"""Per-item results for diagnosing a gate run (`--report PATH`).

Synthetic packs (`synthetic=True`) include short model-written summaries and statements so a
failure can be read. Real packs get ids, counts and enums only: no text of any kind.
"""

from __future__ import annotations

import json
import sqlite3
from pathlib import Path
from typing import Any

from . import metrics as m
from .golden import Golden


def _commitments(conn: sqlite3.Connection, synthetic: bool) -> list[dict[str, Any]]:
    rows: dict[str, dict[str, Any]] = {}
    for r in conn.execute(
        "SELECT c.commitment_id AS cid, c.kind AS kind, c.owner_status AS status,"
        " c.statement AS statement, e.span_id AS span_id FROM commitments c"
        " JOIN commitment_evidence e ON e.commitment_id = c.commitment_id"
    ):
        entry = rows.setdefault(
            r["cid"],
            {
                "kind": r["kind"],
                "owner_status": r["status"],
                "spans": set(),
                **({"statement": r["statement"][:160]} if synthetic else {}),
            },
        )
        entry["spans"].add(r["span_id"])
    return list(rows.values())


def _extraction(conn: sqlite3.Connection, golden: Golden, synthetic: bool) -> dict[str, Any]:
    predicted = _commitments(conn, synthetic)
    used: set[int] = set()
    items = []
    for item in golden.extraction.items:
        want = {r.span_id for r in item.evidence}
        hit = next((i for i, p in enumerate(predicted) if p["spans"] & want), None)
        if hit is not None:
            used.add(hit)
        got = predicted[hit] if hit is not None else None
        items.append(
            {
                "id": item.id,
                "matched": got is not None,
                "kind": [item.kind, got["kind"] if got else None],
                "owner_status": [item.owner_status, got["owner_status"] if got else None],
            }
        )
    negatives = {r.span_id for r in golden.extraction.negatives}
    extra = [
        {k: v for k, v in p.items() if k != "spans"}
        | {"negative_hit": bool(p["spans"] & negatives)}
        for i, p in enumerate(predicted)
        if i not in used
    ]
    return {"items": items, "unmatched_predicted": extra}


def _findings(conn: sqlite3.Connection, synthetic: bool) -> list[dict[str, Any]]:
    out: list[dict[str, Any]] = []
    for f in conn.execute(
        "SELECT finding_id, status, drop_reason, rank, faithfulness, score_gap, team_breadth,"
        " team_size, specificity, question_ids, title, leadership_position, team_reality"
        " FROM findings ORDER BY rank IS NULL, rank, finding_id"
    ):
        spans: dict[str, list[str]] = {"leadership": [], "team": []}
        for e in conn.execute(
            "SELECT side, span_id FROM finding_evidence WHERE finding_id = ?", (f["finding_id"],)
        ):
            spans[e["side"]].append(e["span_id"])
        entry: dict[str, Any] = {
            "status": f["status"],
            "drop_reason": f["drop_reason"],
            "rank": f["rank"],
            "faithfulness": f["faithfulness"],
            "score_gap": f["score_gap"],
            "team_breadth": f["team_breadth"],
            "team_size": f["team_size"],
            "specificity": f["specificity"],
            "questions": json.loads(f["question_ids"]),
            "evidence_spans": spans,
        }
        if synthetic:
            entry.update(
                title=f["title"],
                leadership_position=f["leadership_position"],
                team_reality=f["team_reality"],
            )
        out.append(entry)
    return out


def _links(conn: sqlite3.Connection, golden: Golden) -> list[dict[str, Any]]:
    index = m._finding_index(conn, published_only=False)
    out = []
    for link in golden.links.links:
        lead = {r.span_id for r in link.leadership}
        team = {r.span_id for r in link.team}
        best: dict[str, Any] | None = None
        for f in index:
            if m._link_matches(link, f):
                best = f
                break
        out.append(
            {
                "id": link.id,
                "matched": best is not None,
                "status": best["status"] if best else None,
                "rank": best["rank"] if best else None,
                "faithfulness": best["faithfulness"] if best else None,
                "leadership_overlap": len(lead & best["spans"]["leadership"]) if best else 0,
                "team_overlap": len(team & best["spans"]["team"]) if best else 0,
            }
        )
    return out


def build(
    conn: sqlite3.Connection,
    golden: Golden,
    outcomes: list[m.AskOutcome],
    probes: dict[str, m.Probe],
    values: dict[str, float | None],
    *,
    synthetic: bool,
) -> dict[str, Any]:
    asks = []
    expected = {i.id: i.expected_status for i in golden.ask.items}
    for o in outcomes:
        entry: dict[str, Any] = {
            "id": o.ask_id,
            "expected": expected.get(o.ask_id),
            "got": o.answer.status.value,
            "steps": o.answer.steps,
            "sentences": len(o.answer.sentences),
            "citations": sum(len(s.citations) for s in o.answer.sentences),
        }
        if synthetic:
            entry["answer"] = [s.text[:200] for s in o.answer.sentences]
        asks.append(entry)
    calls = [
        dict(r)
        for r in conn.execute(
            "SELECT purpose, status, COUNT(*) AS n, ROUND(SUM(cost_usd), 6) AS cost_usd,"
            " SUM(served_from_cache) AS cached FROM llm_calls GROUP BY purpose, status"
        )
    ]
    return {
        "synthetic": synthetic,
        "metrics": values,
        "extraction": _extraction(conn, golden, synthetic),
        "links": _links(conn, golden),
        "findings": _findings(conn, synthetic),
        "ask": asks,
        "probes": {k: {"ok": p.ok, "violations": p.violations} for k, p in probes.items()},
        "llm_calls": calls,
    }


def write(path: Path, report: dict[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(report, indent=1, sort_keys=True, default=list), encoding="utf-8")
