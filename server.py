#!/usr/bin/env python3
"""LYPlay: proxy dos sites de links.txt + app web, com login e permissoes.

Sem dependencias externas para uso local: python3 server.py
Para producao: gunicorn --workers 2 --threads 8 --bind 127.0.0.1:8000 wsgi:application
"""
import hashlib
import io
import ipaddress
import json
import mimetypes
import os
import re
import shutil
import sys
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone
import urllib.error
import urllib.parse
import urllib.request
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

import auth
import bytecache
import diagnostics
import netguard
import storage

BASE = Path(__file__).resolve().parent
STATIC = BASE / "static"
DATA_DIR = storage.set_data_dir(os.environ.get("LYPLAY_DATA_DIR"))
LINKS_FILE = DATA_DIR / "links.txt"
STATE_FILE = DATA_DIR / "state.json"   # legado: migrado para state/leonardo.json
STATE_DIR = DATA_DIR / "state"         # um arquivo por usuario (progresso/favoritos/prefs)
STATE_DIR.mkdir(exist_ok=True)
DEFAULT_USER = "leonardo"              # somente para migrar o estado legado
DEFAULT_BIND = "127.0.0.1"
IDLE_TIMEOUT = 60                      # segundos sem request antes de fechar a conexao
REQUEST_QUEUE_SIZE = 128               # conexoes pendentes no backlog do socket


def resolve_bind(value=None):
    """Resolve o bind: loopback por padrao; 0.0.0.0 so quando explicito."""
    if value is None:
        value = os.environ.get("LYPLAY_BIND", DEFAULT_BIND)
    value = str(value or "").strip()
    return value or DEFAULT_BIND


def bind_is_loopback(value):
    """True para 127.0.0.0/8, ::1 e localhost; False para 0.0.0.0/:: e outros."""
    value = str(value or "").strip().lower()
    if value == "localhost":
        return True
    try:
        return ipaddress.ip_address(value.split("%", 1)[0]).is_loopback
    except ValueError:
        return False


def bind_warning(value=None):
    """Mensagem de aviso quando o servidor nao esta restrito ao loopback."""
    resolved = resolve_bind(value)
    if bind_is_loopback(resolved):
        return None
    return ("AVISO: LYPlay esta escutando em %s (fora do loopback). "
            "Use 127.0.0.1 atras de Nginx ou limite a porta no firewall." % resolved)


BIND = resolve_bind()
# User-Agent simples: UAs completos de Chrome sao bloqueados pelo Cloudflare destes sites.
UA = "Mozilla/5.0"

if DATA_DIR.resolve() == STATIC or STATIC in DATA_DIR.resolve().parents:
    raise SystemExit("LYPLAY_DATA_DIR nao pode ficar dentro de static/")

auth.configure(DATA_DIR)
netguard.configure()

# Somente estes tipos podem sair do proxy de midia para o navegador.
MEDIA_TYPES = {
    "application/vnd.apple.mpegurl", "application/x-mpegurl", "application/mpegurl",
    "video/mp2t", "video/mp4", "video/webm", "text/vtt", "application/x-subrip",
    "application/octet-stream",
}
IMAGE_TYPES = {"image/jpeg", "image/png", "image/webp", "image/avif", "image/gif"}

ByteBudgetCache = bytecache.ByteBudgetCache

# Orcamentos iniciais (bytes). Valores invalidos ou abaixo de 1 KiB usam o padrao.
CACHE_META_MAX_BYTES = bytecache.env_bytes(
    "LYPLAY_CACHE_METADATA_BYTES", 32 * 1024 * 1024)
CACHE_MEDIA_MAX_BYTES = bytecache.env_bytes(
    "LYPLAY_CACHE_MEDIA_BYTES", 128 * 1024 * 1024)
CACHE_IMAGE_MAX_BYTES = bytecache.env_bytes(
    "LYPLAY_CACHE_IMAGES_BYTES", 64 * 1024 * 1024)
CACHE_PLAYLIST_MAX_BYTES = bytecache.env_bytes(
    "LYPLAY_CACHE_PLAYLISTS_BYTES", 16 * 1024 * 1024)
# Compatibilidade com o nome usado nos testes de contrato da Etapa 0.
CACHE_MAX_BYTES = CACHE_META_MAX_BYTES

MEDIA_TTL = 3 * 60
IMAGE_TTL = 24 * 3600
PLAYLIST_TTL = 6 * 3600

# Metadados/paginas ficam separados da midia para que um filme grande nao
# expulse o catalogo (e vice-versa). O cache de playlists guarda apenas o mapa
# segmento -> playlist usado para renovar tokens hdntl; o texto do m3u8 ja e
# servido pelo cache de midia e nao precisa ser duplicado.
_cache = bytecache.ByteBudgetCache(CACHE_META_MAX_BYTES, name="metadados")
_media_cache = bytecache.ByteBudgetCache(CACHE_MEDIA_MAX_BYTES, name="midia")
_rewritten = bytecache.ByteBudgetCache(
    CACHE_PLAYLIST_MAX_BYTES, name="playlists")
_image_cache = bytecache.ByteBudgetCache(CACHE_IMAGE_MAX_BYTES, name="imagens")

_link_mtime = 0
_links_cache = []
_started = time.time()

# Cache persistente SOMENTE da biblioteca (titulos/metadados). Nunca guarda
# fontes de midia: /api/play e /api/cast/prepare buscam o episodio frescos.
LIBRARY_CACHE_FILE = "library-cache.json"
LIBRARY_CACHE_REFRESH_TTL = 1800
_library_refresh_lock = threading.Lock()
_library_refreshing = False
_library_last_refresh_attempt = 0.0

# Busca educada as fontes na remontagem da biblioteca: no maximo 2 buscas
# simultaneas por host, com intervalo minimo entre inicios do mesmo host.
# Apos um 429/rate-limit, o host fica em cooldown nesta remontagem e nas
# seguintes (memoria do processo) por HOST_RATE_LIMIT_COOLDOWN segundos.
HOST_FETCH_MAX_CONCURRENT = 2
HOST_FETCH_MIN_INTERVAL = 0.35
HOST_RATE_LIMIT_COOLDOWN = 1800
_host_fetch_semaphores = {}
_host_fetch_semaphores_lock = threading.Lock()
_host_last_start = {}
_host_pace_lock = threading.Lock()
_host_cooldown_until = {}

# Diagnostico somente-leitura: prazo/entradas por cache, sem expor conteudo.
diagnostics.register_cache("server._cache", _cache)
diagnostics.register_cache("server._media_cache", _media_cache)
diagnostics.register_cache("server._rewritten", _rewritten)
diagnostics.register_cache("server._image_cache", _image_cache)


def redact(text) -> str:
    """Nunca escrever URLs dos links, tokens de m3u8 ou CSRF nos logs."""
    s = str(text)
    s = re.sub(r'https?://[^\s<>"\')\]]+', '[link-redacted]', s)
    s = re.sub(r'(?i)([?&](?:url|csrf|token|cast)[^=]*=)[^&\s]+', r'\1[redacted]', s)
    s = re.sub(r'(?i)(hdntl=)[^&\s]+', r'\1[redacted]', s)
    return s[:500]


def client_ip(handler) -> str:
    return (getattr(handler, "client_ip", None)
            or (handler.client_address[0] if getattr(handler, "client_address", None) else "local"))


def _headers():
    return {"User-Agent": UA, "Accept-Language": "pt-BR,pt;q=0.9,en;q=0.8"}


def get(url, timeout=25, headers=None):
    h = _headers()
    if headers:
        h.update(headers)
    data, _, _ = netguard.get(url, timeout=timeout, headers=h, purpose="asset")
    return data, {}  # cabecalhos nao sao mais necessarios fora dos proxies


def get_source(url, timeout=10, headers=None):
    h = _headers()
    if headers:
        h.update(headers)
    return netguard.get(url, timeout=timeout, headers=h, purpose="source")[0:2]


def cached(key, ttl, fn):
    """Serve do cache por TTL; se o refetch falhar, usa a entrada vencida."""
    cache = _media_cache if str(key).startswith("media:") else _cache
    found, fresh, old = cache.lookup(key)
    if found and fresh:
        return old
    try:
        val = fn()
        cache.set(key, val, ttl)
        return val
    except Exception:
        if found:
            return old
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


def normalize_links(urls):
    """Valida destinos e remove duplicidades, mantendo a ordem original."""
    out = []
    for raw in urls or []:
        url = str(raw or "").strip()
        if "/detail/" not in url:
            raise ValueError("Link invalido (precisa conter /detail/)")
        try:
            parsed = netguard.validate_url(url, "source", resolve=False)
        except ValueError as e:
            raise ValueError("Link bloqueado: " + str(e)) from e
        url = netguard.url_string(parsed)
        if url not in out:
            out.append(url)
            netguard.add_source_host(parsed.hostname)
    return out


def _hosts_from_links(urls):
    """Converte URLs da lista em hosts para a allowlist anti-SSRF."""
    return [urllib.parse.urlsplit(u).hostname or "" for u in urls]


def sync_source_hosts():
    netguard.set_source_hosts(_hosts_from_links(read_links()))


def _refresh_links_cache(text=None):
    global _link_mtime, _links_cache
    _links_cache = extract_urls(text if text is not None else links_text())
    try:
        _link_mtime = LINKS_FILE.stat().st_mtime
    except OSError:
        _link_mtime = 0
    _cache.clear()
    _media_cache.clear()
    sync_source_hosts()
    return list(_links_cache)


def append_links(urls):
    """Append atomico: dois usuarios simultaneos nao se sobrescrevem."""
    if len(urls or []) > 50:
        raise ValueError("Maximo de 50 links por vez")
    with storage.file_lock():
        new = normalize_links(urls)
        existing = extract_urls(links_text())
        final = existing + [u for u in new if u not in existing]
        if not new:
            return final
        content = links_text().rstrip()
        content = (content + "\n" if content else "") + "\n".join(
            u for u in final if u not in existing) + "\n"
        storage.atomic_write_text(LINKS_FILE, content)
        return _refresh_links_cache(content)


def replace_links(text):
    """Somente administrador: substitui a lista completa."""
    urls = normalize_links(extract_urls(text))
    if not urls:
        raise ValueError("Nenhum link valido encontrado (precisa conter /detail/)")
    with storage.file_lock():
        storage.atomic_write_text(
            LINKS_FILE,
            "# LYPlay - um link /detail/ por linha (edite aqui ou no app)\n\n"
            + "\n".join(urls) + "\n")
        return _refresh_links_cache()


def read_links():
    """Le links.txt em cada requisicao (edicao a quente)."""
    global _link_mtime, _links_cache
    try:
        mtime = LINKS_FILE.stat().st_mtime
    except OSError:
        return _links_cache
    if mtime != _link_mtime:
        _link_mtime = mtime
        _links_cache = extract_urls(links_text())
        netguard.set_source_hosts(_hosts_from_links(_links_cache))
    return _links_cache


# ---------------- migracao segura do catalogo (links.txt) ----------------

def _link_entry_count(data: bytes) -> int:
    """Conta links (ignora linhas vazias e comentarios), sem expor conteudo."""
    return sum(1 for line in data.decode("utf-8", errors="ignore").splitlines()
               if line.strip() and not line.strip().startswith("#"))


def _migration_paths(source=None) -> tuple[Path, Path]:
    src = Path(source).expanduser() if source else BASE / "links.txt"
    if not src.is_absolute():
        src = BASE / src
    return src.resolve(), LINKS_FILE


def migrate_links(source=None) -> dict:
    """Copia o catalogo atual para LYPLAY_DATA_DIR sem sobrescrever nada.

    Origem padrao: links.txt ao lado do codigo (ou --from / LYPLAY_LINKS_SOURCE).
    Destino: LINKS_FILE, que respeita LYPLAY_DATA_DIR.

    Regras: se o destino ja existir, nada e alterado; antes de copiar, um backup
    da origem e gravado em LYPLAY_BACKUP_DIR (padrao: <dados>/backups). A copia e
    byte a byte: sem normalizar quebras de linha, deduplicar ou reordenar links.
    """
    src, dst = _migration_paths(source)
    with storage.file_lock():
        if dst.exists():
            return {
                "status": "skipped", "source": str(src), "destination": str(dst),
                "backup": None, "entries": 0, "bytes": 0,
                "reason": "destino-existente",
            }
        if not src.is_file():
            raise FileNotFoundError(f"arquivo de origem nao encontrado: {src}")
        if src.resolve() == dst.resolve():
            return {
                "status": "skipped", "source": str(src), "destination": str(dst),
                "backup": None, "entries": 0, "bytes": 0, "reason": "mesmo-arquivo",
            }

        data = src.read_bytes()
        backup_dir = Path(os.environ.get("LYPLAY_BACKUP_DIR")
                          or (storage.data_dir() / "backups")).expanduser()
        if not backup_dir.is_absolute():
            backup_dir = BASE / backup_dir
        backup_dir = backup_dir.resolve()
        backup_dir.mkdir(parents=True, exist_ok=True, mode=0o700)
        stamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%S%fZ")
        backup = backup_dir / f"links.txt.pre-migrate.{stamp}.bak"
        shutil.copy2(src, backup)
        storage.atomic_write_bytes(dst, data)

    if dst.read_bytes() != data:
        raise OSError("catalogo migrado nao confere com a origem")
    return {
        "status": "migrated", "source": str(src), "destination": str(dst),
        "backup": str(backup), "entries": _link_entry_count(data),
        "bytes": len(data), "reason": None,
    }


def migrate_cli(argv: list[str]) -> int:
    source = None
    if "--from" in argv:
        i = argv.index("--from")
        if i + 1 >= len(argv):
            print("ERRO: --from requer um caminho", file=sys.stderr)
            return 2
        source = argv[i + 1]
        extras = [a for j, a in enumerate(argv) if j not in (i, i + 1)]
        if extras:
            print("ERRO: argumento desconhecido: " + redact(" ".join(extras)),
                  file=sys.stderr)
            return 2
    elif os.environ.get("LYPLAY_LINKS_SOURCE"):
        source = os.environ["LYPLAY_LINKS_SOURCE"]
    elif argv:
        print("ERRO: argumento desconhecido: " + redact(" ".join(argv)),
              file=sys.stderr)
        return 2

    try:
        result = migrate_links(source)
    except (OSError, ValueError) as exc:
        print("Falha na migracao: " + redact(str(exc)), file=sys.stderr)
        return 1

    if result["status"] == "migrated":
        print("Catalogo migrado com backup: "
              f"{result['entries']} links, {result['bytes']} bytes.")
        print(f"Destino: {result['destination']}")
        print(f"Backup: {result['backup']}")
    else:
        print("Destino ja possui links.txt; nada foi alterado.")
        print(f"Destino: {result['destination']}")
    return 0


# ---------------- estado por usuario (progresso + favoritos + prefs) ----------------

def valid_user(user):
    """Identidade sempre vem da sessao; nunca de params do navegador."""
    u = str(user or "").strip().lower()
    return u if re.fullmatch(r"[a-z0-9_][a-z0-9_.-]{1,31}", u) else DEFAULT_USER


def user_file(user):
    return STATE_DIR / (valid_user(user) + ".json")


def user_name(user):
    rec = auth.get_user(user)
    return (rec or {}).get("name") or valid_user(user)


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


def _write_state_unlocked(state, user=DEFAULT_USER):
    """Escrita atomica; chamador ja deteve storage.file_lock()."""
    storage.atomic_write_text(
        user_file(user), json.dumps(state, ensure_ascii=False, indent=2))


def write_state(state, user=DEFAULT_USER):
    """Escrita atomica e com lock entre threads/workers."""
    with storage.file_lock():
        _write_state_unlocked(state, user)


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
            _write_state_unlocked(state, uid)
        except Exception:
            pass
    return state


def update_state(changes, user=DEFAULT_USER):
    uid = valid_user(user)
    # Lock entre threads E workers: toda a transacao leitura+escrita e atomica.
    with storage.file_lock():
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
        _write_state_unlocked(state, uid)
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


def _is_ptbr(code):
    """So PT-BR entra na biblioteca (decisao do Leonardo em 26/12/2026)."""
    c = str(code or "").strip().lower().replace("_", "-")
    return c in {"pt", "pt-br", "portuguese", "brazilian portuguese"} or c.startswith("pt-br-")


def meta_from_page(url):
    """Extrai dados do titulo + temporadas de qualquer URL /detail/ ."""
    data, _ = get_source(url)
    text = data.decode("utf-8", "ignore")
    netguard.learn_from_text(text)
    p = parse_next_data(text)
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
        if code and _is_ptbr(code):
            langs.add(str(code))
        vp = d.get("websiteParam")
        if vp and vp != param and _is_ptbr(code):
            variants.append({
                "param": vp,
                "host": host,
                "lang": str(code).strip(),
                "label": "Áudio " + str(code or "original").upper(),
                "category": "movie" if str(d.get("category")) == "0" else "series",
                "name": clean_name(d.get("name")) or clean_name(p.get("name")),
                "cover": d.get("coverVerticalUrl") or cover,
            })
    # legendas disponiveis (pequena amostra)
    for ev in (p.get("episodeVo") or [])[:1]:
        for sub in ev.get("subtitlingList") or []:
            if sub.get("languageAbbr") and _is_ptbr(sub["languageAbbr"]):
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


def _host_fetch_semaphore(host):
    with _host_fetch_semaphores_lock:
        sem = _host_fetch_semaphores.get(host)
        if sem is None:
            sem = threading.Semaphore(HOST_FETCH_MAX_CONCURRENT)
            _host_fetch_semaphores[host] = sem
        return sem


def _host_in_cooldown(host):
    return time.monotonic() < _host_cooldown_until.get(host, 0.0)


def _wait_host_turn(host):
    with _host_pace_lock:
        now = time.monotonic()
        start = max(now, _host_last_start.get(host, 0.0) + HOST_FETCH_MIN_INTERVAL)
        _host_last_start[host] = start
    delay = start - now
    if delay > 0:
        time.sleep(delay)


def _is_rate_limit_error(e):
    if not isinstance(e, urllib.error.HTTPError):
        return False
    if e.code == 429:
        return True
    try:
        body = e.read().decode("utf-8", "ignore").lower()
    except Exception:
        return False
    return "1015" in body or "rate limit" in body or "too many requests" in body


def _polite_fetch(host, fn):
    """Executa fn() respeitando concorrencia/espacamento/cooldown por host."""
    host = netguard.normalize_host(host)
    if _host_in_cooldown(host):
        raise ValueError("host em cooldown por rate limit")
    with _host_fetch_semaphore(host):
        if _host_in_cooldown(host):
            raise ValueError("host em cooldown por rate limit")
        _wait_host_turn(host)
        try:
            return fn()
        except Exception as e:
            if _is_rate_limit_error(e):
                try:
                    e.close()
                except Exception:
                    pass
                _host_cooldown_until[host] = time.monotonic() + HOST_RATE_LIMIT_COOLDOWN
                print("rate limit em fonte; host em cooldown nesta remontagem",
                      file=sys.stderr)
            raise


def _fetch_meta_polite(url):
    host = netguard.normalize_host(urllib.parse.urlparse(url).netloc)
    return _polite_fetch(host, lambda: meta_from_page(url))


def _meta_cached(url):
    return cached("meta:" + url, 6 * 3600, lambda u=url: _fetch_meta_polite(u))


def _fallback_item(url):
    # Mostra pelo menos o titulo mesmo se o site falhar.
    host = urllib.parse.urlparse(url).netloc
    parts = [x for x in url.rstrip("/").split("/") if x]
    slug = parts[-1] if parts and not parts[-1].isdigit() else (parts[-2] if len(parts) > 1 else "")
    title = slug.split("-", 1)[-1].replace("-", " ").replace("_", " ").strip() or slug
    return {
        "id": slug.split("-")[0], "sourceUrl": url, "host": host,
        "param": slug, "baseParam": slug.split("-")[0],
        "title": title.title(),
        "rawName": "", "category": "movie" if "/movie/" in url else "series",
        "cover": "", "backdrop": "", "description": "",
        "seasons": [], "langs": [], "currentEpisode": 1,
        "totalEpisodes": 1, "variants": [], "unavailable": True
    }


def _fetch_metas_parallel(urls):
    """Busca metadados com no maximo 6 buscas simultaneas.

    Retorna {url: (meta|None, erro|None)}. A ordem de conclusao nao importa:
    quem chama monta a saida na ordem original das URLs.
    """
    unique = list(dict.fromkeys(urls))
    results = {}
    if not unique:
        return results
    with ThreadPoolExecutor(max_workers=6) as pool:
        futures = {pool.submit(_meta_cached, u): u for u in unique}
        for future, url in futures.items():
            try:
                results[url] = (future.result(), None)
            except Exception as e:  # falha de uma fonte nao derruba as demais
                results[url] = (None, e)
    return results


def expand_library():
    """Le links.txt e inclui todas as temporadas encontradas (em paralelo)."""
    links = read_links()
    main_keys = list(dict.fromkeys(u.rstrip("/") for u in links))
    main_results = _fetch_metas_parallel(main_keys)

    # URLs extras (temporadas/variantes) sao conhecidas apos as paginas
    # principais; sao buscadas tambem em paralelo, sem repetir URLs.
    extra_urls = []
    seen_extra = set()
    for key in main_keys:
        m, _err = main_results.get(key, (None, None))
        if not m:
            continue
        kind = 'movie' if m['category'] == 'movie' else 'drama'
        for s in m["seasons"]:
            sp = s["param"]
            if not sp or sp == m["param"]:
                continue
            extra_url = f"https://{m['host']}/pt/detail/{kind}/{sp}/1"
            if extra_url.rstrip("/") not in seen_extra:
                seen_extra.add(extra_url.rstrip("/"))
                extra_urls.append(extra_url)
        # Versoes de audio/legenda sao titulos separados no site: entram
        # como entradas extras para aproveitar melhor a fonte.
        for v in m.get("variants") or []:
            vkind = 'movie' if v['category'] == 'movie' else 'drama'
            vurl = f"https://{v['host']}/pt/detail/{vkind}/{v['param']}"
            if vurl.rstrip("/") not in seen_extra:
                seen_extra.add(vurl.rstrip("/"))
                extra_urls.append(vurl)
    extra_results = _fetch_metas_parallel(extra_urls)

    # Montagem na ordem original, com a mesma deduplicacao da versao sequencial.
    out = []
    seen = set()
    for url in links:
        key = url.rstrip("/")
        if key in seen:
            continue
        seen.add(key)
        m, err = main_results.get(key, (None, None))
        if m is None:
            print("erro ao ler", redact(url), redact(str(err)) if err else "",
                  file=sys.stderr)
            out.append(_fallback_item(url))
            continue
        out.append(m)
        kind = 'movie' if m['category'] == 'movie' else 'drama'
        # So busca temporadas extras se a pagina principal trouxer a lista.
        for s in m["seasons"]:
            sp = s["param"]
            if not sp or sp == m["param"]:
                continue
            extra_url = f"https://{m['host']}/pt/detail/{kind}/{sp}/1"
            if extra_url.rstrip("/") in seen:
                continue
            seen.add(extra_url.rstrip("/"))
            extra, _err = extra_results.get(extra_url, (None, None))
            if extra is None:
                continue
            extra = dict(extra)
            extra["parentId"] = m["id"]
            out.append(extra)
        for v in m.get("variants") or []:
            vkind = 'movie' if v['category'] == 'movie' else 'drama'
            vurl = f"https://{v['host']}/pt/detail/{vkind}/{v['param']}"
            if vurl.rstrip("/") in seen:
                continue
            seen.add(vurl.rstrip("/"))
            extra, _err = extra_results.get(vurl, (None, None))
            if extra is None:
                continue
            extra = dict(extra)
            extra["parentId"] = m["id"]
            extra["variantLabel"] = v["label"]
            if v["label"] not in extra["title"]:
                extra["title"] += " · " + v["label"]
            out.append(extra)
    return out


def unique_hosts():
    return list(dict.fromkeys(
        urllib.parse.urlparse(u).netloc for u in read_links()
    ))


def public_items(items):
    """O catálogo do navegador nao precisa da URL bruta da pagina de origem."""
    out = []
    for item in items or []:
        pub = {k: v for k, v in item.items() if k != "sourceUrl"}
        cover_url = item.get("cover") or item.get("backdrop") or ""
        if cover_url:
            pub["coverId"] = _cover_hash(cover_url)
            _register_cover(cover_url, item.get("host") or "")
        out.append(pub)
    return out


def _base_title(title):
    """Titulo da obra sem sufixo de temporada nem de variante de audio."""
    t = str(title or "").strip()
    t = re.sub(r"\s*·\s*Áudio\s+[^\s·]+.*$", "", t, flags=re.I)
    t = re.sub(r"\s+(?:temporada|season)\s*\d+(?:\s+part\s*\d+)?\s*$", "", t, flags=re.I)
    return re.sub(r"\s+", " ", t).strip()


def _season_number(name):
    m = re.search(r"(?:temporada|season|parte)\s*(\d+)", str(name or ""), re.I)
    return int(m.group(1)) if m else None


def _own_season_entry(item):
    seasons = item.get("seasons") or []
    for s in seasons:
        if s.get("param") == item.get("param"):
            return s
    for s in seasons:
        if (s.get("episodes") or 0) > 0:
            return s
    return seasons[0] if seasons else {}


def _item_season_number(item):
    entry = _own_season_entry(item)
    number = _season_number(entry.get("name"))
    if number:
        return number
    m = re.search(r"(?:temporada|season)\s*(\d+)", str(item.get("title") or ""), re.I)
    if m:
        return int(m.group(1))
    return 1


def _candidate_rank(item):
    return (
        1 if item.get("unavailable") else 0,
        1 if item.get("variantLabel") else 0,
        1 if item.get("parentId") else 0,
        -(item.get("totalEpisodes") or 0),
    )


def group_library_items(items):
    """Agrupa itens por obra: uma temporada nao e mais um card.

    Series/anime: itens de todas as origens (principal, extra de temporada
    e variante PT) com o mesmo titulo-base viram um card so, com as
    temporadas ordenadas dentro dele. Spin-offs tem titulo-base diferente
    e ficam separados. Duplicata de temporada vira fonte alternativa da
    mesma temporada; duplicata de audio da mesma temporada e deduplicada
    na escolha do item primario. Filmes nao sao agrupados por partes,
    apenas variantes de audio duplicadas sao absorvidas pelo item principal.
    """
    buckets = {}
    order = []
    for item in items or []:
        if item.get("category") == "movie":
            key = ("movie", _base_title(item.get("title") or "").casefold())
        else:
            key = ("series", _base_title(item.get("title") or "").casefold())
        if not key[1]:
            key = (key[0], str(item.get("id") or len(order)))
        if key not in buckets:
            buckets[key] = []
            order.append(key)
        buckets[key].append(item)

    grouped = []
    for key in order:
        bucket = buckets[key]
        if key[0] == "movie":
            mains = [i for i in bucket if not i.get("variantLabel")]
            chosen = sorted(mains or bucket, key=_candidate_rank)[0]
            card = dict(chosen)
            card["title"] = _base_title(chosen.get("title") or chosen.get("title") or "")
            card.pop("parentId", None)
            if len(bucket) > 1:
                card["ids"] = [str(i.get("id")) for i in bucket if i.get("id")]
            grouped.append(card)
            continue

        by_season = {}
        for item in bucket:
            by_season.setdefault(_item_season_number(item), []).append(item)
        season_numbers = sorted(by_season)
        seasons = []
        for number in season_numbers:
            candidates = sorted(by_season[number], key=_candidate_rank)
            primary = candidates[0]
            own = _own_season_entry(primary)
            entry = {
                "name": f"Temporada {number}",
                "param": primary.get("param") or "",
                "episodes": own.get("episodes") or primary.get("totalEpisodes") or 0,
                "active": number == season_numbers[0],
                "host": primary.get("host") or "",
                "itemId": primary.get("id"),
                "alts": [
                    {"param": c.get("param") or "", "host": c.get("host") or "",
                     "itemId": c.get("id")}
                    for c in candidates[1:]
                    if (c.get("param"), c.get("host")) != (primary.get("param"), primary.get("host"))
                ],
            }
            seasons.append(entry)

        representative = sorted(by_season[season_numbers[0]], key=_candidate_rank)[0]
        card = dict(representative)
        card["title"] = _base_title(representative.get("title") or "") or representative.get("title") or ""
        card.pop("parentId", None)
        card.pop("variantLabel", None)
        card["variants"] = []
        card["seasons"] = seasons
        card["ids"] = [str(i.get("id")) for i in bucket if i.get("id")]
        grouped.append(card)
    return grouped


# ---------------- cache persistente de capas ----------------
# Capas (posteres) sao servidas por /covers/<hash>/<card|full>, autenticado.
# O hash e da URL atual da capa: se a capa mudar na origem, o hash muda e a
# imagem nova entra. Arquivados em <LYPLAY_DATA_DIR>/covers, fora do Git.
COVER_CACHE_TTL = 30 * 86400
COVER_CACHE_MAX_BYTES = bytecache.env_bytes(
    "LYPLAY_COVER_CACHE_MAX_BYTES", 500 * 1024 * 1024, minimum=10 * 1024 * 1024)
COVER_MAX_DOWNLOAD_BYTES = 5_000_000
COVER_CARD_MAX_WIDTH = 400
_cover_registry = {}
_cover_registry_loaded = False
_cover_registry_lock = threading.RLock()
_cover_locks = {}
_cover_locks_lock = threading.Lock()
_cover_warm_lock = threading.Lock()
_cover_warm_thread = None
_cover_warm_generation = 0


def _covers_dir():
    path = storage.path("covers")
    path.mkdir(parents=True, exist_ok=True)
    try:
        os.chmod(path, 0o700)
    except Exception:
        pass
    return path


def _cover_hash(url):
    normalized = str(url or "").strip()
    if normalized.startswith("//"):
        normalized = "https:" + normalized
    return hashlib.sha256(normalized.encode("utf-8", "ignore")).hexdigest()[:40]


def _cover_meta_path(cover_id):
    return _covers_dir() / f"{cover_id}.meta.json"


def _read_cover_meta(cover_id):
    try:
        data = json.loads(_cover_meta_path(cover_id).read_text(encoding="utf-8"))
    except Exception:
        return None
    return data if isinstance(data, dict) and data.get("url") else None


def _load_cover_registry_locked():
    global _cover_registry_loaded
    if _cover_registry_loaded:
        return
    _cover_registry_loaded = True
    try:
        for meta_path in _covers_dir().glob("*.meta.json"):
            try:
                data = json.loads(meta_path.read_text(encoding="utf-8"))
                cover_id = meta_path.name[:-len(".meta.json")]
                if data.get("url"):
                    _cover_registry[cover_id] = {
                        "url": data["url"], "host": data.get("source_host") or ""}
            except Exception:
                continue
    except Exception:
        pass


def _register_cover(url, source_host=""):
    url = str(url or "").strip()
    if url.startswith("//"):
        url = "https:" + url
    if not url.lower().startswith(("http://", "https://")):
        return ""
    cover_id = _cover_hash(url)
    # O host da capa/CDN passa a ser permitido pelo netguard neste processo
    # (a biblioteca e a fonte de confianca dessas URLs).
    try:
        netguard.learn_from_text(url)
    except Exception:
        pass
    with _cover_registry_lock:
        _load_cover_registry_locked()
        entry = _cover_registry.get(cover_id)
        if entry is None:
            _cover_registry[cover_id] = {"url": url, "host": source_host or ""}
        elif source_host and not entry.get("host"):
            entry["host"] = source_host
    # Stub persistente: outro worker (ou um reinicio) encontra a URL pelo
    # hash mesmo antes da primeira busca; fetched_at=0 forca o fetch.
    try:
        meta_path = _cover_meta_path(cover_id)
        if not meta_path.exists():
            storage.atomic_write_json(meta_path, {
                "url": url, "source_host": source_host or "",
                "fetched_at": 0, "variants": {},
            })
    except Exception:
        pass
    return cover_id


def _lookup_cover_entry(cover_id):
    with _cover_registry_lock:
        _load_cover_registry_locked()
        entry = _cover_registry.get(cover_id)
        if entry:
            return entry
    meta = _read_cover_meta(cover_id)
    if meta:
        entry = {"url": meta["url"], "host": meta.get("source_host") or ""}
        with _cover_registry_lock:
            _cover_registry[cover_id] = entry
        return entry
    return None


def _cover_lock(cover_id):
    with _cover_locks_lock:
        lock = _cover_locks.get(cover_id)
        if lock is None:
            lock = threading.Lock()
            _cover_locks[cover_id] = lock
        return lock


def _image_signature_ext(data):
    if data[:3] == b"\xff\xd8\xff":
        return ".jpg", "image/jpeg"
    if data[:8] == b"\x89PNG\r\n\x1a\n":
        return ".png", "image/png"
    if data[:6] in (b"GIF87a", b"GIF89a"):
        return ".gif", "image/gif"
    if len(data) >= 12 and data[:4] == b"RIFF" and data[8:12] == b"WEBP":
        return ".webp", "image/webp"
    if len(data) >= 12 and data[4:8] == b"ftyp" and data[8:12] in (b"avif", b"avis"):
        return ".avif", "image/avif"
    return None


def _make_card_thumb(data):
    try:
        from PIL import Image
    except Exception:
        return None
    try:
        Image.MAX_IMAGE_PIXELS = 30_000_000
        img = Image.open(io.BytesIO(data))
        img.load()
        if img.width * img.height > 30_000_000:
            return None
        if (img.format or "").upper() not in ("JPEG", "PNG", "WEBP", "GIF"):
            return None
        thumb = img.copy()
        thumb.thumbnail((COVER_CARD_MAX_WIDTH, COVER_CARD_MAX_WIDTH))
        if thumb.mode in ("RGBA", "LA", "P"):
            rgba = thumb.convert("RGBA")
            background = Image.new("RGBA", rgba.size, (255, 255, 255, 255))
            background.alpha_composite(rgba)
            thumb = background.convert("RGB")
        elif thumb.mode != "RGB":
            thumb = thumb.convert("RGB")
        out = io.BytesIO()
        try:
            thumb.save(out, "WEBP", quality=75, method=4)
            return out.getvalue(), ".webp", "image/webp"
        except Exception:
            out = io.BytesIO()
            thumb.save(out, "JPEG", quality=75, optimize=True)
            return out.getvalue(), ".jpg", "image/jpeg"
    except Exception:
        return None


def _evict_cover_cache(exclude=""):
    try:
        covers_dir = _covers_dir()
        files = [p for p in covers_dir.iterdir() if p.is_file()]
        total = sum(p.stat().st_size for p in files)
        if total <= COVER_CACHE_MAX_BYTES:
            return
        metas = []
        for meta_path in covers_dir.glob("*.meta.json"):
            try:
                data = json.loads(meta_path.read_text(encoding="utf-8"))
                cover_id = meta_path.name[:-len(".meta.json")]
                metas.append((float(data.get("fetched_at") or 0), cover_id))
            except Exception:
                continue
        for _fetched_at, cover_id in sorted(metas):
            if total <= COVER_CACHE_MAX_BYTES:
                break
            if cover_id == exclude:
                continue
            for path in covers_dir.glob(f"{cover_id}.*"):
                try:
                    total -= path.stat().st_size
                    path.unlink(missing_ok=True)
                except Exception:
                    pass
            with _cover_registry_lock:
                _cover_registry.pop(cover_id, None)
    except Exception:
        pass


def _cover_cached_data(cover_id, variant, allow_stale=False):
    meta = _read_cover_meta(cover_id)
    if not meta:
        return None
    if not allow_stale and time.time() - float(meta.get("fetched_at") or 0) >= COVER_CACHE_TTL:
        return None
    info = (meta.get("variants") or {}).get(variant) or {}
    ext = info.get("ext") or ""
    if ext not in (".jpg", ".png", ".webp", ".gif", ".avif"):
        return None
    path = _covers_dir() / f"{cover_id}.{variant}{ext}"
    if not path.exists():
        return None
    return path.read_bytes(), info.get("ctype") or "image/jpeg", info.get("etag") or ""


def _fetch_cover(cover_id, variant):
    entry = _lookup_cover_entry(cover_id)
    if not entry:
        raise LookupError("capa desconhecida")
    url = entry["url"]
    source_host = entry.get("host") or urllib.parse.urlparse(url).netloc
    try:
        netguard.learn_from_text(url)
    except Exception:
        pass
    hit = _cover_cached_data(cover_id, variant, allow_stale=False)
    if hit:
        return hit
    with _cover_lock(cover_id):
        hit = _cover_cached_data(cover_id, variant, allow_stale=False)
        if hit:
            return hit
        try:
            headers = _headers()
            headers.update({
                "Referer": f"https://{source_host}/", "Origin": f"https://{source_host}",
                "Accept": "image/avif,image/webp,image/png,image/jpeg,*/*",
            })
            fetch_url = urllib.parse.quote(
                url, safe=":/?#[]@!$&'()*+,;=%")
            data, resp_headers, _t = _polite_fetch(
                source_host,
                lambda: netguard.get(fetch_url, timeout=10, headers=headers,
                                     purpose="asset",
                                     max_bytes=COVER_MAX_DOWNLOAD_BYTES))
            ctype_hdr = ""
            try:
                ctype_hdr = str(resp_headers.get("Content-Type", "")).split(";")[0].strip().lower()
            except Exception:
                ctype_hdr = ""
            sig = _image_signature_ext(data)
            if sig is None or (ctype_hdr and ctype_hdr not in IMAGE_TYPES
                               and not ctype_hdr.startswith("image/")):
                raise ValueError("resposta nao e imagem valida")
            full_ext, full_ctype = sig
            thumb = _make_card_thumb(data)
            if thumb:
                card_data, card_ext, card_ctype = thumb
            else:
                card_data, card_ext, card_ctype = data, full_ext, full_ctype
            covers_dir = _covers_dir()
            storage.atomic_write_bytes(covers_dir / f"{cover_id}.full{full_ext}", data)
            storage.atomic_write_bytes(covers_dir / f"{cover_id}.card{card_ext}", card_data)
            meta = {
                "url": url,
                "source_host": source_host,
                "fetched_at": time.time(),
                "content_type": full_ctype,
                "variants": {
                    "full": {"ext": full_ext, "ctype": full_ctype,
                             "etag": '"' + hashlib.sha256(data).hexdigest()[:32] + '"'},
                    "card": {"ext": card_ext, "ctype": card_ctype,
                             "etag": '"' + hashlib.sha256(card_data).hexdigest()[:32] + '"'},
                },
            }
            storage.atomic_write_json(_cover_meta_path(cover_id), meta)
            with _cover_registry_lock:
                _cover_registry[cover_id] = {"url": url, "host": source_host}
            _evict_cover_cache(exclude=cover_id)
            chosen = meta["variants"][variant]
            payload = data if variant == "full" else card_data
            return payload, chosen["ctype"], chosen["etag"]
        except Exception:
            stale = _cover_cached_data(cover_id, variant, allow_stale=True)
            if stale:
                return stale
            raise


def serve_cover(handler, path):
    parts = [x for x in path.split("/") if x]
    if len(parts) != 3 or parts[2] not in ("card", "full") or not re.fullmatch(r"[0-9a-f]{40}", parts[1]):
        return handler.deny(404, "Imagem nao encontrada")
    session = auth.current_session(handler)
    if not session:
        return handler.deny(401, "Entre na sua conta")
    cover_id, variant = parts[1], parts[2]
    try:
        data, ctype, etag = _fetch_cover(cover_id, variant)
    except LookupError:
        return handler.deny(404, "Imagem nao encontrada")
    except Exception:
        return handler.deny(502, "Não foi possível carregar a imagem.")
    if etag and handler.headers.get("If-None-Match") == etag:
        handler.send_response(304)
        handler.send_header("Cache-Control", "private, max-age=2592000")
        handler.send_header("ETag", etag)
        handler.end_headers()
        return
    handler.send_response(200)
    handler.send_header("Content-Type", ctype)
    handler.send_header("Cache-Control", "private, max-age=2592000")
    if etag:
        handler.send_header("ETag", etag)
    handler.send_header("Content-Length", str(len(data)))
    handler.end_headers()
    if handler.command != "HEAD":
        handler.wfile.write(data)


def _start_cover_warming(items):
    if os.environ.get("LYPLAY_COVER_WARMING", "1") == "0":
        return
    priority_ids = set()
    try:
        for state_path in storage.path("state").glob("*.json"):
            try:
                state_data = json.loads(state_path.read_text(encoding="utf-8"))
            except Exception:
                continue
            for fid in state_data.get("favorites") or []:
                priority_ids.add(str(fid))
            for entry in (state_data.get("progress") or {}).values():
                if isinstance(entry, dict):
                    if entry.get("itemId"):
                        priority_ids.add(str(entry["itemId"]))
                    if entry.get("parentId"):
                        priority_ids.add(str(entry["parentId"]))
    except Exception:
        pass

    def priority(item):
        ids = {str(item.get("id"))} | {str(x) for x in (item.get("ids") or [])}
        return (0 if ids & priority_ids else 1,
                str(item.get("title") or "").casefold())

    queue = []
    seen = set()
    for item in sorted(items or [], key=priority):
        url = item.get("cover") or item.get("backdrop") or ""
        if not url:
            continue
        cover_id = _register_cover(url, item.get("host") or "")
        if cover_id and cover_id not in seen:
            seen.add(cover_id)
            queue.append(cover_id)
    if not queue:
        return
    global _cover_warm_thread, _cover_warm_generation
    with _cover_warm_lock:
        if _cover_warm_thread is not None and _cover_warm_thread.is_alive():
            return
        _cover_warm_generation += 1
        generation = _cover_warm_generation

    def worker():
        for cover_id in queue:
            with _cover_warm_lock:
                if generation != _cover_warm_generation:
                    return
            try:
                _fetch_cover(cover_id, "card")
            except Exception:
                continue

    thread = threading.Thread(target=worker, daemon=True, name="cover-warming")
    with _cover_warm_lock:
        _cover_warm_thread = thread
    thread.start()


def _links_fingerprint():
    joined = "\n".join(read_links())
    return hashlib.sha256(joined.encode("utf-8", "ignore")).hexdigest()


def _read_library_cache():
    """Le o ultimo catalogo salvo; None se ausente/vazio/links mudaram."""
    try:
        data = json.loads(storage.path(LIBRARY_CACHE_FILE).read_text(encoding="utf-8"))
    except Exception:
        return None
    if not isinstance(data, dict) or data.get("version") != 2 or data.get("fingerprint") != _links_fingerprint():
        return None
    items = data.get("items")
    if not isinstance(items, list) or not items or not all(isinstance(i, dict) for i in items):
        return None
    try:
        saved_at = float(data.get("saved_at") or 0)
    except (TypeError, ValueError):
        saved_at = 0.0
    return saved_at, public_items(items)


def _save_library_cache(items):
    payload = {
        "version": 2,
        "saved_at": time.time(),
        "fingerprint": _links_fingerprint(),
        "items": items,
    }
    try:
        storage.atomic_write_json(storage.path(LIBRARY_CACHE_FILE), payload)
    except Exception as e:
        print("falha ao salvar cache da biblioteca:", type(e).__name__, file=sys.stderr)


def _library_is_degraded(new_items, prev_items):
    """Remontagem muito menor ou com indisponiveis demais nao substitui a boa."""
    if not prev_items:
        return False
    if len(new_items) < len(prev_items) * 0.85:
        return True
    if new_items:
        unavailable = sum(1 for i in new_items if i.get("unavailable"))
        if unavailable / len(new_items) > 0.20:
            return True
    return False


def _merge_library_items(new_items, prev_items):
    """Preserva capa/metadados/temporadas anteriores onde a rodada falhou."""
    if not prev_items:
        return list(new_items)

    def key(item):
        return (item.get("category") or "", _base_title(item.get("title") or "").casefold())

    prev_by_key = {}
    for prev in prev_items:
        prev_by_key.setdefault(key(prev), prev)
    merged = []
    seen_keys = set()
    for card in new_items:
        k = key(card)
        seen_keys.add(k)
        prev = prev_by_key.get(k)
        if prev is None:
            merged.append(card)
            continue
        if card.get("unavailable") and not prev.get("unavailable"):
            merged.append(dict(prev))
            continue
        if card.get("category") == "movie":
            merged.append(card)
            continue
        card = dict(card)
        by_number = {}
        for entry in card.get("seasons") or []:
            by_number[_season_number(entry.get("name")) or 1] = entry
        for prev_entry in prev.get("seasons") or []:
            number = _season_number(prev_entry.get("name")) or 1
            if number not in by_number:
                by_number[number] = dict(prev_entry)
        card["seasons"] = [by_number[n] for n in sorted(by_number)]
        merged.append(card)
    for prev in prev_items:
        if key(prev) not in seen_keys:
            merged.append(prev)
    return merged


def _fresh_library_items():
    """Monta a biblioteca do zero e salva uma copia publica se houver item util.

    Se a remontagem vier degradada em relacao ao cache atual (total caiu
    mais de 15% ou indisponiveis acima de 20%), ela e mesclada com a
    biblioteca boa anterior (itens/temporadas que falharam mantem os
    metadados anteriores) em vez de substitui-la por uma versao pior.
    """
    new_items = public_items(group_library_items(expand_library()))
    prev_read = _read_library_cache()
    prev_items = prev_read[1] if prev_read else []
    items = new_items
    if prev_items:
        degraded = _library_is_degraded(new_items, prev_items)
        items = _merge_library_items(new_items, prev_items)
        if degraded:
            unavailable = sum(1 for i in new_items if i.get("unavailable"))
            print(f"biblioteca degradada rejeitada: total {len(prev_items)}->{len(new_items)} "
                  f"indisponiveis={unavailable}; biblioteca anterior mesclada mantida",
                  file=sys.stderr)
    if items and any(not i.get("unavailable") for i in items):
        _save_library_cache(items)
    _start_cover_warming(items)
    return items


def _start_library_refresh():
    global _library_refreshing, _library_last_refresh_attempt
    with _library_refresh_lock:
        now = time.time()
        if _library_refreshing or now - _library_last_refresh_attempt < 600:
            return
        _library_refreshing = True
        _library_last_refresh_attempt = now

    def _worker():
        global _library_refreshing
        try:
            _fresh_library_items()
        except Exception as e:
            # Mantem o arquivo anterior intacto; loga apenas o tipo do erro.
            print("falha ao atualizar cache da biblioteca:", type(e).__name__,
                  file=sys.stderr)
        finally:
            with _library_refresh_lock:
                _library_refreshing = False

    threading.Thread(target=_worker, daemon=True, name="library-cache-refresh").start()


def library_items():
    """Catalogo para /api/library: cache em disco na hora, refresh em background.

    Cache e somente de biblioteca (titulos/posteres/metadados). Fontes de
    midia do play nunca sao servidas deste arquivo.
    """
    cached = _read_library_cache()
    if cached is not None:
        saved_at, items = cached
        if time.time() - saved_at > LIBRARY_CACHE_REFRESH_TTL:
            _start_library_refresh()
        _start_cover_warming(items)
        return items
    return _fresh_library_items()


def site_search(host, query):
    """Tenta a busca nativa do site (varios nomes de parametro) e retorna_normalizado."""
    host = netguard.validate_host(host, "source")
    query = str(query or "")[:100]
    key = f"search:{host}:{query.lower()}"
    def load():
        found = []
        for name in ("keyword", "q", "search", "wd"):
            url = f"https://{host}/pt/search?{name}={urllib.parse.quote(query)}"
            try:
                data, _ = get_source(url, timeout=15)
                text = data.decode("utf-8", "ignore")
                netguard.learn_from_text(text)
                p = parse_next_data(text)
            except Exception:
                continue
            rows = p.get("searchRes") or p.get("searchResults") or []
            if rows:
                for r in rows:
                    param = str(r.get("websiteParam") or "")
                    if not re.fullmatch(r"[A-Za-z0-9_.-]{1,120}", param):
                        continue
                    domain = netguard.normalize_host(r.get("domain") or host)
                    if not netguard.is_allowed_host(domain):
                        domain = host
                    kind = "movie" if str(r.get("domainType")) == "0" else "drama"
                    item_url = f"https://{domain}/pt/detail/{kind}/{param}"
                    try:
                        netguard.validate_url(item_url, "source", resolve=False)
                    except ValueError:
                        continue
                    found.append({
                        "title": clean_name(r.get("name")) or r.get("name") or "Sem título",
                        "cover": r.get("coverVerticalUrl") or "",
                        "category": "movie" if kind == "movie" else "series",
                        "host": domain,
                        "param": param,
                        "url": item_url,
                        "fromSite": True,
                    })
                break
        return list({x["url"]: x for x in found}.values())
    return cached(key, 30 * 60, load)


def discover(query):
    query = str(query or "").strip()[:100]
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


def safe_param(param):
    p = str(param or "")
    if not re.fullmatch(r"[A-Za-z0-9_.-]{1,120}", p):
        raise ValueError("Parametro do titulo invalido")
    return p


def page_meta(host, param):
    host = netguard.validate_host(host, "source")
    param = safe_param(param)
    key = f"page:{host}:{param}"
    def load():
        url = f"https://{host}/pt/detail/drama/{param}/1"
        try:
            data, _ = get_source(url)
            text = data.decode("utf-8", "ignore")
            netguard.learn_from_text(text)
            return parse_next_data(text)
        except Exception:
            # filmes ficam em /detail/movie/ sem numero de episodio
            url = f"https://{host}/pt/detail/movie/{param}"
            data, _ = get_source(url)
            text = data.decode("utf-8", "ignore")
            netguard.learn_from_text(text)
            return parse_next_data(text)
    return cached(key, 40 * 60, load)


def _source_rank_label(code):
    """Qualidade legivel e prioridade (menor = entra primeiro) por definicao da origem."""
    c = str(code or "").strip().upper()
    if c in ("GROOT_FHD", "GROOT_HD", "FHD", "HD"):
        return 0, "1080p"
    if c == "GROOT_SD":
        return 1, "720p"
    if c == "GROOT_LD":
        return 2, "540p"
    if c == "GROOT_FD":
        return 3, "360p"
    if c.isdigit():
        n = int(c)
        rank = 0 if n >= 1080 else 1 if n >= 720 else 2 if n >= 540 else 3
        return rank, f"{n}p"
    return 9, (str(code).strip() if code else "auto")


def build_episode(host, param, ep, is_movie=False, fresh=False):
    """Busca no site os dados do episodio e devolve fontes/legendas."""
    host = netguard.validate_host(host, "source")
    param = safe_param(param)
    ep = max(1, min(10000, int(ep or 1)))
    key = f"ep:{host}:{param}:{ep}:{1 if is_movie else 0}"
    # Episodios antigos nao mudam: evita refetch ao voltar a um episodio.
    # O TTL e o mesmo do cached(); o limite de bytes cuida da memoria.
    def load():
        url = (f"https://{host}/pt/detail/movie/{param}" if is_movie
               else f"https://{host}/pt/detail/drama/{param}/{ep}")
        data, _ = get_source(url)
        text = data.decode("utf-8", "ignore")
        netguard.learn_from_text(text)
        p = parse_next_data(text)
        sources = []
        for m in p.get("mediaInfoList") or []:
            u = m.get("mediaUrl")
            if not u:
                continue
            try:
                u = netguard.url_string(netguard.validate_url(u, "asset", resolve=False))
            except ValueError:
                continue
            code = m.get("currentDefinition") or ""
            rank, label = _source_rank_label(code)
            sources.append({"url": u, "label": label, "rank": rank})
        sources.sort(key=lambda x: x["rank"])
        ev = None
        for e in p.get("episodeVo") or []:
            if str(e.get("seriesNo")) == str(ep) or str(e.get("name")) == str(ep):
                ev = e
                break
        subs = []
        if ev:
            for s in ev.get("subtitlingList") or []:
                u = s.get("subtitlingUrl")
                if not u or not s.get("languageAbbr"):
                    continue
                try:
                    u = netguard.url_string(netguard.validate_url(u, "asset", resolve=False))
                except ValueError:
                    continue
                subs.append({"url": u, "label": s.get("language") or s["languageAbbr"],
                             "lang": s["languageAbbr"]})
        return {"sources": sources, "subtitles": subs,
                "currentEpisode": p.get("currentEpisodeNumber")}
    return load() if fresh else cached(key, 20 * 60, load)


def abs_url(base, url):
    return urllib.parse.urljoin(base, url)


def _rate(handler, prefix, limit):
    if not auth.rate_limit(prefix + client_ip(handler), limit, 60):
        raise ValueError("Muitas requisicoes. Aguarde um instante.")


def _asset_headers(host):
    return {"Referer": f"https://{host}/", "Origin": f"https://{host}"}


def _fetch_asset(target, host, timeout=30):
    return netguard.get(target, timeout=timeout, headers=_asset_headers(host), purpose="asset")


def _proxied(url, host, cast_token=""):
    """Reescreve um segmento para /media; descarta destinos nao permitidos."""
    try:
        safe = netguard.url_string(netguard.validate_url(url, "asset", resolve=False))
    except ValueError:
        return None
    out = ("/media?url=" + urllib.parse.quote(safe, safe="")
           + "&host=" + urllib.parse.quote(host, safe=""))
    if cast_token:
        out += "&cast=" + urllib.parse.quote(cast_token, safe="")
    return out


def _cast_content_type(url):
    """Tipo informado ao receptor do Chromecast (Default Media Receiver)."""
    path = urllib.parse.urlsplit(url).path.lower()
    if ".m3u8" in path or "mpegurl" in path:
        return "application/x-mpegURL"
    if path.endswith(".mpd"):
        return "application/dash+xml"
    if path.endswith(".webm"):
        return "video/webm"
    if path.endswith(".mp4") or path.endswith(".m4v"):
        return "video/mp4"
    # As fontes do LYPlay sao HLS; sem extensao reconhecivel, esse e o padrao.
    return "application/x-mpegURL"


def serve_media(handler, url, host, cast_token=""):
    """Proxy de m3u8/segmentos/legendas com validacao de destino em cada salto."""
    _rate(handler, "media:", 900)
    host = netguard.validate_host(host, "source")
    target = netguard.url_string(netguard.validate_url(url, "asset"))

    def load():
        return _fetch_asset(target, host, 30)

    try:
        data, headers, target = cached("media:" + target, MEDIA_TTL, load)
    except ValueError:
        raise
    except Exception as e:
        raise ValueError("Falha ao buscar o segmento") from e
    ctype = headers.get("Content-Type", "").split(";")[0].strip().lower()
    if ctype and ctype not in MEDIA_TYPES:
        raise ValueError("Tipo de midia nao permitido")
    if not ctype:
        ctype = "application/vnd.apple.mpegurl" if ".m3u8" in target else "video/mp2t"
    raw_ctype = str(headers.get("Content-Type", "")).lower()
    is_playlist = (".m3u8" in target or "mpegurl" in ctype or "mpegurl" in raw_ctype
                   or "#EXTM3U" in data[:20].decode("utf-8", "ignore"))

    if is_playlist:
        text = data.decode("utf-8", "ignore")
        # CDNs citadas no playlist tambem podem ser proxadas com seguranca.
        netguard.learn_from_text(text)
        out = []
        base = target
        # O mapa segmento -> playlist evita duplicar o m3u8 inteiro por
        # segmento (era o que inflava a memoria no cache antigo).
        for line in text.splitlines():
            if line.startswith("#"):
                if "URI=" in line:
                    def replace_uri(m):
                        proxied = _proxied(abs_url(base, m.group(1)), host, cast_token)
                        return 'URI="' + (proxied or m.group(1)) + '"'
                    line = re.sub(r'URI="([^"]+)"', replace_uri, line)
                out.append(line)
            elif line.strip():
                proxied = _proxied(abs_url(base, line.strip()), host, cast_token)
                if not proxied:
                    continue
                seg = abs_url(base, line.strip())
                out.append(proxied)
                if "#EXT-X-BYTERANGE" not in text and "hdntl" in seg:
                    _rewritten.set(seg, target, PLAYLIST_TTL)
        data = ("\n".join(out) + "\n").encode()
    elif "hdntl" in target:
        # Token hdntl expira rapido: recarrega o m3u8 e troca o token do segmento.
        playlist_url = _rewritten.get(target)
        new_ctype = None
        if playlist_url:
            try:
                fresh, _, playlist_url = _fetch_asset(playlist_url, host, 30)
                text = fresh.decode("utf-8", "ignore")
                netguard.learn_from_text(text)
                for line in text.splitlines():
                    if line.startswith("#") or not line.strip():
                        continue
                    seg = abs_url(playlist_url, line.strip())
                    _rewritten.set(seg, playlist_url, PLAYLIST_TTL)
                    if urllib.parse.urlsplit(seg).path == urllib.parse.urlsplit(target).path:
                        data, headers, _ = _fetch_asset(seg, host, 30)
                        new_ctype = (headers.get("Content-Type", "").split(";")[0]
                                     .strip().lower())
                        break
            except Exception:
                pass
        if new_ctype:
            if new_ctype not in MEDIA_TYPES:
                raise ValueError("Tipo de midia nao permitido")
            ctype = new_ctype
    # Segmentos e MP4 precisam de Range: varias TVs (e o seek do navegador)
    # pedem bytes especificos e recusam a reproducao quando so existe 200.
    size = len(data)
    start, end, status = 0, size - 1, 200
    rng = handler.headers.get("Range") if not is_playlist else None
    if rng:
        m = re.match(r"bytes=(\d*)-(\d*)", rng)
        if m and (m.group(1) or m.group(2)):
            if m.group(1):
                start = int(m.group(1))
                if m.group(2):
                    end = min(int(m.group(2)), size - 1)
            else:
                # bytes=-N: os N ultimos bytes
                start = max(0, size - int(m.group(2)))
            if start >= size or end < start:
                handler.send_response(416)
                handler.send_header("Content-Range", f"bytes */{size}")
                handler.send_header("Access-Control-Allow-Origin", "*")
                handler.send_header("Content-Length", "0")
                handler.end_headers()
                return
            status = 206

    payload = data[start:end + 1] if status == 206 else data
    handler.send_response(status)
    handler.send_header("Content-Type", ctype)
    handler.send_header("X-Content-Type-Options", "nosniff")
    # O Chromecast busca HLS/manifestos por CORS, fora da origem do LYPlay.
    # O acesso continua protegido pelo token de midia ou pela sessao.
    handler.send_header("Access-Control-Allow-Origin", "*")
    handler.send_header("Access-Control-Allow-Headers", "Range")
    handler.send_header("Access-Control-Expose-Headers",
                        "Content-Length, Content-Range, Accept-Ranges")
    handler.send_header("Cache-Control", "public, max-age=60")
    handler.send_header("Content-Length", str(len(payload)))
    if not is_playlist:
        handler.send_header("Accept-Ranges", "bytes")
    if status == 206:
        handler.send_header("Content-Range", f"bytes {start}-{end}/{size}")
    handler.end_headers()
    if handler.command != "HEAD":
        handler.wfile.write(payload)


def serve_image(handler, raw_url, source_host=""):
    """Proxy de capas: os sites bloqueiam <img> vindo de outro dominio (hotlink)."""
    _rate(handler, "image:", 300)
    parsed = netguard.validate_url(raw_url, "asset")
    site = netguard.normalize_host(parsed.hostname or "")
    netguard.validate_host(site, "asset")
    # Algumas CDNs exigem o host do site de origem como Referer. O host vem do
    # frontend, mas so entra nos cabecalhos se for um nome valido.
    referer = netguard.normalize_host(source_host)
    if len(referer) > 253 or not re.fullmatch(r"[a-z0-9.\-_]+", referer):
        referer = site
    # URL pode vir com caracteres chineses no nome do arquivo.
    target = urllib.parse.urlunsplit((
        parsed.scheme, parsed.netloc,
        urllib.parse.quote(parsed.path, safe="/%"),
        urllib.parse.quote(parsed.query, safe="=&%"), ""))
    item = _image_cache.get(target)
    if item is None:
        headers = _headers()
        headers.update({
            "Referer": f"https://{referer}/", "Origin": f"https://{referer}",
            "Accept": "image/avif,image/webp,image/png,image/jpeg,*/*",
        })
        data, headers, _ = netguard.get(target, timeout=20, headers=headers,
                                        purpose="asset")
        ctype = headers.get("Content-Type", "").split(";")[0].strip().lower()
        if ctype not in IMAGE_TYPES:
            raise ValueError("A URL nao e uma imagem")
        item = (ctype, data)
        _image_cache.set(target, item, IMAGE_TTL)
    ctype, payload = item
    handler.send_response(200)
    handler.send_header("Content-Type", ctype)
    handler.send_header("X-Content-Type-Options", "nosniff")
    handler.send_header("Cache-Control", "public, max-age=86400")
    handler.send_header("Content-Length", str(len(payload)))
    handler.end_headers()
    if handler.command != "HEAD":
        handler.wfile.write(payload)


class Handler(BaseHTTPRequestHandler):
    server_version = "LYPlay/1.3.0"
    timeout = IDLE_TIMEOUT

    def log_message(self, fmt, *args):
        try:
            who = self.address_string()
        except Exception:
            who = "?"
        print("[%s] %s" % (who, redact(fmt % args)), file=sys.stderr)

    def json(self, obj, status=200, headers=None):
        data = json.dumps(obj, ensure_ascii=False).encode()
        self.send_response(status)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Cache-Control", "no-store")
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("Content-Security-Policy", "default-src 'none'")
        # Set-Cookie so enviado aqui, apos o status line (BaseHTTPRequestHandler).
        for key, value in headers or []:
            self.send_header(key, value)
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def text(self, data, ctype, status=200, cache=0):
        if isinstance(data, str):
            data = data.encode()
        self.send_response(status)
        self.send_header("Content-Type", ctype)
        self.send_header("X-Content-Type-Options", "nosniff")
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

    def do_OPTIONS(self):
        # Preflight de CORS para o Chromecast buscar playlists/segmentos.
        if urllib.parse.urlparse(self.path).path == "/media":
            self.send_response(204)
            self.send_header("Access-Control-Allow-Origin", "*")
            self.send_header("Access-Control-Allow-Methods", "GET, HEAD, OPTIONS")
            self.send_header("Access-Control-Allow-Headers", "Range")
            self.send_header("Access-Control-Max-Age", "86400")
            self.send_header("Content-Length", "0")
            self.end_headers()
            return
        self.send_response(404)
        self.send_header("Content-Length", "0")
        self.end_headers()

    def do_HEAD(self):
        self.do_GET()

    def read_body(self, limit=1_000_000):
        length = int(self.headers.get("Content-Length", "0") or 0)
        if length < 0 or length > limit:
            raise ValueError("Corpo da requisicao muito grande")
        raw = self.rfile.read(length).decode("utf-8") if length else ""
        obj = json.loads(raw or "{}")
        if not isinstance(obj, dict):
            raise ValueError("JSON deve ser um objeto")
        return obj

    def deny(self, status, msg):
        return self.json({"error": msg}, status)

    @staticmethod
    def admin_only(session):
        return session["user"].get("role") == "admin"

    def do_POST(self):
        self.client_ip = client_ip(self)
        parsed = urllib.parse.urlparse(self.path)
        path = parsed.path
        q = urllib.parse.parse_qs(parsed.query)

        if path == "/api/auth/csrf":
            if not auth.origin_ok(self):
                return self.deny(403, "CSRF invalido")
            if not auth.rate_limit("csrf:" + client_ip(self), 30, 60):
                return self.deny(429, "Muitas requisicoes")
            token = auth.new_csrf(self)
            return self.json({"csrf": token}, headers=[
                ("Set-Cookie", auth.csrf_cookie_header(self, token))])

        try:
            body = self.read_body()
        except Exception as e:
            return self.deny(400, "JSON invalido: " + redact(str(e))[:120])

        if path == "/api/login":
            if not auth.origin_ok(self) or not auth.csrf_ok(self, None, body, q):
                return self.deny(403, "CSRF invalido")
            user, err = auth.authenticate(self, body.get("username"), body.get("password"))
            if not user:
                return self.deny(401, err or "Usuario ou senha invalidos")
            remember = bool(body.get("remember"))
            sid, token = auth.create_session(user["id"], remember=remember)
            max_age = 30 * 24 * 3600 if remember else None
            return self.json({"ok": True, "user": user, "csrf": token}, headers=[
                ("Set-Cookie", auth.session_cookie_header(self, sid, max_age)),
                ("Set-Cookie", auth.csrf_cookie_header(self, token, max_age)),
            ])

        session = auth.current_session(self)
        if not session:
            return self.deny(401, "Entre na sua conta")
        if not auth.origin_ok(self) or not auth.csrf_ok(self, session, body, q):
            return self.deny(403, "CSRF invalido")
        uid = session["user"]["id"]

        try:
            if path == "/api/logout":
                auth.destroy_session(session["sid"])
                return self.json({"ok": True}, headers=auth.clear_cookie_headers(self))

            if path == "/api/account/password":
                rec = auth.get_user(uid) or {}
                if not auth.verify_password(rec.get("password", ""),
                                            str(body.get("current") or "")):
                    return self.deny(400, "Senha atual incorreta")
                auth.set_password(uid, str(body.get("new") or ""))
                return self.json({"ok": True})

            if path.startswith("/api/admin/"):
                if not self.admin_only(session):
                    return self.deny(403, "Acesso restrito ao administrador")
                if path == "/api/admin/users":
                    user = auth.create_user(
                        str(body.get("id") or ""), str(body.get("name") or ""),
                        str(body.get("password") or ""), str(body.get("role") or "guest"))
                    return self.json({"ok": True, "user": user, "users": auth.list_users()})
                if path == "/api/admin/users/state":
                    target = auth.validate_username(body.get("id"))
                    if target == uid:
                        return self.deny(400, "Voce nao pode bloquear a si mesmo")
                    auth.set_disabled(target, bool(body.get("disabled")))
                    return self.json({"ok": True, "users": auth.list_users()})
                if path == "/api/admin/users/password":
                    auth.set_password(auth.validate_username(body.get("id")),
                                      str(body.get("password") or ""))
                    return self.json({"ok": True})
                if path == "/api/admin/users/role":
                    target = auth.validate_username(body.get("id"))
                    if target == uid:
                        return self.deny(400, "Voce nao pode alterar seu proprio perfil")
                    auth.set_role(target, str(body.get("role") or "guest"))
                    return self.json({"ok": True, "users": auth.list_users()})
                return self.deny(404, "Rota nao encontrada")

            if path == "/api/state":
                if not auth.rate_limit("state:" + session["sid"][:16], 300, 60):
                    return self.deny(429, "Muitas requisicoes")
                return self.json(update_state(body, uid))

            if path == "/api/cast/prepare":
                if not auth.rate_limit("cast:" + session["sid"][:16], 30, 60):
                    return self.deny(429, "Muitas requisicoes")
                host = netguard.validate_host(body.get("host"), "source")
                param = safe_param(body.get("param"))
                ep = max(1, min(10000, int(body.get("ep") or 1)))
                is_movie = bool(body.get("movie"))
                quality = str(body.get("quality") or "")[:40]
                data = build_episode(host, param, ep, is_movie, fresh=True)
                sources = data.get("sources") or []
                if not sources:
                    raise ValueError("Nenhuma fonte de video encontrada")
                source = sources[0]
                for item in sources:
                    if item.get("label") == quality:
                        source = item
                        break
                token = auth.create_cast_token(uid)
                return self.json({
                    "ok": True,
                    "url": _proxied(source["url"], host, token),
                    "contentType": _cast_content_type(source["url"]),
                    "label": source.get("label") or "auto",
                })

            if path == "/api/links/append":
                urls = body.get("links")
                if urls is None:
                    urls = [u for u in re.split(r"[\s,;]+", str(body.get("text") or "")) if u]
                if not isinstance(urls, list):
                    return self.deny(400, "links deve ser uma lista")
                links = append_links([str(u) for u in urls[:50]])
                payload = {
                    "ok": True, "count": len(links), "hosts": unique_hosts(),
                    "items": _fresh_library_items(),
                }
                # URLs brutas do links.txt sao exclusivas do administrador.
                if self.admin_only(session):
                    payload["links"] = links
                return self.json(payload)

            if path == "/api/links":
                if not self.admin_only(session):
                    return self.deny(403, "Somente o administrador pode editar a lista completa")
                text = body.get("text")
                if text is None:
                    values = body.get("links")
                    if not isinstance(values, list):
                        return self.deny(400, "links deve ser uma lista")
                    text = "\n".join(str(v) for v in values[:500])
                links = replace_links(str(text))
                return self.json({"ok": True, "links": links,
                                  "items": _fresh_library_items()})

            if path == "/api/reload":
                if not auth.rate_limit("reload:" + session["sid"][:16], 30, 60):
                    return self.deny(429, "Muitas requisicoes")
                _cache.clear()
                _media_cache.clear()
                sync_source_hosts()
                return self.json({"ok": True, "items": _fresh_library_items()})

            return self.text("404", "text/plain", 404)
        except ValueError as e:
            return self.deny(400, redact(str(e))[:200])
        except Exception as e:
            print("ERRO POST", redact(path), repr(e), file=sys.stderr)
            return self.deny(502, "Falha ao processar a requisicao")

    def do_GET(self):
        self.client_ip = client_ip(self)
        parsed = urllib.parse.urlparse(self.path)
        path = parsed.path
        q = urllib.parse.parse_qs(parsed.query)
        session = None
        # /image e /media tambem sao privados. O Chromecast nao tem o cookie de
        # sessao, entao /media aceita um token de midia assinado e de curta
        # duracao. O token NAO abre /api/* nem /image.
        cast_token = str((q.get("cast") or [""])[0])
        cast_ok = bool(cast_token) and bool(auth.verify_cast_token(cast_token))
        if path.startswith("/covers/"):
            return serve_cover(self, path)
        if path == "/media":
            session = auth.current_session(self)
            if not session and not cast_ok:
                return self.deny(401, "Entre na sua conta")
        elif path.startswith("/api/") or path == "/image":
            session = auth.current_session(self)
            if not session:
                return self.deny(401, "Entre na sua conta")
        if path.startswith("/api/"):
            if not auth.rate_limit("api:" + session["sid"][:16], 300, 60):
                return self.deny(429, "Muitas requisicoes")
        try:
            if path.startswith("/api/"):
                uid = session["user"]["id"]
                if path == "/api/auth/me":
                    return self.json({"user": auth.public_user(session["user"]),
                                      "csrf": session["csrf"]})
                if path == "/api/state":
                    return self.json(read_state(uid))
                if path == "/api/link-hosts":
                    return self.json({"hosts": unique_hosts()})
                if path == "/api/links":
                    if not self.admin_only(session):
                        return self.deny(403, "Somente o administrador pode ver os links brutos")
                    return self.json({"links": read_links(), "text": links_text()})
                if path == "/api/admin/users":
                    if not self.admin_only(session):
                        return self.deny(403, "Acesso restrito ao administrador")
                    return self.json({"users": auth.list_users()})
                if path == "/api/admin/status":
                    if not self.admin_only(session):
                        return self.deny(403, "Acesso restrito ao administrador")
                    return self.json({"users": len(auth.list_users()),
                                      "sessions": auth.session_count(),
                                      "links": len(read_links()),
                                      "items": len(expand_library()),
                                      "uptime": int(time.time() - _started)})
                if path == "/api/discover":
                    query = str((q.get("q") or [""])[0])[:100]
                    return self.json({"results": discover(query),
                                      "hosts": unique_hosts(), "query": query})
                if path == "/api/library":
                    return self.json({"items": library_items()})
                if path == "/api/episodes":
                    p = page_meta((q.get("host") or [""])[0], (q.get("param") or [""])[0])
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
                    if not host or not param:
                        return self.deny(400, "host/param obrigatorios")
                    ep = int((q.get("ep") or ["1"])[0])
                    is_movie = (q.get("movie") or ["0"])[0] == "1"
                    return self.json(build_episode(host, param, ep, is_movie, fresh=True))
                return self.deny(404, "Rota nao encontrada")
            if path == "/image":
                return serve_image(self, (q.get("url") or [""])[0],
                                   (q.get("host") or [""])[0])
            if path == "/media":
                # parse_qs nao converte '+' em espaco: usa %20 no lugar.
                url = str((q.get("url") or [""])[0]).replace(" ", "%20")
                host = (q.get("host") or [""])[0] or urllib.parse.urlparse(url).netloc
                return serve_media(self, url, host, cast_token if cast_ok else "")
            return self.static_file(path)
        except ValueError as e:
            return self.deny(400, redact(str(e))[:200])
        except urllib.error.HTTPError as e:
            return self.json({"error": f"HTTP {e.code} no site de origem"}, 502)
        except Exception as e:
            print("ERRO GET", redact(path), repr(e), file=sys.stderr)
            return self.json({"error": redact(str(e))[:200]}, 502)


class LyPlayHTTPServer(ThreadingHTTPServer):
    """Servidor HTTP com backlog maior e threads daemon para nao segurar o processo."""

    request_queue_size = REQUEST_QUEUE_SIZE
    daemon_threads = True


if __name__ == "__main__":
    sync_source_hosts()
    if len(sys.argv) > 1 and sys.argv[1] == "migrate-links":
        sys.exit(migrate_cli(sys.argv[2:]))
    if len(sys.argv) > 1 and sys.argv[1] in ("setup-admin", "reset-password"):
        sys.exit(auth.admin_cli(sys.argv[1:]))
    port = int(os.environ.get("PORT", "8000"))
    srv = None
    # Se a porta estiver ocupada (ex.: outra instancia aberta), tenta as proximas.
    for attempt in range(20):
        candidate = port + attempt
        try:
            srv = LyPlayHTTPServer((BIND, candidate), Handler)
            port = candidate
            break
        except OSError:
            continue
    if srv is None:
        print(f"Nao foi possivel abrir uma porta entre {port} e {port + 19}.")
        print("Feche outros programas ou rode: PORT=9000 python3 server.py")
        sys.exit(1)
    warning = bind_warning(BIND)
    if warning:
        print(warning, file=sys.stderr)
    print(f"LYPlay rodando em http://localhost:{port}")
    if not auth.load_users():
        print("AVISO: nenhum usuario cadastrado. Rode: python3 server.py setup-admin")
    print("Abra esse endereco no navegador. Ctrl+C para parar.")
    try:
        srv.serve_forever()
    except KeyboardInterrupt:
        print("\nAte mais!")
