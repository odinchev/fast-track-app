"""Ask: a bounded tool loop with citation-verified answers (SPEC §7, D-23, D-27).

At most ASK_MAX_STEPS Sonnet calls; the last one is forced to answer (a mid-conversation
system message plus tool_choice none). Every sentence needs at least one citation that
`locate_quote` finds word for word in the cited span; anything else is removed. Nothing
here answers from general knowledge: no verified sentence means insufficient_evidence.
"""

from __future__ import annotations

import hashlib
import logging
import re
import sqlite3
import threading
import time
from dataclasses import dataclass
from typing import Any

from pydantic import ValidationError

from src.contracts import (
    ASK_MAX_STEPS,
    EVIDENCE_ROLES,
    MODEL_ROUTES,
    AskAnswer,
    AskEngine,
    AskRequest,
    AskSentence,
    AskStatus,
    LabelKind,
    LineageRelation,
    LlmPurpose,
    LlmStatus,
    NodeType,
    Principal,
    QuoteOut,
    Settings,
    SourceKind,
    TraceEvent,
    locate_quote,
    node_key,
    utc_now_iso,
    verify_quote,
)

from .client import LlmClient, ModelRequest, Transport, make_transport
from .corpus import SpanRow, clean_text, load_spans_by_ids
from .prompts import process_nonce
from .prompts.ask import FINAL_STEP_NOTICE, SYSTEM
from .schemas import AskFinalOut, schema_for
from .tools import TOOL_NAMES, TOOLS, AskTools, RefBook, ToolError

_TRACE = logging.getLogger("ft.trace")
MAX_SENTENCES = 12
MAX_CITATIONS_PER_SENTENCE = 3
MAX_TOOL_CALLS_PER_STEP = 4

MSG_INSUFFICIENT = "The evidence in this pack does not answer that question."
MSG_REFUSED = "I can't help with that question. Ask about commitments and survey answers."
MSG_ERROR = "The answer could not be produced. Try again."
MSG_BUDGET = "This question needs more than the budget for one answer. Try a narrower question."
MSG_SENSITIVE_ONLY = "The only supporting evidence is sensitive and cannot be shown first."
MSG_NOT_PERMITTED = "This role cannot use Ask."


def normalise_question(question: str) -> str:
    return re.sub(r"[\s?!.]+$", "", " ".join(question.casefold().split()))


def corpus_version(conn: sqlite3.Connection) -> str:
    """Changes whenever any quotable text, gloss or published finding changes."""
    digest = hashlib.sha256()
    for r in conn.execute(
        "SELECT span_id, text_sha256, gloss_en FROM v_spans_safe ORDER BY span_id"
    ):
        digest.update(f"{r['span_id']}|{r['text_sha256']}|{r['gloss_en'] or ''}\n".encode())
    for r in conn.execute("SELECT finding_id FROM findings WHERE status = 'published' ORDER BY 1"):
        digest.update(f"F|{r['finding_id']}\n".encode())
    return digest.hexdigest()


def ask_cache_key(question: str, role: str, version: str) -> str:
    raw = f"{normalise_question(question)}|{role}|{version}"
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()


def quote_out(span: SpanRow, start: int, end: int, text: str) -> QuoteOut:
    """Build the serving shape from a verified slice. Labels come from the consent view."""
    kind = span.source_kind
    if kind == SourceKind.COMPANY_ITEM.value:
        label, title = "Company profile", "Company profile"
    elif kind == SourceKind.DOC_LINE.value:
        label, title = span.doc_title or "Document", span.doc_title or "Document"
    elif kind == SourceKind.SURVEY_QUESTION.value:
        label, title = "Survey question", span.question_text or "Survey question"
    elif kind == SourceKind.SURVEY_ANSWER.value:
        label, title = span.speaker_label or "a team member", span.question_text or "Survey"
    else:
        label, title = span.speaker_label or "a team member", span.meeting_title or "Meeting"
    occurred = span.meeting_date or (span.occurred_at[:10] if span.occurred_at else None)
    return QuoteOut(
        span_id=span.span_id,
        text=text,
        start=start,
        end=end,
        speaker_label=label,
        speaker_role=span.speaker_role,
        label_kind=LabelKind(span.speaker_label_kind) if span.speaker_label_kind else None,
        source_kind=SourceKind(kind),
        source_title=title,
        occurred_on=occurred,
        score=span.score,
        lang="non_en" if span.lang == "non_en" else "en",
        gloss_en=span.gloss_en,
        sensitive=span.sensitive,
        self_identifying=span.self_identifying,
        injection_suspect=span.injection_suspect,
        trust=span.trust,  # type: ignore[arg-type]
    )


@dataclass(slots=True)
class _Stats:
    steps: int = 0
    dropped: int = 0
    cost: float = 0.0


ASK_DEADLINE_S = 30.0  # wall clock for one answer; ends with status error


class Cancelled(Exception):  # noqa: N818  # logged by class name only
    """The API abandoned the request (its timeout fired): stop spending."""


def _check_cancel(cancel: threading.Event | None) -> None:
    if cancel is not None and cancel.is_set():
        raise Cancelled


class Engine:
    """`contracts.AskEngine` implementation."""

    def __init__(self, settings: Settings, transport: Transport | None = None) -> None:
        self.settings = settings
        self._transport = transport

    def _get_transport(self) -> Transport:
        if self._transport is None:
            self._transport = make_transport(self.settings)
        return self._transport

    # ------------------------------------------------------------------ public

    def answer(
        self,
        conn: sqlite3.Connection,
        request: AskRequest,
        principal: Principal,
        *,
        request_id: str,
        cancel: threading.Event | None = None,
    ) -> AskAnswer:
        """`cancel`: set by the API when the request times out. It is checked before every model
        call and tool step; once set, no further call is made and the answer is status error."""
        started = time.monotonic()
        if principal.role not in EVIDENCE_ROLES:
            return self._plain(request_id, AskStatus.REFUSED, MSG_NOT_PERMITTED, started)
        spans_read: dict[str, SpanRow] = {}
        stats = _Stats()
        try:
            result = self._run(
                conn, request, principal, request_id, started, spans_read, stats, cancel
            )
        except Exception as exc:  # noqa: BLE001  # the engine never raises (contracts.AskEngine)
            self._trace_error(request_id, type(exc).__name__)
            result = self._plain(
                request_id,
                AskStatus.ERROR,
                MSG_ERROR,
                started,
                steps=stats.steps,
                cost=stats.cost,
            )
        self._record_request(conn, request, principal, result, stats.dropped)
        return result

    # ------------------------------------------------------------------ loop

    def _run(
        self,
        conn: sqlite3.Connection,
        request: AskRequest,
        principal: Principal,
        request_id: str,
        started: float,
        spans_read: dict[str, SpanRow],
        stats: _Stats,
        cancel: threading.Event | None = None,
    ) -> AskAnswer:
        _check_cancel(cancel)
        role = principal.role.value
        cache_key = ask_cache_key(request.question, role, corpus_version(conn))
        if self.settings.llm_cache:
            cached = self._from_cache(conn, cache_key, request_id, started)
            if cached is not None:
                return cached
        client = LlmClient(
            conn,
            transport=self._get_transport(),
            budget_usd=self.settings.ask_budget_usd,
            request_id=request_id,
        )
        book = RefBook()
        tools = AskTools(conn, principal.role, process_nonce(), book)
        route = MODEL_ROUTES[LlmPurpose.ASK_STEP]
        schema = schema_for(AskFinalOut)
        messages: list[dict[str, Any]] = [
            {"role": "user", "content": f"Question from the {role}: {request.question}"}
        ]
        final: AskFinalOut | None = None
        failure: AskStatus | None = None
        message = MSG_ERROR
        for step in range(1, ASK_MAX_STEPS + 1):
            _check_cancel(cancel)
            remaining = ASK_DEADLINE_S - (time.monotonic() - started)
            if remaining <= 0:
                failure, message = AskStatus.ERROR, MSG_ERROR
                break
            is_final = step == ASK_MAX_STEPS
            sent = list(messages)
            if is_final:
                sent.append({"role": "system", "content": FINAL_STEP_NOTICE})
            model_request = ModelRequest(
                purpose=LlmPurpose.ASK_STEP,
                scope=f"ask:{step}",
                model=route.model,
                effort=route.effort,
                max_tokens=route.max_tokens,
                system=SYSTEM,
                messages=sent,
                schema=schema,
                tools=TOOLS,
                tool_choice={"type": "none"} if is_final else None,
                cache_conversation=True,
                timeout_s=remaining,
            )
            status, raw, parsed = client.execute(
                model_request, schema_model=AskFinalOut, step=step, allow_tool_calls=not is_final
            )
            stats.steps = step
            stats.cost = client.spent_usd
            if status is not LlmStatus.OK or raw is None:
                failure = AskStatus.REFUSED if status is LlmStatus.REFUSAL else AskStatus.ERROR
                message = {
                    LlmStatus.REFUSAL: MSG_REFUSED,
                    LlmStatus.BUDGET_EXCEEDED: MSG_BUDGET,
                }.get(status, MSG_ERROR)
                break
            if raw.tool_calls and not is_final:
                messages.append({"role": "assistant", "content": raw.content})
                messages.append(
                    {"role": "user", "content": self._tool_results(tools, raw.tool_calls, cancel)}
                )
                continue
            if isinstance(parsed, AskFinalOut):
                final = parsed
            else:
                failure = AskStatus.ERROR
            break
        spans_read.update(book.rows)
        if failure is not None or final is None:
            return self._plain(
                request_id,
                failure or AskStatus.ERROR,
                message,
                started,
                steps=stats.steps,
                cost=client.spent_usd,
            )
        return self._finish(conn, final, book, request_id, started, stats, client, cache_key, role)

    def _tool_results(
        self, tools: AskTools, calls: Any, cancel: threading.Event | None = None
    ) -> list[dict[str, Any]]:
        results: list[dict[str, Any]] = []
        for call in list(calls)[:MAX_TOOL_CALLS_PER_STEP]:
            _check_cancel(cancel)
            try:
                if call.name not in TOOL_NAMES:
                    raise ToolError("unknown tool")
                content = tools.run(call.name, call.input)
                is_error = False
            except ToolError as exc:
                content, is_error = f"Tool error: {exc}", True
            results.append(
                {
                    "type": "tool_result",
                    "tool_use_id": call.id,
                    "content": content,
                    "is_error": is_error,
                }
            )
        for call in list(calls)[MAX_TOOL_CALLS_PER_STEP:]:
            results.append(
                {
                    "type": "tool_result",
                    "tool_use_id": call.id,
                    "content": "Tool error: too many calls in one step",
                    "is_error": True,
                }
            )
        return results

    # ------------------------------------------------------------------ verification

    def _finish(
        self,
        conn: sqlite3.Connection,
        final: AskFinalOut,
        book: RefBook,
        request_id: str,
        started: float,
        stats: _Stats,
        client: LlmClient,
        cache_key: str,
        role: str,
    ) -> AskAnswer:
        steps, cost = stats.steps, client.spent_usd
        if final.status == "refused":
            return self._plain(request_id, AskStatus.REFUSED, MSG_REFUSED, started, steps, cost)
        sentences: list[AskSentence] = []
        for item in final.sentences[:MAX_SENTENCES]:
            citations: list[QuoteOut] = []
            for cite in item.citations[:MAX_CITATIONS_PER_SENTENCE]:
                span = book.span_for(cite.ref)
                match = locate_quote(cite.quote, span.text) if span is not None else None
                if span is None or match is None:
                    continue
                if not verify_quote(match.text, span.text, match.start, match.end):
                    continue
                out = quote_out(span, match.start, match.end, match.text)
                if all(
                    (c.span_id, c.start, c.end) != (out.span_id, out.start, out.end)
                    for c in citations
                ):
                    citations.append(out)
            text = clean_text(item.text, 600)
            if not citations or not text:
                stats.dropped += 1
                continue
            citations.sort(key=lambda c: c.sensitive)  # stable: sensitive quotes after others
            sentences.append(AskSentence(text=text, citations=citations))
        if final.status == "insufficient_evidence" or not sentences:
            return self._plain(
                request_id, AskStatus.INSUFFICIENT_EVIDENCE, MSG_INSUFFICIENT, started, steps, cost
            )
        if sentences[0].citations[0].sensitive:
            lead = next((i for i, s in enumerate(sentences) if not s.citations[0].sensitive), None)
            if lead is None:
                return self._plain(
                    request_id,
                    AskStatus.INSUFFICIENT_EVIDENCE,
                    MSG_SENSITIVE_ONLY,
                    started,
                    steps,
                    cost,
                )
            sentences.insert(0, sentences.pop(lead))
        answer = AskAnswer(
            request_id=request_id,
            status=AskStatus.ANSWERED,
            sentences=sentences,
            message=None,
            steps=steps,
            cost_usd=round(cost, 6),
            latency_ms=int((time.monotonic() - started) * 1000),
            cached=False,
        )
        self._store_cache(conn, cache_key, role, answer, book)
        return answer

    # ------------------------------------------------------------------ cache

    def _store_cache(
        self, conn: sqlite3.Connection, key: str, role: str, answer: AskAnswer, book: RefBook
    ) -> None:
        if not self.settings.llm_cache or not book.rows:
            return  # an ask node with no input edges would be a lineage orphan
        conn.execute(
            "INSERT INTO ask_cache (cache_key, role, answer_json, created_at) VALUES (?, ?, ?, ?)"
            " ON CONFLICT (cache_key) DO UPDATE SET answer_json = excluded.answer_json,"
            " created_at = excluded.created_at",
            (key, role, answer.model_dump_json(), utc_now_iso()),
        )
        child = node_key(NodeType.ASK, key)
        conn.executemany(
            "INSERT INTO lineage_edges (parent, child, relation) VALUES (?, ?, ?)"
            " ON CONFLICT DO NOTHING",
            [
                (node_key(NodeType.SPAN, span_id), child, LineageRelation.INPUT_TO.value)
                for span_id in book.rows
            ],
        )
        conn.commit()

    def _from_cache(
        self, conn: sqlite3.Connection, key: str, request_id: str, started: float
    ) -> AskAnswer | None:
        row = conn.execute(
            "SELECT answer_json FROM ask_cache WHERE cache_key = ?", (key,)
        ).fetchone()
        if row is None:
            return None
        try:
            stored = AskAnswer.model_validate_json(row[0])
        except ValidationError:
            return None
        spans = load_spans_by_ids(conn, {c.span_id for s in stored.sentences for c in s.citations})
        rebuilt: list[AskSentence] = []
        for sentence in stored.sentences:
            cites: list[QuoteOut] = []
            for c in sentence.citations:
                span = spans.get(c.span_id)
                if span is None or not verify_quote(c.text, span.text, c.start, c.end):
                    return None  # the corpus moved on: treat as a miss
                # Labels and flags come from the current views, not from the stored answer.
                cites.append(quote_out(span, c.start, c.end, c.text))
            cites.sort(key=lambda q: q.sensitive)  # sensitive quotes are never first
            rebuilt.append(AskSentence(text=sentence.text, citations=cites))
        return stored.model_copy(
            update={
                "sentences": rebuilt,
                "request_id": request_id,
                "cached": True,
                "cost_usd": 0.0,
                "latency_ms": int((time.monotonic() - started) * 1000),
            }
        )

    # ------------------------------------------------------------------ bookkeeping

    def _plain(
        self,
        request_id: str,
        status: AskStatus,
        message: str,
        started: float,
        steps: int = 0,
        cost: float = 0.0,
    ) -> AskAnswer:
        return AskAnswer(
            request_id=request_id,
            status=status,
            sentences=[],
            message=message,
            steps=steps,
            cost_usd=round(cost, 6),
            latency_ms=int((time.monotonic() - started) * 1000),
            cached=False,
        )

    def _record_request(
        self,
        conn: sqlite3.Connection,
        request: AskRequest,
        principal: Principal,
        answer: AskAnswer,
        dropped: int,
    ) -> None:
        if principal.role not in EVIDENCE_ROLES:
            return  # ask_requests.role only allows ceo and coach
        citations = sum(len(s.citations) for s in answer.sentences)
        conn.execute(
            "INSERT INTO ask_requests (request_id, asked_at, role, question_chars, status, steps,"
            " citations, dropped_claims, cost_usd, latency_ms, cached)"
            " VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)"
            " ON CONFLICT (request_id) DO UPDATE SET status = excluded.status,"
            " steps = excluded.steps, citations = excluded.citations,"
            " dropped_claims = excluded.dropped_claims, cost_usd = excluded.cost_usd,"
            " latency_ms = excluded.latency_ms, cached = excluded.cached",
            (
                answer.request_id,
                utc_now_iso(),
                principal.role.value,
                len(request.question),
                answer.status.value,
                answer.steps,
                citations,
                dropped,
                answer.cost_usd,
                answer.latency_ms,
                int(answer.cached),
            ),
        )
        conn.commit()
        try:
            event = TraceEvent(
                event="ask",
                ts=utc_now_iso(),
                request_id=answer.request_id,
                role=principal.role,
                outcome=answer.status.value,
                duration_ms=answer.latency_ms,
                count=answer.steps,
                cost_usd=answer.cost_usd,
            )
        except ValidationError:
            return
        _TRACE.info(event.to_log())

    def _trace_error(self, request_id: str, error_type: str) -> None:
        try:
            event = TraceEvent(
                event="error", ts=utc_now_iso(), request_id=request_id, error_type=error_type
            )
        except ValidationError:
            return
        _TRACE.info(event.to_log())


def build_engine(settings: Settings, *, transport: Transport | None = None) -> AskEngine:
    """The API wires this lazily. The SDK client is only created on the first model call."""
    return Engine(settings, transport)


__all__ = ["Engine", "build_engine"]
