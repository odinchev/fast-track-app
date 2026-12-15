"""Acceptance checks AC-P1..P11 (SPEC section 14) for src/pipeline.

Packs: the committed synthetic `tests/packs/messy` (expectations in messy.EXPECTED.md) and
small packs built in tmp_path by tests/fixtures/builders.py. Everything is invented text. The
real pack is used only by `@pytest.mark.pack` tests, which assert counts and invariants.
"""

from __future__ import annotations

import io
import itertools
import json
import re
import sqlite3
import subprocess
import sys
from collections import Counter
from pathlib import Path
from typing import Any, cast

import pytest

from src.contracts import (
    MAX_JSON_DEPTH,
    MAX_PACK_FILE_BYTES,
    PHONE_REDACTION,
    Disposition,
    QuarantineRule,
    find_phone_spans,
    make_span_id,
    open_db,
    redact_phones,
    sha256_text,
)
from src.pipeline import erase as erase_mod
from src.pipeline.__main__ import main
from src.pipeline.ingest import IngestSummary
from src.pipeline.runner import build_database
from src.pipeline.textio import parse_csv
from tests.fixtures.builders import Files, good_files, write_pack

# ----------------------------------------------------------------------------- helpers


_DB_COUNTER = itertools.count(1)


def build(
    pack: Path, tmp_path: Path, name: str | None = None
) -> tuple[sqlite3.Connection, IngestSummary]:
    db_path = tmp_path / (name or f"t{next(_DB_COUNTER)}.db")
    summary = build_database(pack, db_path)
    return open_db(db_path), summary


@pytest.fixture
def messy(messy_pack_dir: Path, tmp_path: Path) -> sqlite3.Connection:
    conn, summary = build(messy_pack_dir, tmp_path)
    assert summary.status == "partial"
    return conn


def small(
    tmp_path: Path, **changes: str | bytes | None
) -> tuple[sqlite3.Connection, IngestSummary]:
    """Ingest the good pack with per-path overrides (None removes a file; `__` stands for `/`)."""
    files: Files = good_files()
    for key, value in changes.items():
        rel = key.replace("__", "/")
        if value is None:
            files.pop(rel, None)
        else:
            files[rel] = value
    return build(write_pack(tmp_path / "pack", files), tmp_path)


def rules_in(conn: sqlite3.Connection) -> Counter[tuple[str, str]]:
    rows = conn.execute("SELECT rule, disposition FROM quarantine").fetchall()
    return Counter((r["rule"], r["disposition"]) for r in rows)


def rule_rows(conn: sqlite3.Connection, rule: QuarantineRule) -> list[sqlite3.Row]:
    return conn.execute(
        "SELECT q.*, r.raw_text FROM quarantine q LEFT JOIN raw_records r USING (record_id)"
        " WHERE q.rule = ? ORDER BY q.issue_id",
        (rule.value,),
    ).fetchall()


def canonical_text(conn: sqlite3.Connection, span: sqlite3.Row) -> str:
    """The text char_start/char_end index into (SPEC 4.6): a line, a CSV cell or a JSON string."""
    rec = conn.execute(
        "SELECT raw_text, file_id FROM raw_records WHERE record_id = ?", (span["record_id"],)
    ).fetchone()
    if span["field"] in ("turn", "line") or span["field"].startswith("/"):
        return str(rec["raw_text"])
    header = conn.execute(
        "SELECT raw_text FROM raw_records WHERE file_id = ? AND record_kind = 'csv_header'",
        (rec["file_id"],),
    ).fetchone()
    names = [c.strip().casefold() for c in parse_csv(header["raw_text"])[0].values()]
    cells = parse_csv(rec["raw_text"])[0].values()
    return cells[names.index(span["field"])]


def span_by_locator(conn: sqlite3.Connection, rel_path: str, locator: str) -> sqlite3.Row:
    row = conn.execute(
        "SELECT * FROM spans WHERE span_id = ?", (make_span_id(rel_path, locator),)
    ).fetchone()
    assert row is not None
    return cast(sqlite3.Row, row)


def labels(conn: sqlite3.Connection) -> dict[str, str]:
    return {
        r["person_id"]: r["display_label"]
        for r in conn.execute("SELECT person_id, display_label FROM v_people_safe")
    }


# ----------------------------------------------------------------------------- AC-P1


def test_p1_messy_pack_counts(messy: sqlite3.Connection) -> None:
    def one(sql: str) -> int:
        return int(messy.execute(sql).fetchone()[0])

    assert one("SELECT COUNT(*) FROM people") == 23
    assert one("SELECT COUNT(*) FROM survey_questions") == 6
    assert one("SELECT COUNT(*) FROM survey_responses") == 120
    assert one("SELECT COUNT(*) FROM meetings") == 3
    assert one("SELECT COUNT(*) FROM documents") == 3
    assert one("SELECT COUNT(*) FROM company") == 1
    kinds = dict(messy.execute("SELECT source_kind, COUNT(*) FROM spans GROUP BY 1").fetchall())
    assert kinds == {
        "company_item": 8,
        "doc_line": 22,
        "meeting_turn": 28,
        "survey_answer": 40,
        "survey_question": 6,
    }
    files = dict(messy.execute("SELECT rel_path, status FROM raw_files").fetchall())
    assert len(files) == 12
    assert files["docs/logo.svg"] == "quarantined"
    assert files["meetings/2026-03-16-scratch-notes.txt"] == "quarantined"
    run = messy.execute("SELECT * FROM ingest_runs").fetchone()
    assert run["status"] == "partial"
    assert run["files_seen"] == 12
    assert run["pack_label"] == "messy"  # directory name only, never a path
    assert run["derive_status"] == "pending"


def test_p1_rebuild_gives_identical_span_ids(messy_pack_dir: Path, tmp_path: Path) -> None:
    first, _ = build(messy_pack_dir, tmp_path, "a.db")
    second, _ = build(messy_pack_dir, tmp_path, "b.db")
    sql = "SELECT span_id, text_sha256, char_start, char_end FROM spans ORDER BY span_id"
    assert first.execute(sql).fetchall() == second.execute(sql).fetchall()
    ids = [r[0] for r in first.execute("SELECT span_id FROM spans")]
    assert len(ids) == len(set(ids))


def test_p1_span_ids_follow_the_locator_contract(messy: sqlite3.Connection) -> None:
    rel = "survey_answers.csv"
    assert span_by_locator(messy, rel, "response:KR-1044")["source_kind"] == "survey_answer"
    assert span_by_locator(messy, "survey_questions.csv", "question:SQ-3")["field"] == "text"
    assert (
        span_by_locator(messy, "company.json", "json:/strategy/0")["source_kind"] == "company_item"
    )
    turn = span_by_locator(messy, "meetings/2026-01-05-leadership-weekly.txt", "line:5")
    assert turn["source_kind"] == "meeting_turn"
    assert turn["turn_time"] == "09:00"
    assert turn["occurred_at"] == "2026-01-05"
    assert span_by_locator(messy, "docs/q1_plan.md", "line:3")["source_kind"] == "doc_line"


def test_p1_cli_rerun_semantics(
    messy_pack_dir: Path, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    db = tmp_path / "var" / "x.db"
    assert main(["ingest", str(messy_pack_dir), "--db", str(db)]) == 0
    out = json.loads(capsys.readouterr().out)
    assert out["status"] == "partial"
    assert out["people"] == 23

    before = db.read_bytes()
    assert main(["ingest", str(messy_pack_dir), "--db", str(db)]) == 0
    assert json.loads(capsys.readouterr().out)["status"] == "skipped"
    assert db.read_bytes() == before

    other = write_pack(tmp_path / "other", good_files())
    assert main(["ingest", str(other), "--db", str(db)]) == 2
    assert json.loads(capsys.readouterr().out)["error"] == "database_holds_a_different_pack"
    assert db.read_bytes() == before

    assert main(["ingest", str(other), "--db", str(db), "--rebuild"]) == 0
    capsys.readouterr()
    conn = open_db(db)
    assert conn.execute("SELECT COUNT(*) FROM people").fetchone()[0] == 5
    assert not list(db.parent.glob("*.tmp-*"))


def test_p1_changed_file_is_a_different_pack(tmp_path: Path) -> None:
    pack = write_pack(tmp_path / "pack", good_files())
    db = tmp_path / "x.db"
    assert main(["ingest", str(pack), "--db", str(db)]) == 0
    (pack / "docs" / "q1_plan.md").write_text("# Q1 plan\n\nChanged.\n", encoding="utf-8")
    assert main(["ingest", str(pack), "--db", str(db)]) == 2


def test_p1_missing_required_file_fails_the_run(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    files = good_files()
    del files["survey_answers.csv"]
    pack = write_pack(tmp_path / "pack", files)
    db = tmp_path / "x.db"
    assert main(["ingest", str(pack), "--db", str(db)]) == 1
    out = json.loads(capsys.readouterr().out)
    assert out["status"] == "failed"
    assert out["quarantine_by_rule"] == {"file.missing": 1}
    assert not db.exists()  # a failed rebuild never replaces the database


def test_p1_not_a_directory_is_a_usage_error(tmp_path: Path) -> None:
    assert main(["ingest", str(tmp_path / "nope"), "--db", str(tmp_path / "x.db")]) == 2


# ----------------------------------------------------------------------------- AC-P2

EXPECTED_DISPOSITION: dict[QuarantineRule, Disposition] = {
    QuarantineRule.FILE_MISSING: Disposition.REJECTED,
    QuarantineRule.FILE_UNKNOWN: Disposition.REJECTED,
    QuarantineRule.FILE_ENCODING: Disposition.REJECTED,
    QuarantineRule.FILE_EMPTY: Disposition.REJECTED,
    QuarantineRule.FILE_TOO_LARGE: Disposition.REJECTED,
    QuarantineRule.CSV_MALFORMED: Disposition.REJECTED,
    QuarantineRule.CSV_MISSING_COLUMN: Disposition.REJECTED,
    QuarantineRule.CSV_EXTRA_COLUMN: Disposition.WARNED,
    QuarantineRule.CSV_FIELD_COUNT: Disposition.REJECTED,
    QuarantineRule.JSON_INVALID: Disposition.REJECTED,
    QuarantineRule.COMPANY_FIELD: Disposition.WARNED,
    QuarantineRule.PEOPLE_DUPLICATE: Disposition.REJECTED,
    QuarantineRule.PEOPLE_MISSING_FIELD: Disposition.REJECTED,
    QuarantineRule.PEOPLE_CONSENT: Disposition.REPAIRED,
    QuarantineRule.PEOPLE_UNKNOWN_MANAGER: Disposition.REPAIRED,
    QuarantineRule.PEOPLE_NO_TEAM: Disposition.WARNED,
    QuarantineRule.QUESTION_DUPLICATE: Disposition.REJECTED,
    QuarantineRule.QUESTION_MISSING_FIELD: Disposition.REJECTED,
    QuarantineRule.SURVEY_UNKNOWN_PERSON: Disposition.REJECTED,
    QuarantineRule.SURVEY_UNKNOWN_QUESTION: Disposition.REJECTED,
    QuarantineRule.SURVEY_SCORE: Disposition.REJECTED,
    QuarantineRule.SURVEY_TIMESTAMP: Disposition.REPAIRED,
    QuarantineRule.SURVEY_DUPLICATE_ID: Disposition.REJECTED,
    QuarantineRule.SURVEY_SUPERSEDED: Disposition.REJECTED,
    QuarantineRule.MEETING_HEADER: Disposition.REJECTED,
    QuarantineRule.MEETING_DATE: Disposition.REPAIRED,
    QuarantineRule.MEETING_UNKNOWN_ATTENDEE: Disposition.WARNED,
    QuarantineRule.MEETING_UNKNOWN_SPEAKER: Disposition.REJECTED,
    QuarantineRule.MEETING_CONTINUATION: Disposition.WARNED,
    QuarantineRule.MEETING_MALFORMED_LINE: Disposition.REJECTED,
    QuarantineRule.DOC_EMPTY: Disposition.REJECTED,
    QuarantineRule.DOC_EXTERNAL: Disposition.WARNED,
}

# One tiny pack per rule the messy pack does not plant (path -> content overrides).
EXTRA_RULE_PACKS: dict[QuarantineRule, dict[str, str | bytes | None]] = {
    QuarantineRule.FILE_MISSING: {"survey_answers.csv": None},
    QuarantineRule.FILE_ENCODING: {"meetings/2026-02-01-bad.txt": b"MEETING: x\n\xff\xfe\x00bad\n"},
    QuarantineRule.FILE_EMPTY: {"docs/empty.md": b""},
    QuarantineRule.FILE_TOO_LARGE: {"docs/huge.md": b"x" * (MAX_PACK_FILE_BYTES + 1)},
    QuarantineRule.CSV_MALFORMED: {"survey_questions.csv": 'question_id,text\nQ-1,"open\n'},
    QuarantineRule.CSV_MISSING_COLUMN: {"survey_questions_b.csv": "question_id,topic\nQ-9,x\n"},
    QuarantineRule.CSV_EXTRA_COLUMN: {
        "survey_questions.csv": "question_id,text,topic,note\nQ-1,Is it clear?,ownership,x\n"
    },
    QuarantineRule.JSON_INVALID: {"company.json": "{not json"},
    QuarantineRule.COMPANY_FIELD: {"company.json": '{"name": "Example Freight Ltd"}'},
    QuarantineRule.QUESTION_MISSING_FIELD: {
        "survey_questions.csv": "question_id,text,topic\nQ-1,,ownership\nQ-2,Is it clear?,x\n"
    },
    QuarantineRule.SURVEY_DUPLICATE_ID: {
        "survey_answers.csv": (
            "response_id,person_id,question_id,score\nR-1,P-1,Q-1,5\nR-1,P-2,Q-1,6\n"
        )
    },
    QuarantineRule.MEETING_UNKNOWN_ATTENDEE: {
        "meetings/2026-01-05-ops-sync.txt": (
            "MEETING: Ops sync\nDATE: 5 January 2026\nATTENDEES: Alba Rowe (Chief); Zed Nobody (X)\n"  # noqa: E501
            "\n[09:00] Alba Rowe: Hello team.\n"
        )
    },
    QuarantineRule.MEETING_MALFORMED_LINE: {
        "meetings/2026-01-05-ops-sync.txt": (
            "MEETING: Ops sync\nDATE: 5 January 2026\nstray words before the first turn\n"
            "[09:00] Alba Rowe: Hello team.\n"
        )
    },
    QuarantineRule.DOC_EMPTY: {"docs/blank.md": "   \n\n  \n"},
}


def _extra_rules(tmp_path: Path) -> list[tuple[QuarantineRule, sqlite3.Connection]]:
    out: list[tuple[QuarantineRule, sqlite3.Connection]] = []
    for i, (rule, changes) in enumerate(EXTRA_RULE_PACKS.items()):
        files: Files = good_files()
        for rel, value in changes.items():
            if value is None:
                files.pop(rel, None)
            else:
                files[rel] = value
        pack = write_pack(tmp_path / f"pack{i}", files)
        conn, _ = build(pack, tmp_path, f"x{i}.db")
        out.append((rule, conn))
    return out


def test_p2_every_rule_has_a_case_with_the_right_disposition(
    messy: sqlite3.Connection, tmp_path: Path
) -> None:
    assert set(EXPECTED_DISPOSITION) == set(QuarantineRule)
    seen: dict[str, set[str]] = {}
    for rule, disposition in rules_in(messy):
        seen.setdefault(rule, set()).add(disposition)
    for rule, conn in _extra_rules(tmp_path):
        assert rule.value in {r for r, _ in rules_in(conn)}, rule
        for r, disposition in rules_in(conn):
            seen.setdefault(r, set()).add(disposition)
    for rule in QuarantineRule:
        assert seen.get(rule.value) == {EXPECTED_DISPOSITION[rule].value}, rule


def test_p2_messy_pack_matches_the_expected_file(messy: sqlite3.Connection) -> None:
    got = rules_in(messy)
    expected = {
        ("people.duplicate_id", "rejected"): 1,
        ("people.missing_field", "rejected"): 1,
        ("people.unknown_manager", "repaired"): 1,
        ("csv.field_count", "rejected"): 2,
        ("people.consent_value", "repaired"): 3,
        ("people.no_team", "warned"): 1,
        ("questions.duplicate_id", "rejected"): 1,
        ("survey.unknown_person", "rejected"): 1,
        ("survey.unknown_question", "rejected"): 1,
        ("survey.score", "rejected"): 4,
        ("survey.superseded", "rejected"): 1,
        ("survey.timestamp", "repaired"): 1,
        ("meeting.header", "rejected"): 1,
        ("meeting.date", "repaired"): 1,
        ("meeting.unknown_speaker", "rejected"): 1,
        ("meeting.continuation", "warned"): 1,
        ("file.unknown_kind", "rejected"): 1,
        ("doc.external", "warned"): 1,
    }
    assert dict(got) == expected


def test_p2_quarantined_rows_point_at_the_planted_records(messy: sqlite3.Connection) -> None:
    def raw_of(rule: QuarantineRule) -> list[str]:
        return [r["raw_text"] for r in rule_rows(messy, rule)]

    assert any(t.startswith("K-26,") for t in raw_of(QuarantineRule.CSV_FIELD_COUNT))
    assert any(t.startswith("K-25,") for t in raw_of(QuarantineRule.CSV_FIELD_COUNT))
    assert raw_of(QuarantineRule.PEOPLE_MISSING_FIELD)[0].startswith("K-23,")
    assert raw_of(QuarantineRule.PEOPLE_DUPLICATE)[0].startswith("K-09,")
    assert raw_of(QuarantineRule.PEOPLE_UNKNOWN_MANAGER)[0].startswith("K-24,")
    assert raw_of(QuarantineRule.SURVEY_UNKNOWN_PERSON)[0].startswith("KR-2001,")
    assert raw_of(QuarantineRule.SURVEY_UNKNOWN_QUESTION)[0].startswith("KR-2002,")
    scores = sorted(t.split(",")[0] for t in raw_of(QuarantineRule.SURVEY_SCORE))
    assert scores == ["KR-2003", "KR-2004", "KR-2005", "KR-2007"]
    assert raw_of(QuarantineRule.SURVEY_TIMESTAMP)[0].startswith("KR-2008,")
    assert raw_of(QuarantineRule.QUESTION_DUPLICATE)[0].startswith("SQ-2,")
    unknown = rule_rows(messy, QuarantineRule.MEETING_UNKNOWN_SPEAKER)[0]
    assert unknown["rel_path"] == "meetings/2026-02-02-operations-review.txt"
    assert unknown["locator"] == "line:13"
    assert rule_rows(messy, QuarantineRule.FILE_UNKNOWN)[0]["rel_path"] == "docs/logo.svg"
    header = rule_rows(messy, QuarantineRule.MEETING_HEADER)[0]
    assert header["rel_path"] == "meetings/2026-03-16-scratch-notes.txt"
    assert header["record_id"] is None


def test_p2_reasons_hold_only_codes_and_counts(messy: sqlite3.Connection, tmp_path: Path) -> None:
    conns = [messy, *(c for _, c in _extra_rules(tmp_path))]
    allowed = re.compile(r"^[A-Za-z0-9_ =,.\-]+$")
    for conn in conns:
        values: set[str] = set()
        for r in conn.execute("SELECT full_name FROM people"):
            values.add(r[0].casefold())
            values.update(w.casefold() for w in r[0].split() if len(w) >= 4)
        for r in conn.execute("SELECT text_redacted FROM spans"):
            values.add(r[0].casefold()[:20])
        for row in conn.execute("SELECT rule, reason, locator FROM quarantine"):
            reason = row["reason"]
            assert allowed.match(reason), row["rule"]
            assert len(reason) <= 60
            assert not any(v and v in reason for v in values), row["rule"]
            if row["locator"]:
                assert re.fullmatch(r"(row|line):\d+|json:/[^ ]*", row["locator"])


def test_p2_rejected_records_keep_a_raw_row_and_no_clean_row(messy: sqlite3.Connection) -> None:
    q = messy.execute(
        "SELECT COUNT(*) FROM raw_records WHERE status = 'quarantined' AND record_id IN"
        " (SELECT record_id FROM quarantine WHERE disposition = 'rejected')"
    ).fetchone()[0]
    assert q == 13
    # K-23 and the second K-09 row never reached the people table
    assert messy.execute("SELECT COUNT(*) FROM people WHERE person_id = 'K-23'").fetchone()[0] == 0
    assert messy.execute("SELECT COUNT(*) FROM people WHERE person_id = 'K-09'").fetchone()[0] == 1
    assert (
        messy.execute(
            "SELECT COUNT(*) FROM survey_responses WHERE response_id = 'KR-2003'"
        ).fetchone()[0]
        == 0
    )


def test_p2_superseded_keeps_the_latest_answer(messy: sqlite3.Connection) -> None:
    rows = messy.execute(
        "SELECT response_id, submitted_at FROM survey_responses"
        " WHERE person_id = 'K-07' AND question_id = 'SQ-1'"
    ).fetchall()
    assert len(rows) == 1
    old = rule_rows(messy, QuarantineRule.SURVEY_SUPERSEDED)[0]
    assert old["raw_text"].split(",")[0] != rows[0]["response_id"]
    assert old["raw_text"].split(",")[0].startswith("KR-")


def test_p2_superseded_tie_goes_to_the_later_row(tmp_path: Path) -> None:
    answers = (
        "response_id,person_id,question_id,score,answer_text,submitted_at\n"
        "R-1,P-2,Q-1,3,first,2026-01-10T09:00:00Z\n"
        "R-2,P-2,Q-1,7,second,2026-01-10T09:00:00Z\n"
        "R-3,P-3,Q-1,4,late,2026-01-12T09:00:00Z\n"
        "R-4,P-3,Q-1,5,early,2026-01-11T09:00:00Z\n"
    )
    conn, _ = small(tmp_path, **{"survey_answers.csv": answers})
    kept = {r[0] for r in conn.execute("SELECT response_id FROM survey_responses")}
    assert kept == {"R-2", "R-3"}


def test_p2_empty_and_unknown_inputs_do_not_crash(tmp_path: Path) -> None:
    files = good_files()
    files["notes.bin"] = b"\x00\x01\x02"
    files["docs/readme.docx"] = b"PK"
    files[".hidden"] = b"x"
    conn, summary = build(write_pack(tmp_path / "pack", files), tmp_path)
    assert summary.status == "partial"
    assert rules_in(conn)[("file.unknown_kind", "rejected")] == 2  # hidden files are ignored


def test_p2_header_sniffing_finds_misnamed_csv(tmp_path: Path) -> None:
    files = good_files()
    files["roster_2026.csv"] = files.pop("people.csv")
    conn, summary = build(write_pack(tmp_path / "pack", files), tmp_path)
    assert summary.people == 5
    assert (
        conn.execute("SELECT kind FROM raw_files WHERE rel_path = 'roster_2026.csv'").fetchone()[0]
        == "people"
    )


# ----------------------------------------------------------------------------- AC-P3


def test_p3_bom_and_crlf_are_recorded_and_stripped(messy: sqlite3.Connection) -> None:
    files = {r["rel_path"]: r for r in messy.execute("SELECT * FROM raw_files")}
    assert files["people.csv"]["had_bom"] == 1
    assert files["people.csv"]["newline"] == "lf"
    assert files["survey_answers.csv"]["newline"] == "crlf"
    assert files["meetings/2026-02-02-operations-review.txt"]["newline"] == "crlf"
    assert files["meetings/2026-03-02-leadership-weekly.txt"]["had_bom"] == 1
    assert files["company.json"]["had_bom"] == 0
    first = messy.execute(
        "SELECT raw_text FROM raw_records WHERE file_id = ? AND ordinal = 1",
        (files["people.csv"]["file_id"],),
    ).fetchone()[0]
    assert first.startswith("person_id,")  # BOM gone, header intact
    # sha256 is of the bytes as received
    pack_bytes = (Path(__file__).parent / "packs" / "messy" / "people.csv").read_bytes()
    import hashlib

    assert files["people.csv"]["sha256"] == hashlib.sha256(pack_bytes).hexdigest()
    assert files["people.csv"]["byte_size"] == len(pack_bytes)


def test_p3_no_record_text_holds_a_terminator(messy: sqlite3.Connection) -> None:
    for r in messy.execute(
        "SELECT raw_text, record_kind, line_start, line_end FROM raw_records"
        " WHERE record_kind != 'csv_row' AND record_kind != 'csv_header'"
    ):
        assert "\n" not in r["raw_text"]
        assert "\r" not in r["raw_text"]
        assert r["line_start"] == r["line_end"] or r["line_start"] is None


def test_p3_quoted_newline_record_spans_two_lines(messy: sqlite3.Connection) -> None:
    rec = messy.execute(
        "SELECT * FROM raw_records WHERE raw_text LIKE 'KR-1084,%' AND record_kind = 'csv_row'"
    ).fetchone()
    assert rec["line_end"] == rec["line_start"] + 1
    assert "\r\n" in rec["raw_text"]  # kept exactly as received inside the quoted cell
    assert rec["raw_text"].count("\n") == 1
    span = span_by_locator(messy, "survey_answers.csv", "response:KR-1084")
    cell = canonical_text(messy, span)
    assert "\r\n" in cell
    assert span["text_redacted"] == cell
    assert '"we will fix it next quarter"' in cell  # doubled quotes decoded
    assert span["char_start"] == 0
    assert span["char_end"] == len(cell)


def test_p3_physical_line_numbers_follow_terminators(messy: sqlite3.Connection) -> None:
    after = messy.execute(
        "SELECT line_start FROM raw_records WHERE raw_text LIKE 'KR-1085,%'"
    ).fetchone()
    before = messy.execute(
        "SELECT line_start, line_end FROM raw_records WHERE raw_text LIKE 'KR-1084,%'"
    ).fetchone()
    assert after["line_start"] == before["line_end"] + 1


def test_p3_doubled_quotes_and_embedded_commas(tmp_path: Path) -> None:
    answers = (
        "response_id,person_id,question_id,score,answer_text\n"
        'R-1,P-2,Q-1,3,"She said ""later"", then left, again"\n'
        'R-2,P-3,Q-1,4,"two\nlines\nhere"\n'
    )
    conn, _ = small(tmp_path, **{"survey_answers.csv": answers})
    s1 = span_by_locator(conn, "survey_answers.csv", "response:R-1")
    assert s1["text_redacted"] == 'She said "later", then left, again'
    s2 = span_by_locator(conn, "survey_answers.csv", "response:R-2")
    assert s2["text_redacted"] == "two\nlines\nhere"
    rec = conn.execute(
        "SELECT * FROM raw_records WHERE record_id = ?", (s2["record_id"],)
    ).fetchone()
    assert rec["line_end"] - rec["line_start"] == 2


def test_p3_cr_only_newlines(tmp_path: Path) -> None:
    answers = (
        "response_id,person_id,question_id,score,answer_text\r"
        "R-1,P-2,Q-1,3,first answer\r"
        "R-2,P-3,Q-1,4,second answer\r"
    )
    conn, _ = small(tmp_path, **{"survey_answers.csv": answers})
    assert (
        conn.execute(
            "SELECT newline FROM raw_files WHERE rel_path = 'survey_answers.csv'"
        ).fetchone()[0]
        == "cr"
    )
    assert conn.execute("SELECT COUNT(*) FROM survey_responses").fetchone()[0] == 2
    rec = conn.execute("SELECT * FROM raw_records WHERE raw_text LIKE 'R-2,%'").fetchone()
    assert rec["line_start"] == 3
    assert "\r" not in rec["raw_text"]


def test_p3_mixed_newlines(tmp_path: Path) -> None:
    people = good_files()["people.csv"]
    assert isinstance(people, str)
    mixed = people.replace("\n", "\r\n", 2)
    conn, _ = small(tmp_path, **{"people.csv": mixed})
    assert (
        conn.execute("SELECT newline FROM raw_files WHERE rel_path = 'people.csv'").fetchone()[0]
        == "mixed"
    )
    assert conn.execute("SELECT COUNT(*) FROM people").fetchone()[0] == 5


def test_p3_final_line_without_terminator_and_blank_lines(tmp_path: Path) -> None:
    answers = (
        "response_id,person_id,question_id,score,answer_text\n"
        "R-1,P-2,Q-1,3,first\n"
        "\n"
        "R-2,P-3,Q-1,4,last without newline"
    )
    conn, _ = small(tmp_path, **{"survey_answers.csv": answers})
    assert conn.execute("SELECT COUNT(*) FROM survey_responses").fetchone()[0] == 2
    kinds = [
        r[0]
        for r in conn.execute(
            "SELECT status FROM raw_records WHERE raw_text = '' AND record_kind = 'blank'"
            " AND file_id = (SELECT file_id FROM raw_files WHERE rel_path = 'survey_answers.csv')"
        )
    ]
    assert kinds == ["structural"]


def test_p3_extra_column_is_warned_and_ignored(tmp_path: Path) -> None:
    people = (
        "person_id,name,role,team,nickname\n"
        "P-1,Alba Rowe,Chief Executive,Leadership,Al\n"
        "P-2,Bram Tully,Courier,Ops,Bee\n"
    )
    conn, _ = small(tmp_path, **{"people.csv": people})
    assert conn.execute("SELECT COUNT(*) FROM people").fetchone()[0] == 2
    row = rule_rows(conn, QuarantineRule.CSV_EXTRA_COLUMN)[0]
    assert row["disposition"] == "warned"
    assert row["record_id"] is None
    assert "nickname" not in row["reason"]
    # no consent column: everyone is treated as not consenting, one repair row per person
    assert (
        conn.execute("SELECT COUNT(*) FROM people WHERE consent_named_quotes = 1").fetchone()[0]
        == 0
    )
    assert len(rule_rows(conn, QuarantineRule.PEOPLE_CONSENT)) == 2


def test_p3_missing_required_column_rejects_the_file(tmp_path: Path) -> None:
    conn, summary = small(tmp_path, **{"survey_questions_b.csv": "question_id,topic\nQ-9,x\n"})
    row = rule_rows(conn, QuarantineRule.CSV_MISSING_COLUMN)[0]
    assert row["reason"] == "missing=text"
    assert (
        conn.execute(
            "SELECT status FROM raw_files WHERE rel_path = 'survey_questions_b.csv'"
        ).fetchone()[0]
        == "quarantined"
    )
    assert (
        conn.execute(
            "SELECT COUNT(*) FROM raw_records WHERE file_id = (SELECT file_id FROM raw_files"
            " WHERE rel_path = 'survey_questions_b.csv')"
        ).fetchone()[0]
        == 0
    )
    assert summary.status == "partial"


def test_p3_missing_required_column_in_people_fails_the_run(tmp_path: Path) -> None:
    _, summary = small(tmp_path, **{"people.csv": "person_id,name\nP-1,Alba Rowe\n"})
    assert summary.status == "failed"


def test_p3_field_count_rejects_only_that_row(messy: sqlite3.Connection) -> None:
    rows = rule_rows(messy, QuarantineRule.CSV_FIELD_COUNT)
    assert {r["reason"] for r in rows} == {"fields=7 expected=6", "fields=5 expected=6"}
    assert all(r["rel_path"] == "people.csv" and r["disposition"] == "rejected" for r in rows)
    assert messy.execute("SELECT COUNT(*) FROM people").fetchone()[0] == 23


def test_p3_unterminated_quote_rejects_the_file(tmp_path: Path) -> None:
    conn, _ = small(tmp_path, **{"survey_questions.csv": 'question_id,text\nQ-1,"open\n'})
    assert [r["reason"] for r in rule_rows(conn, QuarantineRule.CSV_MALFORMED)] == [
        "unterminated_quote=1"
    ]
    assert conn.execute("SELECT COUNT(*) FROM survey_questions").fetchone()[0] == 0


def test_p3_non_utf8_file_is_quarantined_whole(tmp_path: Path) -> None:
    conn, summary = small(
        tmp_path,
        **{
            "meetings/2026-02-01-bad.txt": b"MEETING: bad\nDATE: 1 February 2026\n[09:00] A: caf\xe9\n"  # noqa: E501
        },
    )
    row = rule_rows(conn, QuarantineRule.FILE_ENCODING)[0]
    assert row["disposition"] == "rejected"
    assert row["rel_path"] == "meetings/2026-02-01-bad.txt"
    assert summary.status == "partial"
    assert conn.execute("SELECT COUNT(*) FROM meetings").fetchone()[0] == 1


def test_p3_utf16_is_not_guessed(tmp_path: Path) -> None:
    conn, _ = small(tmp_path, **{"docs/utf16.md": "# Title\n".encode("utf-16")})
    assert len(rule_rows(conn, QuarantineRule.FILE_ENCODING)) == 1


def test_p3_invalid_and_odd_json(tmp_path: Path) -> None:
    conn, _ = small(tmp_path, **{"company.json": '["not", "an", "object"]'})
    assert len(rule_rows(conn, QuarantineRule.JSON_INVALID)) == 1
    conn2, _ = small(tmp_path / "b", **{"company.json": '{"name": "X Ltd", "strategy": "text"}'})
    fields = {r["reason"] for r in rule_rows(conn2, QuarantineRule.COMPANY_FIELD)}
    assert fields == {"field=meeting_rhythm state=missing", "field=strategy state=invalid"}


def test_p3_company_json_one_record_per_string_leaf(messy: sqlite3.Connection) -> None:
    rows = messy.execute(
        "SELECT locator, record_kind, status FROM raw_records WHERE file_id ="
        " (SELECT file_id FROM raw_files WHERE rel_path = 'company.json') ORDER BY ordinal"
    ).fetchall()
    assert [r["locator"] for r in rows] == [
        "json:/name",
        "json:/meeting_rhythm/0",
        "json:/meeting_rhythm/1",
        "json:/meeting_rhythm/2",
        "json:/strategy/0",
        "json:/strategy/1",
        "json:/strategy/2",
        "json:/strategy/3",
        "json:/strategy/4",
    ]
    assert rows[0]["status"] == "structural"
    assert messy.execute("SELECT name FROM company").fetchone()[0] == "Kestrel Parcel Ltd"
    assert all(r["record_kind"] == "json_item" for r in rows)


def test_p3_question_topic_defaults_to_general(messy: sqlite3.Connection) -> None:
    assert (
        messy.execute("SELECT topic FROM survey_questions WHERE question_id = 'SQ-6'").fetchone()[0]
        == "general"
    )
    assert (
        messy.execute("SELECT text FROM survey_questions WHERE question_id = 'SQ-2'")
        .fetchone()[0]
        .startswith("How manageable")
    )


def test_p3_timestamps_and_scores(messy: sqlite3.Connection) -> None:
    row = messy.execute("SELECT * FROM survey_responses WHERE response_id = 'KR-2008'").fetchone()
    assert row["submitted_at"] is None
    assert row["score"] == 6
    ok = messy.execute(
        "SELECT submitted_at FROM survey_responses WHERE response_id = 'KR-1001'"
    ).fetchone()
    assert ok[0] == "2026-02-02T09:07:00Z"
    low, high = messy.execute("SELECT MIN(score), MAX(score) FROM survey_responses").fetchone()
    assert 1 <= low <= high <= 10


def test_p3_answer_without_response_id_column(tmp_path: Path) -> None:
    answers = "person_id,question_id,score,answer_text\nP-2,Q-1,3,No ids in this file.\n"
    conn, _ = small(tmp_path, **{"survey_answers.csv": answers})
    resp = conn.execute("SELECT response_id FROM survey_responses").fetchone()[0]
    assert resp.startswith("F-")
    span = conn.execute("SELECT span_id FROM spans WHERE source_kind = 'survey_answer'").fetchone()
    assert span[0] == make_span_id("survey_answers.csv", "line:2")


def test_p3_has_text_follows_the_answer_cell(messy: sqlite3.Connection) -> None:
    assert (
        messy.execute(
            "SELECT has_text FROM survey_responses WHERE response_id = 'KR-1003'"
        ).fetchone()[0]
        == 0
    )
    assert (
        messy.execute(
            "SELECT has_text FROM survey_responses WHERE response_id = 'KR-1002'"
        ).fetchone()[0]
        == 1
    )
    n = messy.execute("SELECT COUNT(*) FROM spans WHERE source_kind = 'survey_answer'").fetchone()[
        0
    ]
    assert (
        n == messy.execute("SELECT COUNT(*) FROM survey_responses WHERE has_text = 1").fetchone()[0]
    )


# ----------------------------------------------------------------------------- AC-P4

MEETING_1 = "meetings/2026-01-05-leadership-weekly.txt"


def test_p4_header_and_attendees(messy: sqlite3.Connection) -> None:
    m = messy.execute(
        "SELECT * FROM meetings WHERE meeting_id = '2026-01-05-leadership-weekly'"
    ).fetchone()
    assert (m["title"], m["meeting_date"]) == ("Leadership weekly", "2026-01-05")
    attendees = messy.execute(
        "SELECT person_id FROM meeting_attendees WHERE meeting_id = ? ORDER BY ordinal",
        (m["meeting_id"],),
    ).fetchall()
    assert [a[0] for a in attendees] == ["K-01", "K-02", "K-03", "K-04", "K-05"]
    kinds = [
        r[0]
        for r in messy.execute(
            "SELECT record_kind FROM raw_records WHERE file_id = ? ORDER BY ordinal",
            (m["file_id"],),
        )
    ]
    assert kinds[:5] == ["meeting_header"] * 3 + ["blank", "meeting_turn"]
    assert m["header_record_id"] is not None


def test_p4_date_formats_and_filename_fallback(messy: sqlite3.Connection) -> None:
    dates = dict(messy.execute("SELECT meeting_id, meeting_date FROM meetings").fetchall())
    assert dates["2026-02-02-operations-review"] == "2026-02-02"
    assert (
        dates["2026-03-02-leadership-weekly"] == "2026-03-02"
    )  # header unparseable, filename used
    row = rule_rows(messy, QuarantineRule.MEETING_DATE)[0]
    assert row["rel_path"] == "meetings/2026-03-02-leadership-weekly.txt"
    assert row["disposition"] == "repaired"


def test_p4_duplicate_times_are_legal_and_ids_use_lines(messy: sqlite3.Connection) -> None:
    rows = messy.execute(
        "SELECT span_id, turn_time, seq FROM spans WHERE meeting_id = '2026-01-05-leadership-weekly'"  # noqa: E501
        " AND turn_time = '09:04' ORDER BY seq"
    ).fetchall()
    assert len(rows) == 2
    assert rows[0]["span_id"] != rows[1]["span_id"]
    assert rows[0]["seq"] < rows[1]["seq"]


def test_p4_first_name_resolution(messy: sqlite3.Connection) -> None:
    pid = messy.execute(
        "SELECT person_id FROM spans WHERE meeting_id = '2026-01-05-leadership-weekly' AND turn_time = '09:04'"  # noqa: E501
        " ORDER BY seq"
    ).fetchall()
    assert [p[0] for p in pid] == ["K-03", "K-02"]  # the second is `Raj:`, unique among attendees
    rec = messy.execute(
        "SELECT subject_person_id FROM raw_records WHERE raw_text LIKE '[09:04] Raj:%'"
    ).fetchone()
    assert rec[0] == "K-02"


def test_p4_continuation_becomes_a_span_of_the_previous_speaker(messy: sqlite3.Connection) -> None:
    row = rule_rows(messy, QuarantineRule.MEETING_CONTINUATION)[0]
    assert row["disposition"] == "warned"
    span = span_by_locator(messy, MEETING_1, "line:" + row["locator"].split(":")[1])
    previous = span_by_locator(messy, MEETING_1, f"line:{int(row['locator'].split(':')[1]) - 1}")
    assert span["person_id"] == previous["person_id"] == "K-04"
    assert span["field"] == "line"
    assert span["seq"] == previous["seq"] + 1
    assert span["text_redacted"].startswith("Everyone gets hands-on training")
    rec = messy.execute(
        "SELECT record_kind, subject_person_id FROM raw_records WHERE record_id = ?",
        (span["record_id"],),
    ).fetchone()
    assert (rec["record_kind"], rec["subject_person_id"]) == ("meeting_continuation", "K-04")


def test_p4_unknown_speaker_turn_is_rejected_with_a_hint(messy: sqlite3.Connection) -> None:
    row = rule_rows(messy, QuarantineRule.MEETING_UNKNOWN_SPEAKER)[0]
    rec = messy.execute(
        "SELECT * FROM raw_records WHERE record_id = ?", (row["record_id"],)
    ).fetchone()
    assert rec["status"] == "quarantined"
    assert rec["subject_person_id"] is None
    assert (
        rec["subject_hint"] == "Sam Ortega"
    )  # erasure matching only; never in a quarantine reason
    assert (
        messy.execute(
            "SELECT COUNT(*) FROM spans WHERE record_id = ?", (rec["record_id"],)
        ).fetchone()[0]
        == 0
    )
    assert "Ortega" not in row["reason"]


def test_p4_speaker_not_attendee_but_unique_in_people(tmp_path: Path) -> None:
    meeting = (
        "MEETING: Ops sync\nDATE: 5 January 2026\nATTENDEES: Alba Rowe (Chief Executive)\n\n"
        "[09:00] Cleo Ward: I was not on the list.\n"
    )
    conn, _ = small(tmp_path, **{"meetings/2026-01-05-ops-sync.txt": meeting})
    assert (
        conn.execute("SELECT person_id FROM spans WHERE meeting_id IS NOT NULL").fetchone()[0]
        == "P-3"
    )


def test_p4_ambiguous_first_name_is_unknown(tmp_path: Path) -> None:
    people = good_files()["people.csv"]
    assert isinstance(people, str)
    people += "P-6,Bram Okoro,Courier,Ops,P-1,yes\n"
    meeting = (
        "MEETING: Ops sync\nDATE: 5 January 2026\n"
        "ATTENDEES: Bram Tully (Courier); Bram Okoro (Courier)\n\n[09:00] Bram: Which Bram am I?\n"
    )
    conn, _ = small(tmp_path, **{"people.csv": people, "meetings/2026-01-05-ops-sync.txt": meeting})
    assert len(rule_rows(conn, QuarantineRule.MEETING_UNKNOWN_SPEAKER)) == 1
    assert (
        conn.execute("SELECT COUNT(*) FROM spans WHERE meeting_id IS NOT NULL").fetchone()[0] == 0
    )


def test_p4_unknown_attendee_warns_without_linking(tmp_path: Path) -> None:
    conn, _ = small(tmp_path, **EXTRA_RULE_PACKS[QuarantineRule.MEETING_UNKNOWN_ATTENDEE])
    row = rule_rows(conn, QuarantineRule.MEETING_UNKNOWN_ATTENDEE)[0]
    assert row["reason"] == "attendee_index=2 matches=0"
    assert conn.execute("SELECT COUNT(*) FROM meeting_attendees").fetchone()[0] == 1


def test_p4_headerless_file_is_rejected_whole(messy: sqlite3.Connection) -> None:
    f = messy.execute("SELECT * FROM raw_files WHERE rel_path LIKE '%scratch-notes%'").fetchone()
    assert f["status"] == "quarantined"
    assert (
        messy.execute(
            "SELECT COUNT(*) FROM raw_records WHERE file_id = ?", (f["file_id"],)
        ).fetchone()[0]
        == 0
    )
    assert (
        messy.execute(
            "SELECT COUNT(*) FROM meetings WHERE file_id = ?", (f["file_id"],)
        ).fetchone()[0]
        == 0
    )


def test_p4_header_without_a_usable_date(tmp_path: Path) -> None:
    meeting = "MEETING: Ops sync\nDATE: sometime\n\n[09:00] Alba Rowe: Hello there.\n"
    conn, _ = small(tmp_path, **{"meetings/ops-sync.txt": meeting})
    row = rule_rows(conn, QuarantineRule.MEETING_HEADER)[0]
    assert row["reason"] == "unusable=DATE"


def test_p4_meeting_with_only_a_title_and_dated_filename(tmp_path: Path) -> None:
    meeting = "MEETING: Ops sync\n\n[09:00] Alba Rowe: Hello there.\n"
    conn, _ = small(tmp_path, **{"meetings/2026-04-01-ops.txt": meeting})
    assert (
        conn.execute(
            "SELECT meeting_date FROM meetings WHERE meeting_id = '2026-04-01-ops'"
        ).fetchone()[0]
        == "2026-04-01"
    )
    assert any(
        r["reason"] == "missing=DATE source=filename"
        for r in rule_rows(conn, QuarantineRule.MEETING_DATE)
    )


def test_p4_turn_span_offsets_cover_only_the_words(messy: sqlite3.Connection) -> None:
    span = span_by_locator(messy, MEETING_1, "line:5")
    raw = canonical_text(messy, span)
    assert raw.startswith("[09:00] Dana Whitlock: ")
    assert raw[span["char_start"] : span["char_end"]] == span["text_redacted"]
    assert span["text_redacted"].startswith("Happy new year.")
    assert span["char_start"] == len("[09:00] Dana Whitlock: ")


def test_p4_crlf_meeting_offsets(messy: sqlite3.Connection) -> None:
    span = span_by_locator(messy, "meetings/2026-02-02-operations-review.txt", "line:5")
    raw = canonical_text(messy, span)
    assert "\r" not in raw
    assert raw[span["char_start"] : span["char_end"]] == span["text_redacted"]


# ----------------------------------------------------------------------------- docs and trust


def test_docs_external_trust_and_injection_tag(messy: sqlite3.Connection) -> None:
    docs = {r["doc_id"]: r for r in messy.execute("SELECT * FROM documents")}
    assert docs["vendor_offer"]["trust"] == "external"
    assert docs["vendor_offer"]["doc_kind"] == "external"
    assert docs["q1_plan"]["trust"] == "internal"
    assert docs["strategy"]["doc_kind"] == "strategy"
    assert docs["q1_plan"]["title"] == "Q1 plan"
    spans = messy.execute(
        "SELECT span_id, trust, is_leadership, person_id FROM spans WHERE doc_id = 'vendor_offer'"
    ).fetchall()
    assert spans
    assert all(s["trust"] == "external" and s["is_leadership"] == 0 for s in spans)
    line8 = span_by_locator(messy, "docs/vendor_offer.md", "line:8")
    tags = {
        r[0]
        for r in messy.execute(
            "SELECT tag FROM span_tags WHERE span_id = ? AND origin = 'rule'", (line8["span_id"],)
        )
    }
    assert tags == {"injection_suspect"}
    others = messy.execute(
        "SELECT COUNT(*) FROM span_tags t JOIN spans s USING (span_id) WHERE s.doc_id = 'vendor_offer'"  # noqa: E501
    ).fetchone()[0]
    assert others == 1
    assert rule_rows(messy, QuarantineRule.DOC_EXTERNAL)[0]["reason"] == "trust=external"


def test_docs_blank_lines_are_structural_and_every_other_line_is_a_span(
    messy: sqlite3.Connection,
) -> None:
    rows = messy.execute(
        "SELECT record_kind, status, ordinal, locator FROM raw_records WHERE file_id ="
        " (SELECT file_id FROM raw_files WHERE rel_path = 'docs/q1_plan.md') ORDER BY ordinal"
    ).fetchall()
    for r in rows:
        assert r["locator"] == f"line:{r['ordinal']}"
        assert (r["record_kind"], r["status"]) in (("blank", "structural"), ("doc_line", "loaded"))
    spans = messy.execute("SELECT COUNT(*) FROM spans WHERE doc_id = 'q1_plan'").fetchone()[0]
    assert spans == sum(1 for r in rows if r["record_kind"] == "doc_line")


# ----------------------------------------------------------------------------- AC-P5


def _all_spans_exact(conn: sqlite3.Connection) -> int:
    n = 0
    for span in conn.execute("SELECT * FROM spans").fetchall():
        canonical = canonical_text(conn, span)
        piece = canonical[span["char_start"] : span["char_end"]]
        assert piece, span["span_id"]
        assert redact_phones(piece) == span["text_redacted"], span["span_id"]
        assert sha256_text(span["text_redacted"]) == span["text_sha256"]
        assert span["has_phone"] == int(piece != span["text_redacted"])
        assert piece == piece.strip() or span["source_kind"] == "doc_line"
        n += 1
    return n


def test_p5_every_span_is_an_exact_redacted_slice(messy: sqlite3.Connection) -> None:
    assert _all_spans_exact(messy) == 104


def test_p5_offsets_are_code_points_not_bytes(tmp_path: Path) -> None:
    answers = (
        "response_id,person_id,question_id,score,answer_text\n"
        'R-1,P-2,Q-1,3,"  Ünïcode ✓ 😀 text, call 07700 900123 now  "\n'
    )
    conn, _ = small(tmp_path, **{"survey_answers.csv": answers})
    span = span_by_locator(conn, "survey_answers.csv", "response:R-1")
    cell = canonical_text(conn, span)
    assert cell[span["char_start"] : span["char_end"]] == "Ünïcode ✓ 😀 text, call 07700 900123 now"
    assert span["char_start"] == 2
    assert span["text_redacted"] == f"Ünïcode ✓ 😀 text, call {PHONE_REDACTION} now"
    assert _all_spans_exact(conn) >= 1


def test_p5_nonlatin_answer_is_non_en_and_verbatim(messy: sqlite3.Connection) -> None:
    span = span_by_locator(messy, "survey_answers.csv", "response:KR-1090")
    assert span["lang"] == "non_en"
    assert canonical_text(messy, span) == span["text_redacted"]
    langs = dict(messy.execute("SELECT lang, COUNT(*) FROM spans GROUP BY 1").fetchall())
    assert langs == {"en": 103, "non_en": 1}


# ----------------------------------------------------------------------------- AC-P6


def test_p6_no_phone_in_spans_or_fts(messy: sqlite3.Connection, tmp_path: Path) -> None:
    for conn in (messy, small(tmp_path)[0]):
        for r in conn.execute("SELECT text_redacted FROM spans"):
            assert find_phone_spans(r[0]) == []
        for r in conn.execute("SELECT body, gloss FROM spans_fts"):
            assert find_phone_spans(r["body"]) == []
            assert find_phone_spans(r["gloss"]) == []
    row = span_by_locator(messy, "survey_answers.csv", "response:KR-1044")
    assert PHONE_REDACTION in row["text_redacted"]
    assert row["has_phone"] == 1
    assert "07700" not in row["text_redacted"]
    assert (
        messy.execute("SELECT COUNT(*) FROM spans_fts WHERE spans_fts MATCH '07700'").fetchone()[0]
        == 0
    )
    assert messy.execute("SELECT COUNT(*) FROM spans WHERE has_phone = 1").fetchone()[0] == 1


def test_p6_phone_redaction_keeps_the_raw_record_but_nothing_else(tmp_path: Path) -> None:
    conn, _ = small(tmp_path)
    assert (
        "07700 900123"
        in conn.execute("SELECT raw_text FROM raw_records WHERE raw_text LIKE 'R-5,%'").fetchone()[
            0
        ]
    )
    queries = (
        "SELECT COUNT(*) FROM spans WHERE text_redacted LIKE '%900123%'",
        "SELECT COUNT(*) FROM spans_fts WHERE body LIKE '%900123%'",
        "SELECT COUNT(*) FROM quarantine WHERE reason LIKE '%900123%'",
    )
    for sql in queries:
        assert conn.execute(sql).fetchone()[0] == 0


# ----------------------------------------------------------------------------- AC-P7

NAMED = {"K-01", "K-02", "K-04", "K-06", "K-09", "K-11", "K-14", "K-16", "K-18"}
EXPECTED_LABELS = {
    "K-01": "Dana Whitlock",
    "K-07": "Warehouse Operative",
    "K-08": "Warehouse Operative",
    "K-22": "Warehouse Operative",
    "K-12": "Care Advisor",
    "K-13": "Care Advisor",
    "K-03": "someone in Leadership",
    "K-05": "someone in Leadership",
    "K-10": "someone in Warehouse",
    "K-24": "someone in Warehouse",
    "K-17": "someone in Engineering",
    "K-15": "Backend Engineer",
    "K-19": "Account Manager",
    "K-20": "a team member",
    "K-21": "a team member",
}


def test_p7_consent_labels_match_the_expected_file(messy: sqlite3.Connection) -> None:
    got = labels(messy)
    names = {r[0]: r[1] for r in messy.execute("SELECT person_id, full_name FROM people")}
    for pid in NAMED:
        assert got[pid] == names[pid], pid
    for pid, label in EXPECTED_LABELS.items():
        assert got[pid] == label, pid
    assert len(got) == 23


def test_p7_consent_normalisation_d08(messy: sqlite3.Connection) -> None:
    consent = {
        r[0]: r[1] for r in messy.execute("SELECT person_id, consent_named_quotes FROM people")
    }
    assert consent["K-04"] == 1  # 'Yes'
    assert consent["K-13"] == 0  # 'No '
    assert consent["K-22"] == 0  # 'maybe' counts as no
    repaired = [r for r in rule_rows(messy, QuarantineRule.PEOPLE_CONSENT)]
    assert len(repaired) == 3
    assert {r["raw_text"].split(",")[0] for r in repaired} == {"K-04", "K-13", "K-22"}


def test_p7_label_kinds_and_roles(messy: sqlite3.Connection) -> None:
    kinds = {r["person_id"]: r["label_kind"] for r in messy.execute("SELECT * FROM v_people_safe")}
    assert kinds["K-01"] == "name"
    assert kinds["K-07"] == "role"
    assert kinds["K-03"] == "team"
    assert kinds["K-20"] == "generic"
    roles = {
        r["person_id"]: r["display_role"] for r in messy.execute("SELECT * FROM v_people_safe")
    }
    assert roles["K-01"] == "Chief Executive Officer"
    assert roles["K-07"] is None  # roles are shown for consenting people only
    assert roles["K-03"] is None


def test_p7_consent_variants(tmp_path: Path) -> None:
    people = (
        "person_id,name,role,team,consent_named_quotes\n"
        "P-1,Alba Rowe,Chief Executive,Leadership,Y\n"
        "P-2,Bram Tully,Courier,Ops,TRUE\n"
        "P-3,Cleo Ward,Courier,Ops,n\n"
        "P-4,Dov Lane,Dispatcher,Ops,0\n"
        "P-5,Edda Finch,Analyst,Ops,\n"
        "P-6,Fay Gold,Analyst,Ops,1\n"
    )
    conn, _ = small(tmp_path, **{"people.csv": people})
    got = {r[0]: r[1] for r in conn.execute("SELECT person_id, consent_named_quotes FROM people")}
    assert got == {"P-1": 1, "P-2": 1, "P-3": 0, "P-4": 0, "P-5": 0, "P-6": 1}
    assert len(rule_rows(conn, QuarantineRule.PEOPLE_CONSENT)) == 6


def test_p7_label_is_live_after_the_role_sharer_goes(tmp_path: Path) -> None:
    conn, _ = small(tmp_path)
    assert labels(conn)["P-3"] == "Courier"  # shares the role with consenting P-2
    conn.execute("DELETE FROM people WHERE person_id = 'P-2'")
    assert labels(conn)["P-3"] == "someone in Ops"


# ----------------------------------------------------------------------------- AC-P8


def test_p8_leadership_by_team(messy: sqlite3.Connection) -> None:
    lead = {r[0] for r in messy.execute("SELECT person_id FROM people WHERE is_leadership = 1")}
    assert lead == {"K-01", "K-02", "K-03", "K-04", "K-05"}
    bad = messy.execute(
        "SELECT COUNT(*) FROM spans s JOIN people p USING (person_id) WHERE s.is_leadership != p.is_leadership"  # noqa: E501
    ).fetchone()[0]
    assert bad == 0
    non_person = messy.execute(
        "SELECT COUNT(*) FROM spans WHERE person_id IS NULL AND is_leadership = 1"
    ).fetchone()[0]
    assert non_person == 0
    stats = {
        (r["question_id"], r["cohort"]): r["n"]
        for r in messy.execute("SELECT * FROM v_question_stats")
    }
    assert stats[("SQ-1", "leadership")] == 5


def test_p8_leadership_falls_back_to_role_titles(tmp_path: Path) -> None:
    people = (
        "person_id,name,role,team,consent_named_quotes\n"
        "P-1,Alba Rowe,Chief Executive,Ops,yes\n"
        "P-2,Bram Tully,Head of Delivery,Ops,yes\n"
        "P-3,Cleo Ward,Courier,Ops,yes\n"
        "P-4,Dov Lane,VP Sales,Sales,yes\n"
        "P-5,Edda Finch,Director of Finance,Finance,yes\n"
        "P-6,Fay Gold,Headstrong Intern,Ops,yes\n"
    )
    conn, _ = small(tmp_path, **{"people.csv": people})
    lead = {r[0] for r in conn.execute("SELECT person_id FROM people WHERE is_leadership = 1")}
    assert lead == {"P-1", "P-2", "P-4", "P-5"}


def test_p8_team_name_wins_over_role_titles(tmp_path: Path) -> None:
    people = (
        "person_id,name,role,team,consent_named_quotes\n"
        "P-1,Alba Rowe,Founder,Management Team,yes\n"
        "P-2,Bram Tully,Director of Ops,Ops,yes\n"
        "P-3,Cleo Ward,Courier,Ops,yes\n"
    )
    conn, _ = small(tmp_path, **{"people.csv": people})
    lead = {r[0] for r in conn.execute("SELECT person_id FROM people WHERE is_leadership = 1")}
    assert lead == {"P-1"}


def test_p8_answer_spans_carry_the_respondents_flag(tmp_path: Path) -> None:
    conn, _ = small(tmp_path)
    flags = {
        r[0]: r[1]
        for r in conn.execute(
            "SELECT person_id, is_leadership FROM spans WHERE source_kind = 'survey_answer'"
        )
    }
    assert flags["P-1"] == 1
    assert flags["P-2"] == 0


# ----------------------------------------------------------------------------- tags


def test_rule_tags_on_answers(messy: sqlite3.Connection) -> None:
    def tags(locator: str) -> set[str]:
        span = span_by_locator(messy, "survey_answers.csv", locator)
        rows = messy.execute(
            "SELECT tag, origin, source_cache_key FROM span_tags WHERE span_id = ?",
            (span["span_id"],),
        ).fetchall()
        assert all(r["origin"] == "rule" and r["source_cache_key"] is None for r in rows)
        return {r["tag"] for r in rows}

    assert tags("response:KR-1044") == {"sensitive"}
    assert tags("response:KR-1078") == {"injection_suspect"}
    assert tags("response:KR-1066") == set()
    total = messy.execute("SELECT COUNT(*) FROM span_tags").fetchone()[0]
    assert total == 3  # sensitive answer, injection answer, injection vendor line


# ----------------------------------------------------------------------------- AC-P10


def test_p10_no_lineage_orphans_after_ingest(messy: sqlite3.Connection, tmp_path: Path) -> None:
    assert messy.execute("SELECT COUNT(*) FROM v_lineage_orphans").fetchone()[0] == 0
    raws = messy.execute(
        "SELECT COUNT(*) FROM lineage_nodes WHERE node_key LIKE 'raw:%'"
    ).fetchone()[0]
    assert raws == messy.execute("SELECT COUNT(*) FROM raw_records").fetchone()[0]
    for prefix, table in (
        ("person", "people"),
        ("response", "survey_responses"),
        ("span", "spans"),
    ):
        n = messy.execute(
            "SELECT COUNT(*) FROM lineage_nodes WHERE node_key LIKE ?", (f"{prefix}:%",)
        ).fetchone()[0]
        assert n == messy.execute(f"SELECT COUNT(*) FROM {table}").fetchone()[0]  # noqa: S608
    conn, _ = small(tmp_path)
    assert conn.execute("SELECT COUNT(*) FROM v_lineage_orphans").fetchone()[0] == 0


def test_every_response_and_span_has_a_raw_parent(messy: sqlite3.Connection) -> None:
    missing = messy.execute(
        "SELECT COUNT(*) FROM survey_responses r WHERE NOT EXISTS (SELECT 1 FROM lineage_edges e"
        " WHERE e.child = 'response:' || r.response_id AND e.parent LIKE 'raw:%')"
    ).fetchone()[0]
    assert missing == 0


def test_subject_person_id_is_the_erasure_seed(messy: sqlite3.Connection) -> None:
    # every loaded record that is someone's data names them
    unseeded = messy.execute(
        "SELECT COUNT(*) FROM raw_records r JOIN people p ON p.record_id = r.record_id"
        " WHERE r.subject_person_id IS NOT p.person_id"
    ).fetchone()[0]
    assert unseeded == 0
    assert (
        messy.execute(
            "SELECT COUNT(*) FROM spans s JOIN raw_records r USING (record_id) WHERE s.person_id IS NOT r.subject_person_id"  # noqa: E501
        ).fetchone()[0]
        == 0
    )
    assert (
        messy.execute(
            "SELECT COUNT(*) FROM survey_responses s JOIN raw_records r ON r.record_id = s.record_id"  # noqa: E501
            " WHERE s.person_id IS NOT r.subject_person_id"
        ).fetchone()[0]
        == 0
    )
    # rejected answers of a known person are still theirs (superseded, bad score)
    sup = rule_rows(messy, QuarantineRule.SURVEY_SUPERSEDED)[0]
    subject = messy.execute(
        "SELECT subject_person_id FROM raw_records WHERE record_id = ?", (sup["record_id"],)
    ).fetchone()[0]
    assert subject == "K-07"
    unknown = rule_rows(messy, QuarantineRule.SURVEY_UNKNOWN_PERSON)[0]
    assert (
        messy.execute(
            "SELECT subject_person_id FROM raw_records WHERE record_id = ?", (unknown["record_id"],)
        ).fetchone()[0]
        == "K-99"  # the erasure seed even for an unknown person (D-64)
    )


def test_telemetry_rows_hold_no_customer_text(messy: sqlite3.Connection) -> None:
    run = dict(messy.execute("SELECT * FROM ingest_runs").fetchone())
    assert re.fullmatch(r"[0-9a-f]{32}", run["run_id"])
    blob = json.dumps(run)
    for name in ("Whitlock", "Okonkwo"):
        assert name not in blob


# ----------------------------------------------------------------------------- AC-P9 (erasure)

SAFE_MARK = "does a great job"  # K-11's free-text mention of K-06: must survive (C5)


def _seed_derived(conn: sqlite3.Connection, reads: list[str], label: str) -> str:
    """One model call that read `reads` (span ids): cache row, call-level lineage, outputs."""
    key = sha256_text(f"test:{label}")
    conn.execute(
        "INSERT INTO llm_cache (cache_key, purpose, model, prompt_version, response_json, created_at)"  # noqa: E501
        " VALUES (?, 'extract', 'claude-haiku-5-5', 'v0', ?, '2026-01-01T00:00:00.000Z')",
        (key, json.dumps({"label": label})),
    )
    for span_id in reads:
        conn.execute(
            "INSERT INTO lineage_edges (parent, child, relation) VALUES (?, ?, 'input_to')",
            (f"span:{span_id}", f"llm:{key}"),
        )
    first = reads[0]
    conn.execute(
        "INSERT INTO commitments (commitment_id, source_cache_key, kind, statement, topic,"
        " owner_status, specificity, confidence, created_at)"
        " VALUES (?, ?, 'commitment', 'a label', 'x', 'unowned', 0, 0.5, '2026-01-01T00:00:00.000Z')",  # noqa: E501
        (f"C-{label}", key),
    )
    conn.execute(
        "INSERT INTO commitment_evidence (commitment_id, ordinal, span_id, quote_start, quote_end,"
        " quote_text) VALUES (?, 1, ?, 0, 4, 'abcd')",
        (f"C-{label}", first),
    )
    conn.execute(
        "INSERT INTO findings (finding_id, source_cache_key, status, rank, rank_score, title,"
        " topic, leadership_position, team_reality, created_at) VALUES (?, ?, 'published', 1,"
        " 0.5, 't', 'x', 'l', 't', '2026-01-01T00:00:00.000Z')",
        (f"F-{label}", key),
    )
    return key


@pytest.fixture
def erasable(messy_pack_dir: Path, tmp_path: Path) -> tuple[Path, dict[str, Any]]:
    db_path = tmp_path / "e.db"
    build_database(messy_pack_dir, db_path)
    conn = open_db(db_path)
    lines = {
        r["person_id"]: r["span_id"]
        for r in conn.execute(
            "SELECT person_id, span_id FROM spans WHERE source_kind = 'survey_answer'"
        )
    }
    k06 = [r[0] for r in conn.execute("SELECT span_id FROM spans WHERE person_id = 'K-06'")]
    k11 = lines["K-11"]
    reads_k06 = _seed_derived(conn, [k06[0], k11], "reads-k06")
    safe = _seed_derived(conn, [k11, lines["K-12"]], "safe")
    conn.execute(
        "INSERT INTO span_glosses (span_id, gloss_en, detected_lang, source_cache_key, created_at)"
        " VALUES (?, 'gloss', 'bg', ?, '2026-01-01T00:00:00.000Z')",
        (k06[0], reads_k06),
    )
    conn.execute(
        "INSERT INTO ask_cache (cache_key, role, answer_json, created_at)"
        " VALUES ('ask1', 'ceo', '{}', '2026-01-01T00:00:00.000Z')"
    )
    conn.execute(
        "INSERT INTO lineage_edges (parent, child, relation) VALUES (?, 'ask:ask1', 'input_to')",
        (f"span:{k11}",),
    )
    assert conn.execute("SELECT COUNT(*) FROM v_lineage_orphans").fetchone()[0] == 0
    conn.commit()
    conn.close()
    return db_path, {"reads": reads_k06, "safe": safe, "k06_spans": k06}


def _db_bytes(db_path: Path) -> bytes:
    return b"".join(
        Path(str(db_path) + s).read_bytes() for s in ("", "-wal") if Path(str(db_path) + s).exists()
    )


def test_p9_erasure_end_to_end(
    erasable: tuple[Path, dict[str, Any]], capsys: pytest.CaptureFixture[str]
) -> None:
    db_path, seeds = erasable
    before = open_db(db_path)
    k06_text = [
        r[0] for r in before.execute("SELECT text_redacted FROM spans WHERE person_id = 'K-06'")
    ]
    answers_before = before.execute("SELECT COUNT(*) FROM survey_responses").fetchone()[0]
    k06_answers = before.execute(
        "SELECT COUNT(*) FROM survey_responses WHERE person_id = 'K-06'"
    ).fetchone()[0]
    assert k06_text
    assert k06_answers >= 1
    before.close()

    code = main(["erase", "K-06", "--db", str(db_path), "--yes", "--no-rederive"])
    out = json.loads(capsys.readouterr().out)
    assert code == 0
    assert out["verification"] == "passed"
    assert out["rederive"] == "skipped_by_flag"
    assert out["rows_deleted"]["people"] == 1
    assert out["rows_deleted"]["llm_cache"] == 1
    assert out["rows_deleted"]["ask_cache"] == 1
    assert out["rows_deleted"]["survey_responses"] == k06_answers
    assert "K-06" not in json.dumps(out)

    conn = open_db(db_path)
    # closure gone
    assert conn.execute("SELECT COUNT(*) FROM people WHERE person_id = 'K-06'").fetchone()[0] == 0
    assert (
        conn.execute(
            "SELECT COUNT(*) FROM raw_records WHERE subject_person_id = 'K-06'"
        ).fetchone()[0]
        == 0
    )
    assert conn.execute("SELECT COUNT(*) FROM spans WHERE person_id = 'K-06'").fetchone()[0] == 0
    assert (
        conn.execute("SELECT COUNT(*) FROM survey_responses").fetchone()[0]
        == answers_before - k06_answers
    )
    assert (
        conn.execute(
            "SELECT COUNT(*) FROM lineage_nodes WHERE node_key IN ('person:K-06', 'ask:ask1')"
        ).fetchone()[0]
        == 0
    )
    # derived outputs of the call that read K-06 are gone, the unrelated call stays
    keys = {r[0] for r in conn.execute("SELECT cache_key FROM llm_cache")}
    assert seeds["reads"] not in keys
    assert seeds["safe"] in keys
    assert (
        conn.execute(
            "SELECT COUNT(*) FROM commitments WHERE commitment_id = 'C-reads-k06'"
        ).fetchone()[0]
        == 0
    )
    assert (
        conn.execute("SELECT COUNT(*) FROM findings WHERE finding_id = 'F-reads-k06'").fetchone()[0]
        == 0
    )
    assert conn.execute("SELECT COUNT(*) FROM span_glosses").fetchone()[0] == 0
    assert (
        conn.execute("SELECT COUNT(*) FROM commitments WHERE commitment_id = 'C-safe'").fetchone()[
            0
        ]
        == 1
    )
    assert (
        conn.execute("SELECT COUNT(*) FROM findings WHERE finding_id = 'F-safe'").fetchone()[0] == 1
    )
    # ask_cache purged entirely (D-27)
    assert conn.execute("SELECT COUNT(*) FROM ask_cache").fetchone()[0] == 0
    # others' free-text mentions stay (C5)
    assert (
        conn.execute(
            "SELECT COUNT(*) FROM spans WHERE text_redacted LIKE ?", (f"%{SAFE_MARK}%",)
        ).fetchone()[0]
        == 1
    )
    # structured references to K-06 are scrubbed from other people's records
    header = conn.execute(
        "SELECT raw_text FROM raw_records WHERE record_kind = 'meeting_header' AND raw_text LIKE 'ATTENDEES:%'"  # noqa: E501
        " AND raw_text LIKE '%[erased attendee]%'"
    ).fetchall()
    assert len(header) == 1
    assert "Lindqvist" not in header[0][0]
    assert header[0][0].count("(") == 4  # the other attendees are untouched
    assert (
        conn.execute(
            "SELECT COUNT(*) FROM meeting_attendees WHERE meeting_id = '2026-02-02-operations-review'"  # noqa: E501
        ).fetchone()[0]
        == 4
    )
    people_file = conn.execute(
        "SELECT file_id FROM raw_files WHERE rel_path = 'people.csv'"
    ).fetchone()[0]
    manager_cells = [
        parse_csv(r[0])[0].values()[4]
        for r in conn.execute(
            "SELECT raw_text FROM raw_records WHERE file_id = ? AND record_kind = 'csv_row'",
            (people_file,),
        )
    ]
    assert "K-06" not in manager_cells
    k07 = conn.execute("SELECT raw_text FROM raw_records WHERE raw_text LIKE 'K-07,%'").fetchone()[
        0
    ]
    assert k07 == "K-07,Arlo Mbeki,Warehouse Operative,Warehouse,,no"  # manager cell emptied
    assert (
        conn.execute("SELECT manager_id FROM people WHERE person_id = 'K-07'").fetchone()[0] is None
    )
    # changed files lose their hash, untouched files keep it
    hashes = {
        r["rel_path"]: r["sha256"] for r in conn.execute("SELECT rel_path, sha256 FROM raw_files")
    }
    assert hashes["people.csv"] is None
    assert hashes["survey_answers.csv"] is None
    assert hashes["meetings/2026-02-02-operations-review.txt"] is None
    assert hashes["company.json"] is not None
    assert (
        conn.execute(
            "SELECT erased_records FROM raw_files WHERE rel_path = 'people.csv'"
        ).fetchone()[0]
        == 1
    )
    assert conn.execute("SELECT derive_status FROM ingest_runs").fetchone()[0] == "stale"
    # audit: counts only
    audit = conn.execute("SELECT * FROM erasure_audit").fetchall()
    assert len(audit) == 1
    assert audit[0]["verification"] == "passed"
    assert audit[0]["erasure_id"] == out["receipt_id"]
    blob = json.dumps(dict(audit[0]))
    assert "K-06" not in blob
    assert "Priya" not in blob
    assert "Lindqvist" not in blob
    rows = json.loads(audit[0]["rows_deleted"])
    assert all(isinstance(v, int) and re.fullmatch(r"[a-z_]+", k) for k, v in rows.items())
    # no orphans, FTS cleaned
    assert conn.execute("SELECT COUNT(*) FROM v_lineage_orphans").fetchone()[0] == 0
    for text in k06_text:
        assert (
            conn.execute("SELECT COUNT(*) FROM spans WHERE text_redacted = ?", (text,)).fetchone()[
                0
            ]
            <= 1
        )
    conn.close()
    # the file itself holds neither the id token nor the person's unique texts
    data = _db_bytes(db_path)
    assert re.search(rb"(?<![A-Za-z0-9_-])K-06(?![A-Za-z0-9_-])", data) is None
    assert b"Priya Lindqvist" in data  # K-11's mention of her name is someone else's text
    for text in k06_text:
        if len(text) > 30:
            assert text.encode() not in data


def test_p9_erased_text_is_not_left_in_the_fts_index(erasable: tuple[Path, dict[str, Any]]) -> None:
    db_path, _ = erasable
    conn = open_db(db_path)
    word = conn.execute(
        "SELECT text_redacted FROM spans WHERE person_id = 'K-06' AND length(text_redacted) > 40"
    ).fetchone()[0]
    probe = re.findall(r"[A-Za-z]{9,}", word)[0]
    conn.close()
    assert probe.encode() in _db_bytes(db_path)
    assert main(["erase", "K-06", "--db", str(db_path), "--yes", "--no-rederive"]) == 0
    conn = open_db(db_path)
    hits = conn.execute(
        "SELECT span_id FROM spans_fts WHERE spans_fts MATCH ?", (probe,)
    ).fetchall()
    for h in hits:  # a surviving hit must belong to somebody else's text
        text = conn.execute("SELECT person_id FROM spans WHERE span_id = ?", (h[0],)).fetchone()
        assert text is not None
        assert text[0] != "K-06"


def test_p9_unknown_person_exits_3(
    erasable: tuple[Path, dict[str, Any]], capsys: pytest.CaptureFixture[str]
) -> None:
    db_path, _ = erasable
    assert main(["erase", "K-404", "--db", str(db_path), "--yes", "--no-rederive"]) == 3
    assert json.loads(capsys.readouterr().out) == {"status": "error", "error": "unknown_person"}
    conn = open_db(db_path)
    assert conn.execute("SELECT COUNT(*) FROM people").fetchone()[0] == 23
    assert conn.execute("SELECT COUNT(*) FROM erasure_audit").fetchone()[0] == 0


def test_p9_missing_database_and_declined_prompt_exit_2(
    erasable: tuple[Path, dict[str, Any]], tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    assert main(["erase", "K-06", "--db", str(tmp_path / "nope.db"), "--yes"]) == 2
    db_path, _ = erasable
    monkeypatch.setattr(sys, "stdin", io.StringIO("no\n"))
    assert main(["erase", "K-06", "--db", str(db_path)]) == 2
    assert (
        open_db(db_path)
        .execute("SELECT COUNT(*) FROM people WHERE person_id = 'K-06'")
        .fetchone()[0]
        == 1
    )
    monkeypatch.setattr(sys, "stdin", io.StringIO("yes\n"))
    assert main(["erase", "K-06", "--db", str(db_path), "--no-rederive"]) == 0


def test_p9_failed_verification_exits_4_and_audits_failed(
    erasable: tuple[Path, dict[str, Any]],
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    db_path, _ = erasable
    monkeypatch.setattr(erase_mod, "_verify", lambda *a, **k: (["closure_node_remains"], "passed"))
    assert main(["erase", "K-06", "--db", str(db_path), "--yes", "--no-rederive"]) == 4
    out = json.loads(capsys.readouterr().out)
    assert out["status"] == "verification_failed"
    assert out["failed_checks"] == ["closure_node_remains"]
    conn = open_db(db_path)
    assert conn.execute("SELECT verification FROM erasure_audit").fetchone()[0] == "failed"


def test_p9_verification_catches_a_leftover_id_token(
    erasable: tuple[Path, dict[str, Any]], capsys: pytest.CaptureFixture[str]
) -> None:
    db_path, _ = erasable
    conn = open_db(db_path)
    # a record outside the closure that still names the person's id token
    conn.execute(
        "UPDATE raw_records SET raw_text = raw_text || ' see K-06' WHERE raw_text LIKE 'KR-1066,%'"
    )
    conn.commit()
    conn.close()
    assert main(["erase", "K-06", "--db", str(db_path), "--yes", "--no-rederive"]) == 4
    assert "person_id_in_db_values" in json.loads(capsys.readouterr().out)["failed_checks"]


def test_p9_rederive_runs_as_a_subprocess_when_available(
    erasable: tuple[Path, dict[str, Any]],
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    db_path, _ = erasable
    calls: list[list[str]] = []

    class Done:
        returncode = 0

    def fake_run(cmd: list[str], **kwargs: Any) -> Done:
        calls.append(cmd)
        assert kwargs["capture_output"] is True
        return Done()

    monkeypatch.setattr(erase_mod, "derive_available", lambda: True)
    monkeypatch.setattr(subprocess, "run", fake_run)
    assert main(["erase", "K-06", "--db", str(db_path), "--yes"]) == 0
    assert json.loads(capsys.readouterr().out)["rederive"] == "ran"
    assert calls == [[sys.executable, "-m", "src.ai", "derive", "--db", str(db_path)]]


def test_p9_without_a_derive_module_findings_stay_stale(
    erasable: tuple[Path, dict[str, Any]],
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    db_path, _ = erasable
    monkeypatch.setattr(erase_mod, "derive_available", lambda: False)
    assert main(["erase", "K-06", "--db", str(db_path), "--yes"]) == 0
    assert json.loads(capsys.readouterr().out)["rederive"] == "unavailable_findings_stale"
    assert (
        open_db(db_path).execute("SELECT derive_status FROM ingest_runs").fetchone()[0] == "stale"
    )


def test_p9_erase_via_unresolved_name_hint(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    people = good_files()["people.csv"]
    assert isinstance(people, str)
    people += "P-6,Bram Okoro,Courier,Ops,P-1,yes\n"
    meeting = (
        "MEETING: Ops sync\nDATE: 5 January 2026\nATTENDEES: Bram Tully (Courier); Bram Okoro (Courier)\n\n"  # noqa: E501
        "[09:00] Bram: Ambiguous speaker.\n[09:01] Bram Tully: Clear speaker.\n"
    )
    pack = write_pack(
        tmp_path / "pack",
        {**good_files(), "people.csv": people, "meetings/2026-01-05-ops-sync.txt": meeting},
    )
    db_path = tmp_path / "h.db"
    build_database(pack, db_path)
    conn = open_db(db_path)
    hint = conn.execute(
        "SELECT record_id FROM raw_records WHERE subject_hint IS NOT NULL"
    ).fetchall()
    assert len(hint) == 1
    assert (
        conn.execute(
            "SELECT subject_hint FROM raw_records WHERE subject_hint IS NOT NULL"
        ).fetchone()[0]
        == "Bram"
    )
    conn.close()
    # D-64: the hint is the first-name token of the erased person, so it is erased too
    assert main(["erase", "P-2", "--db", str(db_path), "--yes", "--no-rederive"]) == 0
    capsys.readouterr()
    conn = open_db(db_path)
    count = conn.execute("SELECT COUNT(*) FROM raw_records WHERE subject_hint IS NOT NULL")
    assert count.fetchone()[0] == 0
    conn.close()
    assert b"Ambiguous speaker" not in _db_bytes(db_path)


def test_p9_full_name_hint_records_are_erased(tmp_path: Path) -> None:
    people = good_files()["people.csv"]
    assert isinstance(people, str)
    people += (
        "P-6,Bram Tully,Courier,Ops,P-1,no\n"  # same name as P-2: a full-name turn is ambiguous
    )
    meeting = (
        "MEETING: Ops sync\nDATE: 5 January 2026\nATTENDEES: Alba Rowe (Chief Executive)\n\n"
        "[09:00] Bram Tully: Which one am I?\n[09:01] Alba Rowe: Hello.\n"
    )
    pack = write_pack(
        tmp_path / "pack",
        {**good_files(), "people.csv": people, "meetings/2026-01-05-ops-sync.txt": meeting},
    )
    db_path = tmp_path / "h.db"
    build_database(pack, db_path)
    conn = open_db(db_path)
    assert (
        conn.execute(
            "SELECT COUNT(*) FROM raw_records WHERE subject_hint = 'Bram Tully'"
        ).fetchone()[0]
        == 1
    )
    conn.close()
    assert main(["erase", "P-2", "--db", str(db_path), "--yes", "--no-rederive"]) == 0
    conn = open_db(db_path)
    assert (
        conn.execute("SELECT COUNT(*) FROM raw_records WHERE subject_hint IS NOT NULL").fetchone()[
            0
        ]
        == 0
    )
    assert b"Which one am I" not in _db_bytes(db_path)


def test_p9_erasing_everyone_in_turn_keeps_the_store_consistent(tmp_path: Path) -> None:
    pack = write_pack(tmp_path / "pack", good_files())
    db_path = tmp_path / "all.db"
    build_database(pack, db_path)
    for pid in ("P-3", "P-1", "P-5", "P-2", "P-4"):
        assert main(["erase", pid, "--db", str(db_path), "--yes", "--no-rederive"]) == 0
    conn = open_db(db_path)
    assert conn.execute("SELECT COUNT(*) FROM people").fetchone()[0] == 0
    assert conn.execute("SELECT COUNT(*) FROM v_lineage_orphans").fetchone()[0] == 0
    assert (
        conn.execute("SELECT COUNT(*) FROM erasure_audit WHERE verification = 'passed'").fetchone()[
            0
        ]
        == 5
    )
    assert conn.execute("PRAGMA foreign_key_check").fetchall() == []


def test_p10_no_orphans_and_fk_integrity_after_erasure(
    erasable: tuple[Path, dict[str, Any]],
) -> None:
    db_path, _ = erasable
    assert main(["erase", "K-11", "--db", str(db_path), "--yes", "--no-rederive"]) == 0
    conn = open_db(db_path)
    assert conn.execute("SELECT COUNT(*) FROM v_lineage_orphans").fetchone()[0] == 0
    assert conn.execute("PRAGMA foreign_key_check").fetchall() == []
    assert conn.execute("PRAGMA integrity_check").fetchone()[0] == "ok"
    dangling = conn.execute(
        "SELECT COUNT(*) FROM lineage_edges e WHERE NOT EXISTS (SELECT 1 FROM lineage_nodes n WHERE n.node_key = e.parent)"  # noqa: E501
    ).fetchone()[0]
    assert dangling == 0


def test_p9_ingest_after_erasure_is_skipped_not_rebuilt(
    erasable: tuple[Path, dict[str, Any]], messy_pack_dir: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    db_path, _ = erasable
    assert main(["erase", "K-06", "--db", str(db_path), "--yes", "--no-rederive"]) == 0
    capsys.readouterr()
    assert main(["ingest", str(messy_pack_dir), "--db", str(db_path)]) == 0
    assert json.loads(capsys.readouterr().out)["status"] == "skipped"  # D-29: erased stays erased
    assert (
        open_db(db_path)
        .execute("SELECT COUNT(*) FROM people WHERE person_id = 'K-06'")
        .fetchone()[0]
        == 0
    )


# ----------------------------------------------------------------------------- source hygiene


def test_pipeline_source_follows_the_writer_rules() -> None:
    root = Path(__file__).resolve().parents[1] / "src" / "pipeline"
    for path in root.glob("*.py"):
        text = path.read_text(encoding="utf-8")
        assert "INSERT OR REPLACE" not in text.upper(), path.name
        assert "sqlite3.connect" not in text, path.name  # contracts.open_db is the only way in
        assert not re.search(r"\bprint\(", text) or path.name == "__main__.py", path.name


# ----------------------------------------------------------------------------- AC-P11 (real pack)


@pytest.mark.pack
def test_p11_real_pack_ingests_with_zero_rejected_people(pack_dir: Path, tmp_path: Path) -> None:
    conn, summary = build(pack_dir, tmp_path, "real.db")
    assert summary.status in ("succeeded", "partial")
    assert summary.people > 0
    assert summary.responses > 0
    assert summary.spans > 0
    rejected = conn.execute(
        "SELECT COUNT(*) FROM quarantine q JOIN raw_files f USING (file_id)"
        " WHERE q.disposition = 'rejected' AND f.kind = 'people'"
    ).fetchone()[0]
    assert rejected == 0
    assert conn.execute("SELECT COUNT(*) FROM people").fetchone()[0] == summary.people


@pytest.mark.pack
def test_p11_real_pack_invariants(pack_dir: Path, tmp_path: Path) -> None:
    conn, _ = build(pack_dir, tmp_path, "real.db")
    assert conn.execute("SELECT COUNT(*) FROM v_lineage_orphans").fetchone()[0] == 0
    assert _all_spans_exact(conn) > 0
    for r in conn.execute("SELECT text_redacted FROM spans"):
        assert find_phone_spans(r[0]) == []
    for r in conn.execute("SELECT body FROM spans_fts"):
        assert find_phone_spans(r[0]) == []
    assert conn.execute("SELECT COUNT(*) FROM people WHERE is_leadership = 1").fetchone()[0] >= 1
    labels_ = {r[0] for r in conn.execute("SELECT display_label FROM v_people_safe")}
    assert labels_
    unseeded = conn.execute(
        "SELECT COUNT(*) FROM spans s JOIN raw_records r USING (record_id)"
        " WHERE s.person_id IS NOT r.subject_person_id"
    ).fetchone()[0]
    assert unseeded == 0
    again, _ = build(pack_dir, tmp_path, "real2.db")
    sql = "SELECT span_id, text_sha256 FROM spans ORDER BY span_id"
    assert conn.execute(sql).fetchall() == again.execute(sql).fetchall()
    external = conn.execute("SELECT COUNT(*) FROM documents WHERE trust = 'external'").fetchone()[0]
    injected = conn.execute(
        "SELECT COUNT(*) FROM span_tags WHERE tag = 'injection_suspect'"
    ).fetchone()[0]
    assert external >= 1
    assert injected >= 1


@pytest.mark.pack
def test_p11_real_pack_erasure_round_trip(pack_dir: Path, tmp_path: Path) -> None:
    conn, _ = build(pack_dir, tmp_path, "real.db")
    row = conn.execute(
        "SELECT person_id FROM spans WHERE source_kind = 'survey_answer' GROUP BY person_id"
        " ORDER BY COUNT(*) DESC LIMIT 1"
    ).fetchone()
    pid = row[0]
    conn.close()
    assert main(["erase", pid, "--db", str(tmp_path / "real.db"), "--yes", "--no-rederive"]) == 0
    after = open_db(tmp_path / "real.db")
    assert after.execute("SELECT COUNT(*) FROM v_lineage_orphans").fetchone()[0] == 0
    assert after.execute("SELECT verification FROM erasure_audit").fetchone()[0] == "passed"


# ----------------------------------------------------------------------------- PR #2 review


def _erase(db_path: Path, pid: str) -> int:
    return main(["erase", pid, "--db", str(db_path), "--yes", "--no-rederive"])


@pytest.mark.parametrize(
    ("pid", "gone"),
    [
        ("K-25", [b"Nadia Ferreira"]),  # seven fields: rejected row, never a people row
        ("K-26", [b"Ortega, Sam", b"Sales would like a say"]),  # rejected row + unknown speaker
        ("K-99", [b"Someone who is not on the people list"]),  # known only from a rejected answer
    ],
)
def test_p9_people_known_only_from_rejected_rows_can_be_erased(
    pid: str, gone: list[bytes], messy_pack_dir: Path, tmp_path: Path
) -> None:
    db_path = tmp_path / "r.db"
    build_database(messy_pack_dir, db_path)
    assert any(needle in _db_bytes(db_path) for needle in gone)
    assert _erase(db_path, pid) == 0
    data = _db_bytes(db_path)
    for needle in gone:
        assert needle not in data
    conn = open_db(db_path)
    assert (
        conn.execute(
            "SELECT COUNT(*) FROM raw_records WHERE subject_person_id = ?", (pid,)
        ).fetchone()[0]
        == 0
    )
    assert conn.execute("SELECT verification FROM erasure_audit").fetchone()[0] == "passed"
    assert conn.execute("SELECT COUNT(*) FROM v_lineage_orphans").fetchone()[0] == 0
    assert _erase(db_path, pid) == 3  # nothing left to erase


def test_p9_reversed_name_hint_is_erased(messy_pack_dir: Path, tmp_path: Path) -> None:
    db_path = tmp_path / "r.db"
    build_database(messy_pack_dir, db_path)
    conn = open_db(db_path)
    assert (
        conn.execute(
            "SELECT COUNT(*) FROM raw_records WHERE subject_hint = 'Sam Ortega'"
        ).fetchone()[0]
        == 1
    )
    conn.close()
    assert _erase(db_path, "K-26") == 0
    conn = open_db(db_path)
    assert (
        conn.execute("SELECT COUNT(*) FROM raw_records WHERE subject_hint IS NOT NULL").fetchone()[
            0
        ]
        == 0
    )


def test_p9_erasure_marks_the_pack_as_erased_but_ingest_still_skips(
    messy_pack_dir: Path, tmp_path: Path
) -> None:
    db_path = tmp_path / "r.db"
    build_database(messy_pack_dir, db_path)
    assert _erase(db_path, "K-08") == 0
    meta = dict(open_db(db_path).execute("SELECT key, value FROM schema_meta").fetchall())
    assert meta["pack_fingerprint"] == "erased"
    assert main(["ingest", str(messy_pack_dir), "--db", str(db_path)]) == 0
    other = write_pack(tmp_path / "other", good_files())
    assert main(["ingest", str(other), "--db", str(db_path)]) == 2


def test_p9_session_row_of_the_erased_person_goes(erasable: tuple[Path, dict[str, Any]]) -> None:
    db_path, _ = erasable
    conn = open_db(db_path)
    conn.execute(
        "INSERT INTO sessions (session_hash, role, person_id, email_hash, created_at,"
        " expires_at, last_seen_at) VALUES ('h1', 'team_member', 'K-06', ?,"
        " '2026-01-01T00:00:00.000Z', '2026-01-02T00:00:00.000Z', '2026-01-01T00:00:00.000Z')",
        ("0" * 64,),
    )
    conn.commit()
    conn.close()
    assert _erase(db_path, "K-06") == 0
    conn = open_db(db_path)
    assert conn.execute("SELECT COUNT(*) FROM sessions").fetchone()[0] == 0
    rows = json.loads(conn.execute("SELECT rows_deleted FROM erasure_audit").fetchone()[0])
    assert rows["sessions"] == 1


def test_p9_verification_fails_while_a_reader_blocks_the_wal_truncate(
    erasable: tuple[Path, dict[str, Any]], capsys: pytest.CaptureFixture[str]
) -> None:
    db_path, _ = erasable
    reader = open_db(db_path)
    reader.execute("BEGIN")
    reader.execute("SELECT COUNT(*) FROM people").fetchone()
    try:
        code = _erase(db_path, "K-06")
    finally:
        reader.rollback()
        reader.close()
    out = json.loads(capsys.readouterr().out)
    assert code == 4
    assert "wal_not_truncated" in out["failed_checks"]
    assert "stop the server" in out["operator_note"]


def test_p9_id_byte_check_is_reported_skipped_when_a_longer_id_exists(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    people = good_files()["people.csv"]
    assert isinstance(people, str)
    people += "P-40,Fay Gold,Courier,Ops,P-1,yes\n"
    pack = write_pack(tmp_path / "pack", {**good_files(), "people.csv": people})
    db_path = tmp_path / "s.db"
    build_database(pack, db_path)
    assert _erase(db_path, "P-4") == 0
    assert json.loads(capsys.readouterr().out)["id_byte_check"] == "skipped"
    assert _erase(db_path, "P-40") == 0
    assert json.loads(capsys.readouterr().out)["id_byte_check"] == "passed"


def test_p9_rederive_has_a_timeout(
    erasable: tuple[Path, dict[str, Any]],
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    db_path, _ = erasable
    seen: dict[str, Any] = {}

    def fake_run(cmd: list[str], **kwargs: Any) -> None:
        seen.update(kwargs)
        raise subprocess.TimeoutExpired(cmd, kwargs["timeout"])

    monkeypatch.setattr(erase_mod, "derive_available", lambda: True)
    monkeypatch.setattr(subprocess, "run", fake_run)
    assert main(["erase", "K-06", "--db", str(db_path), "--yes"]) == 0
    assert seen["timeout"] == 900
    assert json.loads(capsys.readouterr().out)["rederive"] == "failed"


# clean-zone phones (D-19, D-66)

PHONE = "07700 900123"


def _text_columns_of_views(conn: sqlite3.Connection) -> list[tuple[str, str]]:
    found: list[tuple[str, str]] = []
    for (view,) in conn.execute("SELECT name FROM sqlite_master WHERE type = 'view'").fetchall():
        for row in conn.execute(f'SELECT * FROM "{view}"'):  # noqa: S608
            for key in row.keys():  # noqa: SIM118
                if isinstance(row[key], str):
                    found.append((view, row[key]))
    return found


def test_p6_phones_in_clean_zone_columns_never_reach_a_view(tmp_path: Path) -> None:
    files = good_files()
    files["survey_questions.csv"] = (
        f"question_id,text,topic\nQ-1,Call {PHONE} if unclear?,call-{PHONE.replace(' ', '-')}\n"
        "Q-2,Is your workload manageable?,workload\n"
    )
    files["meetings/2026-01-05-ops-sync.txt"] = (
        f"MEETING: Ops sync {PHONE}\nDATE: 5 January 2026\nATTENDEES: Alba Rowe (Chief Executive)\n\n"  # noqa: E501
        "[09:00] Alba Rowe: Hello team.\n"
    )
    files["docs/q1_plan.md"] = f"# Plan {PHONE}\n\nEach plan has an owner.\n"
    files["company.json"] = f'{{"name": "Example {PHONE} Ltd", "strategy": ["Win."]}}'
    conn, _ = build(write_pack(tmp_path / "pack", files), tmp_path)
    cells = _text_columns_of_views(conn)
    assert cells
    for view, value in cells:
        assert find_phone_spans(value) == [], view
    for sql in (
        "SELECT text FROM survey_questions",
        "SELECT title FROM meetings",
        "SELECT title FROM documents",
        "SELECT name FROM company",
        "SELECT topic FROM survey_questions",
        "SELECT meeting_id FROM meetings",
    ):
        for (value,) in conn.execute(sql):
            assert find_phone_spans(value) == [], sql
    assert PHONE_REDACTION in conn.execute("SELECT title FROM meetings").fetchone()[0]


def test_p6_every_view_of_the_messy_pack_is_phone_free(messy: sqlite3.Connection) -> None:
    for view, value in _text_columns_of_views(messy):
        assert find_phone_spans(value) == [], view


# exceptions and odd input (D-65)


def test_company_json_keys_with_spaces_and_hashes_get_valid_locators(tmp_path: Path) -> None:
    company = '{"name": "X Ltd", "key with space": ["one"], "a#b": "two", "100%": "three", "a/b~c": "four"}'  # noqa: E501
    conn, summary = small(tmp_path, **{"company.json": company})
    assert summary.status == "succeeded"
    locators = [
        r[0] for r in conn.execute("SELECT locator FROM raw_records WHERE locator LIKE 'json:%'")
    ]
    assert "json:/key%20with%20space/0" in locators
    assert "json:/a%23b" in locators
    assert "json:/100%25" in locators
    assert "json:/a~1b~0c" in locators
    for loc in locators:
        assert not re.search(r"[\s#]", loc)
        span = conn.execute(
            "SELECT 1 FROM spans WHERE span_id = ?", (make_span_id("company.json", loc),)
        ).fetchone()
        assert span is not None or loc == "json:/name"
    assert _all_spans_exact(conn) > 0


def test_deep_json_is_json_invalid_not_a_crash(tmp_path: Path) -> None:
    deep = "[" * (MAX_JSON_DEPTH + 5) + "]" * (MAX_JSON_DEPTH + 5)
    conn, _ = small(tmp_path, **{"company.json": f'{{"name": "X", "strategy": {deep}}}'})
    assert [r["reason"] for r in rule_rows(conn, QuarantineRule.JSON_INVALID)] == ["parse_error=1"]
    conn2, _ = small(tmp_path / "b", **{"company.json": "[" * 200000})
    assert len(rule_rows(conn2, QuarantineRule.JSON_INVALID)) == 1
    ok = "[" * 3 + "]" * 3
    conn3, _ = small(tmp_path / "c", **{"company.json": f'{{"name": "X", "strategy": {ok}}}'})
    assert not rule_rows(conn3, QuarantineRule.JSON_INVALID)


def test_oversize_file_is_rejected_unread(tmp_path: Path) -> None:
    conn, summary = small(tmp_path, **{"docs/huge.md": b"x" * (MAX_PACK_FILE_BYTES + 1)})
    row = rule_rows(conn, QuarantineRule.FILE_TOO_LARGE)[0]
    assert (row["rel_path"], row["disposition"]) == ("docs/huge.md", "rejected")
    f = conn.execute(
        "SELECT status, sha256, byte_size FROM raw_files WHERE rel_path = 'docs/huge.md'"
    ).fetchone()
    assert (f["status"], f["sha256"]) == ("quarantined", None)
    assert f["byte_size"] == MAX_PACK_FILE_BYTES + 1
    assert (
        conn.execute(
            "SELECT COUNT(*) FROM raw_records WHERE file_id = (SELECT file_id FROM raw_files WHERE rel_path = 'docs/huge.md')"  # noqa: E501
        ).fetchone()[0]
        == 0
    )
    assert summary.status == "partial"


def test_oversize_required_file_fails_the_run(tmp_path: Path) -> None:
    _, summary = small(tmp_path, **{"people.csv": b"x" * (MAX_PACK_FILE_BYTES + 1)})
    assert summary.status == "failed"


def test_symlinks_and_paths_outside_the_pack_are_never_read(tmp_path: Path) -> None:
    secret = tmp_path / "outside.txt"
    secret.write_text("# Outside secret line\n", encoding="utf-8")
    pack = write_pack(tmp_path / "pack", good_files())
    try:
        (pack / "docs" / "linked.md").symlink_to(secret)
        (pack / "linked_dir").symlink_to(tmp_path, target_is_directory=True)
    except (OSError, NotImplementedError):
        pytest.skip("symlinks are not available here")
    conn, _ = build(pack, tmp_path)
    rows = {r["rel_path"]: r for r in rule_rows(conn, QuarantineRule.FILE_UNKNOWN)}
    assert set(rows) == {"docs/linked.md", "linked_dir"}
    assert (
        conn.execute(
            "SELECT COUNT(*) FROM spans WHERE text_redacted LIKE '%Outside secret%'"
        ).fetchone()[0]
        == 0
    )
    assert conn.execute("SELECT COUNT(*) FROM documents").fetchone()[0] == 1  # q1_plan only


def test_cli_prints_no_customer_text_on_an_unexpected_error(
    messy_pack_dir: Path,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    from src.pipeline import runner

    def boom(*a: object, **k: object) -> None:
        raise RuntimeError("Dana Whitlock said something private")

    monkeypatch.setattr(runner, "build_database", boom)
    db = tmp_path / "x.db"
    assert main(["ingest", str(messy_pack_dir), "--db", str(db)]) == 1
    captured = capsys.readouterr()
    assert json.loads(captured.out) == {"status": "error", "error": "internal"}
    assert "Dana" not in captured.out + captured.err
    assert "RuntimeError" in captured.err
    assert not list(tmp_path.glob("*.tmp-*"))
    assert not db.exists()


def test_failed_ingest_leaves_no_temp_database(tmp_path: Path) -> None:
    files = good_files()
    del files["people.csv"]
    pack = write_pack(tmp_path / "pack", files)
    assert main(["ingest", str(pack), "--db", str(tmp_path / "x.db")]) == 1
    assert not list(tmp_path.glob("x.db*"))


def test_p8_account_management_is_not_leadership(tmp_path: Path) -> None:
    people = (
        "person_id,name,role,team,consent_named_quotes\n"
        "P-1,Alba Rowe,Chief Executive,Leadership Team,yes\n"
        "P-2,Bram Tully,Account Executive,Account Management,yes\n"
        "P-3,Cleo Ward,Courier,Ops,yes\n"
        "P-4,Dov Lane,Planner,Executive Team,yes\n"
        "P-5,Edda Finch,Analyst,Management,yes\n"
    )
    conn, _ = small(tmp_path, **{"people.csv": people})
    lead = {r[0] for r in conn.execute("SELECT person_id FROM people WHERE is_leadership = 1")}
    assert lead == {"P-1", "P-4"}


def test_p4_a_first_name_alone_does_not_resolve_outside_the_attendees(tmp_path: Path) -> None:
    meeting = (
        "MEETING: Ops sync\nDATE: 5 January 2026\nATTENDEES: Alba Rowe (Chief Executive)\n\n"
        "[09:00] Cleo: I am in people but not on the list.\n"
    )
    conn, _ = small(tmp_path, **{"meetings/2026-01-05-ops-sync.txt": meeting})
    assert len(rule_rows(conn, QuarantineRule.MEETING_UNKNOWN_SPEAKER)) == 1


# ----------------------------------------------------------------------------- schema version guard


def _age(db_path: Path) -> None:
    conn = open_db(db_path)
    conn.execute("UPDATE schema_meta SET value = '0' WHERE key = 'schema_version'")
    conn.commit()
    conn.execute("PRAGMA wal_checkpoint(TRUNCATE)")
    conn.close()


def _snapshot(db_path: Path) -> tuple[bytes, int]:
    return db_path.read_bytes(), db_path.stat().st_mtime_ns


def test_schema_changed_db_is_not_rebuilt_without_rebuild(
    messy_pack_dir: Path, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    db_path = tmp_path / "old.db"
    build_database(messy_pack_dir, db_path)
    _age(db_path)
    before = _snapshot(db_path)
    assert main(["ingest", str(messy_pack_dir), "--db", str(db_path)]) == 2
    assert json.loads(capsys.readouterr().out) == {
        "status": "error",
        "error": "database_schema_changed",
        "hint": "use --rebuild",
    }
    assert _snapshot(db_path) == before
    assert not list(tmp_path.glob("*.tmp-*"))


def test_erased_db_with_an_old_schema_does_not_restore_the_person(
    messy_pack_dir: Path, tmp_path: Path
) -> None:
    db_path = tmp_path / "old.db"
    build_database(messy_pack_dir, db_path)
    assert _erase(db_path, "K-08") == 0
    _age(db_path)
    before = _snapshot(db_path)
    assert main(["ingest", str(messy_pack_dir), "--db", str(db_path)]) == 2
    assert _snapshot(db_path) == before
    assert b"Fenna de Wit" not in db_path.read_bytes()


def test_rebuild_still_reingests_an_old_schema_db(messy_pack_dir: Path, tmp_path: Path) -> None:
    db_path = tmp_path / "old.db"
    build_database(messy_pack_dir, db_path)
    _age(db_path)
    assert main(["ingest", str(messy_pack_dir), "--db", str(db_path), "--rebuild"]) == 0
    conn = open_db(db_path)
    assert conn.execute("SELECT COUNT(*) FROM people").fetchone()[0] == 23


def test_a_file_that_is_not_a_database_is_refused_and_a_missing_one_is_fresh(
    messy_pack_dir: Path, tmp_path: Path
) -> None:
    junk = tmp_path / "junk.db"
    junk.write_bytes(b"this is not a database")
    assert main(["ingest", str(messy_pack_dir), "--db", str(junk)]) == 2
    assert junk.read_bytes() == b"this is not a database"
    assert main(["ingest", str(messy_pack_dir), "--db", str(tmp_path / "fresh.db")]) == 0


def test_erase_on_an_old_schema_db_fails_closed(
    messy_pack_dir: Path, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    db_path = tmp_path / "old.db"
    build_database(messy_pack_dir, db_path)
    _age(db_path)
    before = _snapshot(db_path)
    assert _erase(db_path, "K-08") == 2
    assert json.loads(capsys.readouterr().out) == {
        "status": "error",
        "error": "database_schema_changed",
    }
    assert _snapshot(db_path) == before


# ----------------------------------------------------------------------------- messy exports


def _count(conn: sqlite3.Connection, table: str) -> int:
    return int(conn.execute(f"SELECT COUNT(*) FROM {table}").fetchone()[0])  # noqa: S608


def _people_text(delimiter: str = ",", header: str | None = None) -> str:
    text = good_files()["people.csv"]
    assert isinstance(text, str)
    if header:
        text = header + "\n" + text.split("\n", 1)[1]
    return text.replace(",", delimiter)


def _answers_with(*lines: str) -> str:
    return "response_id,person_id,question_id,score,answer_text\n" + "".join(
        f"{line}\n" for line in lines
    )


def test_int_p1_cp1252_csv_loads_with_a_warning(tmp_path: Path) -> None:
    people = str(good_files()["people.csv"]).replace("Cleo Ward", "Zoë Ward")
    answers = _answers_with("R-1,P-1,Q-1,9,A café owns it.")
    conn, summary = small(
        tmp_path,
        **{"people.csv": people.encode("cp1252"), "survey_answers.csv": answers.encode("cp1252")},
    )
    assert summary.status == "succeeded"
    assert (
        conn.execute("SELECT full_name FROM people WHERE person_id = 'P-3'").fetchone()[0]
        == "Zoë Ward"
    )
    assert conn.execute(
        "SELECT text_redacted FROM spans WHERE source_kind = 'survey_answer'"
    ).fetchone()[0] == ("A café owns it.")
    rows = rule_rows(conn, QuarantineRule.FILE_ENCODING)
    assert sorted(r["reason"] for r in rows) == ["decoded_as=cp1252"] * 2
    assert {r["disposition"] for r in rows} == {"warned"}


@pytest.mark.parametrize("codec", ["utf-16", "utf-16-le", "utf-16-be"])
def test_int_p1_utf16_csv_with_a_bom_loads(tmp_path: Path, codec: str) -> None:
    def encode(text: str) -> bytes:
        data = text.encode(codec)
        return (
            data
            if codec == "utf-16"
            else {"utf-16-le": b"\xff\xfe", "utf-16-be": b"\xfe\xff"}[codec] + data
        )

    people = str(good_files()["people.csv"])
    conn, summary = small(tmp_path, **{"people.csv": encode(people)})
    assert summary.status == "succeeded"
    assert _count(conn, "people") == 5
    assert [r["reason"] for r in rule_rows(conn, QuarantineRule.FILE_ENCODING)] == [
        "decoded_as=utf-16"
    ]


def test_int_p1_bytes_that_fit_no_encoding_are_still_rejected(tmp_path: Path) -> None:
    conn, summary = small(tmp_path, **{"survey_questions.csv": b"question_id,text\nQ-1,\x81\x8d\n"})
    assert [r["disposition"] for r in rule_rows(conn, QuarantineRule.FILE_ENCODING)] == ["rejected"]
    assert summary.status == "partial"


def test_int_p1_utf8_stays_strict_for_meetings_and_docs(tmp_path: Path) -> None:
    conn, _ = small(tmp_path, **{"docs/latin.md": "# caf\xe9\n".encode("cp1252")})
    assert [r["disposition"] for r in rule_rows(conn, QuarantineRule.FILE_ENCODING)] == ["rejected"]


@pytest.mark.parametrize("delimiter", [";", "\t"])
def test_int_p2_delimiter_is_sniffed(tmp_path: Path, delimiter: str) -> None:
    answers = _answers_with("R-1,P-1,Q-1,9,Owned; clearly, yes").replace(",", delimiter)
    answers = answers.replace(f"Owned; clearly{delimiter} yes", '"Owned; clearly, yes"')
    conn, summary = small(
        tmp_path, **{"people.csv": _people_text(delimiter), "survey_answers.csv": answers}
    )
    assert summary.status == "succeeded"
    assert _count(conn, "people") == 5
    assert conn.execute(
        "SELECT text_redacted FROM spans WHERE source_kind = 'survey_answer'"
    ).fetchone()[0] == ("Owned; clearly, yes")


def test_int_p2_sep_line_is_honoured_and_kept_as_structure(tmp_path: Path) -> None:
    people = "sep=;\n" + _people_text(";")
    conn, summary = small(tmp_path, **{"people.csv": people})
    assert summary.status == "succeeded"
    assert _count(conn, "people") == 5
    first = conn.execute(
        "SELECT r.raw_text, r.status FROM raw_records r JOIN raw_files f USING (file_id)"
        " WHERE f.rel_path = 'people.csv' AND r.ordinal = 1"
    ).fetchone()
    assert (first["raw_text"], first["status"]) == ("sep=;", "structural")
    assert rule_rows(conn, QuarantineRule.CSV_FIELD_COUNT) == []


def test_int_p2_header_names_are_normalised_not_guessed(tmp_path: Path) -> None:
    header = "Person ID,Full-Name,Role,Team,Manager ID,Consent Named Quotes"
    conn, _ = small(tmp_path, **{"people.csv": _people_text(header=header)})
    assert _count(conn, "people") == 0  # "Full-Name" is full_name, not name: no fuzzy matching
    assert rule_rows(conn, QuarantineRule.CSV_MISSING_COLUMN)[0]["reason"] == "missing=name"
    header = "Person ID , NAME,Role,Team,Manager ID,Consent  Named-Quotes"
    conn, summary = small(tmp_path / "ok", **{"people.csv": _people_text(header=header)})
    assert summary.status == "succeeded"
    assert _count(conn, "people") == 5
    assert (
        conn.execute("SELECT manager_id FROM people WHERE person_id = 'P-2'").fetchone()[0] == "P-1"
    )


def test_int_p2_erasure_still_scrubs_a_semicolon_file(tmp_path: Path) -> None:
    pack = write_pack(tmp_path / "pack", {**good_files(), "people.csv": _people_text(";")})
    db_path = tmp_path / "e.db"
    build_database(pack, db_path)
    assert main(["erase", "P-2", "--db", str(db_path), "--yes", "--no-rederive"]) == 0
    conn = open_db(db_path)
    managers = [
        r[0] for r in conn.execute("SELECT manager_id FROM people WHERE person_id IN ('P-4','P-5')")
    ]
    assert managers == [None, None]
    raw = conn.execute("SELECT raw_text FROM raw_records WHERE raw_text LIKE 'P-4;%'").fetchone()[0]
    assert raw == "P-4;Dov Lane;Dispatcher;Ops;;yes"


def test_int_p3_one_unbalanced_quote_costs_one_row(tmp_path: Path) -> None:
    answers = _answers_with(
        "R-1,P-1,Q-1,9,Fine.",
        'R-2,P-2,Q-1,3,"He said never, honestly',
        "R-3,P-3,Q-1,2,Also fine.",
        'R-4,P-4,Q-1,4,"Quoted, and fine."',
    )
    conn, summary = small(tmp_path, **{"survey_answers.csv": answers})
    assert summary.status == "succeeded"  # a rejected row does not make the file partial-failed
    rows = rule_rows(conn, QuarantineRule.CSV_MALFORMED)
    assert [(r["locator"], r["disposition"], r["reason"]) for r in rows] == [
        ("row:3", "rejected", "unterminated_quote=1")
    ]
    assert sorted(r[0] for r in conn.execute("SELECT response_id FROM survey_responses")) == [
        "R-1",
        "R-3",
        "R-4",
    ]
    raw = conn.execute(
        "SELECT subject_person_id, line_start FROM raw_records WHERE record_id = ?",
        (rows[0]["record_id"],),
    ).fetchone()
    assert (raw["subject_person_id"], raw["line_start"]) == ("P-2", 3)
    assert (
        conn.execute("SELECT line_start FROM raw_records WHERE raw_text LIKE 'R-3,%'").fetchone()[0]
        == 4
    )


def test_int_p3_a_malformed_header_still_rejects_the_file(tmp_path: Path) -> None:
    conn, _ = small(tmp_path, **{"survey_questions.csv": 'question_id,"text\nQ-1,Is it clear?\n'})
    assert [r["disposition"] for r in rule_rows(conn, QuarantineRule.CSV_MALFORMED)] == ["rejected"]
    assert _count(conn, "survey_questions") == 0


def test_int_p4_person_id_matches_case_insensitively(tmp_path: Path) -> None:
    answers = _answers_with("R-1, p-2 ,Q-1,3,Nobody follows up.", "R-2,P-9,Q-1,3,Unknown id.")
    conn, _ = small(tmp_path, **{"survey_answers.csv": answers})
    assert conn.execute("SELECT person_id FROM survey_responses").fetchall()[0][0] == "P-2"
    assert (
        conn.execute("SELECT person_id FROM spans WHERE source_kind = 'survey_answer'").fetchone()[
            0
        ]
        == "P-2"
    )
    assert len(rule_rows(conn, QuarantineRule.SURVEY_UNKNOWN_PERSON)) == 1  # P-9 stays unknown


def test_int_p4_an_ambiguous_case_match_is_not_guessed(tmp_path: Path) -> None:
    people = str(good_files()["people.csv"]) + "p-2,Fay Moor,Courier,Ops,P-1,no\n"
    answers = _answers_with("R-1,P-2,Q-1,3,Exact match wins.", "R-2,p-2,Q-1,4,Exact match too.")
    conn, _ = small(tmp_path, **{"people.csv": people, "survey_answers.csv": answers})
    assert [
        r[0] for r in conn.execute("SELECT person_id FROM survey_responses ORDER BY response_id")
    ][:2] == [
        "P-2",
        "p-2",
    ]


@pytest.mark.parametrize(
    ("written", "stored"), [("7.0", 7), ("7/10", 7), ("10/10", 10), ("7.00", 7)]
)
def test_int_p5_scores_are_normalised_and_noted(tmp_path: Path, written: str, stored: int) -> None:
    conn, _ = small(
        tmp_path, **{"survey_answers.csv": _answers_with(f"R-1,P-1,Q-1,{written},Kept.")}
    )
    assert conn.execute("SELECT score FROM survey_responses").fetchone()[0] == stored
    row = rule_rows(conn, QuarantineRule.SURVEY_SCORE)[0]
    assert (row["disposition"], row["reason"]) == ("repaired", "column=score normalised=1")
    assert _count(conn, "spans") >= 1


@pytest.mark.parametrize("written", ["7.5", "11/10", "0/10", "7/5", "seven", "", "7.0.0"])
def test_int_p5_other_scores_stay_rejected(tmp_path: Path, written: str) -> None:
    # survey_responses.score is NOT NULL with a 1..10 CHECK: no way to keep a score-less answer
    conn, _ = small(
        tmp_path, **{"survey_answers.csv": _answers_with(f"R-1,P-1,Q-1,{written},Gone.")}
    )
    assert _count(conn, "survey_responses") == 0
    assert [r["disposition"] for r in rule_rows(conn, QuarantineRule.SURVEY_SCORE)] == ["rejected"]


def test_int_p5_plain_scores_leave_no_note(tmp_path: Path) -> None:
    conn, _ = small(tmp_path)
    assert rule_rows(conn, QuarantineRule.SURVEY_SCORE) == []


def test_int_p6_missing_questions_file_is_loud(tmp_path: Path) -> None:
    conn, summary = small(tmp_path, **{"survey_questions.csv": None})
    assert summary.status == "partial"
    assert summary.responses == 0
    rows = rule_rows(conn, QuarantineRule.FILE_MISSING)
    assert [(r["disposition"], r["reason"]) for r in rows] == [("warned", "kind=survey_questions")]
    assert len(rule_rows(conn, QuarantineRule.SURVEY_UNKNOWN_QUESTION)) == 5
    assert _count(conn, "people") == 5  # the rest of the pack still loads


def test_int_p6_answers_that_all_fail_make_the_run_partial(tmp_path: Path) -> None:
    answers = _answers_with("R-1,P-1,Q-9,5,x", "R-2,P-2,Q-9,5,y")
    _, summary = small(tmp_path, **{"survey_answers.csv": answers})
    assert summary.status == "partial"
    assert summary.responses == 0


def test_int_p6_a_pack_without_answers_rows_is_not_downgraded(tmp_path: Path) -> None:
    _, summary = small(tmp_path, **{"survey_answers.csv": _answers_with()})
    assert summary.status == "succeeded"


def _meeting(*turns: str) -> str:
    head = (
        "MEETING: Ops sync\nDATE: 5 January 2026\n"
        "ATTENDEES: Alba Rowe (Chief Executive); Bram Tully (Courier)\n\n"
    )
    return head + "".join(f"{t}\n" for t in turns)


def test_int_p7_twelve_hour_timestamps(tmp_path: Path) -> None:
    meeting = _meeting(
        "[10:00 AM] Alba Rowe: Morning.",
        "[10:00 pm] Alba Rowe: Evening.",
        "[12:05 am] Bram Tully: Just after midnight.",
        "[12:30PM] Bram Tully: Noon-ish.",
    )
    conn, _ = small(tmp_path, **{"meetings/2026-01-05-ops-sync.txt": meeting})
    times = [
        r[0]
        for r in conn.execute(
            "SELECT turn_time FROM spans WHERE source_kind = 'meeting_turn'"
            " AND meeting_id = '2026-01-05-ops-sync' ORDER BY seq"
        )
    ]
    assert times[-4:] == ["10:00", "22:00", "00:05", "12:30"]
    assert rule_rows(conn, QuarantineRule.MEETING_MALFORMED_LINE) == []


def test_int_p7_speaker_label_with_a_role(tmp_path: Path) -> None:
    meeting = _meeting(
        "[09:00] ALBA ROWE (Chief Executive): We ship Friday.", "[09:01] Bram (Courier): Ok."
    )
    conn, _ = small(tmp_path, **{"meetings/2026-01-05-ops-sync.txt": meeting})
    assert rule_rows(conn, QuarantineRule.MEETING_UNKNOWN_SPEAKER) == []
    span = conn.execute(
        "SELECT text_redacted, char_start FROM spans WHERE text_redacted LIKE 'We ship%'"
    ).fetchone()
    assert span["char_start"] == len("[09:00] ALBA ROWE (Chief Executive): ")


def test_int_p7_unknown_speaker_with_a_role_is_still_quarantined(tmp_path: Path) -> None:
    meeting = _meeting("[09:00] Zed Nobody (Visitor): Hello.")
    conn, _ = small(tmp_path, **{"meetings/2026-01-05-ops-sync.txt": meeting})
    assert len(rule_rows(conn, QuarantineRule.MEETING_UNKNOWN_SPEAKER)) == 1
    hint = conn.execute(
        "SELECT subject_hint FROM raw_records WHERE subject_hint IS NOT NULL"
    ).fetchone()[0]
    assert hint == "Zed Nobody"


@pytest.mark.parametrize(
    ("written", "stored"),
    [
        ("15/09/2026", "2026-09-15"),
        ("2026/09/15", "2026-09-15"),
        ("15.09.2026", "2026-09-15"),
        ("2026-09-15", "2026-09-15"),
        ("03/09/2026", None),  # D/M or M/D: not guessed
        ("31/02/2026", None),
    ],
)
def test_int_p8_meeting_header_dates(tmp_path: Path, written: str, stored: str | None) -> None:
    meeting = _meeting("[09:00] Alba Rowe: Hello.").replace("5 January 2026", written)
    conn, _ = small(tmp_path, **{"meetings/ops-sync.txt": meeting})
    row = conn.execute("SELECT meeting_date FROM meetings WHERE meeting_id = 'ops-sync'").fetchone()
    assert (row[0] if row else None) == stored
    if stored is None:
        assert rule_rows(conn, QuarantineRule.MEETING_HEADER)[0]["reason"] == "unusable=DATE"


def _ingest_and_erase(pack: Path, tmp_path: Path, person_id: str) -> sqlite3.Connection:
    db_path = tmp_path / "erase-case.db"
    build_database(pack, db_path)
    assert main(["erase", person_id, "--db", str(db_path), "--yes", "--no-rederive"]) == 0
    return open_db(db_path)


def test_int_erasure_reaches_rejected_rows_written_in_another_case(tmp_path: Path) -> None:
    answers = _answers_with(
        "R-1,p-2,Q-1,3,Zebra kept? no.",  # loaded
        'R-2,p-2,Q-2,3,"Quokka unterminated',  # malformed
        "R-3,p-2,Q-2,3,Walrus,too,many,cells",  # wrong width
        "R-4,P-3,Q-1,4,Another person.",
    )
    pack = write_pack(tmp_path / "pack", {**good_files(), "survey_answers.csv": answers})
    conn = _ingest_and_erase(pack, tmp_path, "P-2")
    assert (
        conn.execute(
            "SELECT COUNT(*) FROM raw_records WHERE subject_person_id COLLATE NOCASE = 'P-2'"
        ).fetchone()[0]
        == 0
    )
    left = " ".join(r[0] for r in conn.execute("SELECT raw_text FROM raw_records"))
    assert not any(word in left for word in ("Zebra", "Quokka", "Walrus"))
    assert "Another person." in left


def test_int_erasure_scrubs_a_manager_cell_in_another_case(tmp_path: Path) -> None:
    people = str(good_files()["people.csv"]).replace("Dispatcher,Ops,P-2", "Dispatcher,Ops,p-2")
    pack = write_pack(tmp_path / "pack", {**good_files(), "people.csv": people})
    conn = _ingest_and_erase(pack, tmp_path, "P-2")
    raw = conn.execute("SELECT raw_text FROM raw_records WHERE raw_text LIKE 'P-4,%'").fetchone()[0]
    assert raw == "P-4,Dov Lane,Dispatcher,Ops,,yes"


# ----------------------------------------------------------------------------- PR #5 review round


def _ingest_and_erase_code(
    pack: Path, tmp_path: Path, person_id: str
) -> tuple[int, sqlite3.Connection]:
    db_path = tmp_path / "round.db"
    build_database(pack, db_path)
    code = main(["erase", person_id, "--db", str(db_path), "--yes", "--no-rederive"])
    return code, open_db(db_path)


@pytest.mark.parametrize("target", ["P-3", "P-6"])
def test_int_erasure_survives_an_unclosed_quote_row_in_people(tmp_path: Path, target: str) -> None:
    people = str(good_files()["people.csv"]) + 'P-6,"Quincy Marsh,Courier,Ops,P-1,no\n'
    pack = write_pack(tmp_path / "pack", {**good_files(), "people.csv": people})
    conn0 = build(pack, tmp_path)[0]
    assert len(rule_rows(conn0, QuarantineRule.CSV_MALFORMED)) == 1
    code, conn = _ingest_and_erase_code(pack, tmp_path, target)
    assert code == 0
    left = " ".join(r[0] for r in conn.execute("SELECT raw_text FROM raw_records"))
    assert ("Quincy" in left) == (target != "P-6")


def _multiline_answers(prefix: str) -> str:
    return prefix + _answers_with(
        'R-1,P-1,Q-1,9,"First line,\nsecond line"',
        "R-2,P-2,Q-1,3,Plain.",
    )


@pytest.mark.parametrize("prefix", ["", "\n", "sep=,\n", "sep=,\n\n"])
def test_int_multiline_answer_loads_after_blank_or_sep_lines(tmp_path: Path, prefix: str) -> None:
    conn, _ = small(tmp_path, **{"survey_answers.csv": _multiline_answers(prefix)})
    assert rule_rows(conn, QuarantineRule.CSV_MALFORMED) == []
    assert sorted(r[0] for r in conn.execute("SELECT response_id FROM survey_responses")) == [
        "R-1",
        "R-2",
    ]


def test_int_utf8_file_with_one_bad_byte_is_rejected_not_mojibake(tmp_path: Path) -> None:
    people = str(good_files()["people.csv"]).replace("Cleo Ward", "Zoë Ward").encode("utf-8")
    conn, _ = small(tmp_path, **{"people.csv": people.replace(b"Dov", b"D\xa0v")})
    assert [r["disposition"] for r in rule_rows(conn, QuarantineRule.FILE_ENCODING)] == ["rejected"]
    assert _count(conn, "people") == 0


def test_int_genuine_cp1252_file_still_loads(tmp_path: Path) -> None:
    people = str(good_files()["people.csv"]).replace("Cleo Ward", "Zoë Ward").encode("cp1252")
    conn, _ = small(tmp_path, **{"people.csv": people})
    assert [r["disposition"] for r in rule_rows(conn, QuarantineRule.FILE_ENCODING)] == ["warned"]
    assert _count(conn, "people") == 5


def test_int_unclosed_quote_in_last_column_does_not_swallow_the_next_row(tmp_path: Path) -> None:
    answers = _answers_with(
        'R-1,P-1,Q-1,9,"Lost quote here',
        'R-2,P-2,Q-1,3,"Walrus words quoted"',
        "R-3,P-3,Q-1,2,Fine.",
    )
    pack = write_pack(tmp_path / "pack", {**good_files(), "survey_answers.csv": answers})
    conn0 = build(pack, tmp_path)[0]
    assert [r["locator"] for r in rule_rows(conn0, QuarantineRule.CSV_MALFORMED)] == ["row:2"]
    assert sorted(r[0] for r in conn0.execute("SELECT response_id FROM survey_responses")) == [
        "R-2",
        "R-3",
    ]
    code, conn = _ingest_and_erase_code(pack, tmp_path, "P-2")
    assert code == 0
    assert "Walrus" not in " ".join(r[0] for r in conn.execute("SELECT raw_text FROM raw_records"))


# ------------------------------------------------------------ PR #5 approval follow-ups


def test_int_erasure_blanks_the_id_in_another_persons_malformed_row(tmp_path: Path) -> None:
    people = str(good_files()["people.csv"]) + 'P-6,"Quincy Marsh,Courier,Ops,p-2,no\n'
    pack = write_pack(tmp_path / "pack", {**good_files(), "people.csv": people})
    code, conn = _ingest_and_erase_code(pack, tmp_path, "P-2")
    assert code == 0
    raws = [r[0] for r in conn.execute("SELECT raw_text FROM raw_records")]
    assert not any("p-2" in raw.casefold() for raw in raws)
    assert 'P-6,"Quincy Marsh,Courier,Ops,,no' in raws


def test_int_cp1252_german_text_with_a_curly_quote_after_sharp_s_loads(tmp_path: Path) -> None:
    people = str(good_files()["people.csv"]).replace("Cleo Ward", "Zoë Wäß” Müller")
    conn, _ = small(tmp_path, **{"people.csv": people.encode("cp1252")})
    assert [r["disposition"] for r in rule_rows(conn, QuarantineRule.FILE_ENCODING)] == ["warned"]
    assert conn.execute("SELECT full_name FROM people WHERE person_id = 'P-3'").fetchone()[0] == (
        "Zoë Wäß” Müller"
    )


# ----------------------------------------------------------------------------- round 4


def _all_raw(conn: sqlite3.Connection) -> str:
    return " ".join(r[0] for r in conn.execute("SELECT raw_text FROM raw_records"))


@pytest.mark.parametrize(
    "row", ['P-6,"Quincy Marsh,Courier,Ops,P-1,no', 'P-6,Quincy Marsh,Courier,Ops,P-1,"no']
)
def test_int_erasing_a_person_whose_own_row_is_malformed_removes_name_everywhere(
    tmp_path: Path, row: str
) -> None:
    people = str(good_files()["people.csv"]) + row + "\n"
    meeting = _meeting(
        "[09:00] Alba Rowe: Opening.", "[09:01] Quincy Marsh: Quincy words here."
    ).replace("Bram Tully (Courier)", "Quincy Marsh (Courier)")
    pack = write_pack(
        tmp_path / "pack",
        {**good_files(), "people.csv": people, "meetings/2026-01-05-ops-sync.txt": meeting},
    )
    code, conn = _ingest_and_erase_code(pack, tmp_path, "P-6")
    assert code == 0
    left = _all_raw(conn)
    assert "Quincy" not in left


@pytest.mark.parametrize(
    "line",
    [
        "09:03 Bram Tully: Late words.",
        "(09:04) Bram Tully: Late words.",
        "[09:06] Bram Tully - Late words.",
    ],
)
def test_int_turn_like_lines_are_never_credited_to_the_previous_speaker(
    tmp_path: Path, line: str
) -> None:
    meeting = _meeting("[09:00] Alba Rowe: Opening.", line, "tail of that line")
    pack = write_pack(
        tmp_path / "pack", {**good_files(), "meetings/2026-01-05-ops-sync.txt": meeting}
    )
    conn0 = build(pack, tmp_path)[0]
    assert not any(
        "Late words" in (r[0] or "")
        for r in conn0.execute("SELECT text_redacted FROM spans WHERE person_id = 'P-1'")
    )
    code, conn = _ingest_and_erase_code(pack, tmp_path, "P-2")
    assert code == 0
    left = _all_raw(conn)
    assert "Late words" not in left
    assert "tail of that line" not in left
    assert "Opening." in left


def test_int_continuation_after_an_unresolved_speaker_is_erased_with_them(tmp_path: Path) -> None:
    # "Quincy" alone is ambiguous between two people, so the turn is unresolved (D-09)
    people = (
        str(good_files()["people.csv"])
        + "P-6,Quincy Marsh,Courier,Ops,P-1,no\nP-7,Quincy Vale,Courier,Ops,P-1,no\n"
    )
    meeting = _meeting("[09:00] Quincy: Opening.", "carried on in the next line")
    pack = write_pack(
        tmp_path / "pack",
        {**good_files(), "people.csv": people, "meetings/2026-01-05-ops-sync.txt": meeting},
    )
    conn0 = build(pack, tmp_path)[0]
    assert "carried on" in _all_raw(conn0)
    code, conn = _ingest_and_erase_code(pack, tmp_path, "P-6")
    assert code == 0
    assert "carried on" not in _all_raw(conn)


def test_int_renamed_answer_text_column_is_loud(tmp_path: Path) -> None:
    answers = "response_id,person_id,question_id,score,answer\nR-1,P-1,Q-1,9,Some words.\n"
    conn, summary = small(tmp_path, **{"survey_answers.csv": answers})
    assert summary.status == "partial"
    rows = [
        r
        for r in rule_rows(conn, QuarantineRule.CSV_MISSING_COLUMN)
        if r["reason"].startswith("missing=answer_text")
    ]
    assert [r["reason"] for r in rows] == ["missing=answer_text unknown_columns=1"]


def test_int_answer_text_is_optional_when_nothing_else_is_unknown(tmp_path: Path) -> None:
    answers = "response_id,person_id,question_id,score\nR-1,P-1,Q-1,9\n"
    _, summary = small(tmp_path, **{"survey_answers.csv": answers})
    assert summary.status == "succeeded"


@pytest.mark.parametrize("junk", ["  \r\n,,,\r\n", ";;;\n \t \n"])
def test_int_junk_lines_above_the_header_are_skipped(tmp_path: Path, junk: str) -> None:
    people = junk + str(good_files()["people.csv"])
    conn, summary = small(tmp_path, **{"people.csv": people})
    assert summary.status == "succeeded"
    assert _count(conn, "people") == 5
    assert rule_rows(conn, QuarantineRule.CSV_FIELD_COUNT) == []
