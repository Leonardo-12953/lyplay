"""Cache LRU com orcamento aproximado de bytes, sem dependencias externas.

A contabilizacao e uma estimativa consistente, nao uma medicao de RSS:
bytes/str usam o tamanho do conteudo, estruturas simples sao somadas ate a
profundidade 4 e cada entrada recebe um overhead fixo para representar o
custo do dicionario/objeto de entrada. O conteudo nunca e exposto em
``stats`` ou ``repr``.
"""
from __future__ import annotations

import os
import sys
import threading
import time
from collections import OrderedDict
from collections.abc import Mapping, Sequence

ENTRY_OVERHEAD = 128


def env_bytes(name: str, default: int, minimum: int = 1024) -> int:
    """Le bytes de uma variavel de ambiente; invalido/baixo usa o padrao."""
    raw = os.environ.get(name)
    if raw is None:
        return int(default)
    raw = str(raw).strip()
    if not raw:
        return int(default)
    try:
        value = int(raw)
    except (TypeError, ValueError):
        return int(default)
    if value < minimum:
        return int(default)
    return value


def estimate_size(value, seen=None, depth: int = 0) -> int:
    """Estimativa recursiva e limitada; nao e a memoria real do processo."""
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
                total += estimate_size(key, seen, depth + 1)
                total += estimate_size(item, seen, depth + 1)
            return total
        if isinstance(value, (list, tuple, set, frozenset, Sequence)):
            total = sys.getsizeof(value)
            for item in value:
                total += estimate_size(item, seen, depth + 1)
            return total
    finally:
        seen.discard(ident)
    return sys.getsizeof(value)


def entry_size(key, value) -> int:
    """Bytes contabilizados de uma entrada (chave + valor + overhead)."""
    return estimate_size(key) + estimate_size(value) + ENTRY_OVERHEAD


class _Entry:
    __slots__ = ("created", "expires", "value", "nbytes")

    def __init__(self, created: float, expires, value, nbytes: int):
        self.created = created
        self.expires = expires
        self.value = value
        self.nbytes = nbytes


class ByteBudgetCache:
    """Cache thread-safe com limite de bytes, LRU e TTL por entrada.

    ``max_entry_bytes`` padrao e metade de ``max_bytes`` para impedir que uma
    unica entrada domine o cache. Entradas maiores sao rejeitadas: o chamador
    ainda recebe o valor, mas ele nao e armazenado.
    """

    def __init__(self, max_bytes: int, max_entry_bytes: int | None = None,
                 *, name: str = "cache", clock=None):
        max_bytes = int(max_bytes)
        if max_bytes <= 0:
            raise ValueError("max_bytes deve ser positivo")
        if max_entry_bytes is None:
            max_entry_bytes = max(1, max_bytes // 2)
        max_entry_bytes = int(max_entry_bytes)
        if max_entry_bytes <= 0:
            raise ValueError("max_entry_bytes deve ser positivo")
        self.max_bytes = max_bytes
        self.max_entry_bytes = min(max_entry_bytes, max_bytes)
        self.name = str(name)
        self._clock = clock or time.monotonic
        self._data: OrderedDict = OrderedDict()
        self._bytes = 0
        self._lock = threading.RLock()

    # ---------------------- internos (ja com lock) ----------------------

    def _now(self) -> float:
        return float(self._clock())

    @staticmethod
    def _expired(entry: _Entry, now: float) -> bool:
        return entry.expires is not None and now >= entry.expires

    def _remove_locked(self, key):
        entry = self._data.pop(key, None)
        if entry is not None:
            self._bytes -= entry.nbytes
        return entry

    def _purge_expired_locked(self, now: float) -> None:
        if not self._data:
            return
        expired = [key for key, entry in self._data.items()
                   if self._expired(entry, now)]
        for key in expired:
            self._remove_locked(key)

    def _lookup_locked(self, key, now: float, remove_expired: bool):
        entry = self._data.get(key)
        if entry is None:
            return False, False, None
        fresh = not self._expired(entry, now)
        if not fresh and remove_expired:
            self._remove_locked(key)
        return True, fresh, entry.value

    # ---------------------- API publica ----------------------

    def lookup(self, key):
        """Retorna ``(encontrado, fresco, valor)``.

        Entradas expiradas continuam na estrutura para permitir o fallback
        "serve o antigo se o refetch falhar"; ``get`` as remove.
        """
        with self._lock:
            found, fresh, value = self._lookup_locked(key, self._now(), False)
            if fresh:
                self._data.move_to_end(key)
            return found, fresh, value

    def get(self, key, default=None):
        """Retorna o valor fresco; remove e ignora entradas expiradas."""
        with self._lock:
            found, fresh, value = self._lookup_locked(key, self._now(), True)
            if not found or not fresh:
                return default
            self._data.move_to_end(key)
            return value

    def set(self, key, value, ttl=None) -> bool:
        """Armazena se couber no orcamento; retorna False se for grande demais.

        Uma entrada rejeitada nao apaga a anterior. O tamanho e estimado no
        momento da escrita, mantendo os contadores coerentes com o conteudo.
        """
        nbytes = entry_size(key, value)
        with self._lock:
            now = self._now()
            # Uma entrada grande demais e rejeitada sem apagar a anterior.
            if nbytes > self.max_entry_bytes or nbytes > self.max_bytes:
                return False
            self._remove_locked(key)
            if self._bytes + nbytes > self.max_bytes:
                # Libera primeiro o que ja venceu; so depois descarta por LRU.
                self._purge_expired_locked(now)
            while self._data and self._bytes + nbytes > self.max_bytes:
                _, old = self._data.popitem(last=False)
                self._bytes -= old.nbytes
            try:
                expires = now + max(0.0, float(ttl)) if ttl is not None else None
            except (TypeError, ValueError):
                expires = None
            self._data[key] = _Entry(now, expires, value, nbytes)
            self._bytes += nbytes
            return True

    def delete(self, key) -> bool:
        with self._lock:
            return self._remove_locked(key) is not None

    def clear(self) -> None:
        with self._lock:
            self._data.clear()
            self._bytes = 0

    def items(self):
        """Lista ``(chave, valor)`` sem expirados; nao expoe em stats/repr."""
        with self._lock:
            self._purge_expired_locked(self._now())
            return [(key, entry.value) for key, entry in self._data.items()]

    def keys(self):
        with self._lock:
            self._purge_expired_locked(self._now())
            return list(self._data.keys())

    def stats(self) -> dict:
        """Contadores coerentes, sem chaves, valores ou conteudo."""
        with self._lock:
            self._purge_expired_locked(self._now())
            return {
                "entries": len(self._data),
                "estimated_bytes": int(self._bytes),
                "max_bytes": int(self.max_bytes),
                "max_entry_bytes": int(self.max_entry_bytes),
            }

    def __len__(self) -> int:
        with self._lock:
            self._purge_expired_locked(self._now())
            return len(self._data)

    def __contains__(self, key) -> bool:
        with self._lock:
            found, fresh, _ = self._lookup_locked(key, self._now(), True)
            return found and fresh

    def __getitem__(self, key):
        found, fresh, value = self.lookup(key)
        if not found or not fresh:
            raise KeyError(key)
        return value

    def __repr__(self) -> str:
        return ("ByteBudgetCache(name=%r, max_bytes=%d, entries=%d)"
                % (self.name, self.max_bytes, len(self)))
