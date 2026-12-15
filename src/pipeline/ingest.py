"""Ingest: discover the files of a data pack and load them into the SQLite store (SPEC section 4).

Zones: raw_files/raw_records (exact records) -> clean tables -> spans (quotable, phone-redacted)
-> rule tags. Lineage nodes and edges come from the schema triggers. Every rejected, repaired or
warned item gets a quarantine row whose reason holds only codes, column names and counts.
"""

from __future__ import annotations

import hashlib
import json
import os
import re
import sqlite3
import time
import unicodedata
from collections import defaultdict
from dataclasses import dataclass, field, replace
from datetime import UTC, date, datetime
from pathlib import Path
from typing import Any

from src.contracts import (
    MAX_JSON_DEPTH,
    MAX_PACK_FILE_BYTES,
    Disposition,
    FileKind,
    QuarantineRule,
    SourceKind,
    Trust,
    make_file_id,
    make_record_id,
    make_span_id,
    new_opaque_id,
    normalize_key,
    redact_phones,
    rule_tags,
    sha256_text,
    utc_now_iso,
)
from src.pipeline.textio import (
    CsvMalformedError,
    CsvRecord,
    Decoded,
    csv_dialect,
    decode_spreadsheet,
    decode_strict,
    is_junk_line,
    normalise_header,
    parse_csv,
    split_lines,
)

# ----------------------------------------------------------------------------- constants

PEOPLE_REQUIRED = ("person_id", "name", "role")
PEOPLE_OPTIONAL = ("team", "manager_id", "consent_named_quotes")
QUESTIONS_REQUIRED = ("question_id", "text")
QUESTIONS_OPTIONAL = ("topic",)
ANSWERS_REQUIRED = ("person_id", "question_id", "score")
ANSWERS_OPTIONAL = ("response_id", "answer_text", "submitted_at")

_PEOPLE_NAME = re.compile(r"^people.*\.csv$", re.IGNORECASE)
_QUESTIONS_NAME = re.compile(r"^survey_questions.*\.csv$", re.IGNORECASE)
_ANSWERS_NAME = re.compile(r"^survey_answers.*\.csv$", re.IGNORECASE)

_YES = frozenset({"yes", "y", "true", "1"})
_NO = frozenset({"no", "n", "false", "0"})

_LEADERSHIP_TEAMS = frozenset(
    {
        "leadership",
        "leadership team",
        "senior leadership",
        "executive",
        "executive team",
        "management team",
        "slt",
        "c-suite",
        "exec",
    }
)
_LEADERSHIP_ROLE = re.compile(
    r"\b(?:chief|ceo|coo|cfo|cto|cio|cmo|cpo|cso|cro|chro|vp|vice president|director|head of"
    r"|founder|co-?founder|president)\b"
)

_TURN = re.compile(
    r"^\[(\d{1,2}:\d{2})(?::\d{2})?(?:\s*([AaPp])[Mm])?\]\s*([^:\[\]]+?)\s*:\s*(.*?)\s*$"
)
# A line that is not a turn but starts like one (`09:03 Name:`, `(09:04) Name:`, `[09:06] Name -`).
_TURN_LIKE = re.compile(
    r"^\s*[\[(]?\d{1,2}:\d{2}(?::\d{2})?(?:\s*[AaPp][Mm])?[\])]?\s*"
    r"([^\W\d_][^:\[\]]{0,59}?)\s*(?::|\s[-\u2013\u2014](?:\s|$))"
)
_SPEAKER_ROLE = re.compile(r"\s*\([^()]*\)\s*$")
_HEADER_KEY = re.compile(r"^\s*(MEETING|DATE|ATTENDEES)\s*:\s*(.*?)\s*$", re.IGNORECASE)
_FILENAME_DATE = re.compile(r"^(\d{4})-(\d{2})-(\d{2})")
_MONTHS = {
    name: idx
    for idx, names in enumerate(
        (
            ("january", "jan"),
            ("february", "feb"),
            ("march", "mar"),
            ("april", "apr"),
            ("may",),
            ("june", "jun"),
            ("july", "jul"),
            ("august", "aug"),
            ("september", "sep", "sept"),
            ("october", "oct"),
            ("november", "nov"),
            ("december", "dec"),
        ),
        start=1,
    )
    for name in names
}
_DATE_DMY = re.compile(
    r"^(?:(?:mon|tue|wed|thu|fri|sat|sun)[a-z]*\.?,?\s+)?(\d{1,2})\s+([A-Za-z]+)\.?,?\s+(\d{4})$",
    re.IGNORECASE,
)
_DATE_MDY = re.compile(
    r"^(?:(?:mon|tue|wed|thu|fri|sat|sun)[a-z]*\.?,?\s+)?([A-Za-z]+)\.?\s+(\d{1,2}),?\s+(\d{4})$",
    re.IGNORECASE,
)
_DATE_ISO = re.compile(r"^(\d{4})[-/](\d{2})[-/](\d{2})$")  # 2026-09-15 and 2026/09/15
_DATE_DOTTED = re.compile(r"^(\d{1,2})\.(\d{1,2})\.(\d{4})$")  # 15.09.2026: day first
_DATE_SLASHED = re.compile(r"^(\d{1,2})/(\d{1,2})/(\d{4})$")  # 15/09/2026: day first if day > 12

_EXTERNAL_NAME = re.compile(
    r"vendor|supplier|proposal|offer|quote|quotation|external|third[-_ ]?party|partner"
    r"|agency|brochure|tender|rfp",
    re.IGNORECASE,
)
_EXTERNAL_BODY = re.compile(
    r"\b(?:outside|external|third[- ]party)\s+(?:supplier|vendor|party|company|agency|provider)\b"
    r"|\bprepared\s+by\s+(?:an?\s+)?(?:outside|external|third[- ]party)\b",
    re.IGNORECASE,
)
_SLUG_BAD = re.compile(r"[^A-Za-z0-9._-]+")
_TOPIC_BAD = re.compile(r"[^a-z0-9_-]+")


# ----------------------------------------------------------------------------- small helpers


def norm_name(value: str) -> str:
    return " ".join(value.split()).casefold()


def slug(value: str, default: str) -> str:
    return _SLUG_BAD.sub("-", redact_phones(value)).strip("-") or default


def topic_slug(value: str) -> str:
    return _TOPIC_BAD.sub("-", redact_phones(value).strip().casefold()).strip("-") or "general"


def detect_lang(text: str) -> str:
    letters = [c for c in text if c.isalpha()]
    if not letters:
        return "en"
    latin = sum(1 for c in letters if unicodedata.name(c, "").startswith("LATIN"))
    return "non_en" if latin * 2 < len(letters) else "en"


def parse_timestamp(value: str) -> datetime | None:
    raw = value.strip()
    if not raw:
        return None
    candidate = raw[:-1] + "+00:00" if raw.endswith(("Z", "z")) else raw
    try:
        parsed = datetime.fromisoformat(candidate)
    except ValueError:
        return None
    return parsed if parsed.tzinfo else parsed.replace(tzinfo=UTC)


def parse_meeting_date(value: str) -> str | None:
    text = " ".join(value.split())
    try:
        if m := _DATE_ISO.match(text):
            return date(int(m[1]), int(m[2]), int(m[3])).isoformat()
        if m := _DATE_DOTTED.match(text):
            return date(int(m[3]), int(m[2]), int(m[1])).isoformat()
        if (m := _DATE_SLASHED.match(text)) and int(m[1]) > 12:  # otherwise D/M or M/D: unknown
            return date(int(m[3]), int(m[2]), int(m[1])).isoformat()
        if m := _DATE_DMY.match(text):
            month = _MONTHS.get(m[2].casefold())
            if month:
                return date(int(m[3]), month, int(m[1])).isoformat()
        if m := _DATE_MDY.match(text):
            month = _MONTHS.get(m[1].casefold())
            if month:
                return date(int(m[3]), month, int(m[2])).isoformat()
    except ValueError:
        return None
    return None


_SCORE = re.compile(r"(\d{1,2})(?:\.0+)?(?:\s*/\s*10)?")


def parse_score(value: str) -> tuple[int, bool] | None:
    """(score, was it rewritten) for 1..10, also accepting `7.0` and `7/10`; None otherwise."""
    m = _SCORE.fullmatch(value)
    if m is None or not 1 <= int(m[1]) <= 10:
        return None
    return int(m[1]), m[0] != m[1]


def turn_clock(hhmm: str, meridiem: str | None) -> str:
    """The turn time as written, with a 12-hour clock (`10:00 pm`) turned into 24-hour."""
    if meridiem is None:
        return hhmm
    hour, minute = hhmm.split(":")
    return f"{int(hour) % 12 + (12 if meridiem.casefold() == 'p' else 0):02d}:{minute}"


def _pointer_part(part: str | int) -> str:
    """RFC 6901 escaping, then percent-encoding of '%', '#', whitespace and control characters
    so the pointer is a valid span locator (a company.json key may hold any character)."""
    text = str(part).replace("~", "~0").replace("/", "~1")
    out: list[str] = []
    for ch in text:
        if ch in "%#" or ch.isspace() or not ch.isprintable():
            out.append("".join(f"%{b:02X}" for b in ch.encode("utf-8")))
        else:
            out.append(ch)
    return "".join(out)


def json_pointer(parts: list[str | int]) -> str:
    return "/" + "/".join(_pointer_part(p) for p in parts)


def json_depth(node: Any) -> int:
    """Nesting depth, computed without recursion."""
    deepest = 0
    stack: list[tuple[Any, int]] = [(node, 1)]
    while stack:
        item, depth = stack.pop()
        if isinstance(item, dict):
            deepest = max(deepest, depth)
            stack.extend((v, depth + 1) for v in item.values())
        elif isinstance(item, list):
            deepest = max(deepest, depth)
            stack.extend((v, depth + 1) for v in item)
    return deepest


@dataclass(slots=True)
class PackFile:
    rel_path: str
    path: Path
    kind: FileKind
    data: bytes
    sha256: str | None
    skip: str | None = None  # "symlink" | "too_large": never read
    size: int = 0


@dataclass(slots=True)
class PersonInfo:
    person_id: str
    full_name: str
    name_key: str
    leadership: bool = False


@dataclass(slots=True)
class IngestSummary:
    status: str  # succeeded | partial | failed
    run_id: str
    files_seen: int = 0
    records_loaded: int = 0
    records_quarantined: int = 0
    people: int = 0
    responses: int = 0
    meetings: int = 0
    documents: int = 0
    spans: int = 0
    quarantine_by_rule: dict[str, int] = field(default_factory=dict)
    duration_ms: int = 0

    def as_dict(self) -> dict[str, Any]:
        return {
            "status": self.status,
            "run_id": self.run_id,
            "files_seen": self.files_seen,
            "records_loaded": self.records_loaded,
            "records_quarantined": self.records_quarantined,
            "people": self.people,
            "responses": self.responses,
            "meetings": self.meetings,
            "documents": self.documents,
            "spans": self.spans,
            "quarantine_by_rule": dict(sorted(self.quarantine_by_rule.items())),
            "duration_ms": self.duration_ms,
        }


# ----------------------------------------------------------------------------- discovery


def _iter_pack_paths(pack: Path) -> list[tuple[str, Path, str | None]]:
    """(rel path, path, skip reason). Symlinks and paths resolving outside the pack are
    listed but flagged: they are never read (D-65). Directories are not followed."""
    root = pack.resolve()
    found: list[tuple[str, Path, str | None]] = []
    for dirpath, dirnames, filenames in os.walk(pack, followlinks=False):
        base = Path(dirpath)
        dirnames[:] = sorted(d for d in dirnames if not d.startswith("."))
        for d in list(dirnames):
            if (base / d).is_symlink():
                dirnames.remove(d)
                found.append(((base / d).relative_to(pack).as_posix(), base / d, "symlink"))
        for name in sorted(filenames):
            if name.startswith("."):
                continue
            path = base / name
            rel = path.relative_to(pack).as_posix()
            skip: str | None = None
            if path.is_symlink() or not path.resolve().is_relative_to(root):
                skip = "symlink"
            elif not path.is_file():
                continue
            elif path.stat().st_size > MAX_PACK_FILE_BYTES:
                skip = "too_large"
            found.append((rel, path, skip))
    found.sort(key=lambda item: item[0])
    return found


def _sniff_csv_kind(text: str) -> FileKind | None:
    delimiter, has_sep = csv_dialect(text)
    lines = split_lines(text)[int(has_sep) :]
    if not lines:
        return None
    try:
        first = parse_csv(lines[0].text, delimiter)
    except CsvMalformedError:
        return None
    if not first:
        return None
    header = {normalise_header(v) for v in first[0].values()}
    if set(PEOPLE_REQUIRED) <= header:
        return FileKind.PEOPLE
    if set(ANSWERS_REQUIRED) <= header:
        return FileKind.SURVEY_ANSWERS
    if set(QUESTIONS_REQUIRED) <= header:
        return FileKind.SURVEY_QUESTIONS
    return None


def classify(rel_path: str, data: bytes) -> FileKind:
    """Name pattern first, then (for top-level CSV files) the header (D-11)."""
    parts = rel_path.split("/")
    name = parts[-1]
    lower = name.lower()
    if rel_path == "company.json":
        return FileKind.COMPANY
    if len(parts) == 1 and lower.endswith(".csv"):
        if _PEOPLE_NAME.match(name):
            return FileKind.PEOPLE
        if _QUESTIONS_NAME.match(name):
            return FileKind.SURVEY_QUESTIONS
        if _ANSWERS_NAME.match(name):
            return FileKind.SURVEY_ANSWERS
        decoded = decode_spreadsheet(data)
        if decoded is not None:
            return _sniff_csv_kind(decoded.text) or FileKind.UNKNOWN
        return FileKind.UNKNOWN
    if len(parts) == 2 and parts[0] == "meetings" and lower.endswith(".txt"):
        return FileKind.MEETING
    if len(parts) == 2 and parts[0] == "docs" and lower.endswith((".md", ".txt")):
        return FileKind.DOC
    return FileKind.UNKNOWN


def discover(pack: Path) -> list[PackFile]:
    files: list[PackFile] = []
    for rel, path, skip in _iter_pack_paths(pack):
        if skip is not None:
            size = 0 if skip == "symlink" else path.stat().st_size
            kind = FileKind.UNKNOWN if skip == "symlink" else classify(rel, b"")
            files.append(PackFile(rel, path, kind, b"", None, skip, size))
            continue
        data = path.read_bytes()
        files.append(
            PackFile(
                rel,
                path,
                classify(rel, data),
                data,
                hashlib.sha256(data).hexdigest(),
                None,
                len(data),
            )
        )
    return files


def pack_fingerprint(pack: Path) -> tuple[str, str]:
    """(content fingerprint, resolved-path hash): identifies 'the same pack' (SPEC section 2)."""
    digest = hashlib.sha256()
    for rel, path, skip in _iter_pack_paths(pack):
        if skip is None:
            token = hashlib.sha256(path.read_bytes()).hexdigest()
        else:
            token = f"skip:{skip}:{0 if skip == 'symlink' else path.stat().st_size}"
        digest.update(f"{rel}\0{token}\n".encode())
    path_hash = hashlib.sha256(str(pack.resolve()).encode()).hexdigest()
    return digest.hexdigest(), path_hash


# ----------------------------------------------------------------------------- the loader


class _Loader:
    def __init__(self, conn: sqlite3.Connection, pack: Path) -> None:
        self.conn = conn
        self.pack = pack
        self.run_id = new_opaque_id()
        self.t0 = time.monotonic()
        self.started_at = utc_now_iso()
        self.people: dict[str, PersonInfo] = {}
        self.question_ids: set[str] = set()
        self.counts: dict[str, int] = defaultdict(int)  # quarantine rule -> rows
        self.n_spans = 0
        self.n_responses = 0
        self.answer_text_missing = False  # answers file without answer_text but with other columns
        self.n_answer_rows = 0  # data rows seen in survey answer files, loaded or not
        self.n_meetings = 0
        self.n_docs = 0
        self.file_ids: dict[str, str] = {}
        self.file_rejected: dict[str, bool] = {}
        self.file_partial: dict[str, bool] = {}
        self.meeting_ids: set[str] = set()
        self._pending_managers: list[tuple[str, str, str, str, str]] = []
        self.doc_ids: set[str] = set()

    # ------------------------------------------------------------------ writers

    def quarantine(
        self,
        rule: QuarantineRule,
        disposition: Disposition,
        reason: str,
        *,
        rel_path: str,
        file_id: str | None = None,
        record_id: str | None = None,
        locator: str | None = None,
    ) -> None:
        self.conn.execute(
            "INSERT INTO quarantine (run_id, file_id, record_id, rel_path, locator, rule,"
            " disposition, reason, created_at) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)",
            (
                self.run_id,
                file_id,
                record_id,
                rel_path,
                locator,
                rule.value,
                disposition.value,
                reason,
                utc_now_iso(),
            ),
        )
        self.counts[rule.value] += 1
        if file_id is not None and disposition is Disposition.REJECTED:
            if record_id is None:
                self.file_rejected[file_id] = True
            else:
                self.file_partial[file_id] = True

    def add_file(self, pf: PackFile, *, decoded: Decoded | None) -> str:
        file_id = make_file_id(pf.rel_path)
        had_bom = decoded.had_bom if decoded else pf.data.startswith(b"\xef\xbb\xbf")
        self.conn.execute(
            "INSERT INTO raw_files (file_id, run_id, rel_path, kind, sha256, byte_size, had_bom,"
            " newline, status, received_at) VALUES (?, ?, ?, ?, ?, ?, ?, ?, 'loaded', ?)",
            (
                file_id,
                self.run_id,
                pf.rel_path,
                pf.kind.value,
                pf.sha256,
                pf.size,
                int(had_bom),
                decoded.newline if decoded else "none",
                utc_now_iso(),
            ),
        )
        self.file_ids[pf.rel_path] = file_id
        return file_id

    def add_record(
        self,
        file_id: str,
        ordinal: int,
        locator: str,
        raw_text: str,
        record_kind: str,
        *,
        line_start: int | None,
        line_end: int | None,
        status: str = "loaded",
        subject: str | None = None,
        hint: str | None = None,
    ) -> str:
        record_id = make_record_id(file_id, ordinal)
        self.conn.execute(
            "INSERT INTO raw_records (record_id, file_id, ordinal, locator, line_start, line_end,"
            " raw_text, record_kind, subject_person_id, subject_hint, status)"
            " VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
            (
                record_id,
                file_id,
                ordinal,
                locator,
                line_start,
                line_end,
                raw_text,
                record_kind,
                subject,
                hint,
                status,
            ),
        )
        return record_id

    def add_span(
        self,
        *,
        rel_path: str,
        locator: str,
        source_kind: SourceKind,
        record_id: str,
        field_name: str,
        canonical: str,
        start: int,
        end: int,
        seq: int,
        trust: Trust = Trust.INTERNAL,
        **columns: Any,
    ) -> str:
        text = canonical[start:end]
        redacted = redact_phones(text)
        span_id = make_span_id(rel_path, locator)
        values: dict[str, Any] = {
            "span_id": span_id,
            "source_kind": source_kind.value,
            "record_id": record_id,
            "field": field_name,
            "char_start": start,
            "char_end": end,
            "text_redacted": redacted,
            "text_sha256": sha256_text(redacted),
            "seq": seq,
            "lang": detect_lang(redacted),
            "trust": trust.value,
            "has_phone": int(redacted != text),
            **columns,
        }
        names = ", ".join(values)
        marks = ", ".join("?" for _ in values)
        self.conn.execute(
            f"INSERT INTO spans ({names}) VALUES ({marks})",  # noqa: S608
            tuple(values.values()),
        )
        for tag in sorted(rule_tags(redacted), key=lambda t: t.value):
            self.conn.execute(
                "INSERT INTO span_tags (span_id, tag, origin) VALUES (?, ?, 'rule')",
                (span_id, tag.value),
            )
        self.n_spans += 1
        return span_id

    # ------------------------------------------------------------------ file level

    def reject_file(
        self, pf: PackFile, rule: QuarantineRule, reason: str, *, file_id: str | None = None
    ) -> None:
        fid = file_id or self.add_file(pf, decoded=None)
        self.quarantine(rule, Disposition.REJECTED, reason, rel_path=pf.rel_path, file_id=fid)
        self.file_rejected[fid] = True

    def prepare_text(
        self, pf: PackFile, *, spreadsheet: bool = False
    ) -> tuple[str, Decoded] | None:
        """Decode a recognised file; records file-level rejections (encoding, empty).

        Spreadsheet exports may also be UTF-16 or Windows-1252; that is recorded as a warning.
        """
        decoded = decode_spreadsheet(pf.data) if spreadsheet else decode_strict(pf.data)
        if decoded is None:
            self.reject_file(pf, QuarantineRule.FILE_ENCODING, "invalid_utf8=1")
            return None
        file_id = self.add_file(pf, decoded=decoded)
        if decoded.encoding != "utf-8":
            self.quarantine(
                QuarantineRule.FILE_ENCODING,
                Disposition.WARNED,
                f"decoded_as={decoded.encoding}",
                rel_path=pf.rel_path,
                file_id=file_id,
            )
        if len(pf.data) == 0:
            self.quarantine(
                QuarantineRule.FILE_EMPTY,
                Disposition.REJECTED,
                "bytes=0",
                rel_path=pf.rel_path,
                file_id=file_id,
            )
            self.file_rejected[file_id] = True
            return None
        return file_id, decoded

    # ------------------------------------------------------------------ CSV plumbing

    def read_csv(
        self, pf: PackFile, required: tuple[str, ...], optional: tuple[str, ...]
    ) -> tuple[str, list[CsvRecord], dict[str, int], CsvRecord] | None:
        """Parse a CSV file: (file_id, records, column index, header), or None if rejected."""
        prepared = self.prepare_text(pf, spreadsheet=True)
        if prepared is None:
            return None
        file_id, decoded = prepared
        delimiter, has_sep = csv_dialect(decoded.text)
        records = parse_csv(decoded.text, delimiter, isolate=True)
        if has_sep:
            records[0] = replace(records[0], directive=True)
        header = next((r for r in records if not is_junk_line(r.raw) and not r.is_blank), None)
        for idx, rec in enumerate(records):  # junk above the header is structure, not a row
            if rec is header:
                break
            if is_junk_line(rec.raw) and not rec.is_blank:
                records[idx] = replace(rec, directive=True)
        if header is not None and header.malformed:
            self.quarantine(
                QuarantineRule.CSV_MALFORMED,
                Disposition.REJECTED,
                "unterminated_quote=1 header=1",
                rel_path=pf.rel_path,
                file_id=file_id,
            )
            self.file_rejected[file_id] = True
            return None
        if header is None:
            self.quarantine(
                QuarantineRule.FILE_EMPTY,
                Disposition.REJECTED,
                "records=0",
                rel_path=pf.rel_path,
                file_id=file_id,
            )
            self.file_rejected[file_id] = True
            return None
        columns: dict[str, int] = {}
        for idx, cell in enumerate(header.values()):
            columns.setdefault(normalise_header(cell), idx)
        missing = [name for name in required if name not in columns]
        if missing:
            self.quarantine(
                QuarantineRule.CSV_MISSING_COLUMN,
                Disposition.REJECTED,
                "missing=" + ",".join(missing),
                rel_path=pf.rel_path,
                file_id=file_id,
            )
            self.file_rejected[file_id] = True
            return None
        known = set(required) | set(optional)
        extra = sum(1 for name in columns if name not in known)
        if extra:
            self.quarantine(
                QuarantineRule.CSV_EXTRA_COLUMN,
                Disposition.WARNED,
                f"ignored_columns={extra}",
                rel_path=pf.rel_path,
                file_id=file_id,
            )
        return file_id, records, columns, header

    def csv_structural(self, file_id: str, rec: CsvRecord, *, header: bool) -> str:
        return self.add_record(
            file_id,
            rec.ordinal,
            f"row:{rec.ordinal}",
            rec.raw,
            "csv_header" if header else "blank",
            line_start=rec.line_start,
            line_end=rec.line_end,
            status="structural",
        )

    def csv_row(
        self,
        pf: PackFile,
        file_id: str,
        rec: CsvRecord,
        *,
        status: str,
        subject: str | None = None,
    ) -> str:
        return self.add_record(
            file_id,
            rec.ordinal,
            f"row:{rec.ordinal}",
            rec.raw,
            "csv_row",
            line_start=rec.line_start,
            line_end=rec.line_end,
            status=status,
            subject=subject,
        )

    def reject_row(
        self,
        pf: PackFile,
        file_id: str,
        rec: CsvRecord,
        rule: QuarantineRule,
        reason: str,
        *,
        subject: str | None = None,
    ) -> None:
        record_id = self.csv_row(pf, file_id, rec, status="quarantined", subject=subject)
        self.quarantine(
            rule,
            Disposition.REJECTED,
            reason,
            rel_path=pf.rel_path,
            file_id=file_id,
            record_id=record_id,
            locator=f"row:{rec.ordinal}",
        )

    def reject_malformed_row(
        self, pf: PackFile, file_id: str, rec: CsvRecord, *, person_col: int | None = None
    ) -> None:
        """An unterminated quote costs only the line it opened on (the rows after it load)."""
        subject = self._subject_from_cell(rec, person_col) if person_col is not None else None
        self.reject_row(
            pf, file_id, rec, QuarantineRule.CSV_MALFORMED, "unterminated_quote=1", subject=subject
        )

    # ------------------------------------------------------------------ company.json

    def load_company(self, pf: PackFile) -> None:
        prepared = self.prepare_text(pf)
        if prepared is None:
            return
        file_id, decoded = prepared
        try:
            doc = json.loads(decoded.text)
            too_deep = json_depth(doc) > MAX_JSON_DEPTH
        except (ValueError, RecursionError):
            doc, too_deep = None, True
        if too_deep:
            self.quarantine(
                QuarantineRule.JSON_INVALID,
                Disposition.REJECTED,
                "parse_error=1",
                rel_path=pf.rel_path,
                file_id=file_id,
            )
            self.file_rejected[file_id] = True
            return
        if not isinstance(doc, dict):
            self.quarantine(
                QuarantineRule.JSON_INVALID,
                Disposition.REJECTED,
                "top_level_not_object=1",
                rel_path=pf.rel_path,
                file_id=file_id,
            )
            self.file_rejected[file_id] = True
            return
        for key, expected in (("name", str), ("meeting_rhythm", list), ("strategy", list)):
            value = doc.get(key)
            if not isinstance(value, expected) or (
                isinstance(value, str | list) and len(value) == 0
            ):
                self.quarantine(
                    QuarantineRule.COMPANY_FIELD,
                    Disposition.WARNED,
                    f"field={key} state={'missing' if key not in doc else 'invalid'}",
                    rel_path=pf.rel_path,
                    file_id=file_id,
                )
        leaves: list[tuple[str, str]] = []

        def walk(node: Any, path: list[str | int]) -> None:
            if isinstance(node, str):
                leaves.append((json_pointer(path), node))
            elif isinstance(node, dict):
                for k, v in node.items():
                    walk(v, [*path, str(k)])
            elif isinstance(node, list):
                for i, v in enumerate(node):
                    walk(v, [*path, i])

        walk(doc, [])
        seq = 0
        for ordinal, (pointer, text) in enumerate(leaves, start=1):
            locator = f"json:{pointer}"
            is_name = pointer == "/name"
            record_id = self.add_record(
                file_id,
                ordinal,
                locator,
                text,
                "json_item",
                line_start=None,
                line_end=None,
                status="structural" if is_name or not text.strip() else "loaded",
            )
            if is_name:
                if text.strip():
                    self.conn.execute(
                        "INSERT INTO company (company_id, name, record_id)"
                        " VALUES ('company', ?, ?)",
                        (redact_phones(text.strip()), record_id),
                    )
                continue
            if not text.strip():
                continue
            seq += 1
            self.add_span(
                rel_path=pf.rel_path,
                locator=locator,
                source_kind=SourceKind.COMPANY_ITEM,
                record_id=record_id,
                field_name=pointer,
                canonical=text,
                start=0,
                end=len(text),
                seq=seq,
            )

    # ------------------------------------------------------------------ people.csv

    def load_people(self, pf: PackFile) -> None:
        parsed = self.read_csv(pf, PEOPLE_REQUIRED, PEOPLE_OPTIONAL)
        if parsed is None:
            return
        file_id, records, cols, header = parsed
        width = len(header.fields)
        manager_checks: list[tuple[str, str, str]] = []  # (record_id, person_id, manager_id)
        for rec in records:
            if rec.is_blank or rec is header:
                self.csv_structural(file_id, rec, header=rec is header)
                continue
            if rec.malformed:
                self.reject_malformed_row(pf, file_id, rec, person_col=cols["person_id"])
                continue
            if len(rec.fields) != width:
                subject = self._subject_from_cell(rec, cols["person_id"])
                self.reject_row(
                    pf,
                    file_id,
                    rec,
                    QuarantineRule.CSV_FIELD_COUNT,
                    f"fields={len(rec.fields)} expected={width}",
                    subject=subject,
                )
                continue
            vals = rec.values()

            def cell(name: str, vals: list[str] = vals) -> str:
                idx = cols.get(name)
                return vals[idx].strip() if idx is not None else ""

            person_id, full_name, role = cell("person_id"), cell("name"), cell("role")
            empty = [
                name
                for name, value in (("person_id", person_id), ("name", full_name), ("role", role))
                if not value
            ]
            if person_id in self.people:
                self.reject_row(
                    pf,
                    file_id,
                    rec,
                    QuarantineRule.PEOPLE_DUPLICATE,
                    "column=person_id",
                    subject=person_id,
                )
                continue
            if empty:
                self.reject_row(
                    pf,
                    file_id,
                    rec,
                    QuarantineRule.PEOPLE_MISSING_FIELD,
                    "empty=" + ",".join(empty),
                    subject=person_id or None,
                )
                continue
            record_id = self.csv_row(pf, file_id, rec, status="loaded", subject=person_id)
            consent_raw = cell("consent_named_quotes")
            token = consent_raw.casefold()
            consent = 1 if token in _YES else 0
            if consent_raw not in ("yes", "no"):
                self.quarantine(
                    QuarantineRule.PEOPLE_CONSENT,
                    Disposition.REPAIRED,
                    "column=consent_named_quotes value="
                    + ("normalised" if token in _YES | _NO else "unrecognised_as_no"),
                    rel_path=pf.rel_path,
                    file_id=file_id,
                    record_id=record_id,
                    locator=f"row:{rec.ordinal}",
                )
            team = cell("team") or None
            if team is None:
                self.quarantine(
                    QuarantineRule.PEOPLE_NO_TEAM,
                    Disposition.WARNED,
                    "column=team",
                    rel_path=pf.rel_path,
                    file_id=file_id,
                    record_id=record_id,
                    locator=f"row:{rec.ordinal}",
                )
            self.conn.execute(
                "INSERT INTO people (person_id, full_name, role, role_key, team, team_key,"
                " manager_id, consent_named_quotes, is_leadership, record_id)"
                " VALUES (?, ?, ?, ?, ?, ?, NULL, ?, 0, ?)",
                (
                    person_id,
                    full_name,
                    role,
                    normalize_key(role),
                    team,
                    normalize_key(team) if team else None,
                    consent,
                    record_id,
                ),
            )
            self.people[person_id] = PersonInfo(person_id, full_name, norm_name(full_name))
            manager = cell("manager_id")
            if manager:
                manager_checks.append((record_id, person_id, manager))
        self._pending_managers.extend((pf.rel_path, file_id, *item) for item in manager_checks)

    def finish_people(self) -> None:
        """Managers can appear later in the file: resolve them after every row is in."""
        for rel_path, file_id, record_id, person_id, manager in self._pending_managers:
            if manager in self.people and manager != person_id:
                self.conn.execute(
                    "UPDATE people SET manager_id = ? WHERE person_id = ?", (manager, person_id)
                )
            else:
                ordinal = int(record_id.rsplit(":", 1)[1])
                self.quarantine(
                    QuarantineRule.PEOPLE_UNKNOWN_MANAGER,
                    Disposition.REPAIRED,
                    "column=manager_id",
                    rel_path=rel_path,
                    file_id=file_id,
                    record_id=record_id,
                    locator=f"row:{ordinal}",
                )
        self._pending_managers.clear()
        rows = self.conn.execute("SELECT person_id, team_key, role_key FROM people").fetchall()
        by_team = any(r["team_key"] in _LEADERSHIP_TEAMS for r in rows)
        for r in rows:
            if by_team:
                lead = r["team_key"] in _LEADERSHIP_TEAMS
            else:
                lead = bool(_LEADERSHIP_ROLE.search(r["role_key"]))
            self.people[r["person_id"]].leadership = lead
            self.conn.execute(
                "UPDATE people SET is_leadership = ? WHERE person_id = ?",
                (int(lead), r["person_id"]),
            )

    def _subject_from_cell(self, rec: CsvRecord, idx: int) -> str | None:
        """The erasure seed from a person_id cell, spelled as in people.csv when it matches."""
        if idx < len(rec.fields):
            cell = rec.fields[idx].value.strip().strip('"')
            return self._canonical_person_id(cell, self._person_ids_by_key()) or None
        return None

    # ------------------------------------------------------------------ survey_questions.csv

    def load_questions(self, pf: PackFile) -> None:
        parsed = self.read_csv(pf, QUESTIONS_REQUIRED, QUESTIONS_OPTIONAL)
        if parsed is None:
            return
        file_id, records, cols, header = parsed
        width = len(header.fields)
        seq = 0
        for rec in records:
            if rec.is_blank or rec is header:
                self.csv_structural(file_id, rec, header=rec is header)
                continue
            if rec.malformed:
                self.reject_malformed_row(pf, file_id, rec)
                continue
            if len(rec.fields) != width:
                self.reject_row(
                    pf,
                    file_id,
                    rec,
                    QuarantineRule.CSV_FIELD_COUNT,
                    f"fields={len(rec.fields)} expected={width}",
                )
                continue
            vals = rec.values()
            qid = vals[cols["question_id"]].strip()
            text = vals[cols["text"]]
            topic = vals[cols["topic"]] if "topic" in cols else ""
            bad_id = not qid or re.search(r"[\s#]", qid) is not None
            empty = [n for n, v in (("question_id", qid), ("text", text.strip())) if not v]
            if qid in self.question_ids:
                self.reject_row(
                    pf, file_id, rec, QuarantineRule.QUESTION_DUPLICATE, "column=question_id"
                )
                continue
            if empty or bad_id:
                self.reject_row(
                    pf,
                    file_id,
                    rec,
                    QuarantineRule.QUESTION_MISSING_FIELD,
                    "empty=" + ",".join(empty) if empty else "column=question_id invalid=1",
                )
                continue
            record_id = self.csv_row(pf, file_id, rec, status="loaded")
            self.question_ids.add(qid)
            self.conn.execute(
                "INSERT INTO survey_questions (question_id, text, topic, record_id)"
                " VALUES (?, ?, ?, ?)",
                (qid, redact_phones(text.strip()), topic_slug(topic), record_id),
            )
            seq += 1
            idx = cols["text"]
            field_ = rec.fields[idx]
            canonical = field_.value
            start = len(canonical) - len(canonical.lstrip())
            end = len(canonical.rstrip())
            self.add_span(
                rel_path=pf.rel_path,
                locator=f"question:{qid}",
                source_kind=SourceKind.SURVEY_QUESTION,
                record_id=record_id,
                field_name="text",
                canonical=canonical,
                start=start,
                end=end,
                seq=seq,
                question_id=qid,
            )

    # ------------------------------------------------------------------ survey_answers.csv

    def _person_ids_by_key(self) -> dict[str, list[str]]:
        by_key: dict[str, list[str]] = defaultdict(list)
        for person_id in self.people:
            by_key[person_id.casefold()].append(person_id)
        return by_key

    @staticmethod
    def _canonical_person_id(cell: str, by_key: dict[str, list[str]]) -> str:
        """The people.csv spelling of an id written in another case; unchanged if unknown or
        ambiguous (an exact match always wins)."""
        matches = by_key.get(cell.casefold(), [])
        return matches[0] if len(matches) == 1 else cell

    def _warn_if_answer_text_renamed(
        self, pf: PackFile, file_id: str, cols: dict[str, int]
    ) -> None:
        """No answer_text column but unknown ones: every answer text would vanish quietly."""
        known = set(ANSWERS_REQUIRED) | set(ANSWERS_OPTIONAL)
        unknown = sum(1 for name in cols if name not in known)
        if "answer_text" in cols or not unknown:
            return
        self.answer_text_missing = True
        self.quarantine(
            QuarantineRule.CSV_MISSING_COLUMN,
            Disposition.WARNED,
            f"missing=answer_text unknown_columns={unknown}",
            rel_path=pf.rel_path,
            file_id=file_id,
        )

    def load_answers(self, files: list[PackFile]) -> None:
        @dataclass(slots=True)
        class Row:
            pf: PackFile
            file_id: str
            rec: CsvRecord
            cols: dict[str, int]
            person_id: str
            question_id: str
            score: int
            rewritten_score: bool
            response_id: str
            has_response_id: bool
            submitted_at: str | None
            when: datetime | None
            order: int
            status: str = "loaded"

        rows: list[Row] = []
        ids_by_key = self._person_ids_by_key()
        structural: list[tuple[PackFile, str, CsvRecord, bool]] = []
        seen_ids: set[str] = set()
        order = 0
        for pf in files:
            parsed = self.read_csv(pf, ANSWERS_REQUIRED, ANSWERS_OPTIONAL)
            if parsed is None:
                continue
            file_id, records, cols, header = parsed
            width = len(header.fields)
            self._warn_if_answer_text_renamed(pf, file_id, cols)
            for rec in records:
                if rec.is_blank or rec is header:
                    structural.append((pf, file_id, rec, rec is header))
                    continue
                self.n_answer_rows += 1
                if rec.malformed:
                    self.reject_malformed_row(pf, file_id, rec, person_col=cols["person_id"])
                    continue
                if len(rec.fields) != width:
                    self.reject_row(
                        pf,
                        file_id,
                        rec,
                        QuarantineRule.CSV_FIELD_COUNT,
                        f"fields={len(rec.fields)} expected={width}",
                        subject=self._subject_from_cell(rec, cols["person_id"]),
                    )
                    continue
                vals = rec.values()
                person_id = vals[cols["person_id"]].strip()
                question_id = vals[cols["question_id"]].strip()
                score_raw = vals[cols["score"]].strip()
                person_id = self._canonical_person_id(person_id, ids_by_key)
                subject = person_id or None  # the erasure seed, whatever the row's fate
                if person_id not in self.people:
                    self.reject_row(
                        pf,
                        file_id,
                        rec,
                        QuarantineRule.SURVEY_UNKNOWN_PERSON,
                        "column=person_id",
                        subject=subject,
                    )
                    continue
                if question_id not in self.question_ids:
                    self.reject_row(
                        pf,
                        file_id,
                        rec,
                        QuarantineRule.SURVEY_UNKNOWN_QUESTION,
                        "column=question_id",
                        subject=subject,
                    )
                    continue
                score = parse_score(score_raw)
                if score is None:
                    self.reject_row(
                        pf,
                        file_id,
                        rec,
                        QuarantineRule.SURVEY_SCORE,
                        "column=score range=1-10",
                        subject=subject,
                    )
                    continue
                rid_raw = vals[cols["response_id"]].strip() if "response_id" in cols else ""
                has_rid = bool(rid_raw) and re.search(r"[\s#]", rid_raw) is None
                response_id = rid_raw if has_rid else f"{file_id}:r{rec.ordinal}"
                if response_id in seen_ids:
                    self.reject_row(
                        pf,
                        file_id,
                        rec,
                        QuarantineRule.SURVEY_DUPLICATE_ID,
                        "column=response_id",
                        subject=subject,
                    )
                    continue
                seen_ids.add(response_id)
                ts_raw = vals[cols["submitted_at"]].strip() if "submitted_at" in cols else ""
                when = parse_timestamp(ts_raw)
                order += 1
                rows.append(
                    Row(
                        pf,
                        file_id,
                        rec,
                        cols,
                        person_id,
                        question_id,
                        score[0],
                        score[1],
                        response_id,
                        has_rid,
                        ts_raw if when else None,
                        when,
                        order,
                    )
                )
                if ts_raw and when is None:
                    row = rows[-1]
                    row.status = "timestamp"

        # D-07: the latest submitted_at wins (ties: the later row); the older one is superseded.
        groups: dict[tuple[str, str], list[Row]] = defaultdict(list)
        for row in rows:
            groups[(row.person_id, row.question_id)].append(row)
        floor = datetime.min.replace(tzinfo=UTC)
        superseded: set[int] = set()
        for group in groups.values():
            if len(group) > 1:
                winner = max(group, key=lambda r: (r.when or floor, r.order))
                superseded.update(r.order for r in group if r is not winner)

        for _pf, file_id, rec, is_header in structural:
            self.csv_structural(file_id, rec, header=is_header)
        seq = 0
        for row in sorted(rows, key=lambda r: (r.pf.rel_path, r.rec.ordinal)):
            rec = row.rec
            if row.order in superseded:
                self.reject_row(
                    row.pf,
                    row.file_id,
                    rec,
                    QuarantineRule.SURVEY_SUPERSEDED,
                    "column=submitted_at newer_answer=1",
                    subject=row.person_id,
                )
                continue
            record_id = self.csv_row(
                row.pf, row.file_id, rec, status="loaded", subject=row.person_id
            )
            locator_row = f"row:{rec.ordinal}"
            if row.status == "timestamp":
                self.quarantine(
                    QuarantineRule.SURVEY_TIMESTAMP,
                    Disposition.REPAIRED,
                    "column=submitted_at",
                    rel_path=row.pf.rel_path,
                    file_id=row.file_id,
                    record_id=record_id,
                    locator=locator_row,
                )
            if row.rewritten_score:
                self.quarantine(
                    QuarantineRule.SURVEY_SCORE,
                    Disposition.REPAIRED,
                    "column=score normalised=1",
                    rel_path=row.pf.rel_path,
                    file_id=row.file_id,
                    record_id=record_id,
                    locator=locator_row,
                )
            idx = row.cols.get("answer_text")
            canonical = rec.fields[idx].value if idx is not None else ""
            has_text = bool(canonical.strip())
            self.conn.execute(
                "INSERT INTO survey_responses (response_id, person_id, question_id, score,"
                " has_text, submitted_at, record_id) VALUES (?, ?, ?, ?, ?, ?, ?)",
                (
                    row.response_id,
                    row.person_id,
                    row.question_id,
                    row.score,
                    int(has_text),
                    row.submitted_at,
                    record_id,
                ),
            )
            self.n_responses += 1
            seq += 1
            if has_text:
                start = len(canonical) - len(canonical.lstrip())
                end = len(canonical.rstrip())
                locator = (
                    f"response:{row.response_id}"
                    if row.has_response_id
                    else f"line:{rec.line_start}"
                )
                self.add_span(
                    rel_path=row.pf.rel_path,
                    locator=locator,
                    source_kind=SourceKind.SURVEY_ANSWER,
                    record_id=record_id,
                    field_name="answer_text",
                    canonical=canonical,
                    start=start,
                    end=end,
                    seq=seq,
                    person_id=row.person_id,
                    is_leadership=int(self.people[row.person_id].leadership),
                    response_id=row.response_id,
                    question_id=row.question_id,
                    occurred_at=row.submitted_at,
                )

    # ------------------------------------------------------------------ meetings

    def _resolve_speaker(self, name: str, attendees: list[str]) -> str | None:
        key = norm_name(name)
        if not key:
            return None

        def tier(pool: list[str], *, tokens: bool) -> tuple[str | None, bool]:
            hits: list[str] = []
            for pid in pool:
                full = self.people[pid].name_key
                parts = full.split()
                if full == key or (tokens and parts and key in (parts[0], parts[-1])):
                    hits.append(pid)
            return (hits[0], False) if len(hits) == 1 else (None, len(hits) > 1)

        everyone = list(self.people)
        for pool, tokens in ((attendees, False), (attendees, True)):
            found, ambiguous = tier(pool, tokens=tokens)
            if found:
                return found
            if ambiguous:
                return None
        for pool, tokens in (
            (everyone, False),
        ):  # D-09: first/last names count among attendees only
            found, ambiguous = tier(pool, tokens=tokens)
            if found:
                return found
            if ambiguous:
                return None
        return None

    def load_meeting(self, pf: PackFile) -> None:
        prepared = self.prepare_text(pf)
        if prepared is None:
            return
        file_id, decoded = prepared
        lines = split_lines(decoded.text)
        stem = Path(pf.rel_path).stem

        header: dict[str, tuple[int, str]] = {}
        first_turn = next((i for i, ln in enumerate(lines) if _TURN.match(ln.text)), len(lines))
        for ln in lines[:first_turn]:
            m = _HEADER_KEY.match(ln.text)
            if m and m[1].upper() not in header:
                header[m[1].upper()] = (ln.number, m[2])
        title = header.get("MEETING", (0, ""))[1].strip()
        if not title:
            self.quarantine(
                QuarantineRule.MEETING_HEADER,
                Disposition.REJECTED,
                "missing=MEETING",
                rel_path=pf.rel_path,
                file_id=file_id,
            )
            self.file_rejected[file_id] = True
            return
        meeting_date = parse_meeting_date(header["DATE"][1]) if "DATE" in header else None
        repaired_date = False
        if meeting_date is None:
            fm = _FILENAME_DATE.match(Path(pf.rel_path).name)
            if fm:
                try:
                    meeting_date = date(int(fm[1]), int(fm[2]), int(fm[3])).isoformat()
                except ValueError:
                    meeting_date = None
            repaired_date = meeting_date is not None
        if meeting_date is None:
            self.quarantine(
                QuarantineRule.MEETING_HEADER,
                Disposition.REJECTED,
                "unusable=DATE",
                rel_path=pf.rel_path,
                file_id=file_id,
            )
            self.file_rejected[file_id] = True
            return

        meeting_id = slug(stem, "meeting")
        base, n = meeting_id, 1
        while meeting_id in self.meeting_ids:
            n += 1
            meeting_id = f"{base}-{n}"
        self.meeting_ids.add(meeting_id)
        self.conn.execute(
            "INSERT INTO meetings (meeting_id, file_id, title, meeting_date) VALUES (?, ?, ?, ?)",
            (meeting_id, file_id, redact_phones(title), meeting_date),
        )
        self.n_meetings += 1

        if repaired_date and "DATE" not in header:
            self.quarantine(
                QuarantineRule.MEETING_DATE,
                Disposition.REPAIRED,
                "missing=DATE source=filename",
                rel_path=pf.rel_path,
                file_id=file_id,
            )
        attendees: list[str] = []
        used_header: set[str] = set()
        last_speaker: str | None = None
        last_hint: str | None = None  # name of a turn we could not credit: its lines follow it
        last_turn_seen = False
        seq = 0
        for idx, ln in enumerate(lines):
            text = ln.text
            locator = f"line:{ln.number}"

            def rec(
                kind: str,
                *,
                status: str = "loaded",
                subject: str | None = None,
                hint: str | None = None,
                ln_number: int = ln.number,
                raw: str = text,
                loc: str = locator,
            ) -> str:
                return self.add_record(
                    file_id,
                    ln_number,
                    loc,
                    raw,
                    kind,
                    line_start=ln_number,
                    line_end=ln_number,
                    status=status,
                    subject=subject,
                    hint=hint,
                )

            if not text.strip():
                rec("blank", status="structural")
                continue
            if idx < first_turn:
                m = _HEADER_KEY.match(text)
                if m and header.get(m[1].upper(), (0, ""))[0] == ln.number:
                    key = m[1].upper()
                    record_id = rec("meeting_header", status="structural")
                    used_header.add(key)
                    if key == "MEETING":
                        self.conn.execute(
                            "UPDATE meetings SET header_record_id = ? WHERE meeting_id = ?",
                            (record_id, meeting_id),
                        )
                    elif key == "DATE" and repaired_date:
                        self.quarantine(
                            QuarantineRule.MEETING_DATE,
                            Disposition.REPAIRED,
                            "column=DATE source=filename",
                            rel_path=pf.rel_path,
                            file_id=file_id,
                            record_id=record_id,
                            locator=locator,
                        )
                    elif key == "ATTENDEES":
                        attendees = self._load_attendees(
                            pf, file_id, record_id, locator, meeting_id, header["ATTENDEES"][1]
                        )
                    continue
                if m:  # repeated header key before the first turn: harmless
                    rec("meeting_other", status="structural")
                    continue
                record_id = rec("meeting_other", status="quarantined")
                self.quarantine(
                    QuarantineRule.MEETING_MALFORMED_LINE,
                    Disposition.REJECTED,
                    "before_first_turn=1",
                    rel_path=pf.rel_path,
                    file_id=file_id,
                    record_id=record_id,
                    locator=locator,
                )
                continue
            turn = _TURN.match(text)
            if turn:
                last_turn_seen = True
                label = _SPEAKER_ROLE.sub("", turn[3])  # `NAME (Role)`: the name is what counts
                speaker = self._resolve_speaker(label, attendees)
                words = turn[4]
                if speaker is None:
                    record_id = rec("meeting_turn", status="quarantined", hint=label.strip())
                    self.quarantine(
                        QuarantineRule.MEETING_UNKNOWN_SPEAKER,
                        Disposition.REJECTED,
                        "speaker_unresolved=1",
                        rel_path=pf.rel_path,
                        file_id=file_id,
                        record_id=record_id,
                        locator=locator,
                    )
                    last_speaker, last_hint = None, label.strip()
                    continue
                last_speaker, last_hint = speaker, None
                if not words:
                    record_id = rec("meeting_turn", status="quarantined", subject=speaker)
                    self.quarantine(
                        QuarantineRule.MEETING_MALFORMED_LINE,
                        Disposition.REJECTED,
                        "empty_turn=1",
                        rel_path=pf.rel_path,
                        file_id=file_id,
                        record_id=record_id,
                        locator=locator,
                    )
                    continue
                record_id = rec("meeting_turn", subject=speaker)
                start = turn.start(4)
                seq += 1
                self._turn_span(
                    pf,
                    record_id,
                    locator,
                    text,
                    start,
                    start + len(words),
                    seq,
                    speaker,
                    meeting_id,
                    turn_clock(turn[1], turn[2]),
                    meeting_date,
                    "turn",
                )
                continue
            if like := _TURN_LIKE.match(text):  # never credit a turn-like line to someone else
                label = _SPEAKER_ROLE.sub("", like[1]).strip()
                record_id = rec("meeting_other", status="quarantined", hint=label)
                self.quarantine(
                    QuarantineRule.MEETING_MALFORMED_LINE,
                    Disposition.REJECTED,
                    "turn_like=1",
                    rel_path=pf.rel_path,
                    file_id=file_id,
                    record_id=record_id,
                    locator=locator,
                )
                last_speaker, last_hint = None, label
                continue
            # a non-turn line after a turn: continuation of the previous speaker (D-10)
            if last_turn_seen and last_speaker is not None:
                record_id = rec("meeting_continuation", subject=last_speaker)
                self.quarantine(
                    QuarantineRule.MEETING_CONTINUATION,
                    Disposition.WARNED,
                    "continues_previous_turn=1",
                    rel_path=pf.rel_path,
                    file_id=file_id,
                    record_id=record_id,
                    locator=locator,
                )
                start = len(text) - len(text.lstrip())
                seq += 1
                self._turn_span(
                    pf,
                    record_id,
                    locator,
                    text,
                    start,
                    len(text.rstrip()),
                    seq,
                    last_speaker,
                    meeting_id,
                    None,
                    meeting_date,
                    "line",
                )
                continue
            record_id = rec("meeting_other", status="quarantined", hint=last_hint)
            self.quarantine(
                QuarantineRule.MEETING_MALFORMED_LINE,
                Disposition.REJECTED,
                "not_a_turn=1",
                rel_path=pf.rel_path,
                file_id=file_id,
                record_id=record_id,
                locator=locator,
            )

    def _turn_span(
        self,
        pf: PackFile,
        record_id: str,
        locator: str,
        canonical: str,
        start: int,
        end: int,
        seq: int,
        speaker: str,
        meeting_id: str,
        turn_time: str | None,
        meeting_date: str,
        field_name: str,
    ) -> None:
        self.add_span(
            rel_path=pf.rel_path,
            locator=locator,
            source_kind=SourceKind.MEETING_TURN,
            record_id=record_id,
            field_name=field_name,
            canonical=canonical,
            start=start,
            end=end,
            seq=seq,
            person_id=speaker,
            is_leadership=int(self.people[speaker].leadership),
            meeting_id=meeting_id,
            turn_time=turn_time,
            occurred_at=meeting_date,
        )

    def _load_attendees(
        self,
        pf: PackFile,
        file_id: str,
        record_id: str,
        locator: str,
        meeting_id: str,
        value: str,
    ) -> list[str]:
        linked: list[str] = []
        by_name: dict[str, list[str]] = defaultdict(list)
        for p in self.people.values():
            by_name[p.name_key].append(p.person_id)
        for index, entry in enumerate((e for e in value.split(";") if e.strip()), start=1):
            m = re.match(r"^\s*(.*?)\s*\([^)]*\)\s*$", entry)
            name = norm_name(m[1] if m else entry)
            ids = by_name.get(name, [])
            if len(ids) == 1 and ids[0] not in linked:
                linked.append(ids[0])
                self.conn.execute(
                    "INSERT INTO meeting_attendees (meeting_id, person_id, ordinal)"
                    " VALUES (?, ?, ?)",
                    (meeting_id, ids[0], len(linked)),
                )
            elif not ids or len(ids) > 1:
                self.quarantine(
                    QuarantineRule.MEETING_UNKNOWN_ATTENDEE,
                    Disposition.WARNED,
                    f"attendee_index={index} matches={len(ids)}",
                    rel_path=pf.rel_path,
                    file_id=file_id,
                    record_id=record_id,
                    locator=locator,
                )
        return linked

    # ------------------------------------------------------------------ docs

    def load_doc(self, pf: PackFile) -> None:
        prepared = self.prepare_text(pf)
        if prepared is None:
            return
        file_id, decoded = prepared
        lines = split_lines(decoded.text)
        if not any(ln.text.strip() for ln in lines):
            self.quarantine(
                QuarantineRule.DOC_EMPTY,
                Disposition.REJECTED,
                "non_blank_lines=0",
                rel_path=pf.rel_path,
                file_id=file_id,
            )
            self.file_rejected[file_id] = True
            return
        stem = Path(pf.rel_path).stem
        head = "\n".join(ln.text for ln in lines[:15])
        external = bool(_EXTERNAL_NAME.search(stem) or _EXTERNAL_BODY.search(head))
        first = next(ln.text for ln in lines if ln.text.strip())
        title = first.lstrip("# \t").strip() or stem
        lowered = stem.casefold()
        if external:
            doc_kind = "external"
        elif "strateg" in lowered or "vision" in lowered:
            doc_kind = "strategy"
        elif "plan" in lowered or "roadmap" in lowered:
            doc_kind = "plan"
        else:
            doc_kind = "other"
        doc_id = slug(stem, "doc")
        base, n = doc_id, 1
        while doc_id in self.doc_ids:
            n += 1
            doc_id = f"{base}-{n}"
        self.doc_ids.add(doc_id)
        trust = Trust.EXTERNAL if external else Trust.INTERNAL
        self.conn.execute(
            "INSERT INTO documents (doc_id, file_id, title, doc_kind, trust)"
            " VALUES (?, ?, ?, ?, ?)",
            (doc_id, file_id, redact_phones(title), doc_kind, trust.value),
        )
        self.n_docs += 1
        if external:
            self.quarantine(
                QuarantineRule.DOC_EXTERNAL,
                Disposition.WARNED,
                "trust=external",
                rel_path=pf.rel_path,
                file_id=file_id,
            )
        for ln in lines:
            blank = not ln.text.strip()
            record_id = self.add_record(
                file_id,
                ln.number,
                f"line:{ln.number}",
                ln.text,
                "blank" if blank else "doc_line",
                line_start=ln.number,
                line_end=ln.number,
                status="structural" if blank else "loaded",
            )
            if blank:
                continue
            self.add_span(
                rel_path=pf.rel_path,
                locator=f"line:{ln.number}",
                source_kind=SourceKind.DOC_LINE,
                record_id=record_id,
                field_name="line",
                canonical=ln.text,
                start=0,
                end=len(ln.text),
                seq=ln.number,
                trust=trust,
                doc_id=doc_id,
            )

    # ------------------------------------------------------------------ orchestration

    def run(self) -> IngestSummary:
        files = discover(self.pack)
        self.conn.execute(
            "INSERT INTO ingest_runs (run_id, pack_label, started_at, status)"
            " VALUES (?, ?, ?, 'running')",
            (self.run_id, self.pack.resolve().name or "pack", self.started_at),
        )
        by_kind: dict[FileKind, list[PackFile]] = defaultdict(list)
        skipped = [pf for pf in files if pf.skip is not None]
        for pf in files:
            if pf.skip is None:
                by_kind[pf.kind].append(pf)

        for pf in by_kind[FileKind.UNKNOWN]:
            self.reject_file(pf, QuarantineRule.FILE_UNKNOWN, "kind=unknown")
        for pf in skipped:
            if pf.skip == "too_large":
                self.reject_file(pf, QuarantineRule.FILE_TOO_LARGE, "over_limit=1")
            else:
                self.reject_file(pf, QuarantineRule.FILE_UNKNOWN, "kind=unknown")
        for pf in by_kind[FileKind.COMPANY]:
            self.load_company(pf)
        for pf in by_kind[FileKind.PEOPLE]:
            self.load_people(pf)
        self.finish_people()
        for pf in by_kind[FileKind.SURVEY_QUESTIONS]:
            self.load_questions(pf)
        self.load_answers(by_kind[FileKind.SURVEY_ANSWERS])
        for pf in by_kind[FileKind.MEETING]:
            self.load_meeting(pf)
        for pf in by_kind[FileKind.DOC]:
            self.load_doc(pf)

        failed = False
        for kind, pattern in (
            (FileKind.PEOPLE, "people*.csv"),
            (FileKind.SURVEY_ANSWERS, "survey_answers*.csv"),
        ):
            usable = [
                pf
                for pf in by_kind[kind]
                if pf.rel_path in self.file_ids
                and not self.file_rejected.get(self.file_ids[pf.rel_path], False)
            ]
            if not usable:
                failed = True
                self.quarantine(
                    QuarantineRule.FILE_MISSING,
                    Disposition.REJECTED,
                    f"kind={kind.value}",
                    rel_path=pattern,
                )

        questions_loaded = any(
            pf.rel_path in self.file_ids
            and not self.file_rejected.get(self.file_ids[pf.rel_path], False)
            for pf in by_kind[FileKind.SURVEY_QUESTIONS]
        )
        if not questions_loaded:  # loud, but the run goes on: people and meetings still load
            self.quarantine(
                QuarantineRule.FILE_MISSING,
                Disposition.WARNED,
                f"kind={FileKind.SURVEY_QUESTIONS.value}",
                rel_path="survey_questions*.csv",
            )
        answers_all_lost = self.n_answer_rows > 0 and self.n_responses == 0

        for pf in files:
            fid = self.file_ids.get(pf.rel_path)
            if fid is None:
                continue
            if self.file_rejected.get(fid):
                status = "quarantined"
            elif self.file_partial.get(fid):
                status = "partial"
            else:
                status = "loaded"
            self.conn.execute("UPDATE raw_files SET status = ? WHERE file_id = ?", (status, fid))

        loaded = self.conn.execute(
            "SELECT COUNT(*) FROM raw_records WHERE status = 'loaded'"
        ).fetchone()[0]
        quarantined = self.conn.execute(
            "SELECT (SELECT COUNT(*) FROM raw_records WHERE status = 'quarantined')"
            " + (SELECT COUNT(*) FROM raw_files WHERE status = 'quarantined')"
        ).fetchone()[0]
        any_rejected_file = any(self.file_rejected.values())
        status = "failed" if failed else "succeeded"
        if status == "succeeded" and (
            any_rejected_file or answers_all_lost or self.answer_text_missing
        ):
            status = "partial"
        self.conn.execute(
            "UPDATE ingest_runs SET status = ?, finished_at = ?, files_seen = ?,"
            " records_loaded = ?, records_quarantined = ? WHERE run_id = ?",
            (status, utc_now_iso(), len(files), loaded, quarantined, self.run_id),
        )
        return IngestSummary(
            status=status,
            run_id=self.run_id,
            files_seen=len(files),
            records_loaded=int(loaded),
            records_quarantined=int(quarantined),
            people=len(self.people),
            responses=self.n_responses,
            meetings=self.n_meetings,
            documents=self.n_docs,
            spans=self.n_spans,
            quarantine_by_rule=dict(self.counts),
            duration_ms=int((time.monotonic() - self.t0) * 1000),
        )


def load_pack(conn: sqlite3.Connection, pack: Path) -> IngestSummary:
    """Load `pack` into an empty database inside one transaction."""
    loader = _Loader(conn, pack)
    try:
        summary = loader.run()
        fingerprint, path_hash = pack_fingerprint(pack)
        for key, value in (("pack_fingerprint", fingerprint), ("pack_path_hash", path_hash)):
            conn.execute(
                "INSERT INTO schema_meta (key, value) VALUES (?, ?)"
                " ON CONFLICT (key) DO UPDATE SET value = excluded.value",
                (key, value),
            )
        conn.commit()
    except BaseException:
        conn.rollback()
        raise
    return summary
