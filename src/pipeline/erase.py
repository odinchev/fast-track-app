"""Erasure of one person (SPEC section 12, D-26..D-29).

Seeds are the person's own raw records and person node; everything derived from them (and every
model call that read them) goes too. Other people's free-text mentions stay (C5); structured
references (ATTENDEES entries, manager_id cells) are scrubbed. The audit row holds counts only.
"""

from __future__ import annotations

import json
import re
import sqlite3
import subprocess
import sys
from collections import defaultdict
from collections.abc import Iterator
from dataclasses import dataclass, field
from pathlib import Path

from src.contracts import (
    ERASURE_CLOSURE_SQL,
    SCHEMA_VERSION,
    new_opaque_id,
    open_db,
    utc_now_iso,
)
from src.pipeline.ingest import norm_name
from src.pipeline.textio import CsvRecord, header_columns, parse_csv

REDERIVE_TIMEOUT_S = 900
ERASED_ATTENDEE = "[erased attendee]"
_ATTENDEES = re.compile(r"^(\s*ATTENDEES\s*:)(.*)$", re.IGNORECASE | re.DOTALL)

_COUNTED_TABLES = (
    "raw_records",
    "people",
    "survey_responses",
    "spans",
    "span_tags",
    "span_glosses",
    "meeting_attendees",
    "quarantine",
    "sessions",
    "llm_cache",
    "commitments",
    "commitment_evidence",
    "team_claims",
    "findings",
    "finding_evidence",
    "ask_cache",
)

_REFERENCE_CHECKS = (
    "SELECT COUNT(*) FROM raw_records WHERE subject_person_id = :p",
    "SELECT COUNT(*) FROM people WHERE person_id = :p OR manager_id = :p",
    "SELECT COUNT(*) FROM survey_responses WHERE person_id = :p",
    "SELECT COUNT(*) FROM spans WHERE person_id = :p",
    "SELECT COUNT(*) FROM meeting_attendees WHERE person_id = :p",
    "SELECT COUNT(*) FROM commitments WHERE owner_person_id = :p",
    "SELECT COUNT(*) FROM sessions WHERE person_id = :p",
)


class SchemaChangedError(RuntimeError):
    """The database is not at the current schema version: nothing is touched."""


class UnknownPersonError(LookupError):
    """No people row and no raw record belongs to the requested person id."""


@dataclass(slots=True)
class ErasureResult:
    receipt_id: str
    verification: str  # passed | failed
    rows_deleted: dict[str, int]
    nodes_deleted: int
    failures: list[str] = field(default_factory=list)  # check names only, never values
    rederive: str = "not_run"
    id_byte_check: str = "passed"  # passed | skipped | failed

    def as_dict(self) -> dict[str, object]:
        out: dict[str, object] = {
            "status": "ok" if self.verification == "passed" else "verification_failed",
            "receipt_id": self.receipt_id,
            "verification": self.verification,
            "rows_deleted": self.rows_deleted,
            "nodes_deleted": self.nodes_deleted,
            "failed_checks": self.failures,
            "rederive": self.rederive,
            "id_byte_check": self.id_byte_check,
            "notice": "erase the same person from the source export too (D-29)",
        }
        if "wal_not_truncated" in self.failures:
            out["operator_note"] = "stop the server that holds the database, then run erase again"
        return out


def name_variants(name: str) -> tuple[set[str], set[str]]:
    """(full-name keys, first/last tokens) of a name; "Last, First" also gives "first last"."""
    keys = {norm_name(name)}
    natural = name
    if "," in name:
        last, _, first = name.partition(",")
        natural = f"{first.strip()} {last.strip()}"
        keys.add(norm_name(natural))
    parts = norm_name(natural).split()
    tokens = {p for p in (parts[:1] + parts[-1:]) if len(p) >= 2}
    return {k for k in keys if k}, tokens


def _name_from_raw_rows(conn: sqlite3.Connection, person_id: str) -> str | None:
    """The name cell of a people-file row that never became a people row (rejected rows)."""
    for rec in conn.execute(
        "SELECT r.raw_text, r.file_id FROM raw_records r JOIN raw_files f USING (file_id)"
        " WHERE f.kind = 'people' AND r.record_kind = 'csv_row' AND r.subject_person_id = ?",
        (person_id,),
    ).fetchall():
        header = conn.execute(
            "SELECT raw_text FROM raw_records WHERE file_id = ? AND record_kind = 'csv_header'",
            (rec["file_id"],),
        ).fetchone()
        if header is None:
            continue
        delimiter, cols = header_columns(header["raw_text"])
        row = parse_csv(rec["raw_text"], delimiter, isolate=True)
        if "name" in cols and row and cols.index("name") < len(row[0].fields):
            # a malformed row's fields are a naive split: the opening quote may stick to a cell
            value = row[0].fields[cols.index("name")].value.strip().strip('"').strip()
            if value:
                return value
    return None


def _counts(conn: sqlite3.Connection) -> dict[str, int]:
    # Table names come from the fixed tuple above, never from input.
    return {
        t: int(conn.execute(f"SELECT COUNT(*) FROM {t}").fetchone()[0])  # noqa: S608
        for t in _COUNTED_TABLES
    }


def _scrub_attendees(conn: sqlite3.Connection, name_keys: set[str]) -> set[str]:
    """Replace the person's ATTENDEES entry in everyone else's meeting headers."""
    changed: set[str] = set()
    rows = conn.execute(
        "SELECT record_id, file_id, raw_text FROM raw_records WHERE record_kind = 'meeting_header'"
    ).fetchall()
    for row in rows:
        m = _ATTENDEES.match(row["raw_text"])
        if m is None:
            continue
        parts = m.group(2).split(";")
        out: list[str] = []
        hit = False
        for part in parts:
            entry_name = norm_name(part.split("(", 1)[0])
            if entry_name and entry_name in name_keys:
                lead = part[: len(part) - len(part.lstrip())]
                out.append(lead + ERASED_ATTENDEE)
                hit = True
            else:
                out.append(part)
        if hit:
            conn.execute(
                "UPDATE raw_records SET raw_text = ? WHERE record_id = ?",
                (m.group(1) + ";".join(out), row["record_id"]),
            )
            changed.add(row["file_id"])
    return changed


def _scrub_managers(conn: sqlite3.Connection, person_id: str) -> set[str]:
    """Empty the manager_id cell of other people's rows that name the erased person."""
    changed: set[str] = set()
    files = conn.execute("SELECT file_id FROM raw_files WHERE kind = 'people'").fetchall()
    for f in files:
        header_row = conn.execute(
            "SELECT raw_text FROM raw_records WHERE file_id = ? AND record_kind = 'csv_header'",
            (f["file_id"],),
        ).fetchone()
        if header_row is None:
            continue
        delimiter, cols = header_columns(header_row["raw_text"])
        if "manager_id" not in cols:
            continue
        idx = cols.index("manager_id")
        rows = conn.execute(
            "SELECT record_id, raw_text FROM raw_records"
            " WHERE file_id = ? AND record_kind = 'csv_row'",
            (f["file_id"],),
        ).fetchall()
        for row in rows:
            parsed = parse_csv(row["raw_text"], delimiter, isolate=True)
            if len(parsed) != 1:
                continue
            scrubbed = _scrub_manager_cell(row["raw_text"], parsed[0], idx, delimiter, person_id)
            if scrubbed is None:
                continue
            conn.execute(
                "UPDATE raw_records SET raw_text = ? WHERE record_id = ?",
                (scrubbed, row["record_id"]),
            )
            changed.add(f["file_id"])
    return changed


def _scrub_manager_cell(
    raw: str, rec: CsvRecord, idx: int, delimiter: str, person_id: str
) -> str | None:
    """`raw` without the cell that names the erased person, or None when no cell does.

    A malformed row has no reliable cell offsets, so there every delimiter-separated cell that
    equals the id is blanked: the id must not survive, wherever the quote left it.
    """
    wanted = person_id.casefold()
    if rec.malformed:
        cells = raw.split(delimiter)
        if not any(c.strip().strip('"').casefold() == wanted for c in cells):
            return None
        return delimiter.join("" if c.strip().strip('"').casefold() == wanted else c for c in cells)
    if idx >= len(rec.fields) or rec.fields[idx].value.strip().casefold() != wanted:
        return None
    cell = rec.fields[idx]
    return raw[: cell.start] + raw[cell.end :]


def _bytes_of(db_path: Path) -> bytes:
    blob = b""
    for suffix in ("", "-wal", "-journal"):
        p = Path(str(db_path) + suffix)
        if p.exists():
            blob += p.read_bytes()
    return blob


def erase_person(db_path: Path, person_id: str) -> ErasureResult:
    try:
        conn = open_db(db_path, apply_schema=False)  # never alter an old database's schema
    except (sqlite3.DatabaseError, RuntimeError) as exc:
        raise SchemaChangedError from exc
    try:
        conn.execute("BEGIN IMMEDIATE")  # no writer can slip in between closure and delete
        row = conn.execute(
            "SELECT full_name FROM people WHERE person_id = ?", (person_id,)
        ).fetchone()
        known = row is not None or (
            conn.execute(
                "SELECT 1 FROM raw_records WHERE subject_person_id = ? LIMIT 1", (person_id,)
            ).fetchone()
            is not None
        )
        if not known:
            raise UnknownPersonError
        full_name = row["full_name"] if row is not None else _name_from_raw_rows(conn, person_id)
        name_keys, name_tokens = name_variants(full_name) if full_name else (set(), set())

        closure = {r[0] for r in conn.execute(ERASURE_CLOSURE_SQL, {"person_id": person_id})}
        # D-64: over-delete. A speaker hint that is the full name, the reversed name or a first
        # or last name token goes, even when the token is ambiguous.
        for r in conn.execute(
            "SELECT record_id, subject_hint FROM raw_records WHERE subject_hint IS NOT NULL"
        ).fetchall():
            hint_keys, _ = name_variants(r["subject_hint"])
            if hint_keys & (name_keys | name_tokens):
                closure.add(f"raw:{r['record_id']}")

        raw_ids = [k[4:] for k in closure if k.startswith("raw:")]
        needles: set[str] = {full_name} if full_name else set()
        files_with_deletes: dict[str, int] = defaultdict(int)
        for rid in raw_ids:
            rec = conn.execute(
                "SELECT file_id, raw_text FROM raw_records WHERE record_id = ?", (rid,)
            ).fetchone()
            if rec is not None:
                files_with_deletes[rec["file_id"]] += 1
                needles.add(rec["raw_text"])
        for key in closure:
            if key.startswith("span:"):
                srow = conn.execute(
                    "SELECT text_redacted FROM spans WHERE span_id = ?", (key[5:],)
                ).fetchone()
                if srow is not None:
                    needles.add(srow["text_redacted"])

        before = _counts(conn)
        nodes_before = int(conn.execute("SELECT COUNT(*) FROM lineage_nodes").fetchone()[0])

        by_type: dict[str, list[str]] = defaultdict(list)
        for key in sorted(closure):
            kind, _, ref = key.partition(":")
            by_type[kind].append(ref)

        # --- one transaction ------------------------------------------------------------
        for ref in by_type["llm"]:
            conn.execute("DELETE FROM llm_cache WHERE cache_key = ?", (ref,))
        conn.execute("DELETE FROM ask_cache")
        changed_files: set[str] = set(files_with_deletes)
        if name_keys:
            changed_files |= _scrub_attendees(conn, name_keys)
        changed_files |= _scrub_managers(conn, person_id)
        conn.execute("UPDATE people SET manager_id = NULL WHERE manager_id = ?", (person_id,))
        for ref in by_type["raw"]:
            conn.execute("DELETE FROM raw_records WHERE record_id = ?", (ref,))
        for ref in by_type["finding"]:
            conn.execute("DELETE FROM findings WHERE finding_id = ?", (ref,))
        for ref in by_type["claim"]:
            conn.execute("DELETE FROM team_claims WHERE claim_id = ?", (ref,))
        for ref in by_type["commitment"]:
            conn.execute("DELETE FROM commitments WHERE commitment_id = ?", (ref,))
        for ref in by_type["tag"]:
            span_id, _, tag = ref.partition("|")
            conn.execute(
                "DELETE FROM span_tags WHERE span_id = ? AND tag = ? AND origin = 'llm'",
                (span_id, tag),
            )
        for ref in by_type["gloss"]:
            conn.execute("DELETE FROM span_glosses WHERE span_id = ?", (ref,))
        for ref in by_type["span"]:
            conn.execute("DELETE FROM spans WHERE span_id = ?", (ref,))
        for ref in by_type["response"]:
            conn.execute("DELETE FROM survey_responses WHERE response_id = ?", (ref,))
        conn.execute("DELETE FROM people WHERE person_id = ?", (person_id,))
        for file_id in changed_files:
            conn.execute(
                "UPDATE raw_files SET sha256 = NULL, erased_records = erased_records + ?"
                " WHERE file_id = ?",
                (files_with_deletes.get(file_id, 0), file_id),
            )
        conn.execute("UPDATE ingest_runs SET derive_status = 'stale'")
        conn.execute("UPDATE schema_meta SET value = 'erased' WHERE key = 'pack_fingerprint'")
        conn.commit()

        # --- physical removal ---------------------------------------------------------------
        conn.execute("INSERT INTO spans_fts (spans_fts) VALUES ('optimize')")
        conn.commit()
        conn.execute("PRAGMA temp_store = MEMORY")  # no temp file may keep erased pages
        conn.execute("VACUUM")
        checkpoint = conn.execute("PRAGMA wal_checkpoint(TRUNCATE)").fetchone()
        wal = Path(str(db_path) + "-wal")
        wal_clean = checkpoint[0] == 0 and (not wal.exists() or wal.stat().st_size == 0)

        after = _counts(conn)
        nodes_after = int(conn.execute("SELECT COUNT(*) FROM lineage_nodes").fetchone()[0])
        rows_deleted = {t: before[t] - after[t] for t in _COUNTED_TABLES if before[t] > after[t]}

        failures, id_byte_check = _verify(conn, db_path, person_id, closure, needles)
        if not wal_clean:
            failures.append("wal_not_truncated")
        verification = "passed" if not failures else "failed"
        receipt = new_opaque_id()
        conn.execute(
            "INSERT INTO erasure_audit (erasure_id, executed_at, actor, rows_deleted,"
            " nodes_deleted, verification, schema_version) VALUES (?, ?, 'cli', ?, ?, ?, ?)",
            (
                receipt,
                utc_now_iso(),
                json.dumps(rows_deleted, sort_keys=True),
                nodes_before - nodes_after,
                verification,
                SCHEMA_VERSION,
            ),
        )
        conn.commit()
        conn.execute("PRAGMA wal_checkpoint(TRUNCATE)")
        return ErasureResult(
            receipt_id=receipt,
            verification=verification,
            rows_deleted=rows_deleted,
            nodes_deleted=nodes_before - nodes_after,
            failures=failures,
            id_byte_check=id_byte_check,
        )
    finally:
        conn.close()


def _verify(
    conn: sqlite3.Connection,
    db_path: Path,
    person_id: str,
    closure: set[str],
    needles: set[str],
) -> tuple[list[str], str]:
    failures: list[str] = []
    if conn.execute(ERASURE_CLOSURE_SQL, {"person_id": person_id}).fetchone() is not None:
        failures.append("closure_seed_remains")
    keys = sorted(closure)
    for i in range(0, len(keys), 500):
        chunk = keys[i : i + 500]
        marks = ",".join("?" for _ in chunk)
        left = conn.execute(
            f"SELECT COUNT(*) FROM lineage_nodes WHERE node_key IN ({marks})",  # noqa: S608
            chunk,
        ).fetchone()[0]
        if left:
            failures.append("closure_node_remains")
            break
    if any(conn.execute(sql, {"p": person_id}).fetchone()[0] for sql in _REFERENCE_CHECKS):
        failures.append("person_reference_remains")
    if conn.execute("SELECT 1 FROM v_lineage_orphans LIMIT 1").fetchone() is not None:
        failures.append("lineage_orphans")

    if _live_token_hits(conn, person_id) > 0:
        failures.append("person_id_in_db_values")
    blob = _bytes_of(db_path)
    for (sql,) in conn.execute("SELECT sql FROM sqlite_master WHERE sql IS NOT NULL").fetchall():
        blob = blob.replace(sql.encode("utf-8"), b"")  # the schema text is not customer data
    # Packed rows have no separators between columns, so a boundary check on raw bytes is
    # unreliable: a plain substring search is used, and only when no live value contains the
    # id as a substring (e.g. a longer id such as K-060) that would make a hit legitimate.
    id_byte_check = "passed"
    if _live_substring_hits(conn, person_id) > 0:
        id_byte_check = "skipped"  # a live value legitimately contains the id as a substring
    elif person_id.encode("utf-8") in blob:
        id_byte_check = "failed"
        failures.append("person_id_in_db_bytes")
    # A former text that other people's surviving records also contain (e.g. "Agreed.") is
    # legitimately still in the file: only texts unique to the erased person are checked.
    remaining = "\n".join(
        [r[0] for r in conn.execute("SELECT raw_text FROM raw_records")]
        + [r[0] for r in conn.execute("SELECT text_redacted FROM spans")]
    )
    for text in needles:
        if text and text not in remaining and text.encode("utf-8") in blob:
            failures.append("former_text_in_db_bytes")
            break
    return failures, id_byte_check


def _text_cells(conn: sqlite3.Connection) -> Iterator[str]:
    """Every TEXT value of every table (virtual tables included, FTS shadow tables excluded)."""
    tables = [
        r[0]
        for r in conn.execute(
            "SELECT name FROM sqlite_master WHERE type = 'table' AND name NOT LIKE 'sqlite_%'"
            " AND name NOT LIKE 'spans_fts_%'"
        )
    ]
    for table in tables:
        cols = [r["name"] for r in conn.execute(f'PRAGMA table_info("{table}")')]
        if not cols:
            continue
        select = ", ".join(f'"{c}"' for c in cols)
        for row in conn.execute(f'SELECT {select} FROM "{table}"'):  # noqa: S608
            for value in row:
                if isinstance(value, str):
                    yield value


def _live_token_hits(conn: sqlite3.Connection, person_id: str) -> int:
    token = re.compile(r"(?<![A-Za-z0-9_-])" + re.escape(person_id) + r"(?![A-Za-z0-9_-])")
    return sum(1 for value in _text_cells(conn) if token.search(value))


def _live_substring_hits(conn: sqlite3.Connection, person_id: str) -> int:
    return sum(1 for value in _text_cells(conn) if person_id in value)


def derive_available() -> bool:
    return (Path(__file__).resolve().parents[1] / "ai" / "__main__.py").is_file()


def rederive(db_path: Path) -> str:
    """Re-run derive as a subprocess (cache hits for calls that never read the person)."""
    if not derive_available():
        return "unavailable_findings_stale"
    root = Path(__file__).resolve().parents[2]
    try:
        done = subprocess.run(  # noqa: S603
            [sys.executable, "-m", "src.ai", "derive", "--db", str(db_path)],
            cwd=root,
            capture_output=True,
            check=False,
            timeout=REDERIVE_TIMEOUT_S,
        )
    except subprocess.TimeoutExpired:
        return "failed"
    return "ran" if done.returncode == 0 else "failed"
