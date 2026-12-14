"""Database access for the API: one short-lived connection per request (`contracts.open_db`)."""

from __future__ import annotations

import sqlite3
import threading
from pathlib import Path

from src.contracts import open_db


class Database:
    """Opens connections to the SQLite file; applies the schema once, on first use.

    Connections are opened with `check_same_thread=False` because FastAPI may create a dependency
    in one worker thread and use it in another. A connection is never shared between requests.
    """

    def __init__(self, path: Path) -> None:
        self._path = path
        self._ready = False
        self._lock = threading.Lock()

    def connect(self) -> sqlite3.Connection:
        with self._lock:
            first = not self._ready
            self._ready = True
        return open_db(self._path, apply_schema=first, check_same_thread=False)
