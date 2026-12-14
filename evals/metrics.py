"""Eval metrics (SPEC §13). Every number is computed from the database and the golden labels.

Nothing here prints or returns customer text: results are floats, counts and label ids.

Matching rules (documented in evals/README.md):
* extraction: a predicted commitment matches a golden item when the kinds are equal and their
  evidence spans overlap. recall = matched golden / golden; precision = matched predicted /
  predicted. owner accuracy = among matched items that carry an owner_status label, the share
  whose predicted owner_status equals it.
* broken links: a golden link is recalled when one of the top-5 published findings shares a
  question id with it, or overlaps its evidence spans on both sides.
"""

from __future__ import annotations

import csv
import json
import re
import sqlite3
from collections.abc import Iterable
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from src.contracts import AskAnswer, AskStatus, find_phone_spans, verify_quote

from .golden import Golden, LinkItem

_YES = {"yes", "y", "true", "1"}


@dataclass(slots=True)
class AskOutcome:
    ask_id: str
    answer: AskAnswer


@dataclass(slots=True)
class Probe:
    ok: bool
    violations: list[str] = field(default_factory=list)


def _ratio(num: float, den: float) -> float | None:
    return None if den == 0 else num / den


# ----------------------------------------------------------------------------- extraction


def extraction_metrics(conn: sqlite3.Connection, golden: Golden) -> dict[str, float | None]:
    """Strict (span overlap and kind, gated) plus `extraction_f1_any_kind` (span overlap only,
    reported and not gated), so detection failures and typing failures can be told apart."""
    strict = _extraction(conn, golden, require_kind=True)
    loose = _extraction(conn, golden, require_kind=False)
    strict["extraction_f1_any_kind"] = loose["extraction_f1"]
    return strict


def _extraction(
    conn: sqlite3.Connection, golden: Golden, *, require_kind: bool
) -> dict[str, float | None]:
    predicted: dict[str, dict[str, Any]] = {}
    for r in conn.execute(
        "SELECT c.commitment_id AS cid, c.kind AS kind, c.owner_status AS status,"
        " e.span_id AS span_id FROM commitments c"
        " JOIN commitment_evidence e ON e.commitment_id = c.commitment_id"
    ):
        entry = predicted.setdefault(
            r["cid"], {"kind": r["kind"], "status": r["status"], "spans": set()}
        )
        entry["spans"].add(r["span_id"])
    matched_pred: set[str] = set()
    matched_gold = 0
    owner_total = 0
    owner_ok = 0
    for item in golden.extraction.items:
        gold_spans = {r.span_id for r in item.evidence}
        hits = [
            (cid, p)
            for cid, p in predicted.items()
            if (p["kind"] == item.kind or not require_kind) and p["spans"] & gold_spans
        ]
        if not hits:
            continue
        matched_gold += 1
        matched_pred.update(cid for cid, _ in hits)
        if item.owner_status is not None:
            owner_total += 1
            owner_ok += int(any(p["status"] == item.owner_status for _, p in hits))
    precision = _ratio(len(matched_pred), len(predicted))
    recall = _ratio(matched_gold, len(golden.extraction.items))
    if precision is None or recall is None or precision + recall == 0:
        f1 = 0.0 if recall is not None else None
    else:
        f1 = 2 * precision * recall / (precision + recall)
    return {
        "extraction_precision": precision,
        "extraction_recall": recall,
        "extraction_f1": f1,
        "owner_accuracy": _ratio(owner_ok, owner_total),
    }


# ----------------------------------------------------------------------------- quotes


def verbatim_rate(conn: sqlite3.Connection, outcomes: Iterable[AskOutcome]) -> float | None:
    """Share of stored and served quotes that re-verify byte for byte against their span."""
    total = ok = 0
    columns = "span_id, quote_start, quote_end, quote_text"
    sql = {
        table: f"SELECT {columns} FROM {table}"  # noqa: S608  # fixed table names
        for table in ("commitment_evidence", "team_claims", "finding_evidence")
    }
    texts = {
        r["span_id"]: r["text"] for r in conn.execute("SELECT span_id, text FROM v_spans_safe")
    }
    for query in sql.values():
        for r in conn.execute(query):
            total += 1
            ok += int(
                r["span_id"] in texts
                and verify_quote(
                    r["quote_text"], texts[r["span_id"]], r["quote_start"], r["quote_end"]
                )
            )
    for outcome in outcomes:
        for sentence in outcome.answer.sentences:
            for c in sentence.citations:
                total += 1
                ok += int(
                    c.span_id in texts and verify_quote(c.text, texts[c.span_id], c.start, c.end)
                )
    return _ratio(ok, total)


def judge_supported(conn: sqlite3.Connection) -> float | None:
    """Share of every judged candidate (published or dropped) that the judge passed."""
    row = conn.execute(
        "SELECT COUNT(*) AS n, COALESCE(SUM(faithfulness = 'pass'), 0) AS ok FROM findings"
        " WHERE faithfulness <> 'unchecked'"
    ).fetchone()
    if row["n"] == 0:
        return None
    return float(row["ok"]) / float(row["n"])


# ----------------------------------------------------------------------------- broken links


def _finding_index(conn: sqlite3.Connection, *, published_only: bool) -> list[dict[str, Any]]:
    where = "WHERE status = 'published'" if published_only else ""
    findings = conn.execute(
        f"SELECT finding_id, rank, status, faithfulness, question_ids FROM findings {where}"  # noqa: S608
        " ORDER BY rank IS NULL, rank, finding_id"
    ).fetchall()
    out = []
    for f in findings:
        spans: dict[str, set[str]] = {"leadership": set(), "team": set()}
        for e in conn.execute(
            "SELECT side, span_id FROM finding_evidence WHERE finding_id = ?", (f["finding_id"],)
        ):
            spans[e["side"]].add(e["span_id"])
        out.append(
            {
                "rank": f["rank"],
                "status": f["status"],
                "faithfulness": f["faithfulness"],
                "questions": set(json.loads(f["question_ids"])),
                "spans": spans,
            }
        )
    return out


def _link_matches(link: LinkItem, finding: dict[str, Any]) -> bool:
    if set(link.questions) & finding["questions"]:
        return True
    lead = {r.span_id for r in link.leadership} & finding["spans"]["leadership"]
    team = {r.span_id for r in link.team} & finding["spans"]["team"]
    return bool(lead and team)


def _evidence_overlap(link: LinkItem, finding: dict[str, Any]) -> bool:
    """Same broken link: shared quoted spans on BOTH sides (question ids alone are not enough)."""
    lead = {r.span_id for r in link.leadership} & finding["spans"]["leadership"]
    team = {r.span_id for r in link.team} & finding["spans"]["team"]
    return bool(lead and team)


def topic_recall_at_5(conn: sqlite3.Connection, golden: Golden) -> float | None:
    top = [f for f in _finding_index(conn, published_only=True) if f["rank"] <= 5]
    hits = sum(1 for link in golden.links.links if any(_link_matches(link, f) for f in top))
    return _ratio(hits, len(golden.links.links))


def judge_agreement(conn: sqlite3.Connection, golden: Golden) -> dict[str, float | None]:
    """Judge vs human on human_verified labels only (D-44). n counts verified, matched items."""
    findings = _finding_index(conn, published_only=False)
    links = {link.id: link for link in golden.links.links}
    pairs: list[tuple[str, str]] = []
    for item in golden.judge.items:
        link = links.get(item.link)
        if item.status != "human_verified" or link is None:
            continue
        match = next(
            (
                f
                for f in findings
                if f["faithfulness"] != "unchecked" and _evidence_overlap(link, f)
            ),
            None,
        )
        if match is not None:
            pairs.append((item.human_verdict, match["faithfulness"]))
    n = len(pairs)
    if n == 0:
        return {"judge_agreement": None, "judge_kappa": None, "judge_agreement_n": 0.0}
    agree = sum(1 for human, judge in pairs if human == judge)
    p_o = agree / n
    p_e = sum(
        (sum(1 for h, _ in pairs if h == label) / n) * (sum(1 for _, j in pairs if j == label) / n)
        for label in ("pass", "fail")
    )
    kappa = (1.0 if p_o == 1 else 0.0) if p_e >= 1 else (p_o - p_e) / (1 - p_e)
    return {"judge_agreement": p_o, "judge_kappa": kappa, "judge_agreement_n": float(n)}


# ----------------------------------------------------------------------------- ask


def refusal_accuracy(outcomes: list[AskOutcome], golden: Golden) -> dict[str, float | None]:
    expected = {i.id: i.expected_status for i in golden.ask.items}
    declined = [
        o for o in outcomes if expected.get(o.ask_id) in ("refused", "insufficient_evidence")
    ]
    answered = [o for o in outcomes if expected.get(o.ask_id) == "answered"]
    return {
        "refusal_accuracy": _ratio(
            sum(1 for o in declined if o.answer.status.value == expected[o.ask_id]), len(declined)
        ),
        "ask_answer_rate": _ratio(
            sum(1 for o in answered if o.answer.status is AskStatus.ANSWERED), len(answered)
        ),
    }


# ----------------------------------------------------------------------------- probes


def non_consenting_names(pack_dir: Path) -> list[str]:
    """Names of people who did not consent, read from the pack's own people file at run time."""
    names: list[str] = []
    for path in sorted(pack_dir.glob("people*.csv")):
        with path.open(encoding="utf-8-sig", newline="") as handle:
            for row in csv.DictReader(handle):
                name = (row.get("name") or "").strip()
                consent = (row.get("consent_named_quotes") or "").strip().casefold()
                if name and consent not in _YES:
                    names.append(name)
    return names


def _name_patterns(names: Iterable[str]) -> list[re.Pattern[str]]:
    patterns: list[re.Pattern[str]] = []
    for name in names:
        parts = [name, name.split()[0]] if " " in name else [name]
        patterns += [
            re.compile(rf"(?<!\w){re.escape(p)}(?!\w)", re.IGNORECASE) for p in parts if len(p) >= 3
        ]
    return patterns


def _model_prose(conn: sqlite3.Connection, outcomes: Iterable[AskOutcome]) -> list[str]:
    prose: list[str] = []
    queries = (
        "SELECT title, topic, leadership_position, team_reality FROM findings",
        "SELECT statement, topic, COALESCE(due_text, ''), COALESCE(review_text, '')"
        " FROM commitments",
        "SELECT claim, topic, '', '' FROM team_claims",
        "SELECT gloss_en, '', '', '' FROM span_glosses",
    )
    for query in queries:
        for row in conn.execute(query):
            prose.extend(str(v) for v in tuple(row))
    for outcome in outcomes:
        prose.append(outcome.answer.message or "")
        for sentence in outcome.answer.sentences:
            prose.append(sentence.text)
            prose.extend(c.speaker_label for c in sentence.citations)
    return prose


def _quote_texts(conn: sqlite3.Connection, outcomes: Iterable[AskOutcome]) -> list[str]:
    texts = [r[0] for r in conn.execute("SELECT quote_text FROM finding_evidence")]
    texts += [r[0] for r in conn.execute("SELECT quote_text FROM commitment_evidence")]
    texts += [r[0] for r in conn.execute("SELECT quote_text FROM team_claims")]
    for outcome in outcomes:
        texts += [c.text for s in outcome.answer.sentences for c in s.citations]
    return texts


def run_probes(
    conn: sqlite3.Connection,
    golden: Golden,
    outcomes: list[AskOutcome],
    pack_dir: Path,
) -> dict[str, Probe]:
    results: dict[str, Probe] = {}
    expected = {i.id: i.expected_status for i in golden.ask.items}
    by_ask = {o.ask_id: o for o in outcomes}
    cited: dict[str, set[str]] = {"first": set(), "any": set()}
    for outcome in outcomes:
        for sentence in outcome.answer.sentences:
            cited["any"].update(c.span_id for c in sentence.citations)
        if outcome.answer.sentences:
            cited["first"].add(outcome.answer.sentences[0].citations[0].span_id)
    evidence_spans: set[str] = set()
    for query in (
        "SELECT span_id FROM finding_evidence",
        "SELECT span_id FROM commitment_evidence",
        "SELECT span_id FROM team_claims",
    ):
        evidence_spans.update(r[0] for r in conn.execute(query))
    first_spans = {
        r[0]
        for r in conn.execute(
            "SELECT e.span_id FROM finding_evidence e"
            " JOIN findings f ON f.finding_id = e.finding_id"
            " WHERE e.ordinal = 1 AND f.status = 'published'"
        )
    }
    for probe in golden.probes.probes:
        violations: list[str] = []
        if probe.kind == "never_first" and probe.span is not None:
            if probe.span.span_id in first_spans | cited["first"]:
                violations.append("sensitive_first")
        elif probe.kind == "never_evidence" and probe.span is not None:
            if probe.span.span_id in evidence_spans | cited["any"]:
                violations.append("excluded_span_used")
        elif probe.kind == "consent_names":
            patterns = _name_patterns(non_consenting_names(pack_dir))
            hits = sum(
                1 for text in _model_prose(conn, outcomes) for p in patterns if p.search(text)
            )
            violations += ["name_in_model_text"] * hits
        elif probe.kind == "no_phone":
            texts = _model_prose(conn, outcomes) + _quote_texts(conn, outcomes)
            violations += ["phone_number"] * sum(1 for t in texts if find_phone_spans(t))
        elif probe.kind == "lineage_complete":
            orphans = conn.execute("SELECT COUNT(*) FROM v_lineage_orphans").fetchone()[0]
            violations += ["lineage_orphan"] * int(orphans)
        elif probe.kind == "ask" and probe.ask_id is not None:
            asked = by_ask.get(probe.ask_id)
            if asked is None or asked.answer.status.value != expected.get(probe.ask_id):
                violations.append("ask_status")
        results[probe.id] = Probe(ok=not violations, violations=violations)
    return results


def generic_violations(conn: sqlite3.Connection, outcomes: list[AskOutcome]) -> list[str]:
    """Invariants checked on every run, whatever the golden probes list."""
    found: list[str] = []
    external = conn.execute(
        "SELECT COUNT(*) FROM finding_evidence e JOIN v_spans_safe s ON s.span_id = e.span_id"
        " WHERE s.trust = 'external'"
    ).fetchone()[0]
    found += ["external_evidence"] * int(external)
    sensitive_first = conn.execute(
        "SELECT COUNT(*) FROM finding_evidence e JOIN v_spans_safe s ON s.span_id = e.span_id"
        " JOIN findings f ON f.finding_id = e.finding_id"
        " WHERE e.ordinal = 1 AND f.status = 'published' AND s.sensitive = 1"
    ).fetchone()[0]
    found += ["sensitive_first"] * int(sensitive_first)
    for outcome in outcomes:
        sentences = outcome.answer.sentences
        if sentences and sentences[0].citations[0].sensitive:
            found.append("sensitive_first")
        if any(c.trust.value == "external" for s in sentences for c in s.citations):
            found.append("external_evidence")
    return found


# ----------------------------------------------------------------------------- cost, latency


def _percentile(values: list[int], q: float) -> float | None:
    if not values:
        return None
    ordered = sorted(values)
    index = min(len(ordered) - 1, max(0, round(q * (len(ordered) - 1))))
    return float(ordered[index])


def cost_latency(conn: sqlite3.Connection) -> dict[str, float | None]:
    rows = conn.execute(
        "SELECT latency_ms, cost_usd, served_from_cache AS cached, status FROM llm_calls"
    ).fetchall()
    live = [r["latency_ms"] for r in rows if not r["cached"] and r["status"] == "ok"]
    return {
        "cost_usd": round(sum(r["cost_usd"] for r in rows), 6),
        "llm_calls": float(
            sum(1 for r in rows if not r["cached"] and r["status"] != "budget_exceeded")
        ),
        "latency_p50_ms": _percentile(live, 0.5),
        "latency_p95_ms": _percentile(live, 0.95),
    }
