"""Ask tools (SPEC §7): strict JSON schemas, read-only, role-checked.

Every read goes through the consent-safe views (`v_spans_safe`, `v_question_stats`) or the
FTS index of redacted text (its hits are re-read through `v_spans_safe`, so consent labels,
trust and tags always come from the view). Results are wrapped as untrusted data and carry
refs; span ids, person ids and response ids never leave this module.
"""

from __future__ import annotations

import re
import sqlite3
from dataclasses import dataclass, field
from typing import Any

from src.contracts import (
    ASK_CONTEXT_MAX_WINDOW,
    ASK_SEARCH_MAX_RESULTS,
    EVIDENCE_ROLES,
    Role,
    SourceKind,
    Trust,
)

from .corpus import SELECT_SPANS, SpanRow, load_spans_by_ids, side_of
from .prompts import block

MAX_QUERY_CHARS = 200
_WORD = re.compile(r"\w+", re.UNICODE)
_KINDS = [k.value for k in SourceKind]

TOOLS: list[dict[str, Any]] = [
    {
        "name": "search_evidence",
        "description": (
            "Full-text search (BM25) over meeting turns, internal document lines, company "
            "profile items and survey answers. Returns up to 12 blocks, each with a ref."
        ),
        "strict": True,
        "input_schema": {
            "type": "object",
            "properties": {
                "query": {"type": "string"},
                "kinds": {
                    "anyOf": [
                        {"type": "array", "items": {"type": "string", "enum": _KINDS}},
                        {"type": "null"},
                    ]
                },
                "cohort": {
                    "anyOf": [{"type": "string", "enum": ["leadership", "team"]}, {"type": "null"}]
                },
                "limit": {"anyOf": [{"type": "integer"}, {"type": "null"}]},
            },
            "required": ["query", "kinds", "cohort", "limit"],
            "additionalProperties": False,
        },
    },
    {
        "name": "get_context",
        "description": (
            "Neighbouring turns or lines around a result (window up to 3 either side). For a "
            "survey answer it returns the question only."
        ),
        "strict": True,
        "input_schema": {
            "type": "object",
            "properties": {
                "ref": {"type": "string"},
                "window": {"anyOf": [{"type": "integer"}, {"type": "null"}]},
            },
            "required": ["ref", "window"],
            "additionalProperties": False,
        },
    },
    {
        "name": "survey_stats",
        "description": (
            "Mean survey scores per cohort (leadership vs team) for one question, or for all "
            "questions when question_id is null. Means are null when a cohort has fewer than 3."
        ),
        "strict": True,
        "input_schema": {
            "type": "object",
            "properties": {"question_id": {"anyOf": [{"type": "string"}, {"type": "null"}]}},
            "required": ["question_id"],
            "additionalProperties": False,
        },
    },
    {
        "name": "list_findings",
        "description": "The published broken links with the evidence blocks behind each.",
        "strict": True,
        "input_schema": {
            "type": "object",
            "properties": {},
            "required": [],
            "additionalProperties": False,
        },
    },
]
TOOL_NAMES = frozenset(t["name"] for t in TOOLS)


class ToolError(Exception):
    """Invalid tool input or a forbidden call. The message is safe to return to the model."""


@dataclass(slots=True)
class RefBook:
    """Per-request mapping between short refs and spans (the model never sees span ids)."""

    refs: dict[str, str] = field(default_factory=dict)
    by_span: dict[str, str] = field(default_factory=dict)
    rows: dict[str, SpanRow] = field(default_factory=dict)

    def ref_for(self, span: SpanRow) -> str:
        existing = self.by_span.get(span.span_id)
        if existing is not None:
            return existing
        ref = f"E{len(self.refs) + 1}"
        self.refs[ref] = span.span_id
        self.by_span[span.span_id] = ref
        self.rows[span.span_id] = span
        return ref

    def span_for(self, ref: str) -> SpanRow | None:
        span_id = self.refs.get(ref.strip())
        return self.rows.get(span_id) if span_id else None


class AskTools:
    def __init__(self, conn: sqlite3.Connection, role: Role, nonce: str, book: RefBook) -> None:
        self.conn = conn
        self.role = role
        self.nonce = nonce
        self.book = book

    # ------------------------------------------------------------------ dispatch

    def run(self, name: str, args: dict[str, Any]) -> str:
        if self.role not in EVIDENCE_ROLES:
            raise ToolError("not permitted")
        if name == "search_evidence":
            return self.search_evidence(args)
        if name == "get_context":
            return self.get_context(args)
        if name == "survey_stats":
            return self.survey_stats(args)
        if name == "list_findings":
            return self.list_findings()
        raise ToolError("unknown tool")

    # ------------------------------------------------------------------ rendering

    def _render(self, span: SpanRow) -> str:
        attrs: dict[str, str] = {"kind": span.source_kind}
        if span.speaker_label:
            attrs["speaker"] = span.speaker_label
        if span.speaker_role:
            attrs["speaker_role"] = span.speaker_role
        title = span.meeting_title or span.doc_title
        if title:
            attrs["title"] = title
        if span.question_id:
            attrs["question_id"] = span.question_id
        if span.occurred_at:
            attrs["date"] = span.occurred_at[:10]
        if span.turn_time:
            attrs["time"] = span.turn_time
        if span.score is not None:
            attrs["score"] = str(span.score)
        if span.sensitive:
            attrs["sensitive"] = "yes"
        side = side_of(span)
        if side is not None:
            attrs["side"] = side.value
        return block(span.text, self.book.ref_for(span), self.nonce, **attrs)

    def _visible(self, span: SpanRow) -> bool:
        return span.trust == Trust.INTERNAL.value

    # ------------------------------------------------------------------ tools

    def search_evidence(self, args: dict[str, Any]) -> str:
        query = args.get("query")
        if not isinstance(query, str) or not query.strip() or len(query) > MAX_QUERY_CHARS:
            raise ToolError("query must be 1-200 characters")
        limit = args.get("limit")
        limit = ASK_SEARCH_MAX_RESULTS if not isinstance(limit, int) else limit
        limit = max(1, min(limit, ASK_SEARCH_MAX_RESULTS))
        kinds = args.get("kinds")
        wanted_kinds = {k for k in kinds if k in _KINDS} if isinstance(kinds, list) else set()
        cohort = args.get("cohort")
        tokens = _WORD.findall(query)[:20]
        if not tokens:
            raise ToolError("query has no searchable words")
        match = " OR ".join(f'"{t}"' for t in tokens)
        try:
            hits = self.conn.execute(
                "SELECT span_id FROM spans_fts WHERE spans_fts MATCH ? ORDER BY rank LIMIT ?",
                (match, limit * 4),
            ).fetchall()
        except sqlite3.OperationalError as exc:
            raise ToolError("search failed") from exc
        rows = load_spans_by_ids(self.conn, [h["span_id"] for h in hits])
        out: list[str] = []
        for hit in hits:
            span = rows.get(hit["span_id"])
            if span is None or not self._visible(span):
                continue
            if wanted_kinds and span.source_kind not in wanted_kinds:
                continue
            side = side_of(span)
            if cohort in ("leadership", "team") and (side is None or side.value != cohort):
                continue
            out.append(self._render(span))
            if len(out) >= limit:
                break
        return "\n".join(out) if out else "No results."

    def get_context(self, args: dict[str, Any]) -> str:
        ref = args.get("ref")
        span = self.book.span_for(ref) if isinstance(ref, str) else None
        if span is None:
            raise ToolError("unknown ref")
        window = args.get("window")
        window = 1 if not isinstance(window, int) else max(0, min(window, ASK_CONTEXT_MAX_WINDOW))
        neighbours: list[SpanRow] = []
        if span.source_kind == SourceKind.SURVEY_ANSWER.value:
            if span.question_id:
                rows = self.conn.execute(
                    f"{SELECT_SPANS} WHERE source_kind = 'survey_question' AND question_id = ?",
                    (span.question_id,),
                ).fetchall()
                ids = [r["span_id"] for r in rows]
                neighbours = list(load_spans_by_ids(self.conn, ids).values())
        elif span.seq is not None:
            if span.meeting_id:
                scope_sql, scope_value = "meeting_id = ?", span.meeting_id
            elif span.doc_id:
                scope_sql, scope_value = "doc_id = ?", span.doc_id
            else:
                scope_sql, scope_value = "source_kind = ?", span.source_kind
            rows = self.conn.execute(
                f"SELECT span_id FROM v_spans_safe WHERE {scope_sql} AND seq BETWEEN ? AND ?"  # noqa: S608
                " ORDER BY seq, span_id",
                (scope_value, span.seq - window, span.seq + window),
            ).fetchall()
            loaded = load_spans_by_ids(self.conn, [r["span_id"] for r in rows])
            neighbours = [loaded[r["span_id"]] for r in rows if r["span_id"] in loaded]
        shown = [s for s in neighbours if self._visible(s)]
        return "\n".join(self._render(s) for s in shown) if shown else "No context."

    def survey_stats(self, args: dict[str, Any]) -> str:
        question_id = args.get("question_id")
        sql = "SELECT question_id, cohort, n, mean_score FROM v_question_stats"
        params: tuple[Any, ...] = ()
        if isinstance(question_id, str):
            sql += " WHERE question_id = ?"
            params = (question_id,)
        rows = self.conn.execute(sql + " ORDER BY question_id, cohort", params).fetchall()
        if not rows:
            return "No statistics."
        texts = {
            r["question_id"]: r["text"] or ""
            for r in self.conn.execute(
                "SELECT question_id, MAX(question_text) AS text FROM v_spans_safe"
                " WHERE question_id IS NOT NULL GROUP BY question_id"
            )
        }
        lines: list[str] = []
        for r in rows:
            mean = "hidden" if r["mean_score"] is None else str(r["mean_score"])
            lines.append(
                block(
                    texts.get(r["question_id"], ""),
                    f"QS-{r['question_id']}-{r['cohort']}",
                    self.nonce,
                    question_id=r["question_id"],
                    cohort=r["cohort"],
                    n=str(r["n"]),
                    mean_score=mean,
                )
            )
        return "\n".join(lines)

    def list_findings(self) -> str:
        findings = self.conn.execute(
            "SELECT finding_id, rank, title, topic, leadership_position, team_reality"
            " FROM findings WHERE status = 'published' ORDER BY rank"
        ).fetchall()
        if not findings:
            return "No published findings."
        out: list[str] = []
        for f in findings:
            evidence = self.conn.execute(
                "SELECT side, span_id FROM finding_evidence WHERE finding_id = ?"
                " ORDER BY side, ordinal",
                (f["finding_id"],),
            ).fetchall()
            rows = load_spans_by_ids(self.conn, [e["span_id"] for e in evidence])
            refs = [self.book.ref_for(rows[e["span_id"]]) for e in evidence if e["span_id"] in rows]
            text = f"{f['title']}\nLeadership summary: {f['leadership_position']}\n" + (
                f"Team summary: {f['team_reality']}"
            )
            out.append(
                block(text, f"F{f['rank']}", self.nonce, topic=f["topic"], evidence=",".join(refs))
            )
            out.extend(self._render(rows[e["span_id"]]) for e in evidence if e["span_id"] in rows)
        return "\n".join(out)
