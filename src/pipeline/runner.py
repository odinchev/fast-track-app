"""Ingest orchestration: build into a temp file, then rename (SPEC section 4.9, D-29)."""

from __future__ import annotations

import os
import sqlite3
from dataclasses import dataclass
from pathlib import Path

from src.contracts import open_db
from src.pipeline.ingest import IngestSummary, load_pack, pack_fingerprint

EXIT_OK = 0
EXIT_FAILED = 1
EXIT_USAGE = 2


@dataclass(slots=True)
class IngestOutcome:
    exit_code: int
    summary: dict[str, object]


def build_database(pack: Path, target: Path) -> IngestSummary:
    """Load `pack` into a fresh database file at exactly `target` (replacing any file there)."""
    for suffix in ("", "-wal", "-shm"):
        Path(str(target) + suffix).unlink(missing_ok=True)
    conn = open_db(target)
    try:
        summary = load_pack(conn, pack)
        conn.execute("PRAGMA wal_checkpoint(TRUNCATE)")
    finally:
        conn.close()
    return summary


def schema_matches(db_path: Path) -> bool:
    """True when the file is a database of the current schema version. Read-only: the schema
    is never applied. A file that is not such a database counts as a mismatch (fail closed)."""
    try:
        open_db(db_path, apply_schema=False).close()
    except (sqlite3.DatabaseError, RuntimeError):
        return False
    return True


def _stored_pack(db_path: Path) -> tuple[str, str] | None:
    """(fingerprint, path hash) of a completed ingest held by the database, if any."""
    if not db_path.is_file():
        return None
    try:
        conn = open_db(db_path, apply_schema=False)
    except (sqlite3.DatabaseError, RuntimeError):
        return None
    try:
        meta = dict(conn.execute("SELECT key, value FROM schema_meta").fetchall())
        last = conn.execute(
            "SELECT status FROM ingest_runs ORDER BY started_at DESC, rowid DESC LIMIT 1"
        ).fetchone()
    except sqlite3.DatabaseError:
        return None
    finally:
        conn.close()
    if last is None or last[0] not in ("succeeded", "partial"):
        return None
    if "pack_fingerprint" not in meta or "pack_path_hash" not in meta:
        return None
    return meta["pack_fingerprint"], meta["pack_path_hash"]


def ingest(pack: Path, db_path: Path, *, rebuild: bool) -> IngestOutcome:
    if not pack.is_dir():
        return IngestOutcome(EXIT_USAGE, {"status": "error", "error": "pack_not_a_directory"})
    if db_path.exists() and not rebuild and not schema_matches(db_path):
        # An older database may hold an erasure: rebuilding it from the pack would bring the
        # erased person back (D-29). Only an explicit --rebuild may do that.
        return IngestOutcome(
            EXIT_USAGE,
            {"status": "error", "error": "database_schema_changed", "hint": "use --rebuild"},
        )
    stored = _stored_pack(db_path)
    if stored is not None and not rebuild:
        fingerprint, path_hash = pack_fingerprint(pack)
        # after an erasure the stored fingerprint is 'erased': same path still means "skip" (D-29)
        if stored[1] == path_hash and stored[0] in (fingerprint, "erased"):
            return IngestOutcome(
                EXIT_OK, {"status": "skipped", "reason": "same_pack_already_ingested"}
            )
        return IngestOutcome(
            EXIT_USAGE,
            {
                "status": "error",
                "error": "database_holds_a_different_pack",
                "hint": "use --rebuild",
            },
        )
    tmp = db_path.with_name(db_path.name + f".tmp-{os.getpid()}")
    try:
        summary = build_database(pack, tmp)
        if summary.status == "failed":
            return IngestOutcome(EXIT_FAILED, summary.as_dict())
        for suffix in ("-wal", "-shm"):
            Path(str(db_path) + suffix).unlink(missing_ok=True)
        os.replace(tmp, db_path)
        return IngestOutcome(EXIT_OK, summary.as_dict())
    finally:
        for suffix in ("", "-wal", "-shm"):
            Path(str(tmp) + suffix).unlink(missing_ok=True)
