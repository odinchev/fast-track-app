"""A compact stand-in for `python -m src.pipeline ingest`, used by the OFFLINE tier only.

The real pipeline is built in parallel (pipeline-worker) and is not importable from this
branch, and `src.ai` must never import it. The offline gate needs spans in a database, so this
module loads a pack into the schema's raw -> clean -> span tables the way SPEC §4 describes
(span ids per §4.6, phone redaction, rule tags, consent and leadership per D-08/D-13). It is
deliberately small and only as faithful as the offline gate needs; the live gate always uses
the real pipeline. Never import this from src/.
"""

from __future__ import annotations

import csv
import io
import json
import re
import sqlite3
from dataclasses import dataclass
from datetime import date
from pathlib import Path
from typing import Any

from src.contracts import (
    make_file_id,
    make_record_id,
    make_span_id,
    new_opaque_id,
    normalize_key,
    open_db,
    redact_phones,
    rule_tags,
    sha256_text,
    utc_now_iso,
)

_LEADERSHIP_TEAM = re.compile(r"leadership|executive|management|\bslt\b|c-suite", re.IGNORECASE)
_LEADERSHIP_ROLE = re.compile(
    r"\bchief\b|\bc[a-z]o\b|\bvp\b|vice president|\bdirector\b|head of|founder", re.IGNORECASE
)
_EXTERNAL_NAME = re.compile(r"vendor|proposal|offer|supplier|quote", re.IGNORECASE)
_TURN = re.compile(r"^\[(\d{2}:\d{2})\]\s+([^:]+?):\s+(.*)$")
_DATE_TEXT = re.compile(
    r"(\d{1,2})(?:st|nd|rd|th)?(?:\s+of)?\s+([A-Za-z]+),?\s+(\d{4})", re.IGNORECASE
)
_MONTHS = {
    m: i
    for i, m in enumerate(
        [
            "january",
            "february",
            "march",
            "april",
            "may",
            "june",
            "july",
            "august",
            "september",
            "october",
            "november",
            "december",
        ],
        start=1,
    )
}
_YES = {"yes", "y", "true", "1"}
_NO = {"no", "n", "false", "0"}


def _slug(value: str) -> str:
    return re.sub(r"[^a-z0-9_-]+", "-", value.casefold()).strip("-") or "general"


def _read(path: Path) -> str:
    return path.read_bytes().decode("utf-8-sig")


def _rows(text: str) -> list[list[str]]:
    return list(csv.reader(io.StringIO(text, newline="")))


def _non_latin_share(text: str) -> float:
    letters = [c for c in text if c.isalpha()]
    if not letters:
        return 0.0
    return sum(1 for c in letters if not ("a" <= c.casefold() <= "z")) / len(letters)


@dataclass(slots=True)
class _Loader:
    conn: sqlite3.Connection
    run_id: str
    now: str

    def file(self, rel_path: str, kind: str) -> str:
        file_id = make_file_id(rel_path)
        self.conn.execute(
            "INSERT INTO raw_files (file_id, run_id, rel_path, kind, sha256, byte_size, had_bom,"
            " newline, status, received_at) VALUES (?, ?, ?, ?, ?, 0, 0, 'lf', 'loaded', ?)",
            (file_id, self.run_id, rel_path, kind, sha256_text(rel_path), self.now),
        )
        return file_id

    def record(
        self,
        file_id: str,
        ordinal: int,
        locator: str,
        text: str,
        kind: str,
        subject: str | None = None,
        status: str = "loaded",
    ) -> str:
        record_id = make_record_id(file_id, ordinal)
        self.conn.execute(
            "INSERT INTO raw_records (record_id, file_id, ordinal, locator, raw_text, record_kind,"
            " subject_person_id, status) VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
            (record_id, file_id, ordinal, locator, text, kind, subject, status),
        )
        return record_id

    def span(
        self,
        rel_path: str,
        locator: str,
        source_kind: str,
        record_id: str,
        field: str,
        start: int,
        text: str,
        seq: int,
        **columns: Any,
    ) -> None:
        redacted = redact_phones(text)
        span_id = make_span_id(rel_path, locator)
        values: dict[str, Any] = {
            "span_id": span_id,
            "source_kind": source_kind,
            "record_id": record_id,
            "field": field,
            "char_start": start,
            "char_end": start + len(text),
            "text_redacted": redacted,
            "text_sha256": sha256_text(redacted),
            "seq": seq,
            "has_phone": int(redacted != text),
            "trust": "internal",
            "lang": "non_en" if _non_latin_share(redacted) > 0.5 else "en",
            **columns,
        }
        names = ", ".join(values)
        marks = ", ".join("?" for _ in values)
        self.conn.execute(f"INSERT INTO spans ({names}) VALUES ({marks})", tuple(values.values()))  # noqa: S608
        for tag in rule_tags(redacted):
            self.conn.execute(
                "INSERT INTO span_tags (span_id, tag, origin) VALUES (?, ?, 'rule')",
                (span_id, tag.value),
            )


def load_pack(pack: Path, db_path: str | Path = ":memory:") -> sqlite3.Connection:
    """Load `pack` into a fresh database and return the open connection."""
    conn = open_db(db_path)
    run_id = new_opaque_id()
    now = utc_now_iso()
    conn.execute(
        "INSERT INTO ingest_runs (run_id, pack_label, started_at, status)"
        " VALUES (?, ?, ?, 'succeeded')",
        (run_id, pack.name, now),
    )
    ld = _Loader(conn, run_id, now)
    people = _load_people(ld, pack)
    _load_questions(ld, pack)
    _load_answers(ld, pack, people)
    _load_meetings(ld, pack, people)
    _load_docs(ld, pack)
    _load_company(ld, pack)
    conn.commit()
    return conn


# ----------------------------------------------------------------------------- people


def _find(pack: Path, pattern: str) -> list[Path]:
    return sorted(p for p in pack.glob(pattern) if p.is_file())


def _load_people(ld: _Loader, pack: Path) -> dict[str, dict[str, Any]]:
    (path,) = _find(pack, "people*.csv")[:1]
    rel = path.relative_to(pack).as_posix()
    file_id = ld.file(rel, "people")
    rows = _rows(_read(path))
    header = [h.strip() for h in rows[0]]
    ld.record(file_id, 1, "row:1", ",".join(rows[0]), "csv_header", status="structural")
    parsed: list[dict[str, Any]] = []
    seen: set[str] = set()
    for ordinal, row in enumerate(rows[1:], start=2):
        if len(row) != len(header):
            continue
        cells = dict(zip(header, (c.strip() for c in row), strict=True))
        pid, name, role = cells.get("person_id", ""), cells.get("name", ""), cells.get("role", "")
        if not pid or not name or not role or pid in seen:
            continue
        seen.add(pid)
        consent = cells.get("consent_named_quotes", "").casefold()
        parsed.append(
            {
                "person_id": pid,
                "name": name,
                "role": role,
                "team": cells.get("team") or None,
                "manager": cells.get("manager_id") or None,
                "consent": consent in _YES,
                "ordinal": ordinal,
                "raw": ",".join(row),
            }
        )
    any_team_match = any(p["team"] and _LEADERSHIP_TEAM.search(p["team"]) for p in parsed)
    out: dict[str, dict[str, Any]] = {}
    for p in parsed:
        record_id = ld.record(
            file_id, p["ordinal"], f"row:{p['ordinal']}", p["raw"], "csv_row", p["person_id"]
        )
        if any_team_match:
            leadership = bool(p["team"] and _LEADERSHIP_TEAM.search(p["team"]))
        else:
            leadership = bool(_LEADERSHIP_ROLE.search(p["role"]))
        manager = p["manager"] if p["manager"] in seen else None
        ld.conn.execute(
            "INSERT INTO people (person_id, full_name, role, role_key, team, team_key, manager_id,"
            " consent_named_quotes, is_leadership, record_id)"
            " VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
            (
                p["person_id"],
                p["name"],
                p["role"],
                normalize_key(p["role"]),
                p["team"],
                normalize_key(p["team"]) if p["team"] else None,
                manager,
                int(p["consent"]),
                int(leadership),
                record_id,
            ),
        )
        out[p["person_id"]] = {**p, "leadership": leadership}
    return out


# ----------------------------------------------------------------------------- survey


def _load_questions(ld: _Loader, pack: Path) -> None:
    (path,) = _find(pack, "survey_questions*.csv")[:1]
    rel = path.relative_to(pack).as_posix()
    file_id = ld.file(rel, "survey_questions")
    rows = _rows(_read(path))
    ld.record(file_id, 1, "row:1", ",".join(rows[0]), "csv_header", status="structural")
    header = [h.strip() for h in rows[0]]
    seen: set[str] = set()
    for ordinal, row in enumerate(rows[1:], start=2):
        if len(row) != len(header):
            continue
        cells = dict(zip(header, (c.strip() for c in row), strict=True))
        qid, text = cells.get("question_id", ""), cells.get("text", "")
        if not qid or not text or qid in seen:
            continue
        seen.add(qid)
        record_id = ld.record(file_id, ordinal, f"row:{ordinal}", ",".join(row), "csv_row")
        ld.conn.execute(
            "INSERT INTO survey_questions (question_id, text, topic, record_id)"
            " VALUES (?, ?, ?, ?)",
            (qid, text, _slug(cells.get("topic", "")), record_id),
        )
        ld.span(
            rel,
            f"question:{qid}",
            "survey_question",
            record_id,
            "text",
            0,
            text,
            ordinal - 1,
            question_id=qid,
        )


def _load_answers(ld: _Loader, pack: Path, people: dict[str, dict[str, Any]]) -> None:
    (path,) = _find(pack, "survey_answers*.csv")[:1]
    rel = path.relative_to(pack).as_posix()
    file_id = ld.file(rel, "survey_answers")
    rows = _rows(_read(path))
    header = [h.strip() for h in rows[0]]
    ld.record(file_id, 1, "row:1", ",".join(rows[0]), "csv_header", status="structural")
    questions = {r[0] for r in ld.conn.execute("SELECT question_id FROM survey_questions")}
    candidates: dict[tuple[str, str], tuple[str, int, dict[str, str]]] = {}
    seen_ids: set[str] = set()
    for ordinal, row in enumerate(rows[1:], start=2):
        if len(row) != len(header):
            continue
        cells = dict(zip(header, row, strict=True))
        rid, pid, qid = cells["response_id"], cells["person_id"], cells["question_id"]
        score = cells["score"].strip()
        if pid not in people or qid not in questions or rid in seen_ids:
            continue
        if not re.fullmatch(r"\d+", score) or not 1 <= int(score) <= 10:
            continue
        seen_ids.add(rid)
        stamp = cells.get("submitted_at", "")
        key = (pid, qid)
        rank = (stamp if re.match(r"\d{4}-", stamp) else "", ordinal)
        if key not in candidates or rank > (candidates[key][0], candidates[key][1]):
            candidates[key] = (rank[0], ordinal, {**cells, "_row": str(ordinal)})
    for (pid, qid), (_, ordinal, cells) in sorted(candidates.items(), key=lambda kv: kv[1][1]):
        stamp = cells.get("submitted_at", "")
        valid_stamp = stamp if re.match(r"\d{4}-\d{2}-\d{2}", stamp) else None
        text = cells["answer_text"]
        record_id = ld.record(
            file_id, ordinal, f"row:{ordinal}", ",".join(cells.values()), "csv_row", pid
        )
        ld.conn.execute(
            "INSERT INTO survey_responses (response_id, person_id, question_id, score, has_text,"
            " submitted_at, record_id) VALUES (?, ?, ?, ?, ?, ?, ?)",
            (
                cells["response_id"],
                pid,
                qid,
                int(cells["score"]),
                int(bool(text.strip())),
                valid_stamp,
                record_id,
            ),
        )
        if text.strip():
            ld.span(
                rel,
                f"response:{cells['response_id']}",
                "survey_answer",
                record_id,
                "answer_text",
                0,
                text,
                ordinal - 1,
                person_id=pid,
                is_leadership=int(people[pid]["leadership"]),
                response_id=cells["response_id"],
                question_id=qid,
                occurred_at=valid_stamp,
            )


# ----------------------------------------------------------------------------- meetings


def _meeting_date(header_date: str, stem: str) -> str:
    m = _DATE_TEXT.search(header_date)
    if m and m.group(2).casefold() in _MONTHS:
        return date(int(m.group(3)), _MONTHS[m.group(2).casefold()], int(m.group(1))).isoformat()
    return stem[:10]


def _resolve_speaker(
    name: str, people: dict[str, dict[str, Any]], attendees: list[str]
) -> str | None:
    exact = [pid for pid, p in people.items() if p["name"].casefold() == name.casefold()]
    if len(exact) == 1:
        return exact[0]
    pool = [pid for pid in attendees if pid in people] or list(people)
    hits = [
        pid
        for pid in pool
        if name.casefold() in (part.casefold() for part in re.split(r"[\s,]+", people[pid]["name"]))
        or name.casefold() == people[pid]["name"].split()[0].casefold()
    ]
    return hits[0] if len(hits) == 1 else None


def _load_meetings(ld: _Loader, pack: Path, people: dict[str, dict[str, Any]]) -> None:
    for path in _find(pack, "meetings/*.txt"):
        rel = path.relative_to(pack).as_posix()
        lines = _read(path).splitlines()
        head = {k: "" for k in ("MEETING", "DATE", "ATTENDEES")}
        for line in lines[:6]:
            key, _, value = line.partition(":")
            if key in head and not head[key]:
                head[key] = value.strip()
        if not head["MEETING"] or not head["DATE"] or not head["ATTENDEES"]:
            continue
        file_id = ld.file(rel, "meeting")
        meeting_id = _slug(path.stem)
        ld.conn.execute(
            "INSERT INTO meetings (meeting_id, file_id, title, meeting_date) VALUES (?, ?, ?, ?)",
            (meeting_id, file_id, head["MEETING"], _meeting_date(head["DATE"], path.stem)),
        )
        attendees: list[str] = []
        for entry in head["ATTENDEES"].split(";"):
            name = re.sub(r"\(.*?\)", "", entry).strip()
            pid = _resolve_speaker(name, people, [])
            if pid and pid not in attendees:
                attendees.append(pid)
        for ordinal, pid in enumerate(attendees, start=1):
            ld.conn.execute(
                "INSERT INTO meeting_attendees (meeting_id, person_id, ordinal) VALUES (?, ?, ?)",
                (meeting_id, pid, ordinal),
            )
        occurred = _meeting_date(head["DATE"], path.stem)
        seq = 0
        last: tuple[str, str] | None = None
        for line_no, line in enumerate(lines, start=1):
            if line_no <= 3 or not line.strip():
                kind = "meeting_header" if 0 < line_no <= 3 else "blank"
                ld.record(file_id, line_no, f"line:{line_no}", line, kind, status="structural")
                continue
            turn = _TURN.match(line)
            if turn is None and last is None:
                continue
            if turn is not None:
                pid = _resolve_speaker(turn.group(2), people, attendees)
                if pid is None:
                    last = None
                    continue
                time_text, words, kind = turn.group(1), turn.group(3), "meeting_turn"
                start = turn.start(3)
                last = (pid, time_text)
            else:
                assert last is not None
                pid, time_text = last
                words, kind, start = line, "meeting_continuation", 0
            seq += 1
            record_id = ld.record(file_id, line_no, f"line:{line_no}", line, kind, pid)
            ld.span(
                rel,
                f"line:{line_no}",
                "meeting_turn",
                record_id,
                "turn",
                start,
                words,
                seq,
                person_id=pid,
                is_leadership=int(people[pid]["leadership"]),
                meeting_id=meeting_id,
                turn_time=time_text,
                occurred_at=occurred,
            )


# ----------------------------------------------------------------------------- docs, company


def _load_docs(ld: _Loader, pack: Path) -> None:
    for path in _find(pack, "docs/*"):
        if path.suffix.casefold() not in (".md", ".txt"):
            continue
        rel = path.relative_to(pack).as_posix()
        text = _read(path)
        external = bool(_EXTERNAL_NAME.search(path.stem))
        file_id = ld.file(rel, "doc")
        kind = (
            "external"
            if external
            else "strategy"
            if "strategy" in path.stem
            else ("plan" if "plan" in path.stem else "other")
        )
        title = next(
            (ln.lstrip("# ").strip() for ln in text.splitlines() if ln.startswith("#")), path.stem
        )
        doc_id = _slug(path.stem)
        ld.conn.execute(
            "INSERT INTO documents (doc_id, file_id, title, doc_kind, trust)"
            " VALUES (?, ?, ?, ?, ?)",
            (doc_id, file_id, title, kind, "external" if external else "internal"),
        )
        for line_no, line in enumerate(text.splitlines(), start=1):
            if not line.strip():
                ld.record(file_id, line_no, f"line:{line_no}", line, "blank", status="structural")
                continue
            record_id = ld.record(file_id, line_no, f"line:{line_no}", line, "doc_line")
            ld.span(
                rel,
                f"line:{line_no}",
                "doc_line",
                record_id,
                "line",
                0,
                line,
                line_no,
                doc_id=doc_id,
                trust="external" if external else "internal",
            )


def _leaves(value: Any, pointer: str = "") -> list[tuple[str, str]]:
    if isinstance(value, str):
        return [(pointer, value)]
    if isinstance(value, list):
        return [x for i, v in enumerate(value) for x in _leaves(v, f"{pointer}/{i}")]
    if isinstance(value, dict):
        return [x for k, v in value.items() for x in _leaves(v, f"{pointer}/{k}")]
    return []


def _load_company(ld: _Loader, pack: Path) -> None:
    path = pack / "company.json"
    if not path.is_file():
        return
    data = json.loads(_read(path))
    file_id = ld.file("company.json", "company")
    for ordinal, (pointer, text) in enumerate(_leaves(data), start=1):
        record_id = ld.record(
            file_id,
            ordinal,
            f"json:{pointer}",
            text,
            "json_item",
            status="structural" if pointer == "/name" else "loaded",
        )
        if pointer == "/name":
            ld.conn.execute(
                "INSERT INTO company (company_id, name, record_id) VALUES ('company', ?, ?)",
                (text, record_id),
            )
            continue
        ld.span(
            "company.json", f"json:{pointer}", "company_item", record_id, pointer, 0, text, ordinal
        )
