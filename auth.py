"""Autenticacao, sessoes, permissoes e CSRF do LYPlay.

Sem dependencias externas: scrypt da stdlib (memory-hard, equivalente ao
Argon2id para este caso), sessoes em disco e cookies HttpOnly/Secure/SameSite.
"""
from __future__ import annotations

import argparse
import base64
import getpass
import hashlib
import hmac
import json
import os
import re
import secrets
import sys
import threading
import time
from http.cookies import SimpleCookie

import diagnostics
import storage

SESSION_COOKIE = "lyplay_session"
CSRF_COOKIE = "lyplay_csrf"
USERNAME_RE = re.compile(r"^[a-z0-9_][a-z0-9_.-]{1,31}$")

_scrypt_n = 16384
_scrypt_r = 8
_scrypt_p = 1
_maxmem = 64 * 1024 * 1024
_ttl = 86400
_secure_override = os.environ.get("LYPLAY_COOKIE_SECURE", "auto").strip().lower()
_rate_lock = threading.Lock()
_rate_hits: dict[str, list[float]] = {}

# Token de midia para o Chromecast: o receptor nao tem o cookie de sessao.
# Curto, assinado e restrito a /media pelo servidor.
CAST_SECRET_FILE = "cast_secret"
CAST_TOKEN_TTL = 6 * 3600
_cast_secret_cache: bytes | None = None

# Diagnostico sob demanda: apenas a quantidade de chaves, nunca os valores.
diagnostics.register_gauge("auth.rate_hits_keys", lambda: len(_rate_hits))


def configure(data_dir=None) -> None:
    global _ttl, _secure_override, _scrypt_n, _maxmem, _cast_secret_cache
    storage.set_data_dir(data_dir)
    _cast_secret_cache = None
    _ttl = max(300, int(os.environ.get("LYPLAY_SESSION_TTL", str(_ttl))))
    _secure_override = os.environ.get("LYPLAY_COOKIE_SECURE", "auto").strip().lower()
    _scrypt_n = max(8192, int(os.environ.get("LYPLAY_SCRYPT_N", str(_scrypt_n))))
    _maxmem = max(32 * 1024 * 1024,
                  int(os.environ.get("LYPLAY_SCRYPT_MAXMEM", str(_maxmem))))


# ---------------------- usuarios ----------------------

def _users_file():
    return storage.path("users.json")


def load_users() -> dict:
    return storage.read_json(_users_file(), {"users": {}}).get("users", {})


def save_users(users: dict) -> None:
    storage.atomic_write_json(_users_file(), {"users": users})


def get_user(user_id: str):
    return load_users().get(str(user_id or "").lower())


def _scrypt(password: bytes, salt: bytes, *, n: int, r: int, p: int,
            dklen: int, maxmem: int) -> bytes:
    """Executa scrypt com metricas de concorrencia/duracao, sem guardar dados."""
    with diagnostics.track_scrypt():
        return hashlib.scrypt(password, salt=salt, n=n, r=r, p=p,
                              dklen=dklen, maxmem=maxmem)


def hash_password(password: str) -> str:
    if not isinstance(password, str) or len(password) < 10:
        raise ValueError("A senha deve ter pelo menos 10 caracteres")
    salt = secrets.token_bytes(16)
    digest = _scrypt(
        password.encode("utf-8"), salt, n=_scrypt_n, r=_scrypt_r,
        p=_scrypt_p, dklen=32, maxmem=_maxmem)
    return f"scrypt${_scrypt_n}${_scrypt_r}${_scrypt_p}${salt.hex()}${digest.hex()}"


def verify_password(stored: str, password: str) -> bool:
    try:
        alg, n, r, p, salt, expected = str(stored).split("$")
        if alg != "scrypt":
            return False
        digest = _scrypt(
            password.encode("utf-8"), bytes.fromhex(salt),
            n=int(n), r=int(r), p=int(p), dklen=len(bytes.fromhex(expected)),
            maxmem=_maxmem)
        return hmac.compare_digest(digest.hex(), expected)
    except Exception:
        return False


def validate_username(user_id: str) -> str:
    uid = str(user_id or "").strip().lower()
    if not USERNAME_RE.fullmatch(uid):
        raise ValueError("Usuario deve ter de 2 a 32 letras minusculas, numeros, _, . ou -")
    return uid


def create_user(user_id: str, name: str, password: str, role: str = "guest") -> dict:
    uid = validate_username(user_id)
    role = "admin" if role == "admin" else "guest"
    if role not in ("admin", "guest"):
        raise ValueError("Perfil invalido")
    name = str(name or uid).strip()[:60] or uid
    with storage.file_lock():
        users = load_users()
        if uid in users:
            raise ValueError("Usuario ja existe")
        users[uid] = {
            "id": uid,
            "name": name,
            "role": role,
            "disabled": False,
            "password": hash_password(password),
            "created": int(time.time()),
            "failed": 0,
            "locked_until": 0,
        }
        save_users(users)
    return {"id": uid, "name": name, "role": role}


def public_user(record: dict) -> dict:
    return {"id": record["id"], "name": record.get("name") or record["id"],
            "role": record.get("role", "guest"), "disabled": bool(record.get("disabled"))}


def list_users() -> list:
    return [public_user(u) for u in load_users().values()]


def set_password(user_id: str, password: str) -> None:
    uid = validate_username(user_id)
    with storage.file_lock():
        users = load_users()
        if uid not in users:
            raise ValueError("Usuario nao encontrado")
        users[uid]["password"] = hash_password(password)
        users[uid]["failed"] = 0
        users[uid]["locked_until"] = 0
        save_users(users)
    destroy_user_sessions(uid)


def set_disabled(user_id: str, disabled: bool) -> None:
    uid = validate_username(user_id)
    with storage.file_lock():
        users = load_users()
        if uid not in users:
            raise ValueError("Usuario nao encontrado")
        users[uid]["disabled"] = bool(disabled)
        users[uid]["failed"] = 0
        users[uid]["locked_until"] = 0
        save_users(users)
    if disabled:
        destroy_user_sessions(uid)


def set_role(user_id: str, role: str) -> None:
    uid = validate_username(user_id)
    if role not in ("admin", "guest"):
        raise ValueError("Perfil invalido")
    with storage.file_lock():
        users = load_users()
        if uid not in users:
            raise ValueError("Usuario nao encontrado")
        users[uid]["role"] = role
        save_users(users)


def is_locked(record: dict) -> bool:
    return bool(record.get("locked_until", 0) > time.time())


def record_failure(user_id: str) -> None:
    uid = validate_username(user_id)
    with storage.file_lock():
        users = load_users()
        rec = users.get(uid)
        if not rec:
            return
        rec["failed"] = int(rec.get("failed", 0)) + 1
        if rec["failed"] >= 5:
            rec["locked_until"] = int(time.time()) + 900
            rec["failed"] = 0
        save_users(users)


def clear_failures(user_id: str) -> None:
    uid = validate_username(user_id)
    with storage.file_lock():
        users = load_users()
        rec = users.get(uid)
        if rec and (rec.get("failed") or rec.get("locked_until")):
            rec["failed"] = 0
            rec["locked_until"] = 0
            save_users(users)


# ---------------------- sessoes ----------------------

def _sessions_file():
    return storage.path("sessions.json")


def load_sessions() -> dict:
    return storage.read_json(_sessions_file(), {})


def save_sessions(sessions: dict) -> None:
    storage.atomic_write_json(_sessions_file(), sessions)


def create_session(user_id: str, remember: bool = False) -> tuple[str, str]:
    sid = secrets.token_hex(32)
    csrf = secrets.token_hex(32)
    now = int(time.time())
    # remember: 30 days; else use default TTL
    ttl = 30 * 24 * 3600 if remember else _ttl
    with storage.file_lock():
        sessions = load_sessions()
        sessions[sid] = {"user": user_id, "csrf": csrf, "created": now, "last_seen": now, "ttl": ttl}
        save_sessions(sessions)
    return sid, csrf


def get_session(sid: str):
    if not sid or not re.fullmatch(r"[0-9a-f]{64}", sid):
        return None
    sessions = load_sessions()
    rec = sessions.get(sid)
    if not rec:
        return None
    ttl = int(rec.get("ttl") or _ttl)
    if int(rec.get("last_seen", 0)) + ttl < int(time.time()):
        destroy_session(sid)
        return None
    return rec


def touch_session(sid: str) -> None:
    now = int(time.time())
    with storage.file_lock():
        sessions = load_sessions()
        rec = sessions.get(sid)
        if not rec or now - int(rec.get("last_seen", 0)) < 60:
            return
        rec["last_seen"] = now
        save_sessions(sessions)


def destroy_session(sid: str) -> None:
    with storage.file_lock():
        sessions = load_sessions()
        if sid in sessions:
            sessions.pop(sid, None)
            save_sessions(sessions)


def destroy_user_sessions(user_id: str) -> None:
    with storage.file_lock():
        sessions = load_sessions()
        keep = {k: v for k, v in sessions.items() if v.get("user") != user_id}
        if keep != sessions:
            save_sessions(keep)


def current_session(handler):
    sid = get_cookie(handler, SESSION_COOKIE)
    rec = get_session(sid)
    if rec:
        user = get_user(rec.get("user"))
        if not user or user.get("disabled") or is_locked(user):
            return None
        touch_session(sid)
        return {"sid": sid, "csrf": rec.get("csrf"), "user": user}
    return None


# ---------------------- midia para Chromecast ----------------------

def _b64encode(raw: bytes) -> str:
    return base64.urlsafe_b64encode(raw).rstrip(b"=").decode("ascii")


def _b64decode(text: str) -> bytes:
    pad = "=" * (-len(text) % 4)
    return base64.urlsafe_b64decode(text + pad)


def _cast_secret() -> bytes:
    """Segredo persistente por instalacao; nunca fica no codigo/git."""
    global _cast_secret_cache
    if _cast_secret_cache:
        return _cast_secret_cache
    target = storage.path(CAST_SECRET_FILE)
    try:
        raw = target.read_bytes().strip()
        if len(raw) >= 32:
            _cast_secret_cache = raw
            return raw
    except OSError:
        pass
    with storage.file_lock():
        try:
            raw = target.read_bytes().strip()
            if len(raw) < 32:
                raise OSError("segredo invalido")
        except OSError:
            raw = secrets.token_bytes(32)
            storage.atomic_write_bytes(target, raw)
            try:
                os.chmod(target, 0o600)
            except OSError:
                pass
        _cast_secret_cache = raw
        return raw


def create_cast_token(user_id: str, ttl: int | None = None) -> str:
    """Gera um token assinado, valido apenas para /media.

    O cookie de sessao continua sendo a unica forma de acessar /api/*, /image
    e as telas. O Chromecast recebe somente este token de curta duracao.
    """
    uid = validate_username(user_id)
    expires = int(time.time()) + max(1, int(CAST_TOKEN_TTL if ttl is None else ttl))
    payload = json.dumps(
        {"v": 1, "u": uid, "e": expires, "n": secrets.token_hex(8)},
        separators=(",", ":"), sort_keys=True).encode("utf-8")
    body = _b64encode(payload)
    signature = hmac.new(_cast_secret(), body.encode("ascii"), hashlib.sha256).digest()
    return body + "." + _b64encode(signature)


def verify_cast_token(token: str):
    """Devolve o usuario publico se o token for valido e o usuario estiver ativo."""
    try:
        body, signature = str(token or "").split(".", 1)
        given = _b64decode(signature)
        expected = hmac.new(_cast_secret(), body.encode("ascii"), hashlib.sha256).digest()
        if not hmac.compare_digest(given, expected):
            return None
        payload = json.loads(_b64decode(body))
        if not isinstance(payload, dict):
            return None
        if int(payload.get("e") or 0) < int(time.time()):
            return None
        uid = validate_username(payload.get("u"))
    except Exception:
        return None
    user = get_user(uid)
    if not user or user.get("disabled") or is_locked(user):
        return None
    return public_user(user)


def session_count() -> int:
    return len(load_sessions())


# ---------------------- cookies / CSRF ----------------------

def get_cookie(handler, name: str) -> str:
    raw = handler.headers.get("Cookie") or ""
    try:
        jar = SimpleCookie()
        jar.load(raw)
        morsel = jar.get(name)
        return morsel.value if morsel else ""
    except Exception:
        return ""


def request_is_secure(handler) -> bool:
    if _secure_override in ("1", "true", "yes", "on"):
        return True
    if _secure_override in ("0", "false", "no", "off"):
        return False
    # So o esquema informado pelo servidor WSGI (configurado pelo proxy de
    # confianca) conta; cabecalho X-Forwarded-Proto do cliente e ignorado.
    return getattr(handler, "url_scheme", "") == "https"


def cookie_header(handler, name: str, value: str, max_age: int | None,
                  http_only: bool) -> str:
    """Monta o cabecalho sem enviar: o Handler envia depois do status line."""
    parts = [f"{name}={value}", "Path=/", "SameSite=Strict"]
    if max_age is not None:
        parts.append(f"Max-Age={max_age}")
    if http_only:
        parts.append("HttpOnly")
    if request_is_secure(handler):
        parts.append("Secure")
    return "; ".join(parts)


def _cookie(handler, name: str, value: str, max_age: int, http_only: bool) -> None:
    handler.send_header("Set-Cookie", cookie_header(
        handler, name, value, max_age, http_only))


def session_cookie_header(handler, sid: str, max_age: int | None = None) -> str:
    age = _ttl if max_age is None else max_age
    return cookie_header(handler, SESSION_COOKIE, sid, age, True)


def csrf_cookie_header(handler, token: str, max_age: int | None = None) -> str:
    # O JS precisa ler este cookie para enviar X-CSRF-Token; o de sessao e HttpOnly.
    age = _ttl if max_age is None else max_age
    return cookie_header(handler, CSRF_COOKIE, token, age, False)


def clear_cookie_headers(handler) -> list[tuple[str, str]]:
    return [
        ("Set-Cookie", cookie_header(handler, SESSION_COOKIE, "", 0, True)),
        ("Set-Cookie", cookie_header(handler, CSRF_COOKIE, "", 0, False)),
    ]


def set_session_cookie(handler, sid: str, max_age: int | None = None) -> None:
    age = _ttl if max_age is None else max_age
    _cookie(handler, SESSION_COOKIE, sid, age, True)


def set_csrf_cookie(handler, token: str, max_age: int | None = None) -> None:
    age = _ttl if max_age is None else max_age
    _cookie(handler, CSRF_COOKIE, token, age, False)


def clear_cookies(handler) -> None:
    _cookie(handler, SESSION_COOKIE, "", 0, True)
    _cookie(handler, CSRF_COOKIE, "", 0, False)


def new_csrf(handler) -> str:
    """Gera o token; quem responde inclui o Set-Cookie apos o status line."""
    return secrets.token_hex(32)


def csrf_ok(handler, session=None, body=None, query=None) -> bool:
    def first(value):
        if isinstance(value, (list, tuple)):
            return value[0] if value else ""
        return value or ""

    supplied = (handler.headers.get("X-CSRF-Token")
                or first((body or {}).get("_csrf"))
                or first((query or {}).get("csrf")) or "")
    cookie = get_cookie(handler, CSRF_COOKIE)
    if not supplied or not cookie or not hmac.compare_digest(str(supplied), cookie):
        return False
    if session and not hmac.compare_digest(str(supplied), str(session.get("csrf") or "")):
        return False
    return True


def origin_ok(handler) -> bool:
    origin = (handler.headers.get("Origin") or "").strip()
    if not origin:
        return True
    allowed = [o.strip() for o in os.environ.get("LYPLAY_ALLOWED_ORIGINS", "").split(",") if o.strip()]
    if allowed:
        return origin in allowed
    host = (handler.headers.get("Host") or "").strip()
    return bool(host) and urllib_parse_origin(origin) == host


def urllib_parse_origin(origin: str) -> str:
    from urllib.parse import urlsplit
    p = urlsplit(origin)
    if p.scheme not in ("http", "https"):
        return ""
    return p.netloc


def rate_limit(key: str, limit: int, window: int) -> bool:
    now = time.time()
    with _rate_lock:
        hits = _rate_hits.setdefault(key, [])
        hits[:] = [t for t in hits if now - t < window]
        if len(hits) >= limit:
            return False
        hits.append(now)
        return True


def authenticate(handler, username: str, password: str) -> tuple[dict | None, str]:
    """Nao revela se o usuario existe (mesmo tempo de resposta e mensagem)."""
    uid = str(username or "").strip().lower()
    rec = get_user(uid)
    ip = getattr(handler, "client_ip", "") or "local"
    if not rate_limit("login:ip:" + ip, 20, 900):
        return None, "Muitas tentativas. Tente novamente em alguns minutos."
    if not rec or rec.get("disabled") or is_locked(rec):
        # Mesmo custo do hash real para nao vazar existencia por tempo.
        _scrypt(b"lyplay-dummy", b"0" * 16, n=_scrypt_n,
                r=_scrypt_r, p=_scrypt_p, dklen=32, maxmem=_maxmem)
        return None, "Usuario ou senha invalidos."
    if not verify_password(rec.get("password", ""), password):
        record_failure(uid)
        return None, "Usuario ou senha invalidos."
    clear_failures(uid)
    return public_user(rec), ""


# ---------------------- CLI de administracao ----------------------

def admin_cli(argv: list[str]) -> int:
    parser = argparse.ArgumentParser(prog="lyplay", description="LYPlay - administracao local")
    sub = parser.add_subparsers(dest="cmd", required=True)
    setup = sub.add_parser("setup-admin", help="criar a conta administrativa inicial")
    setup.add_argument("--username", default="leonardo")
    setup.add_argument("--name", default="Leonardo")
    reset = sub.add_parser("reset-password", help="redefinir a senha de um usuario")
    reset.add_argument("username")
    args = parser.parse_args(argv)
    try:
        if args.cmd == "setup-admin":
            if load_users():
                print("Ja existem usuarios cadastrados. Use 'reset-password' se preciso.", file=sys.stderr)
                return 1
            pw = getpass.getpass("Senha do administrador (min. 10 caracteres): ")
            if pw != getpass.getpass("Repita a senha: "):
                print("As senhas nao coincidem.", file=sys.stderr)
                return 1
            user = create_user(args.username, args.name, pw, "admin")
            print(f"Administrador '{user['id']}' criado. Guarde a senha em local seguro.")
            return 0
        if args.cmd == "reset-password":
            validate_username(args.username)
            if not get_user(args.username):
                print("Usuario nao encontrado.", file=sys.stderr)
                return 1
            pw = getpass.getpass("Nova senha (min. 10 caracteres): ")
            if pw != getpass.getpass("Repita a nova senha: "):
                print("As senhas nao coincidem.", file=sys.stderr)
                return 1
            set_password(args.username, pw)
            print("Senha redefinida. As sessoes desse usuario foram encerradas.")
            return 0
    except ValueError as e:
        print("Erro:", e, file=sys.stderr)
        return 1
    return 1
