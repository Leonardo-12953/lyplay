#!/usr/bin/env python3
"""LYPlay - servidor local: faz proxy dos sites de links.txt e serve o app web.

Sem dependencias externas. Uso: python3 server.py
"""
import gzip
import hashlib
import io
import json
import mimetypes
import os
import re
import socket
import subprocess
import sys
import threading
import time
from xml.sax.saxutils import escape as xml_escape
import urllib.error
import urllib.parse
import urllib.request
import zlib
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

BASE = Path(__file__).resolve().parent
STATIC = BASE / "static"
LINKS_FILE = BASE / "links.txt"
STATE_FILE = BASE / "state.json"   # legado: migrado para state/leonardo.json
STATE_DIR = BASE / "state"         # um arquivo por usuario (progresso/favoritos/prefs)
STATE_DIR.mkdir(exist_ok=True)
USERS = {"leonardo": "Leonardo", "yasmin": "Yasmin", "casal": "Casal"}
DEFAULT_USER = "leonardo"
TV_CACHE = BASE / "tv_cache"       # episodios convertidos para MP4 (formato aceito por TVs)
TV_CACHE.mkdir(exist_ok=True)
TV_CACHE_LIMIT = 5 * 1024 ** 3     # no maximo ~5 GB de episodios em cache
# User-Agent simples: UAs completos de Chrome sao bloqueados pelo Cloudflare destes sites.
UA = "Mozilla/5.0"

_cache = {}          # chave -> (timestamp, valor)
_meta_cache = {}     # host+param -> (timestamp, dados)
_link_mtime = 0
_links_cache = []


def get(url, timeout=25, headers=None):
    h = {"User-Agent": UA, "Accept-Language": "pt-BR,pt;q=0.9,en;q=0.8"}
    if headers:
        h.update(headers)
    req = urllib.request.Request(url, headers=h)
    with urllib.request.urlopen(req, timeout=timeout) as r:
        data = r.read()
        enc = r.headers.get("Content-Encoding", "")
        try:
            if enc == "gzip":
                data = gzip.decompress(data)
            elif enc == "deflate":
                data = zlib.decompress(data, -zlib.MAX_WBITS)
        except Exception:
            pass
        return data, r.headers


def cached(key, ttl, fn):
    now = time.time()
    item = _cache.get(key)
    if item and now - item[0] < ttl:
        return item[1]
    try:
        val = fn()
        _cache[key] = (now, val)
        return val
    except Exception:
        if item:
            return item[1]
        raise


def extract_urls(text):
    """Aceita uma URL por linha, separadas por espaco, virgula ou familiares do WhatsApp."""
    return list(dict.fromkeys(
        u.rstrip(".,;)") for u in re.findall(r'https?://[^\s,;"\'<>]+', text or "")
        if "/detail/" in u
    ))


def links_text():
    try:
        return LINKS_FILE.read_text(encoding="utf-8", errors="ignore")
    except OSError:
        return ""


def write_links(text):
    urls = extract_urls(text)
    if not urls:
        raise ValueError("Nenhum link valido encontrado (precisa conter /detail/)")
    LINKS_FILE.write_text(
        "# LYPlay - um link /detail/ por linha (edite aqui ou no app)\n\n"
        + "\n".join(urls) + "\n", encoding="utf-8")
    global _link_mtime
    _link_mtime = LINKS_FILE.stat().st_mtime
    _links_cache.clear()
    _links_cache.extend(urls)
    _cache.clear()
    return urls


def read_links():
    """Le links.txt na cada requisicao (edicao a quente)."""
    global _link_mtime, _links_cache
    try:
        mtime = LINKS_FILE.stat().st_mtime
    except OSError:
        return _links_cache
    if mtime != _link_mtime:
        _link_mtime = mtime
        _links_cache = extract_urls(links_text())
    return _links_cache


# ---------------- estado por usuario (progresso + favoritos + prefs) ----------------

_state_lock = threading.Lock()


def valid_user(user):
    u = str(user or "").strip().lower()
    return u if u in USERS else DEFAULT_USER


def user_file(user):
    return STATE_DIR / (valid_user(user) + ".json")


def user_name(user):
    return USERS.get(valid_user(user), USERS[DEFAULT_USER])


def request_user(q=None, headers=None):
    """Usuario vem da query (?user=) ou do header X-LYPlay-User."""
    u = ""
    if q:
        u = (q.get("user") or [""])[0]
    if not u and headers:
        u = headers.get("X-LYPlay-User") or ""
    return valid_user(u)


def empty_state():
    return {"progress": {}, "favorites": [], "prefs": {}}


def fill_state(state, data):
    if not isinstance(data, dict):
        return state
    if isinstance(data.get("progress"), dict):
        state["progress"] = data["progress"]
    if isinstance(data.get("favorites"), list):
        state["favorites"] = data["favorites"]
    if isinstance(data.get("prefs"), dict):
        state["prefs"] = data["prefs"]
    return state


def write_state(state, user=DEFAULT_USER):
    """Escrita atomica: nunca corrompe o arquivo se o processo cair no meio."""
    f = user_file(user)
    tmp = f.with_suffix(".tmp")
    tmp.write_text(json.dumps(state, ensure_ascii=False, indent=2), encoding="utf-8")
    os.replace(tmp, f)


def read_state(user=DEFAULT_USER):
    """Cada usuario tem seu proprio progresso/favoritos no servidor."""
    uid = valid_user(user)
    f = user_file(uid)
    state = empty_state()
    try:
        return fill_state(state, json.loads(f.read_text(encoding="utf-8")))
    except (OSError, ValueError, AttributeError):
        pass
    # Migracao unica do arquivo antigo para o Leonardo.
    if uid == DEFAULT_USER and STATE_FILE.is_file():
        try:
            fill_state(state, json.loads(STATE_FILE.read_text(encoding="utf-8")))
            write_state(state, uid)
        except Exception:
            pass
    return state


def update_state(changes, user=DEFAULT_USER):
    uid = valid_user(user)
    with _state_lock:  # evita que dois aparelhos sobrescrevam a mesma escrita
        state = read_state(uid)
        state.setdefault("prefs", {})
        progress = changes.get("progress")
        if isinstance(progress, dict):
            state["progress"].update(progress)
        remove = changes.get("removeProgress")
        if isinstance(remove, list):
            for key in remove:
                state["progress"].pop(str(key), None)
        if "favorites" in changes and isinstance(changes["favorites"], list):
            state["favorites"] = changes["favorites"]
        if "clearProgress" in changes and changes["clearProgress"]:
            state["progress"] = {}
        prefs = changes.get("prefs")
        if isinstance(prefs, dict):
            state["prefs"].update(prefs)
        write_state(state, uid)
        return state


def parse_next_data(html):
    m = re.search(r'<script id="__NEXT_DATA__" type="application/json">(.*?)</script>',
                  html, re.S)
    if not m:
        m = re.search(r'window\.__NEXT_DATA__\s*=\s*(\{.*?\});?\s*</script>', html, re.S)
    if not m:
        raise ValueError("__NEXT_DATA__ nao encontrado")
    return json.loads(m.group(1))["props"]["pageProps"]


def clean_name(name):
    if not name:
        return ""
    return re.sub(r"^\[[^\]]+\]", "", str(name)).strip()


def meta_from_page(url):
    """Extrai dados do titulo + temporadas de qualquer URL /detail/ ."""
    data, _ = get(url)
    p = parse_next_data(data.decode("utf-8", "ignore"))
    host = urllib.parse.urlparse(url).netloc
    param = str(p.get("websiteParam") or "")
    if not param:
        raise ValueError("websiteParam ausente")
    seasons = []
    for s in p.get("seasons") or []:
        sp = s.get("websiteParam")
        if not sp:
            continue
        seasons.append({
            "id": str(s.get("id") or ""),
            "name": s.get("name") or "Temporada",
            "number": s.get("seriesNo"),
            "param": sp,
            "episodes": max(len(s.get("episodes") or []),
                            len(p.get("episodeVo") or []) if
                            (s.get("active") or str(s.get("id")) == str(p.get("id"))) else 0),
            "active": bool(s.get("active")),
        })
    cover = p.get("coverVerticalUrl") or p.get("coverHorizontalUrl") or ""
    # Os sites marcam animes com a tag "Animação". Fallback pelo dominio
    # (321moviesfree e um site de anime) para titulos sem tag preenchida.
    tags = [str(t).lower().strip() for t in (p.get("tagNameList") or [])]
    anime = any(t in ("animação", "animacao", "anime") or "animação" in t
                or "animacao" in t for t in tags)
    if not tags and "321moviesfree" in host:
        anime = True
    ep_count = len(p.get("episodeVo") or [])
    # Alguns sites so preenchem episodeVo parcialmente; a contagem de episodios
    # da temporada e mais confiavel.
    for s in p.get("seasons") or []:
        if s.get("active") or str(s.get("id")) == str(p.get("id")):
            if s.get("episodes"):
                ep_count = max(ep_count, len(s["episodes"]))
    langs = set()
    variants = []
    for d in p.get("dubbingList") or []:
        code = d.get("dubLang") or d.get("audioLanguageCode")
        if code:
            langs.add(str(code))
        vp = d.get("websiteParam")
        if vp and vp != param:
            variants.append({
                "param": vp,
                "host": host,
                "label": "Áudio " + str(d.get("dubLang") or d.get("audioLanguageCode") or "original").upper(),
                "category": "movie" if str(d.get("category")) == "0" else "series",
                "name": clean_name(d.get("name")) or clean_name(p.get("name")),
                "cover": d.get("coverVerticalUrl") or cover,
            })
    # legendas disponiveis (pequena amostra)
    for ev in (p.get("episodeVo") or [])[:1]:
        for sub in ev.get("subtitlingList") or []:
            if sub.get("languageAbbr"):
                langs.add(sub["languageAbbr"])
    return {
        "id": str(p.get("id") or "") or param.split("-")[0],
        "sourceUrl": url,
        "host": host,
        "param": param,
        "baseParam": str(p.get("paramIds") or param.split("-")[0]),
        "title": clean_name(p.get("name")),
        "rawName": p.get("name") or "",
        "category": "movie" if str(p.get("category")) == "0" else "series",
        "anime": bool(anime),
        "tags": tags,
        "cover": cover,
        "backdrop": p.get("coverHorizontalUrl") or cover,
        "description": p.get("introduction") or "",
        "year": None,
        "seasons": seasons,
        "langs": sorted(langs),
        "currentEpisode": int(p.get("currentEpisodeNumber") or 1),
        "totalEpisodes": ep_count,
        "variants": variants,
    }


def expand_library():
    """Le links.txt e inclui todas as temporadas encontradas."""
    out = []
    seen = set()
    for url in read_links():
        try:
            key = url.rstrip("/")
            if key in seen:
                continue
            seen.add(key)
            m = cached("meta:" + key, 6 * 3600, lambda u=key: meta_from_page(u))
            out.append(m)
            # So busca temporadas extras se a pagina principal trouxer a lista.
            for s in m["seasons"]:
                sp = s["param"]
                if not sp or sp == m["param"]:
                    continue
                extra_url = f"https://{m['host']}/pt/detail/{'movie' if m['category']=='movie' else 'drama'}/{sp}/1"
                if extra_url.rstrip("/") in seen:
                    continue
                seen.add(extra_url.rstrip("/"))
                try:
                    extra = cached("meta:" + extra_url, 6 * 3600,
                                   lambda u=extra_url: meta_from_page(u))
                    extra["parentId"] = m["id"]
                    out.append(extra)
                except Exception:
                    pass
            # Versoes de audio/legenda sao titulos separados no site: entram
            # como entradas extras para aproveitar melhor a fonte.
            for v in m.get("variants") or []:
                vurl = f"https://{v['host']}/pt/detail/{'movie' if v['category']=='movie' else 'drama'}/{v['param']}"
                if vurl.rstrip("/") in seen:
                    continue
                seen.add(vurl.rstrip("/"))
                try:
                    extra = cached("meta:" + vurl, 6 * 3600, lambda u=vurl: meta_from_page(u))
                    extra["parentId"] = m["id"]
                    extra["variantLabel"] = v["label"]
                    if v["label"] not in extra["title"]:
                        extra["title"] += " · " + v["label"]
                    out.append(extra)
                except Exception:
                    pass
        except Exception as e:
            print("erro ao ler", url, e, file=sys.stderr)
            # fallback: mostra pelo menos o titulo mesmo se o site falhar
            host = urllib.parse.urlparse(url).netloc
            parts = [x for x in url.rstrip("/").split("/") if x]
            slug = parts[-1] if parts and not parts[-1].isdigit() else (parts[-2] if len(parts) > 1 else "")
            title = slug.split("-", 1)[-1].replace("-", " ").replace("_", " ").strip() or slug
            out.append({
                "id": slug.split("-")[0], "sourceUrl": url, "host": host,
                "param": slug, "baseParam": slug.split("-")[0],
                "title": title.title(),
                "rawName": "", "category": "movie" if "/movie/" in url else "series",
                "cover": "", "backdrop": "", "description": "",
                "seasons": [], "langs": [], "currentEpisode": 1,
                "totalEpisodes": 1, "variants": [], "unavailable": True
            })
    return out


def unique_hosts():
    return list(dict.fromkeys(
        urllib.parse.urlparse(u).netloc for u in read_links()
    ))


def site_search(host, query):
    """Tenta a busca nativa do site (varios nomes de parametro) e retorna_normalizado."""
    key = f"search:{host}:{query.lower()}"
    def load():
        found = []
        for name in ("keyword", "q", "search", "wd"):
            url = f"https://{host}/pt/search?{name}={urllib.parse.quote(query)}"
            try:
                data, _ = get(url, timeout=15)
                p = parse_next_data(data.decode("utf-8", "ignore"))
            except Exception:
                continue
            rows = p.get("searchRes") or p.get("searchResults") or []
            if rows:
                for r in rows:
                    param = r.get("websiteParam")
                    if not param:
                        continue
                    domain = r.get("domain") or host
                    kind = "movie" if str(r.get("domainType")) == "0" else "drama"
                    found.append({
                        "title": clean_name(r.get("name")) or r.get("name") or "Sem título",
                        "cover": r.get("coverVerticalUrl") or "",
                        "category": "movie" if kind == "movie" else "series",
                        "host": domain,
                        "param": param,
                        "url": f"https://{domain}/pt/detail/{kind}/{param}",
                        "fromSite": True,
                    })
                break
        return list({x["url"]: x for x in found}.values())
    return cached(key, 30 * 60, load)


def discover(query):
    query = (query or "").strip()
    if len(query) < 2:
        return []
    results = []
    hosts = unique_hosts()
    # busca local primeiro (instantanea e sempre disponivel)
    for item in expand_library():
        hay = " ".join([item.get("title", ""), item.get("rawName", ""),
                        " ".join(item.get("langs") or []), item.get("description", "")]).lower()
        if query.lower() in hay:
            results.append({
                "title": item["title"], "cover": item.get("cover") or "",
                "category": item.get("category"), "host": item.get("host"),
                "param": item.get("param"), "url": item.get("sourceUrl") or "",
                "episodes": item.get("totalEpisodes"), "inLibrary": True,
                "fromSite": False,
            })
    for host in hosts:
        try:
            for r in site_search(host, query):
                r["inLibrary"] = any(
                    x.get("param") == r["param"] and x.get("host") == r["host"]
                    for x in expand_library()
                )
                results.append(r)
        except Exception:
            pass
    # dedupe por url
    return list({x.get("url") or x["title"]: x for x in results}.values())


def page_meta(host, param):
    key = f"page:{host}:{param}"
    def load():
        url = f"https://{host}/pt/detail/drama/{param}/1"
        try:
            data, _ = get(url)
            return parse_next_data(data.decode("utf-8", "ignore"))
        except Exception:
            # filmes ficam em /detail/movie/ sem numero de episodio
            url = f"https://{host}/pt/detail/movie/{param}"
            data, _ = get(url)
            return parse_next_data(data.decode("utf-8", "ignore"))
    return cached(key, 40 * 60, load)


def build_episode(host, param, ep, is_movie=False, fresh=False):
    """Busca no site os dados do episodio e devolve fontes/legendas."""
    key = f"ep:{host}:{param}:{ep}"
    if (not fresh and key in _cache and time.time() - _cache[key][0] < 15 * 60
            and ep < 100 and '/movie/' not in str(host)):
        # Episodios antigos nao mudam: evita refetch desnecessario ao voltar
        # para um episodio ja assistido (o token e gerado novamente no proxy).
        return _cache[key][1]
    def load():
        url = (f"https://{host}/pt/detail/movie/{param}" if is_movie
               else f"https://{host}/pt/detail/drama/{param}/{ep}")
        data, _ = get(url)
        p = parse_next_data(data.decode("utf-8", "ignore"))
        sources = []
        order = {"GROOT_SD": 0, "GROOT_LD": 1, "GROOT_FD": 2}
        for m in p.get("mediaInfoList") or []:
            u = m.get("mediaUrl")
            if not u:
                continue
            code = m.get("currentDefinition") or ""
            label = {"GROOT_SD": "720p", "GROOT_LD": "540p", "GROOT_FD": "360p"}.get(code, code or "auto")
            sources.append({"url": u, "label": label, "rank": order.get(code, 9)})
        sources.sort(key=lambda x: x["rank"])
        ev = None
        for e in p.get("episodeVo") or []:
            if str(e.get("seriesNo")) == str(ep) or str(e.get("name")) == str(ep):
                ev = e
                break
        subs = []
        if ev:
            for s in ev.get("subtitlingList") or []:
                if s.get("subtitlingUrl") and s.get("languageAbbr"):
                    subs.append({"url": s["subtitlingUrl"],
                                 "label": s.get("language") or s["languageAbbr"],
                                 "lang": s["languageAbbr"]})
        return {"sources": sources, "subtitles": subs,
                "currentEpisode": p.get("currentEpisodeNumber")}
    # fresh=True busca de novo: tokens HLS expiram e a TV precisa de URLs validas.
    return load() if fresh else cached(key, 20 * 60, load)


def abs_url(base, url):
    return urllib.parse.urljoin(base, url)


# ----------------rede / TV (DLNA) ----------------

def lan_ip():
    """IP da maquina na rede local (para celular/TV acessarem o player)."""
    s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    try:
        s.connect(("8.8.8.8", 80))
        return s.getsockname()[0]
    except Exception:
        try:
            return socket.gethostbyname(socket.gethostname())
        except Exception:
            return "127.0.0.1"
    finally:
        s.close()


def lan_info():
    ip = lan_ip()
    port = srv_port.value if hasattr(srv_port, "value") else 8000
    return {"ip": ip, "port": port, "url": f"http://{ip}:{port}"}


class PortHolder:
    value = 8000


srv_port = PortHolder()


def ssdp_devices(timeout=4):
    """Descobre Media Renderers (Smart TVs, Chromecast com DLNA, etc.) na rede."""
    msg = ('M-SEARCH * HTTP/1.1\r\n'
           'HOST: 239.255.255.250:1900\r\n'
           'MAN: "ssdp:discover"\r\n'
           'MX: 2\r\n'
           'ST: urn:schemas-upnp-org:device:MediaRenderer:1\r\n\r\n').encode()
    sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
    sock.setsockopt(socket.IPPROTO_IP, socket.IP_MULTICAST_TTL, 2)
    locations = set()
    try:
        sock.sendto(msg, ("239.255.255.250", 1900))
        end = time.time() + timeout
        sock.settimeout(0.5)
        while time.time() < end:
            try:
                data, _ = sock.recvfrom(65535)
            except socket.timeout:
                continue
            text = data.decode("utf-8", "ignore")
            m = re.search(r'(?i)location:\s*(\S+)', text)
            if m:
                locations.add(m.group(1).strip())
    except Exception as e:
        print("SSDP:", e, file=sys.stderr)
    finally:
        sock.close()
    return list(locations)


def device_info(location):
    """Le o XML do aparelho e extrai o endpoint de controle do AVTransport."""
    data, _ = get(location, timeout=8)
    root = data.decode("utf-8", "ignore")
    name = re.search(r"<friendlyName>(.*?)</friendlyName>", root, re.S | re.I)
    model = re.search(r"<modelName>(.*?)</modelName>", root, re.S | re.I)
    services = re.findall(r"<service>(.*?)</service>", root, re.S | re.I)
    control = None
    for s in services:
        st = re.search(r"<serviceType>(.*?)</serviceType>", s, re.S | re.I)
        cu = re.search(r"<controlURL>(.*?)</controlURL>", s, re.S | re.I)
        if st and cu and "AVTransport" in st.group(1):
            control = urllib.parse.urljoin(location, cu.group(1).strip())
            break
    if not control:
        raise ValueError("Aparelho sem AVTransport (nao aceita reproduzir video)")
    return {
        "location": location,
        "controlURL": control,
        "name": (name.group(1).strip() if name else "TV na rede"),
        "model": (model.group(1).strip() if model else ""),
    }


def soap_call(control_url, action, params):
    body = (f'<?xml version="1.0" encoding="utf-8"?>'
            f'<s:Envelope xmlns:s="http://schemas.xmlsoap.org/soap/envelope/" '
            f's:encodingStyle="http://schemas.xmlsoap.org/soap/encoding/">'
            f'<s:Body><u:{action} xmlns:u="urn:schemas-upnp-org:service:AVTransport:1">'
            + "".join(f"<{k}>{v}</{k}>" for k, v in params.items())
            + f'</u:{action}></s:Body></s:Envelope>')
    req = urllib.request.Request(
        control_url, data=body.encode("utf-8"), method="POST",
        headers={"Content-Type": 'text/xml; charset="utf-8"',
                 "SOAPACTION": f'"urn:schemas-upnp-org:service:AVTransport:1#{action}"',
                 "User-Agent": "LYPlay/1.0"})
    try:
        urllib.request.urlopen(req, timeout=10).read()
    except urllib.error.HTTPError as e:
        err = e.read(400).decode("utf-8", "ignore")
        m = re.search(r"<s:Text>(.*?)</s:Text>", err, re.S)
        if m and "human readable" not in m.group(1):
            raise ValueError(m.group(1)[:120])
        raise
    return True


def soap_query(control_url, action, params):
    """Igual soap_call, mas devolve o XML de resposta (para consultar o estado)."""
    body = ('<?xml version="1.0" encoding="utf-8"?>'
            f'<s:Envelope xmlns:s="http://schemas.xmlsoap.org/soap/envelope/" '
            's:encodingStyle="http://schemas.xmlsoap.org/soap/encoding/">'
            f'<s:Body><u:{action} xmlns:u="urn:schemas-upnp-org:service:AVTransport:1">'
            + "".join(f"<{k}>{v}</{k}>" for k, v in params.items())
            + f'</u:{action}></s:Body></s:Envelope>')
    req = urllib.request.Request(
        control_url, data=body.encode("utf-8"), method="POST",
        headers={"Content-Type": 'text/xml; charset="utf-8"',
                 "SOAPACTION": f'"urn:schemas-upnp-org:service:AVTransport:1#{action}"',
                 "User-Agent": "LYPlay/1.0"})
    return urllib.request.urlopen(req, timeout=10).read().decode("utf-8", "ignore")


def dlna_seconds(text):
    """Converte '0:24:29' ou '0:00:07.584' em segundos."""
    try:
        parts = [float(x) for x in str(text).split(":")]
        return parts[0] * 3600 + parts[1] * 60 + parts[2]
    except Exception:
        return 0.0


def cast_to_tv(device, url, title):
    info = device_info(device)
    # HLS (.m3u8) precisa do MIME correto; alguns renderizadores exigem GET/
    # HTTP com esse tipo, outros aceitam apenas video/mp4.
    mime = ("application/vnd.apple.mpegurl" if ".m3u8" in url.lower()
            else "video/mp4")
    metadata = (
        '<DIDL-Lite xmlns="urn:schemas-upnp-org:metadata-1-0/DIDL-Lite/" '
        'xmlns:dc="http://purl.org/dc/elements/1.1/" '
        'xmlns:upnp="urn:schemas-upnp-org:metadata-1-0/upnp/">'
        '<item id="0" parentID="-1" restricted="1">'
        f'<dc:title>{xml_escape(title or "LYPlay")}</dc:title>'
        '<upnp:class>object.item.videoItem</upnp:class>'
        f'<res protocolInfo="http-get:*:{mime}:*">{xml_escape(url)}</res>'
        '</item></DIDL-Lite>'
    )
    # Samsung recusa SetAVTransportURI enquanto esta tocando: para primeiro.
    try:
        soap_call(info["controlURL"], "Stop", {"InstanceID": "0"})
    except Exception:
        pass
    soap_call(info["controlURL"], "SetAVTransportURI", {
        "InstanceID": "0", "CurrentURI": xml_escape(url),
        "CurrentURIMetaData": xml_escape(metadata),
    })
    soap_call(info["controlURL"], "Play", {"InstanceID": "0", "Speed": "1"})
    return info


# ---------------- MP4 para TVs (a maioria nao toca HLS) ----------------

_tv_jobs = {}
_tv_lock = threading.Lock()


def tv_key(host, param, ep, movie, quality):
    raw = f"{host}|{param}|{ep}|{movie}|{quality}"
    return hashlib.sha1(raw.encode()).hexdigest()[:16]


def tv_status(key):
    with _tv_lock:
        job = dict(_tv_jobs.get(key) or {})
    if not job:
        f = TV_CACHE / (key + ".mp4")
        if f.is_file() and f.stat().st_size > 10000:
            return {"key": key, "status": "ready", "progress": 100,
                    "url": "/tv/" + f.name}
        return {"key": key, "status": "idle", "progress": 0}
    job["key"] = key
    return job


def tv_trim():
    """Mantem o cache dentro do limite, apagando os episodios mais antigos."""
    files = sorted(TV_CACHE.glob("*.mp4"), key=lambda f: f.stat().st_mtime)
    total = sum(f.stat().st_size for f in files)
    for f in files:
        if total <= TV_CACHE_LIMIT:
            break
        try:
            total -= f.stat().st_size
            f.unlink()
            with _tv_lock:
                for k, j in list(_tv_jobs.items()):
                    if j.get("file") == f.name:
                        _tv_jobs.pop(k, None)
        except OSError:
            pass


def tv_worker(key, local, total, final):
    """Converte HLS -> MP4 sem re-codificar (sem perda de qualidade)."""
    tmp = TV_CACHE / (key + ".part.mp4")
    cmd = ["ffmpeg", "-hide_banner", "-loglevel", "error", "-extension_picky", "0",
           "-i", local, "-c", "copy", "-movflags", "+faststart",
           "-progress", "pipe:1", "-nostats", "-y", str(tmp)]
    try:
        proc = subprocess.Popen(cmd, stdout=subprocess.PIPE,
                                stderr=subprocess.DEVNULL, text=True, bufsize=1)
        for line in proc.stdout:
            if not line.startswith(("out_time_us=", "out_time_ms=")):
                continue
            try:
                secs = float(line.split("=", 1)[1])
                if "out_time_ms=" in line:
                    secs /= 1000.0  # ffmpeg antigo: campo em milissegundos
                else:
                    secs /= 1000000.0
            except ValueError:
                continue
            pct = min(99, int(secs / total * 100)) if total else 0
            with _tv_lock:
                if key in _tv_jobs:
                    _tv_jobs[key]["progress"] = pct
        rc = proc.wait()
        if rc != 0 or not tmp.is_file() or tmp.stat().st_size < 10000:
            raise ValueError(f"ffmpeg falhou (codigo {rc})")
        os.replace(tmp, final)
        tv_trim()
        with _tv_lock:
            _tv_jobs[key] = {"status": "ready", "progress": 100,
                             "url": "/tv/" + final.name, "file": final.name}
    except Exception as e:
        try:
            tmp.unlink()
        except OSError:
            pass
        with _tv_lock:
            _tv_jobs[key] = {"status": "error", "progress": 0, "error": str(e)[:200]}
        print("ERRO TV", key, repr(e), file=sys.stderr)


def tv_prepare(host, param, ep, movie, quality="720p"):
    """Prepara o episodio em MP4; se ja estiver pronto/devolve o cache na hora."""
    if not host or not param:
        return {"status": "error", "error": "Episodio sem host/parametro"}
    key = tv_key(host, param, ep, bool(movie), quality)
    current = tv_status(key)
    if current["status"] in ("ready", "preparing"):
        return current
    try:
        d = build_episode(host, param, ep, is_movie=bool(movie), fresh=True)
        if not d["sources"]:
            raise ValueError("Site nao devolveu fontes de video")
        src = next((s["url"] for s in d["sources"] if s["label"] == quality),
                   d["sources"][0]["url"])
        local = (f"http://127.0.0.1:{srv_port.value}/media?url="
                 f"{urllib.parse.quote(src, safe='')}&host={urllib.parse.quote(host, safe='')}")
        playlist, _ = get(local, timeout=40)
        total = sum(float(x) for x in re.findall(
            r"#EXTINF:([\d.]+)", playlist.decode("utf-8", "ignore")))
    except Exception as e:
        return {"key": key, "status": "error", "progress": 0, "error": str(e)[:200]}
    with _tv_lock:
        _tv_jobs[key] = {"status": "preparing", "progress": 0}
    threading.Thread(target=tv_worker, args=(key, local, total, TV_CACHE / (key + ".mp4")),
                     daemon=True).start()
    return tv_status(key)


# ---------------- auto-próximo na TV ----------------

_tv_auto = {}
_tv_auto_lock = threading.Lock()
_tv_owner = {}          # aparelho -> usuario que esta transmitindo
_tv_owner_lock = threading.Lock()


def tv_owner(device):
    with _tv_owner_lock:
        return _tv_owner.get(device)


def tv_set_owner(device, user):
    with _tv_owner_lock:
        _tv_owner[device] = valid_user(user)


def tv_clear_owner(device, user=None):
    with _tv_owner_lock:
        current = _tv_owner.get(device)
        if user and current and current != valid_user(user):
            return False
        _tv_owner.pop(device, None)
        return True


def tv_auto_status(device=None):
    with _tv_auto_lock:
        if device:
            s = _tv_auto.get(device)
            return dict(s) if s else None
        return [dict(s) for s in _tv_auto.values()]


def tv_auto_stop(device, user=None):
    """Para a sessao. Com user, so para se a sessao for desse usuario."""
    with _tv_auto_lock:
        s = _tv_auto.get(device)
        if not s:
            return False
        if user and valid_user(user) != s.get("user"):
            return False
        s["stop"] = True
        _tv_auto.pop(device, None)
        return True


def tv_auto_next(seasons, param, ep):
    seasons = [s for s in (seasons or [])
               if int(s.get("episodes") or 0) > 0 or s.get("param") == param]
    idx = next((i for i, s in enumerate(seasons) if s.get("param") == param), -1)
    if idx < 0:
        return None
    count = int(seasons[idx].get("episodes") or 0)
    if not count or ep < count:
        return param, ep + 1
    for s in seasons[idx + 1:]:
        if int(s.get("episodes") or 0) > 0:
            return s.get("param"), 1
    return None


def tv_auto_loop(device):
    fails = 0
    while True:
        time.sleep(5)
        with _tv_auto_lock:
            s = dict(_tv_auto.get(device) or {})
        if not s or s.get("stop"):
            return
        try:
            ctrl = device_info(device)["controlURL"]
            info = soap_query(ctrl, "GetTransportInfo", {"InstanceID": "0"})
            pos_xml = soap_query(ctrl, "GetPositionInfo", {"InstanceID": "0"})
            m = re.search(r"<CurrentTransportState>(.*?)</CurrentTransportState>", info)
            state = m.group(1) if m else "UNKNOWN"
            m = re.search(r"<RelTime>(.*?)</RelTime>", pos_xml)
            pos = dlna_seconds(m.group(1)) if m else 0.0
            m = re.search(r"<TrackDuration>(.*?)</TrackDuration>", pos_xml)
            dur = dlna_seconds(m.group(1)) if m else 0.0
            fails = 0
        except Exception:
            fails += 1
            if fails >= 6:
                tv_auto_stop(device)
                return
            continue

        if state == "PLAYING":
            with _tv_auto_lock:
                if device in _tv_auto:
                    _tv_auto[device]["played"] = True
                    _tv_auto[device]["pos"] = pos
                    _tv_auto[device]["dur"] = dur
            continue
        if not s.get("played") or state not in ("STOPPED", "NO_MEDIA_PRESENT"):
            continue
        # Parou no meio: foi o usuario, nao fim de episodio.
        if s.get("dur") and s.get("pos") and s["pos"] < s["dur"] * 0.85:
            tv_auto_stop(device)
            return

        nxt = tv_auto_next(s.get("seasons"), s["param"], int(s["ep"]))
        if not nxt:
            tv_auto_stop(device)
            return
        # Marca o episodio anterior como assistido no estado compartilhado.
        try:
            end = s.get("dur") or s.get("pos") or 1
            key = f"{s.get('itemId', '')}|{s['param']}|{s['ep']}"
            update_state({"progress": {key: {
                "itemId": s.get("itemId"), "parentId": None,
                "seasonParam": s["param"], "ep": int(s["ep"]),
                "time": end, "duration": end, "updated": int(time.time() * 1000),
                "title": s.get("title", ""),
            }}}, s.get("user"))
        except Exception:
            pass
        param, ep = nxt
        st = tv_prepare(s["host"], param, ep, s.get("movie", False), s.get("quality", "720p"))
        deadline = time.time() + 900
        while st.get("status") == "preparing" and time.time() < deadline:
            time.sleep(3)
            st = tv_status(st.get("key", ""))
            with _tv_auto_lock:
                if device not in _tv_auto or _tv_auto[device].get("stop"):
                    return
        if st.get("status") != "ready":
            tv_auto_stop(device)
            return
        url = lan_info()["url"] + st["url"]
        title = f"{s.get('baseTitle', 'LYPlay')} • Ep {ep}"
        try:
            cast_to_tv(device, url, title)
        except Exception:
            tv_auto_stop(device)
            return
        with _tv_auto_lock:
            if device in _tv_auto:
                _tv_auto[device].update({"param": param, "ep": ep, "played": False,
                                         "pos": 0, "dur": 0, "title": title})


def tv_auto_start(device, host, param, ep, movie, quality, seasons, item_id, title,
                  user=DEFAULT_USER):
    tv_auto_stop(device)
    session = {"device": device, "user": valid_user(user), "host": host,
               "param": param, "ep": int(ep), "movie": bool(movie),
               "quality": quality or "720p", "seasons": seasons or [],
               "itemId": item_id, "title": title, "baseTitle": title,
               "played": False, "pos": 0, "dur": 0, "stop": False}
    with _tv_auto_lock:
        _tv_auto[device] = session
    threading.Thread(target=tv_auto_loop, args=(device,), daemon=True).start()
    return dict(session)


def serve_tv_file(handler, name):
    """Entrega o MP4 com suporte a Range (a TV precisa para adiantar/voltar)."""
    if not re.fullmatch(r"[a-f0-9]{16}\.mp4", name):
        return handler.text("404", "text/plain", 404)
    f = TV_CACHE / name
    if not f.is_file():
        return handler.text("404", "text/plain", 404)
    size = f.stat().st_size
    start, end = 0, size - 1
    code = 200
    rng = handler.headers.get("Range")
    if rng:
        m = re.match(r"bytes=(\d*)-(\d*)", rng)
        if m:
            if m.group(1):
                start = int(m.group(1))
            if m.group(2):
                end = min(int(m.group(2)), size - 1)
            if start >= size or end < start:
                handler.send_response(416)
                handler.send_header("Content-Range", f"bytes */{size}")
                handler.end_headers()
                return
            code = 206
    handler.send_response(code)
    handler.send_header("Content-Type", "video/mp4")
    handler.send_header("Accept-Ranges", "bytes")
    handler.send_header("Content-Length", str(end - start + 1))
    if code == 206:
        handler.send_header("Content-Range", f"bytes {start}-{end}/{size}")
    handler.send_header("Cache-Control", "public, max-age=86400")
    handler.end_headers()
    if handler.command == "HEAD":
        return
    try:
        with f.open("rb") as fh:
            fh.seek(start)
            rest = end - start + 1
            while rest > 0:
                chunk = fh.read(min(256 * 1024, rest))
                if not chunk:
                    break
                handler.wfile.write(chunk)
                rest -= len(chunk)
    except (BrokenPipeError, ConnectionResetError):
        pass


_rewritten = {}  # url do segmento -> novo m3u8 com o hdntl mais recente


def serve_media(handler, url, host):
    """Proxy de m3u8/segmentos/legendas: adiciona headers e reescreve URLs relativas."""
    key = "media:" + url
    data, headers = cached(key, 3 * 60, lambda: get(
        url, timeout=30, headers={"Referer": f"https://{host}/", "Origin": f"https://{host}"}))
    ctype = headers.get("Content-Type", "").split(";")[0].strip()
    if not ctype:
        ctype = "application/vnd.apple.mpegurl" if ".m3u8" in url else "video/mp2t"
    raw_ctype = headers.get("Content-Type", "")
    is_playlist = (".m3u8" in url or "mpegurl" in ctype
                   or "mpegURL" in raw_ctype or "#EXTM3U" in data[:20].decode("utf-8", "ignore"))

    if is_playlist:
        text = data.decode("utf-8", "ignore")
        out = []
        base = url
        if "#EXT-X-PLAYLIST-TYPE:VOD" in text:
            _rewritten[url] = text
        for line in text.splitlines():
            if line.startswith("#"):
                if "URI=" in line:
                    line = re.sub(r'URI="([^"]+)"',
                                  lambda m: 'URI="/media?url=' + urllib.parse.quote(abs_url(base, m.group(1))) + '&host=' + urllib.parse.quote(host) + '"', line)
                out.append(line)
            elif line.strip():
                seg = abs_url(base, line.strip())
                out.append("/media?url=" + urllib.parse.quote(seg) + "&host=" + urllib.parse.quote(host))
                if "#EXT-X-BYTERANGE" not in text and "hdntl" in seg:
                    _rewritten[seg] = text
        data = ("\n".join(out) + "\n").encode()
    elif url in _rewritten and "hdntl" in url:
        # Token hdntl expira rapido: se o segmento falhar, recarrega o m3u8 e
        # reescreve o mesmo segmento com o token novo (transparente para o player).
        playlist = _rewritten[url]
        playlist_url = next((u for u, t in _rewritten.items() if t == playlist and ".m3u8" in u), None)
        if playlist_url:
            try:
                fresh, _ = get(playlist_url, timeout=30,
                               headers={"Referer": f"https://{host}/", "Origin": f"https://{host}"})
                text = fresh.decode("utf-8", "ignore")
                base = playlist_url
                for line in text.splitlines():
                    if line.startswith("#") or not line.strip():
                        continue
                    seg = abs_url(base, line.strip())
                    _rewritten[seg] = text
                    if urllib.parse.urlsplit(seg).path == urllib.parse.urlsplit(url).path:
                        try:
                            data, headers = get(seg, timeout=30,
                                                headers={"Referer": f"https://{host}/", "Origin": f"https://{host}"})
                            ctype = headers.get("Content-Type", "").split(";")[0].strip() or "video/mp2t"
                            break
                        except Exception:
                            pass
            except Exception:
                pass
    handler.send_response(200)
    handler.send_header("Content-Type", ctype)
    handler.send_header("Access-Control-Allow-Origin", "*")
    handler.send_header("Cache-Control", "public, max-age=60")
    handler.send_header("Content-Length", str(len(data)))
    handler.end_headers()
    if handler.command != "HEAD":
        handler.wfile.write(data)


_image_cache = {}     # url -> (timestamp, content-type, bytes)


def serve_image(handler, raw_url):
    """Proxy de capas: os sites bloqueiam <img> vindo de outro dominio (hotlink)."""
    parts = urllib.parse.urlsplit(raw_url)
    if parts.scheme not in ("http", "https"):
        return handler.text("bad url", "text/plain", 400)
    # URL pode vir com caracteres chineses no nome do arquivo.
    target = urllib.parse.urlunsplit((
        parts.scheme, parts.netloc,
        urllib.parse.quote(parts.path, safe="/%"),
        urllib.parse.quote(parts.query, safe="=&%"),
        ""))
    item = _image_cache.get(target)
    if not item or time.time() - item[0] > 24 * 3600:
        site = parts.netloc.split(".", 1)[-1] if parts.netloc.startswith("img.") else parts.netloc
        data, headers = get(target, timeout=20, headers={
            "Referer": f"https://{site}/", "Origin": f"https://{site}",
            "Accept": "image/avif,image/webp,image/png,image/jpeg,*/*",
        })
        ctype = headers.get("Content-Type", "").split(";")[0].strip()
        if not ctype.startswith("image/"):
            raise ValueError("A URL nao e uma imagem")
        item = (time.time(), ctype, data)
        _image_cache[target] = item
    handler.send_response(200)
    handler.send_header("Content-Type", item[1])
    handler.send_header("Cache-Control", "public, max-age=86400")
    handler.send_header("Content-Length", str(len(item[2])))
    handler.end_headers()
    if handler.command != "HEAD":
        handler.wfile.write(item[2])


class Handler(BaseHTTPRequestHandler):
    server_version = "LYPlay/1.0"

    def log_message(self, fmt, *args):
        print("[%s] %s" % (self.address_string(), fmt % args), file=sys.stderr)

    def json(self, obj, status=200):
        data = json.dumps(obj, ensure_ascii=False).encode()
        self.send_response(status)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Access-Control-Allow-Origin", "*")
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def text(self, data, ctype, status=200, cache=0):
        if isinstance(data, str):
            data = data.encode()
        self.send_response(status)
        self.send_header("Content-Type", ctype)
        self.send_header("Cache-Control", f"public, max-age={cache}")
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        if self.command != "HEAD":
            self.wfile.write(data)

    def static_file(self, path):
        rel = path.lstrip("/")
        if not rel:
            rel = "index.html"
        f = (STATIC / rel).resolve()
        if STATIC not in f.parents and f != STATIC:
            return self.text("404", "text/plain", 404)
        if not f.is_file():
            return self.text("404", "text/plain", 404)
        ctype = mimetypes.guess_type(str(f))[0] or "application/octet-stream"
        if ctype.startswith("text/") or ctype in ("application/javascript", "application/json"):
            ctype += "; charset=utf-8"
        self.text(f.read_bytes(), ctype, cache=0)

    def do_HEAD(self):
        self.do_GET()

    def do_POST(self):
        parsed = urllib.parse.urlparse(self.path)
        q = urllib.parse.parse_qs(parsed.query)
        user = request_user(q, self.headers)
        try:
            length = int(self.headers.get("Content-Length", "0"))
            body = json.loads(self.rfile.read(length).decode("utf-8") or "{}")
        except Exception as e:
            return self.json({"error": "JSON invalido: " + str(e)}, 400)
        if parsed.path == "/api/tv/autonext/stop":
            device = str(body.get("device") or "")
            if not tv_auto_stop(device, user):
                owner = tv_owner(device)
                if owner and owner != user:
                    return self.json({"error": f"A TV está com {user_name(owner)}",
                                      "owner": owner, "name": user_name(owner)}, 409)
            return self.json({"ok": True})
        if parsed.path == "/api/tv/autonext/start":
            device = str(body.get("device") or "")
            owner = tv_owner(device)
            if owner and owner != user and not body.get("takeover"):
                return self.json({"error": f"A TV está com {user_name(owner)}",
                                  "owner": owner, "name": user_name(owner)}, 409)
            try:
                tv_set_owner(device, user)
                session = tv_auto_start(
                    device, str(body.get("host") or ""),
                    str(body.get("param") or ""), int(body.get("ep") or 1),
                    bool(body.get("movie")), str(body.get("quality") or "720p"),
                    body.get("seasons") or [], str(body.get("itemId") or ""),
                    str(body.get("baseTitle") or "LYPlay"), user)
                return self.json({"ok": True, "session": session})
            except Exception as e:
                return self.json({"error": str(e)}, 400)
        if parsed.path == "/api/tv/prepare":
            try:
                return self.json(tv_prepare(
                    str(body.get("host") or ""), str(body.get("param") or ""),
                    int(body.get("ep") or 1), bool(body.get("movie")),
                    str(body.get("quality") or "720p")))
            except Exception as e:
                return self.json({"error": str(e)}, 400)
        if parsed.path == "/api/cast":
            device = str(body.get("device") or "")
            owner = tv_owner(device)
            if owner and owner != user and not body.get("takeover"):
                return self.json({"error": f"A TV está com {user_name(owner)}",
                                  "owner": owner, "name": user_name(owner)}, 409)
            try:
                info = cast_to_tv(device, body.get("url", ""), body.get("title", ""))
                tv_set_owner(device, user)
                return self.json({"ok": True, "device": info, "user": user})
            except Exception as e:
                if owner:
                    tv_set_owner(device, owner)
                return self.json({"error": str(e)}, 502)
        if parsed.path == "/api/cast/stop":
            device = str(body.get("device") or "")
            if not tv_clear_owner(device, user):
                owner = tv_owner(device)
                return self.json({"error": f"A TV está com {user_name(owner)}",
                                  "owner": owner, "name": user_name(owner)}, 409)
            tv_auto_stop(device, user)
            try:
                info = device_info(device)
                soap_call(info["controlURL"], "Stop", {"InstanceID": "0"})
                return self.json({"ok": True})
            except Exception as e:
                tv_set_owner(device, user)
                return self.json({"error": str(e)}, 502)
        if parsed.path == "/api/state":
            try:
                return self.json(update_state(body, user))
            except Exception as e:
                return self.json({"error": str(e)}, 400)
        if parsed.path != "/api/links":
            return self.text("404", "text/plain", 404)
        try:
            text = body.get("text")
            if text is None:
                urls = body.get("links") or []
                if not isinstance(urls, list):
                    return self.json({"error": "links deve ser uma lista"}, 400)
                text = "\n".join(str(u) for u in urls)
            if body.get("append"):
                text = links_text() + "\n" + text
            urls = write_links(text)
            return self.json({"ok": True, "links": urls, "items": expand_library()})
        except Exception as e:
            return self.json({"error": str(e)}, 400)

    def do_GET(self):
        parsed = urllib.parse.urlparse(self.path)
        path = parsed.path
        q = urllib.parse.parse_qs(parsed.query)
        try:
            if path == "/api/users":
                return self.json({"users": [{"id": k, "name": v} for k, v in USERS.items()]})
            if path == "/api/state":
                return self.json(read_state(request_user(q, self.headers)))
            if path == "/api/tv/status":
                return self.json(tv_status((q.get("key") or [""])[0]))
            if path == "/api/tv/owner":
                dev = (q.get("device") or [""])[0]
                owner = tv_owner(dev)
                return self.json({"owner": owner,
                                  "name": user_name(owner) if owner else None})
            if path == "/api/tv/autonext/status":
                dev = (q.get("device") or [""])[0]
                return self.json({"session": tv_auto_status(dev) if dev else tv_auto_status()})
            if path.startswith("/tv/") and path.endswith(".mp4"):
                return serve_tv_file(self, path[4:])
            if path == "/api/network":
                return self.json(lan_info())
            if path == "/api/devices":
                refresh = (q.get("refresh") or ["0"])[0] == "1"
                if refresh:
                    _cache.pop("devices", None)
                def scan():
                    out = []
                    for loc in ssdp_devices(4):
                        try:
                            out.append(device_info(loc))
                        except Exception:
                            pass
                    return out
                return self.json({"devices": cached("devices", 60, scan)})
            if path == "/api/links":
                return self.json({"links": read_links(), "text": links_text()})
            if path == "/api/discover":
                query = (q.get("q") or [""])[0]
                return self.json({"results": discover(query),
                                  "hosts": unique_hosts(), "query": query})
            if path == "/api/library":
                return self.json({"items": expand_library()})
            if path == "/api/reload":
                _cache.clear()
                _meta_cache.clear()
                return self.json({"ok": True, "items": expand_library()})
            if path == "/api/episodes":
                host = (q.get("host") or [""])[0]
                param = (q.get("param") or [""])[0]
                if not host or not param:
                    return self.json({"error": "host/param obrigatorios"}, 400)
                p = page_meta(host, param)
                eps = []
                for e in p.get("episodeVo") or []:
                    eps.append({"number": int(e.get("seriesNo") or e.get("name") or 0),
                                "title": e.get("name") or "",
                                "image": e.get("imageUrl") or ""})
                seasons = []
                for s in p.get("seasons") or []:
                    if not s.get("websiteParam"):
                        continue
                    seasons.append({"name": s.get("name") or "Temporada",
                                    "param": s["websiteParam"],
                                    "active": bool(s.get("active")),
                                    "episodes": max(len(s.get("episodes") or []),
                                                    len(eps) if s.get("active") else 0)})
                return self.json({"episodes": eps, "seasons": seasons,
                                  "currentEpisode": int(p.get("currentEpisodeNumber") or 1)})
            if path == "/api/play":
                host = (q.get("host") or [""])[0]
                param = (q.get("param") or [""])[0]
                ep = int((q.get("ep") or ["1"])[0])
                is_movie = (q.get("movie") or ["0"])[0] == "1"
                if not host or not param:
                    return self.json({"error": "host/param obrigatorios"}, 400)
                return self.json(build_episode(host, param, ep, is_movie))
            if path == "/image":
                url = (q.get("url") or [""])[0]
                if not url.startswith(("http://", "https://")):
                    return self.text("bad url", "text/plain", 400)
                return serve_image(self, url)
            if path == "/media":
                url = (q.get("url") or [""])[0]
                # parse_qs nao converte '+' em espaco: usa %20 no lugar (o site
                # aceita espacos codificados, mas nao aceita '+').
                url = url.replace(" ", "%20")
                host = (q.get("host") or [""])[0] or urllib.parse.urlparse(url).netloc
                if not url.startswith("https://"):
                    return self.text("bad url", "text/plain", 400)
                return serve_media(self, url, host)
            return self.static_file(path)
        except urllib.error.HTTPError as e:
            return self.json({"error": f"HTTP {e.code} no site de origem"}, 502)
        except Exception as e:
            print("ERRO", path, repr(e), file=sys.stderr)
            return self.json({"error": str(e)}, 502)


if __name__ == "__main__":
    port = int(os.environ.get("PORT", "8000"))
    srv = None
    # Se a porta estiver ocupada (ex.: outra instancia aberta), tenta as proximas.
    for attempt in range(20):
        candidate = port + attempt
        try:
            srv = ThreadingHTTPServer(("0.0.0.0", candidate), Handler)
            port = candidate
            break
        except OSError:
            continue
    if srv is None:
        print(f"Nao foi possivel abrir uma porta entre {port} e {port + 19}.")
        print("Feche outros programas ou rode: PORT=9000 python3 server.py")
        sys.exit(1)
    srv_port.value = port
    print(f"LYPlay rodando em http://localhost:{port}")
    print(f"Rede local: {lan_info()['url']}")
    print("Abra esse endereco no navegador. Ctrl+C para parar.")
    try:
        srv.serve_forever()
    except KeyboardInterrupt:
        print("\nAte mais!")
