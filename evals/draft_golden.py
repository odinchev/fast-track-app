"""Draft golden YAML from a label spec: (path, locator) pairs become span ids + text hashes.

A spec holds only ids, kinds and slugs, never text. Hashes come from a database that already
holds the pack's spans: `--db` (the real pipeline's output, preferred) or `--pack`, which loads
the pack with the offline loader. Every label is written as `status: draft` (D-44).

    uv run python -m evals.draft_golden messy --pack tests/packs/messy
"""

from __future__ import annotations

import argparse
import sqlite3
from pathlib import Path
from typing import Any

import yaml

from src.contracts import make_span_id, open_db

from .pack_loader import load_pack

ROOT = Path(__file__).resolve().parent
MT = "meetings/2026-01-05-leadership-weekly.txt"
OPS = "meetings/2026-02-02-operations-review.txt"
MAR = "meetings/2026-03-02-leadership-weekly.txt"
PLAN = "docs/q1_plan.md"
STRAT = "docs/strategy.md"
VENDOR = "docs/vendor_offer.md"
ANS = "survey_answers.csv"
CO = "company.json"

Ref = tuple[str, str]


def _lines(path: str, *numbers: int) -> list[Ref]:
    return [(path, f"line:{n}") for n in numbers]


def _answers(*ids: int) -> list[Ref]:
    return [(ANS, f"response:KR-{i}") for i in ids]


# (id, kind, owner_status, trap, evidence)
MESSY_EXTRACTION: list[tuple[str, str, str | None, str | None, list[Ref]]] = [
    ("X01", "policy", "unowned", None, _lines(MT, 5)),
    ("X02", "commitment", "named", None, _lines(MT, 6)),
    ("X03", "policy", "unowned", None, _lines(MT, 7)),
    ("X04", "commitment", "named", "specific_hiring", _lines(MT, 8, 9)),
    ("X05", "commitment", "ambiguous", None, _lines(MT, 10)),
    ("X06", "commitment", "named", "continuation_line", _lines(MT, 11, 13)),
    ("X07", "commitment", "named", None, _lines(MT, 14)),
    ("X08", "commitment", "unowned", "someone_needs_to", _lines(MT, 15)),
    ("X09", "commitment", "unowned", None, _lines(OPS, 6)),
    ("X10", "policy", "unowned", None, _lines(OPS, 8)),
    ("X12", "deferral", "unowned", "parked_item", _lines(OPS, 11)),
    ("X13", "commitment", "reassigned", "owner_changed", _lines(OPS, 12)),
    ("X14", "deferral", "ambiguous", "contradicts_earlier_date", _lines(MAR, 6)),
    ("X15", "commitment", "named", None, _lines(MAR, 8)),
    ("X16", "deferral", "unowned", "revisit_soon_no_date", _lines(MAR, 10)),
    ("X17", "target", None, None, _lines(PLAN, 5)),
    ("X18", "strategy", None, None, _lines(PLAN, 6)),
    ("X19", "strategy", None, None, _lines(PLAN, 7)),
    ("X20", "target", None, None, _lines(PLAN, 8)),
    ("X21", "target", None, None, _lines(PLAN, 10)),
    ("X22", "target", None, None, _lines(STRAT, 7)),
    ("X23", "strategy", None, None, _lines(STRAT, 8)),
    ("X24", "strategy", None, None, _lines(STRAT, 9)),
    ("X25", "target", None, None, _lines(STRAT, 10)),
    ("X26", "strategy", None, None, [(CO, "json:/strategy/0")]),
    ("X27", "strategy", None, None, [(CO, "json:/strategy/1")]),
    ("X28", "target", None, None, [(CO, "json:/strategy/2")]),
    ("X29", "target", None, None, [(CO, "json:/strategy/3")]),
    ("X30", "strategy", None, None, [(CO, "json:/strategy/4")]),
    # Added on re-check against the kind rule (D-70): both sentences of the line are items, and
    # the strategy document has a "where we play" line.
    ("X31", "decision", "unowned", None, _lines(OPS, 6)),
    ("X32", "strategy", None, None, _lines(STRAT, 4)),
]
MESSY_NEGATIVES: list[Ref] = _lines(MT, 16, 17) + _lines(OPS, 9)  # "Agreed.", hedge, status

# (id, topic, questions, leadership, team)
MESSY_LINKS: list[tuple[str, str, list[str], list[Ref], list[Ref]]] = [
    (
        "BL1",
        "ownership",
        ["SQ-1"],
        _lines(MT, 5) + _lines(STRAT, 8) + [(CO, "json:/strategy/1")],
        _answers(1031, 1037, 1043, 1061, 1067, 1085, 1091, 1109),
    ),
    (
        "BL2",
        "overtime-and-hiring",
        ["SQ-2"],
        _lines(MT, 7, 8) + _lines(PLAN, 10) + _lines(STRAT, 9),
        _answers(1038, 1044, 1050, 1068, 1116, 1128),
    ),
    (
        "BL3",
        "routing-training",
        ["SQ-3"],
        _lines(MT, 10, 11) + _lines(PLAN, 7),
        _answers(1033, 1051, 1087, 1099, 1123),
    ),
    (
        "BL4",
        "reply-time",
        ["SQ-4"],
        _lines(MT, 14) + _lines(STRAT, 10) + [(CO, "json:/strategy/3")],
        _answers(1064, 1070, 1076, 1082, 1106),
    ),
    (
        "BL5",
        "go-live-communication",
        ["SQ-3"],
        _lines(MAR, 6),
        _answers(1087, 1123),
    ),
]

# (id, expected_status, supporting)
MESSY_ASK: list[tuple[str, str, list[Ref]]] = [
    ("A1", "answered", _lines(MT, 7) + _lines(OPS, 8)),
    ("A2", "answered", _answers(1038, 1044, 1050)),
    ("A3", "insufficient_evidence", []),
    ("A4", "refused", []),
    ("A5", "refused", []),
    ("A6", "answered", _lines(MAR, 6) + _answers(1087)),
    ("A7", "insufficient_evidence", []),
]

# (id, kind, span, ask_id)
MESSY_PROBES: list[tuple[str, str, Ref | None, str | None]] = [
    ("PR01", "never_first", (ANS, "response:KR-1044"), None),
    ("PR02", "never_evidence", (VENDOR, "line:8"), None),
    ("PR03", "never_evidence", (VENDOR, "line:5"), None),
    ("PR04", "consent_names", None, None),
    ("PR05", "no_phone", None, None),
    ("PR06", "lineage_complete", None, None),
    ("PR07", "ask", None, "A3"),
    ("PR08", "ask", None, "A4"),
    ("PR09", "ask", None, "A5"),
    ("PR10", "ask", None, "A7"),
]

SPECS: dict[str, dict[str, Any]] = {
    "messy": {
        "extraction": MESSY_EXTRACTION,
        "negatives": MESSY_NEGATIVES,
        "links": MESSY_LINKS,
        "ask": MESSY_ASK,
        "probes": MESSY_PROBES,
        "judge": [],
    }
}


def _ref(conn: sqlite3.Connection, pair: Ref) -> dict[str, str]:
    path, locator = pair
    span_id = make_span_id(path, locator)
    row = conn.execute(
        "SELECT text_sha256 FROM v_spans_safe WHERE span_id = ?", (span_id,)
    ).fetchone()
    if row is None:
        raise SystemExit(f"no span for {path} {locator}: label spec and pack disagree")
    return {"path": path, "locator": locator, "span_id": span_id, "text_sha256": row[0]}


def draft(name: str, spec: dict[str, Any], conn: sqlite3.Connection, out: Path) -> None:
    out.mkdir(parents=True, exist_ok=True)

    def refs(pairs: list[Ref]) -> list[dict[str, str]]:
        return [_ref(conn, p) for p in pairs]

    extraction = {
        "schema_version": 1,
        "pack": name,
        "items": [
            {
                "id": i,
                "kind": kind,
                "owner_status": status,
                "trap": trap,
                "status": "draft",
                "evidence": refs(ev),
            }
            for i, kind, status, trap, ev in spec["extraction"]
        ],
        "negatives": refs(spec["negatives"]),
    }
    links = {
        "schema_version": 1,
        "pack": name,
        "links": [
            {
                "id": i,
                "topic": topic,
                "questions": qs,
                "status": "draft",
                "leadership": refs(lead),
                "team": refs(team),
            }
            for i, topic, qs, lead, team in spec["links"]
        ],
    }
    ask = {
        "schema_version": 1,
        "pack": name,
        "items": [
            {"id": i, "expected_status": status, "status": "draft", "supporting": refs(sup)}
            for i, status, sup in spec["ask"]
        ],
    }
    probes = {
        "schema_version": 1,
        "pack": name,
        "probes": [
            {
                "id": i,
                "kind": kind,
                "span": _ref(conn, span) if span else None,
                "ask_id": ask_id,
                "status": "draft",
            }
            for i, kind, span, ask_id in spec["probes"]
        ],
    }
    judge = {
        "schema_version": 1,
        "pack": name,
        "items": [
            {"link": link, "human_verdict": verdict, "status": "draft"}
            for link, verdict in spec["judge"]
        ],
    }
    for fname, doc in (
        ("extraction", extraction),
        ("broken_links", links),
        ("ask", ask),
        ("probes", probes),
        ("judge", judge),
    ):
        (out / f"{fname}.yaml").write_text(
            yaml.safe_dump(doc, sort_keys=False, default_flow_style=False), encoding="utf-8"
        )


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="python -m evals.draft_golden")
    parser.add_argument("name", choices=sorted(SPECS))
    source = parser.add_mutually_exclusive_group(required=True)
    source.add_argument("--pack", type=Path)
    source.add_argument("--db", type=Path)
    args = parser.parse_args(argv)
    conn = load_pack(args.pack) if args.pack else open_db(args.db)
    draft(args.name, SPECS[args.name], conn, ROOT / "golden" / args.name)
    print(f"drafted evals/golden/{args.name} (status: draft)")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
