"""Adaptador WSGI fino: reaproveita o Handler existente sem reescrever o server.

Uso: gunicorn --workers 2 --threads 8 --bind 127.0.0.1:8000 wsgi:application
"""
from __future__ import annotations

import io
import ipaddress
import os
import sys
from http import HTTPStatus

import auth
import server

# No modo WSGI nao passamos pelo bloco __main__ do server.py: inicializa a
# allowlist de fontes a partir do links.txt preservado em LYPLAY_DATA_DIR.
server.sync_source_hosts()


def _trusted_proxies() -> set[str]:
    out = set()
    for item in os.environ.get("LYPLAY_TRUSTED_PROXIES", "").split(","):
        item = item.strip()
        if not item:
            continue
        try:
            out.add(str(ipaddress.ip_address(item)))
        except ValueError:
            continue
    return out


class _Headers:
    def __init__(self, environ):
        self._data = {}
        for key, value in environ.items():
            if key.startswith("HTTP_"):
                self._data[key[5:].lower().replace("_", "-")] = str(value)
            elif key in ("CONTENT_TYPE", "CONTENT_LENGTH"):
                self._data[key.lower().replace("_", "-")] = str(value)

    def get(self, name, default=None):
        return self._data.get(name.lower().replace("_", "-"), default)


class RequestShim(server.Handler):
    """Fornece ao Handler a mesma interface do BaseHTTPRequestHandler."""

    def __init__(self, environ):
        self.command = environ.get("REQUEST_METHOD", "GET").upper()
        query = environ.get("QUERY_STRING", "")
        # PATH_INFO e a forma canonica entregue pelo servidor WSGI; RAW_URI
        # pode ser manipulado por proxy e nao deve decidir rotas.
        self.path = environ.get("PATH_INFO", "") + ("?" + query if query else "")
        self.headers = _Headers(environ)
        self.rfile = environ["wsgi.input"]
        self.wfile = io.BytesIO()
        self.requestline = f"{self.command} {self.path} HTTP/1.1"
        addr = environ.get("REMOTE_ADDR", "")
        self.client_address = (addr, 0)
        self.client_ip = addr
        if addr in _trusted_proxies():
            chain = [x.strip() for x in
                     (self.headers.get("X-Forwarded-For") or "").split(",") if x.strip()]
            if chain:
                # O ultimo costuma ser o proprio proxy; penultimo e o cliente
                # real quando ha mais de um salto.
                self.client_ip = chain[-2] if len(chain) > 1 else chain[-1]
        self.url_scheme = environ.get("wsgi.url_scheme", "")
        self._status = 200
        self._headers = []

    def send_response(self, code, message=None):
        self._status = int(code)

    def send_header(self, key, value):
        self._headers.append((str(key), str(value)))

    def end_headers(self):
        pass

    def log_message(self, fmt, *args):
        print("[wsgi] " + server.redact(fmt % args), file=sys.stderr)


def application(environ, start_response):
    shim = RequestShim(environ)
    try:
        if shim.command == "POST":
            shim.do_POST()
        elif shim.command in ("GET", "HEAD"):
            shim.do_GET()
        elif shim.command == "OPTIONS":
            shim.do_OPTIONS()
        else:
            shim.text("Metodo nao permitido", "text/plain", 405)
    except Exception as exc:  # nunca devolver traceback/informacao interna
        print("[wsgi] erro interno:", server.redact(repr(exc)), file=sys.stderr)
        shim.wfile = io.BytesIO()
        shim._headers = []
        shim.json({"error": "Erro interno do servidor"}, 500)
    body = b"" if shim.command == "HEAD" else shim.wfile.getvalue()
    phrase = HTTPStatus(shim._status).phrase if shim._status in HTTPStatus._value2member_map_ else ""
    start_response(f"{shim._status} {phrase}".strip(), shim._headers)
    return [body]
