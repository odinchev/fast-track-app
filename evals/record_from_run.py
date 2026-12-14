"""Re-record the synthetic messy recording from the database of a real (live) gate run.

    uv run python -m evals.record_from_run PATH_TO_RUN_DB

Takes the analysis, synthesis candidates and their verified evidence from the run. The extract
and ask scripts stay as they are (hand-authored; extract is re-recorded after the next live run
that uses the current prompt). Synthetic pack only: the output holds invented text.
"""

from __future__ import annotations

import json
import sqlite3
import sys
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parent.parent
OUT = ROOT / "evals" / "recorded" / "messy.json"


def _analyze(conn: sqlite3.Connection) -> dict[str, Any]:
    claims = {
        r["span_id"]: r
        for r in conn.execute("SELECT span_id, claim, stance, quote_text FROM team_claims")
    }
    tags: dict[str, set[str]] = {}
    for r in conn.execute("SELECT span_id, tag FROM span_tags WHERE origin = 'llm'"):
        tags.setdefault(r["span_id"], set()).add(r["tag"])
    glosses = {
        r["span_id"]: r
        for r in conn.execute("SELECT span_id, gloss_en, detected_lang FROM span_glosses")
    }
    out: dict[str, Any] = {}
    for r in conn.execute(
        "SELECT span_id, text, question_id FROM v_spans_safe"
        " WHERE source_kind = 'survey_answer' ORDER BY question_id, span_id"
    ):
        claim = claims.get(r["span_id"])
        gloss = glosses.get(r["span_id"])
        entry: dict[str, Any] = {
            "find": r["text"],
            "claim": claim["claim"] if claim else None,
            "stance": claim["stance"] if claim else "neutral",
            "quote": claim["quote_text"] if claim else None,
            "self_identifying": "self_identifying" in tags.get(r["span_id"], set()),
            "sensitive": "sensitive" in tags.get(r["span_id"], set()),
            "detected_lang": gloss["detected_lang"] if gloss else "en",
            "gloss_en": gloss["gloss_en"] if gloss else None,
        }
        out.setdefault(r["question_id"], {"answers": []})["answers"].append(entry)
    return out


def _statements(recording: dict[str, Any]) -> list[tuple[str, list[str]]]:
    """(statement, evidence quotes) of the recorded extraction items."""
    return [
        (item["statement"], [q["quote"] for q in item["evidence"]])
        for unit in recording["extract"].values()
        for item in unit["items"]
    ]


def _synthesize(conn: sqlite3.Connection, recording: dict[str, Any]) -> dict[str, Any]:
    statements = _statements(recording)
    texts = {
        r["question_id"]: r["text"]
        for r in conn.execute(
            "SELECT question_id, MAX(question_text) AS text FROM v_spans_safe"
            " WHERE question_id IS NOT NULL GROUP BY question_id"
        )
    }
    candidates = []
    for f in conn.execute(
        "SELECT finding_id, title, topic, leadership_position, team_reality, question_ids"
        " FROM findings ORDER BY rank IS NULL, rank, finding_id"
    ):
        evidence: dict[str, list[dict[str, str]]] = {"leadership": [], "team": []}
        lead_texts: list[str] = []
        for e in conn.execute(
            "SELECT e.side AS side, e.quote_text AS quote, v.text AS text FROM finding_evidence e"
            " JOIN v_spans_safe v ON v.span_id = e.span_id WHERE e.finding_id = ?"
            " ORDER BY e.side, e.ordinal",
            (f["finding_id"],),
        ):
            evidence[e["side"]].append({"quote": e["quote"]})
            if e["side"] == "leadership":
                lead_texts.append(e["text"])
        refs = [
            f"@{statement}"
            for statement, quotes in statements
            if any(q in text for q in quotes for text in lead_texts)
        ]
        if not (evidence["leadership"] and evidence["team"]):
            continue
        candidates.append(
            {
                "title": f["title"],
                "topic": f["topic"],
                "question_refs": [
                    f"@{texts[q]}" for q in json.loads(f["question_ids"]) if q in texts
                ],
                "commitment_refs": list(dict.fromkeys(refs)),
                "leadership_position": f["leadership_position"],
                "team_reality": f["team_reality"],
                "leadership_evidence": evidence["leadership"],
                "team_evidence": evidence["team"],
            }
        )
    return {"candidates": candidates}


def main(argv: list[str]) -> int:
    conn = sqlite3.connect(f"file:{argv[1]}?mode=ro", uri=True)
    conn.row_factory = sqlite3.Row
    recording = json.loads(OUT.read_text(encoding="utf-8"))
    recording["analyze"] = _analyze(conn)
    recording["synthesize"] = _synthesize(conn, recording)
    recording["judge"] = {}
    OUT.write_text(json.dumps(recording, indent=1, ensure_ascii=False) + "\n", encoding="utf-8")
    n = len(recording["synthesize"]["candidates"])
    print(f"re-recorded analyze and synthesize from the run ({n} candidates)")
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv))
