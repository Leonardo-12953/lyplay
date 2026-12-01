"""Armazenamento persistente com lock entre processos (local e Gunicorn).

Nenhum segredo fica no codigo: todos os arquivos ficam em LYPLAY_DATA_DIR
(padrao: a propria pasta do projeto, para nao quebrar a instalacao local).
"""
from __future__ import annotations

import fcntl
import json
import os
import tempfile
import threading
import time
from contextlib import contextmanager
from pathlib import Path

import diagnostics

_data_dir: Path | None = None
_thread_lock = threading.RLock()


def set_data_dir(value: str | Path | None) -> Path:
    global _data_dir
    if value:
        p = Path(value).expanduser()
        if not p.is_absolute():
            p = Path(__file__).resolve().parent / p
    else:
        p = Path(__file__).resolve().parent
    p.mkdir(parents=True, exist_ok=True)
    _data_dir = p
    return p


def data_dir() -> Path:
    if _data_dir is None:
        return set_data_dir(os.environ.get("LYPLAY_DATA_DIR"))
    return _data_dir


def path(name: str) -> Path:
    return data_dir() / name


@contextmanager
def file_lock():
    """Lock exclusivo compartilhado por threads e por workers do Gunicorn."""
    started = time.perf_counter()
    with _thread_lock:
        lock_file = path(".lyplay.lock")
        with lock_file.open("a+") as fp:
            fcntl.flock(fp.fileno(), fcntl.LOCK_EX)
            acquired = time.perf_counter()
            try:
                yield
            finally:
                held = time.perf_counter()
                fcntl.flock(fp.fileno(), fcntl.LOCK_UN)
                diagnostics.record_lock(acquired - started, held - acquired)


def atomic_write_bytes(target: Path, data: bytes) -> None:
    """Escreve bytes exatamente como recebidos, sem normalizar quebras de linha.

    O arquivo temporario e verificado antes do os.replace: nunca substituimos o
    destino por uma copia corrompida ou incompleta.
    """
    target.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp = tempfile.mkstemp(prefix=target.name + ".", suffix=".tmp", dir=target.parent)
    try:
        with os.fdopen(fd, "wb") as fp:
            fp.write(data)
            fp.flush()
            os.fsync(fp.fileno())
        if Path(tmp).read_bytes() != data:
            raise OSError("falha ao verificar escrita atomica")
        os.replace(tmp, target)
    finally:
        try:
            os.unlink(tmp)
        except OSError:
            pass


def atomic_write_text(target: Path, text: str) -> None:
    atomic_write_bytes(target, text.encode("utf-8"))


def atomic_write_json(target: Path, obj) -> None:
    atomic_write_text(target, json.dumps(obj, ensure_ascii=False, indent=2) + "\n")


def read_json(target: Path, default):
    try:
        return json.loads(target.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return default
