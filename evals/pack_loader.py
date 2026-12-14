"""Load a pack with the real pipeline (src.pipeline) into an in-memory or file database."""

from __future__ import annotations

import sqlite3
from pathlib import Path

from src.contracts import open_db
from src.pipeline.ingest import load_pack as _pipeline_load


def load_pack(pack: Path, db_path: str | Path = ":memory:") -> sqlite3.Connection:
    """Ingest `pack` with the pipeline and return the open connection."""
    conn = open_db(db_path)
    _pipeline_load(conn, pack)
    return conn
