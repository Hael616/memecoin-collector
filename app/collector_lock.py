"""Cross-process lock so only one collector runs per database."""

from __future__ import annotations

import fcntl
import hashlib
import os
import tempfile
from pathlib import Path


class CollectorAlreadyRunning(RuntimeError):
    """Raised when another collector process already owns this database."""


def lock_path(database_path: str) -> Path:
    """Return a temp-dir lock path derived from the resolved database path."""
    resolved = str(Path(database_path).expanduser().resolve())
    digest = hashlib.sha256(resolved.encode("utf-8")).hexdigest()[:24]
    return Path(tempfile.gettempdir()) / f"memecoin-collector-{digest}.lock"


class CollectorLock:
    def __init__(self, database_path: str):
        self.path = lock_path(database_path)
        self._file = None

    def acquire(self) -> bool:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        handle = open(self.path, "a+", encoding="utf-8")
        try:
            fcntl.flock(handle.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError:
            handle.close()
            return False
        handle.seek(0)
        handle.truncate()
        handle.write(f"{os.getpid()}\n")
        handle.flush()
        self._file = handle
        return True

    def release(self) -> None:
        if self._file is None:
            return
        try:
            fcntl.flock(self._file.fileno(), fcntl.LOCK_UN)
        finally:
            self._file.close()
            self._file = None


def is_collector_running(database_path: str) -> bool:
    """Return True when any process currently holds this database's lock."""
    lock = CollectorLock(database_path)
    if lock.acquire():
        lock.release()
        return False
    return True
