"""Metricas leves de diagnostico do LYPlay.

O modulo nao guarda chaves, URLs, senhas, tokens nem conteudo de cache: apenas
contadores e estimativas de tamanho. A coleta sob demanda (``snapshot``) evita
trabalho no caminho normal das requisicoes; os hooks de lock/scrypt apenas
somam tempos em memoria.

Nao altera o comportamento do servidor: se a leitura de /proc falhar, os campos
correspondentes viram ``None``.
"""
from __future__ import annotations

import os
import sys
import threading
import time
from collections.abc import Mapping, Sequence
from contextlib import contextmanager

_lock = threading.Lock()
_started = time.monotonic()

_lock_metrics = {
    "count": 0,
    "wait_total_s": 0.0,
    "wait_max_s": 0.0,
    "wait_last_s": 0.0,
    "hold_total_s": 0.0,
    "hold_max_s": 0.0,
    "hold_last_s": 0.0,
}

_scrypt_metrics = {
    "count": 0,
    "active": 0,
    "max_active": 0,
    "total_s": 0.0,
    "max_s": 0.0,
    "last_s": 0.0,
}

_cache_providers: dict[str, tuple[object, object | None]] = {}
_gauge_providers: dict[str, object] = {}


def reset_metrics() -> None:
    """Zera contadores. Nao remove caches nem provedores registrados."""
    with _lock:
        for key in _lock_metrics:
            _lock_metrics[key] = 0 if key == "count" else 0.0
        for key in _scrypt_metrics:
            _scrypt_metrics[key] = 0


def record_lock(wait_seconds: float, hold_seconds: float) -> None:
    """Registra espera e duracao de uma secao protegida por lock."""
    try:
        wait = max(0.0, float(wait_seconds))
        hold = max(0.0, float(hold_seconds))
    except (TypeError, ValueError):
        return
    with _lock:
        _lock_metrics["count"] += 1
        _lock_metrics["wait_total_s"] += wait
        _lock_metrics["wait_last_s"] = wait
        if wait > _lock_metrics["wait_max_s"]:
            _lock_metrics["wait_max_s"] = wait
        _lock_metrics["hold_total_s"] += hold
        _lock_metrics["hold_last_s"] = hold
        if hold > _lock_metrics["hold_max_s"]:
            _lock_metrics["hold_max_s"] = hold


@contextmanager
def track_scrypt():
    """Mede concorrencia e duracao de uma chamada scrypt, sem dados sensiveis."""
    started = time.perf_counter()
    with _lock:
        _scrypt_metrics["active"] += 1
        if _scrypt_metrics["active"] > _scrypt_metrics["max_active"]:
            _scrypt_metrics["max_active"] = _scrypt_metrics["active"]
    try:
        yield
    finally:
        elapsed = max(0.0, time.perf_counter() - started)
        with _lock:
            _scrypt_metrics["active"] -= 1
            _scrypt_metrics["count"] += 1
            _scrypt_metrics["total_s"] += elapsed
            _scrypt_metrics["last_s"] = elapsed
            if elapsed > _scrypt_metrics["max_s"]:
                _scrypt_metrics["max_s"] = elapsed


def _estimate_size(value, seen=None, depth: int = 0) -> int:
    """Estimativa recursiva e limitada; nao e um medidor exato de heap."""
    if value is None or isinstance(value, (bool, int, float, complex)):
        return sys.getsizeof(value)
    if isinstance(value, (bytes, bytearray, memoryview)):
        return len(value)
    if isinstance(value, str):
        return len(value.encode("utf-8", "ignore"))
    if depth >= 4:
        return sys.getsizeof(value)

    seen = set() if seen is None else seen
    ident = id(value)
    if ident in seen:
        return 0
    seen.add(ident)
    try:
        if isinstance(value, Mapping):
            total = sys.getsizeof(value)
            for key, item in value.items():
                total += _estimate_size(key, seen, depth + 1)
                total += _estimate_size(item, seen, depth + 1)
            return total
        if isinstance(value, (list, tuple, set, frozenset, Sequence)):
            total = sys.getsizeof(value)
            for item in value:
                total += _estimate_size(item, seen, depth + 1)
            return total
    finally:
        seen.discard(ident)
    return sys.getsizeof(value)


def cache_stats(mapping, sizer=None) -> dict:
    """Retorna entradas e bytes estimados sem expor chaves ou valores.

    Caches com ``stats()`` (ByteBudgetCache) informam os proprios contadores,
    que sao mantidos no caminho de escrita. Mapeamentos simples continuam
    sendo estimados sob demanda.
    """
    stats = getattr(mapping, "stats", None)
    if callable(stats):
        try:
            data = stats()
            result = {"entries": int(data.get("entries", 0)),
                      "estimated_bytes": int(data.get("estimated_bytes", 0))}
            for extra in ("max_bytes", "max_entry_bytes"):
                if extra in data:
                    result[extra] = int(data[extra])
            return result
        except (TypeError, ValueError, AttributeError, RuntimeError):
            pass
    try:
        items = list(mapping.items())
    except (AttributeError, RuntimeError):
        return {"entries": 0, "estimated_bytes": 0, "error": "cache indisponivel"}
    total = 0
    for key, value in items:
        total += _estimate_size(key)
        total += (sizer(value) if sizer else _estimate_size(value))
    return {"entries": len(items), "estimated_bytes": total}


def register_cache(name: str, mapping, sizer=None) -> None:
    """Registra um cache para aparecer em ``snapshot``."""
    _cache_providers[str(name)] = (mapping, sizer)


def register_gauge(name: str, provider) -> None:
    """Registra um valor calculado sob demanda (ex.: numero de chaves)."""
    _gauge_providers[str(name)] = provider


def _fd_count():
    try:
        return len(os.listdir("/proc/self/fd"))
    except OSError:
        return None


def _thread_count():
    try:
        with open("/proc/self/status", encoding="ascii", errors="ignore") as fp:
            for line in fp:
                if line.startswith("Threads:"):
                    return int(line.split()[1])
    except (OSError, ValueError, IndexError):
        pass
    return threading.active_count()


def snapshot() -> dict:
    """Retorna metricas agregadas; nao inclui conteudo de caches nem segredos."""
    with _lock:
        locks = dict(_lock_metrics)
        scrypt = dict(_scrypt_metrics)
        caches = list(_cache_providers.items())
        gauges = list(_gauge_providers.items())

    cache_values = {}
    for name, (mapping, sizer) in caches:
        cache_values[name] = cache_stats(mapping, sizer)

    gauge_values = {}
    for name, provider in gauges:
        try:
            gauge_values[name] = provider()
        except Exception:
            gauge_values[name] = None

    return {
        "uptime_s": round(time.monotonic() - _started, 3),
        "threads": _thread_count(),
        "fds": _fd_count(),
        "locks": {key: round(value, 9) if isinstance(value, float) else value
                   for key, value in locks.items()},
        "scrypt": {key: round(value, 9) if isinstance(value, float) else value
                    for key, value in scrypt.items()},
        "caches": cache_values,
        "gauges": gauge_values,
    }
