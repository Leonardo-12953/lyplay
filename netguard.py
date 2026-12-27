"""Validacao de destinos externos (SSRF) para o LYPlay.

So sites cadastrados (e hosts aprendidos a partir das paginas deles) podem ser
acessados. Loopback, redes privadas, link-local e metadados da nuvem sao
bloqueados ate com redirecionamento.
"""
from __future__ import annotations

import functools
import http.client
import ipaddress
import os
import re
import socket
import time
import urllib.error
import urllib.parse
import urllib.request
import zlib

_source_hosts: set[str] = set()
_learned_hosts: set[str] = set()
_extra_hosts: set[str] = set()
_dns_cache: dict[str, tuple[float, list]] = {}
_allow_http = False
_allow_private = False
_allowed_ports: set[int] = {80, 443}
_max_bytes = 64 * 1024 * 1024
_dns_ttl = 300
_max_redirects = 5
_max_learned_hosts = 200

_BLOCKED_NETWORKS = [
    ipaddress.ip_network(n) for n in (
        "0.0.0.0/8", "10.0.0.0/8", "100.64.0.0/10", "127.0.0.0/8",
        "169.254.0.0/16", "172.16.0.0/12", "192.0.0.0/24", "192.0.2.0/24",
        "192.168.0.0/16", "198.18.0.0/15", "198.51.100.0/24",
        "203.0.113.0/24", "224.0.0.0/4", "240.0.0.0/4",
        "::1/128", "fc00::/7", "fe80::/10", "::ffff:0:0/96",
        "2001:db8::/32", "2001:20::/28",
    )
]
_BLOCKED_NAMES = {"localhost", "localhost.localdomain", "metadata", "metadata.google.internal"}


def configure() -> None:
    global _allow_http, _allow_private, _allowed_ports, _max_bytes, _dns_ttl, _max_redirects
    _allow_http = os.environ.get("LYPLAY_ALLOW_HTTP", "0").strip().lower() in ("1", "true", "yes")
    _allow_private = os.environ.get("LYPLAY_ALLOW_PRIVATE_HOSTS", "0").strip().lower() in ("1", "true", "yes")
    ports = os.environ.get("LYPLAY_ALLOWED_PORTS", "80,443")
    _allowed_ports = {int(p) for p in ports.split(",") if p.strip().isdigit()} or {80, 443}
    _max_bytes = max(1024 * 1024, int(os.environ.get("LYPLAY_MAX_RESPONSE_BYTES", str(_max_bytes))))
    _dns_ttl = max(0, int(os.environ.get("LYPLAY_DNS_CACHE_TTL", str(_dns_ttl))))
    _max_redirects = max(0, min(10, int(os.environ.get("LYPLAY_REDIRECT_MAX", str(_max_redirects)))))
    _extra_hosts.clear()
    for h in os.environ.get("LYPLAY_ALLOWED_HOSTS", "").split(","):
        h = normalize_host(h)
        if h:
            _extra_hosts.add(h)


def normalize_host(host: str) -> str:
    h = str(host or "").strip().lower().rstrip(".")
    if h.startswith("[") and "]" in h:
        h = h[1:h.index("]")]
    if h.count(":") == 1 and not h.startswith("["):
        h = h.split(":", 1)[0]
    return h


def _ip_blocked(ip) -> bool:
    if _allow_private:
        return False
    if ip.is_unspecified or ip.is_loopback or ip.is_multicast or ip.is_link_local:
        return True
    if isinstance(ip, ipaddress.IPv6Address) and ip.ipv4_mapped:
        ip = ip.ipv4_mapped
    return any(ip in net for net in _BLOCKED_NETWORKS)


def _resolve(host: str, port: int) -> list:
    now = time.time()
    cached = _dns_cache.get(host)
    if cached and now - cached[0] < _dns_ttl:
        return cached[1]
    try:
        infos = socket.getaddrinfo(host, port, type=socket.SOCK_STREAM)
    except OSError as e:
        raise ValueError("Host nao pôde ser resolvido: " + host) from e
    ips = []
    for info in infos:
        try:
            ip = ipaddress.ip_address(info[4][0])
        except ValueError:
            continue
        if _ip_blocked(ip):
            raise ValueError("Destino bloqueado (rede interna/metadados)")
        if ip not in ips:
            ips.append(ip)
    if not ips:
        raise ValueError("Host sem endereco IP valido")
    _dns_cache[host] = (now, ips)
    return ips


def set_source_hosts(hosts) -> None:
    _source_hosts.clear()
    for h in hosts:
        h = normalize_host(h)
        if h:
            _source_hosts.add(h)


def add_source_host(host: str) -> None:
    h = normalize_host(host)
    if h:
        _source_hosts.add(h)


def is_allowed_host(host: str) -> bool:
    h = normalize_host(host)
    return h in _source_hosts or h in _learned_hosts or h in _extra_hosts


def learn_from_text(text: str) -> None:
    """Aprende hosts de CDNs citados pelas paginas dos sites cadastrados."""
    for raw in re.findall(r"https?://[^\s\"'<>]+", text or ""):
        try:
            h = normalize_host(urllib.parse.urlsplit(raw).hostname or "")
        except ValueError:
            continue
        if not h or h in _BLOCKED_NAMES or h in _learned_hosts:
            continue
        if len(_learned_hosts) >= _max_learned_hosts:
            continue
        try:
            ip = ipaddress.ip_address(h)
        except ValueError:
            _learned_hosts.add(h)
            continue
        if not _ip_blocked(ip):
            _learned_hosts.add(h)


def validate_host(host: str, purpose: str = "asset", resolve: bool = True) -> str:
    h = normalize_host(host)
    if not h or len(h) > 253 or h in _BLOCKED_NAMES or " " in h:
        raise ValueError("Host invalido ou bloqueado")
    if not re.fullmatch(r"[a-z0-9.\-_]+", h):
        raise ValueError("Host com caracteres invalidos")
    try:
        ip = ipaddress.ip_address(h)
    except ValueError:
        ip = None
    if ip is not None and _ip_blocked(ip):
        raise ValueError("Endereco IP bloqueado")
    if resolve:
        _resolve(h, 443 if purpose == "source" else 0)
    if purpose in ("source", "asset") and not is_allowed_host(h):
        raise ValueError("Host nao esta na lista de fontes permitidas")
    return h


def validate_url(url: str, purpose: str = "asset", resolve: bool = True) -> urllib.parse.SplitResult:
    try:
        p = urllib.parse.urlsplit(str(url or "").strip())
    except ValueError as e:
        raise ValueError("URL invalida") from e
    if p.scheme not in (("http", "https") if _allow_http else ("https",)):
        raise ValueError("Protocolo nao permitido")
    if p.username or p.password:
        raise ValueError("URL com credenciais nao permitida")
    host = validate_host(p.hostname or "", purpose, resolve=resolve)
    port = p.port or (80 if p.scheme == "http" else 443)
    if port not in _allowed_ports:
        raise ValueError("Porta nao permitida")
    if len(p.path) > 4096 or len(p.query) > 8192:
        raise ValueError("URL muito longa")
    netloc = host if port == (80 if p.scheme == "http" else 443) else f"{host}:{port}"
    return urllib.parse.SplitResult(p.scheme, netloc, p.path, p.query, "")


def url_string(p: urllib.parse.SplitResult) -> str:
    return urllib.parse.urlunsplit(p)


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    handler_order = 100

    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


class _PinnedHTTPConnection(http.client.HTTPConnection):
    """Conecta no IP validado, mas mantem Host/SNI do host original."""

    def __init__(self, host, port=None, *, pinned_ip=None, **kwargs):
        self._pinned_ip = pinned_ip
        super().__init__(host, port, **kwargs)

    def connect(self):
        original = self.host
        self.host = self._pinned_ip
        try:
            http.client.HTTPConnection.connect(self)
        finally:
            self.host = original


class _PinnedHTTPSConnection(http.client.HTTPSConnection):
    def __init__(self, host, port=None, *, pinned_ip=None, **kwargs):
        self._pinned_ip = pinned_ip
        super().__init__(host, port, **kwargs)

    def connect(self):
        original = self.host
        self.host = self._pinned_ip
        try:
            http.client.HTTPConnection.connect(self)
        finally:
            self.host = original
        server_hostname = self._tunnel_host or original
        self.sock = self._context.wrap_socket(self.sock,
                                              server_hostname=server_hostname)


class _PinnedHTTPHandler(urllib.request.HTTPHandler):
    handler_order = 100  # prevalece sobre o HTTPHandler padrao

    def __init__(self, pinned_ip):
        self._pinned_ip = pinned_ip
        super().__init__()

    def http_open(self, req):
        conn = functools.partial(_PinnedHTTPConnection, pinned_ip=self._pinned_ip)
        return self.do_open(conn, req)


class _PinnedHTTPSHandler(urllib.request.HTTPSHandler):
    handler_order = 100  # prevalece sobre o HTTPSHandler padrao

    def __init__(self, pinned_ip):
        self._pinned_ip = pinned_ip
        super().__init__()

    def https_open(self, req):
        conn = functools.partial(_PinnedHTTPSConnection, pinned_ip=self._pinned_ip)
        return self.do_open(conn, req, context=self._context)


def _limited_decompress(raw: bytes, encoding: str, limit: int) -> bytes:
    """Descompacta com teto real (sem zip bomb) e sem engolir dados invalidos."""
    encoding = (encoding or "").strip().lower()
    if encoding not in ("gzip", "deflate"):
        return raw
    wbits = 16 + zlib.MAX_WBITS if encoding == "gzip" else zlib.MAX_WBITS
    try:
        dec = zlib.decompressobj(wbits)
    except zlib.error:
        dec = zlib.decompressobj(-zlib.MAX_WBITS)
    out = bytearray()
    pending = raw
    while True:
        chunk = dec.decompress(pending, max(1, limit + 1 - len(out)))
        out.extend(chunk)
        if len(out) > limit:
            raise ValueError("Resposta comprimida muito grande")
        pending = dec.unconsumed_tail
        if not pending:
            break
    out.extend(dec.flush())
    if len(out) > limit:
        raise ValueError("Resposta comprimida muito grande")
    return bytes(out)


def get(url, timeout=25, headers=None, purpose="asset", max_bytes=None,
        max_redirects=None, resolve=True):
    """GET seguro: IPs validados por salto, sem proxy, sem DNS rebinding e sem zip bomb.

    Em cada salto, tenta os IPs ja resolvidos/validados em sequencia, sempre
    fixando a conexao (Host/SNI originais) no IP da tentativa. O prazo total
    do salto e o `timeout` informado; com mais de um IP, cada tentativa usa
    no maximo 5s, para um IP travado nao consumir o prazo inteiro. Erros
    HTTP nao-redirecionamento sao definitivos e nao disparam nova tentativa.
    """
    limit = max_bytes or _max_bytes
    hops = _max_redirects if max_redirects is None else max_redirects
    target = url_string(validate_url(url, purpose, resolve=False))
    for hop in range(hops + 1):
        parsed = urllib.parse.urlsplit(target)
        host = parsed.hostname or ""
        port = parsed.port or (80 if parsed.scheme == "http" else 443)
        ips = _resolve(host, port)  # todos validados; sem segundo DNS.
        hop_deadline = time.monotonic() + timeout
        last_error = None
        redirected = False
        for ip in ips:
            remaining = hop_deadline - time.monotonic()
            if remaining <= 0:
                break
            attempt_timeout = remaining if len(ips) == 1 else min(remaining, 5.0)
            # ProxyHandler vazio desativa proxies de ambiente (que burlariam a checagem).
            opener = urllib.request.build_opener(
                urllib.request.ProxyHandler({}), _NoRedirect,
                _PinnedHTTPHandler(str(ip)), _PinnedHTTPSHandler(str(ip)))
            req = urllib.request.Request(target, headers=headers or {})
            try:
                resp = opener.open(req, timeout=attempt_timeout)
                data = bytearray()
                while True:
                    chunk = resp.read(65536)
                    if not chunk:
                        break
                    data.extend(chunk)
                    if len(data) > limit:
                        raise ValueError("Resposta muito grande")
            except urllib.error.HTTPError as e:
                if e.code not in (301, 302, 303, 307, 308) or hop >= hops:
                    raise
                location = e.headers.get("Location")
                if not location:
                    raise ValueError("Redirecionamento sem destino")
                target = url_string(validate_url(
                    urllib.parse.urljoin(target, location), purpose, resolve=False))
                redirected = True
                break
            except (urllib.error.URLError, OSError,
                    http.client.HTTPException) as e:
                last_error = e
                continue
            data = _limited_decompress(
                bytes(data), resp.headers.get("Content-Encoding") or "", limit)
            return data, resp.headers, target
        if redirected:
            continue
        if last_error is not None:
            raise last_error
        raise TimeoutError("tempo esgotado ao contatar a origem")
    raise ValueError("Redirecionamentos demais")


configure()
