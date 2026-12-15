"""Data routes (SPEC §8). Every route's role is fixed by its dependency, never by the client.

| Route                          | Roles            |
|--------------------------------|------------------|
| GET  /healthz                  | none             |
| GET  /api/me                   | all signed in    |
| GET  /api/me/responses         | team_member      |
| GET  /api/findings             | ceo, coach       |
| GET  /api/spans/{id}/source    | ceo, coach       |
| POST /api/ask                  | ceo, coach       |
| GET  /api/runs/latest          | ceo, coach       |
| GET  /api/quarantine           | ceo, coach       |

No route accepts a person id: a team member's person comes from the session row only.
"""

from __future__ import annotations

import functools
import hashlib
import re
import sqlite3
import threading
import time

import anyio
from fastapi import APIRouter, HTTPException, Request
from fastapi.concurrency import run_in_threadpool
from fastapi.responses import JSONResponse
from pydantic import ValidationError

from src.api import ask as ask_wiring
from src.api import evidence
from src.api.db import Database
from src.api.deps import Authenticated, Conn, EvidencePrincipal, TeamMemberPrincipal
from src.api.middleware import MAX_BODY_BYTES, emit
from src.api.slots import SlotPool, SlotTicket
from src.contracts import (
    EVIDENCE_ROLES,
    AskAnswer,
    AskEngine,
    AskRequest,
    AskStatus,
    Disposition,
    FindingOut,
    MeOut,
    MyResponseOut,
    Principal,
    QuarantineSummaryOut,
    Role,
    RunMetricsOut,
    SourceDrawer,
    SourceKind,
    TraceEvent,
    redact_phones,
    utc_now_iso,
)
from src.ops.metrics import ask_summary

router = APIRouter()


@router.get("/healthz")
def healthz() -> dict[str, str]:
    return {"status": "ok"}


@router.get("/api/me", response_model=MeOut)
def me(principal: Authenticated, conn: Conn) -> MeOut:
    label: str | None = None
    consent: bool | None = None
    if principal.role is Role.TEAM_MEMBER:
        row = conn.execute(
            "SELECT display_label, consent_named_quotes FROM v_people_safe WHERE person_id = ?",
            (principal.person_id,),
        ).fetchone()
        if row is not None:
            label, consent = row["display_label"], bool(row["consent_named_quotes"])
    return MeOut(
        role=principal.role,
        can_use_evidence=principal.role in EVIDENCE_ROLES,
        display_label=label,
        consent_named_quotes=consent,
    )


@router.get("/api/me/responses", response_model=list[MyResponseOut])
def my_responses(principal: TeamMemberPrincipal, conn: Conn) -> list[MyResponseOut]:
    # The person comes from the session row; this is the only place v_my_responses is filtered.
    rows = conn.execute(
        "SELECT question_id, question_text, question_topic, score, answer_text, sensitive"
        " FROM v_my_responses WHERE person_id = ? ORDER BY question_id",
        (principal.person_id,),
    ).fetchall()
    return [
        MyResponseOut(
            question_id=r["question_id"],
            question_text=redact_phones(r["question_text"]),
            topic=r["question_topic"],
            score=r["score"],
            answer_text=redact_phones(r["answer_text"]) if r["answer_text"] else None,
            sensitive=bool(r["sensitive"]),
        )
        for r in rows
    ]


def _trace_id(request: Request) -> str:
    trace = request.scope.get("ft_trace") or {}
    return str(trace.get("request_id", ""))


def _quote_rejected(request: Request, conn: sqlite3.Connection, count: int, route: str) -> None:
    """Log and store render-time verification failures: the paging alert reads the table."""
    if count:
        with conn:
            conn.execute(
                "INSERT INTO quote_rejections (request_id, rejected_at, route, count)"
                " VALUES (?, ?, ?, ?)",
                (_trace_id(request), utc_now_iso(), route, count),
            )
        emit(
            TraceEvent(
                event="quote_rejected",
                ts=utc_now_iso(),
                request_id=_trace_id(request),
                route=route,
                count=count,
            )
        )


@router.get("/api/findings", response_model=list[FindingOut])
def findings(request: Request, _: EvidencePrincipal, conn: Conn) -> list[FindingOut]:
    served, stats = evidence.build_findings(conn)
    _quote_rejected(request, conn, stats.quotes_rejected, "/api/findings")
    return served


def _served_as_evidence(request: Request, conn: sqlite3.Connection, span_id: str) -> bool:
    """Cited by a published finding, or returned in an Ask answer to THIS session (D-67, D-74).

    The per-session list is the `session_spans` table, so it works with several workers and goes
    with the session (logout, expiry) and with the span (erasure).
    """
    key = request.scope.get("ft_session_key")
    if (
        key is not None
        and conn.execute(
            "SELECT 1 FROM session_spans WHERE session_hash = ? AND span_id = ?", (key, span_id)
        ).fetchone()
    ):
        return True
    return evidence.cited_by_published_finding(conn, span_id)


@router.get("/api/spans/{span_id}/source", response_model=SourceDrawer)
def span_source(span_id: str, request: Request, _: EvidencePrincipal, conn: Conn) -> SourceDrawer:
    if not evidence.is_span_id(span_id):
        raise HTTPException(status_code=404, detail="not_found")
    drawer = evidence.build_drawer(conn, span_id)
    if drawer is None:
        raise HTTPException(status_code=404, detail="not_found")
    if drawer.source_kind is SourceKind.SURVEY_ANSWER and not _served_as_evidence(
        request, conn, span_id
    ):
        # D-67: span ids are guessable, so a survey answer opens only if it was shown as evidence.
        raise HTTPException(status_code=404, detail="not_found")
    return drawer


@router.get("/api/runs/latest", response_model=RunMetricsOut)
def latest_run(_: EvidencePrincipal, conn: Conn) -> RunMetricsOut:
    row = conn.execute(
        "SELECT run_id, status, derive_status, started_at, wall_ms, first_finding_ms, cost_usd,"
        " llm_calls, input_tokens, output_tokens, cache_read_tokens, cache_write_tokens,"
        " records_loaded, records_quarantined FROM ingest_runs"
        " ORDER BY started_at DESC, run_id DESC LIMIT 1"
    ).fetchone()
    if row is None:
        raise HTTPException(status_code=404, detail="not_found")
    asks = ask_summary(conn)
    return RunMetricsOut(
        **{k: row[k] for k in row.keys()},  # noqa: SIM118 - sqlite3.Row iterates values
        ask_answers=asks.requests,
        ask_p50_ms=asks.p50_ms,
        ask_p95_ms=asks.p95_ms,
    )


_FOLDER = re.compile(r"^[A-Za-z0-9_-]{1,32}$")
_POSITION = re.compile(r"^[A-Za-z0-9_:.\- ]{1,40}$")


def _opaque_locator(rel_path: str, locator: str | None) -> str:
    """`<folder>/file-<8 hex of sha256(path)> <position>`: stable, but not a name."""
    parts = rel_path.replace("\\", "/").split("/")
    folder = parts[0] if len(parts) > 1 and _FOLDER.match(parts[0]) else "(root)"
    number = hashlib.sha256(rel_path.encode("utf-8")).hexdigest()[:8]
    position = f" {locator}" if locator and _POSITION.match(locator) else ""
    return f"{folder}/file-{number}{position}"


@router.get("/api/quarantine", response_model=list[QuarantineSummaryOut])
def quarantine(_: EvidencePrincipal, conn: Conn) -> list[QuarantineSummaryOut]:
    groups = conn.execute(
        "SELECT rule, disposition, COUNT(*) AS n FROM quarantine"
        " GROUP BY rule, disposition ORDER BY n DESC, rule, disposition"
    ).fetchall()
    out: list[QuarantineSummaryOut] = []
    for g in groups:
        where = conn.execute(
            "SELECT rel_path, locator FROM quarantine WHERE rule = ? AND disposition = ?"
            " ORDER BY issue_id LIMIT 20",
            (g["rule"], g["disposition"]),
        ).fetchall()
        # Folder + opaque file number + position only: a file NAME can carry a person's name and
        # would bypass the consent labelling, so it is never served.
        locators = [_opaque_locator(w["rel_path"], w["locator"]) for w in where]
        out.append(
            QuarantineSummaryOut(
                rule=g["rule"],
                disposition=Disposition(g["disposition"]),
                count=g["n"],
                locators=locators,
            )
        )
    return out


# --------------------------------------------------------------------------- Ask


async def _read_body(request: Request) -> bytes | None:
    """The request body, or None when it exceeds the cap (also covers chunked uploads)."""
    chunks: list[bytes] = []
    size = 0
    async for chunk in request.stream():
        size += len(chunk)
        if size > MAX_BODY_BYTES:
            return None
        chunks.append(chunk)
    return b"".join(chunks)


def _recorded_cost(conn: sqlite3.Connection, request_id: str) -> float:
    """What `llm_calls` says this request cost so far (an abandoned engine may add more)."""
    row = conn.execute(
        "SELECT COALESCE(SUM(cost_usd), 0.0) FROM llm_calls WHERE request_id = ?", (request_id,)
    ).fetchone()
    return round(float(row[0]), 6)


def _run_engine(
    db: Database,
    engine: AskEngine,
    body: AskRequest,
    principal: Principal,
    request_id: str,
    ticket: SlotTicket,
    cancel: threading.Event,
) -> AskAnswer:
    """The engine gets its OWN connection, opened and closed in the worker thread. If the request
    times out and the thread is abandoned, it can still finish its llm_calls/cost writes without
    touching (or being cut off by the closing of) the request's connection."""
    try:
        if not ticket.begin():  # the request was cancelled before this thread started
            raise RuntimeError("cancelled before start")
        own = db.connect()
        try:
            return engine.answer(own, body, principal, request_id=request_id, cancel=cancel)
        finally:
            own.close()
    finally:
        ticket.release()  # only now: until the thread ends, its model calls may still be spending


@router.post("/api/ask", response_model=AskAnswer)
async def ask(
    request: Request, principal: EvidencePrincipal, conn: Conn
) -> AskAnswer | JSONResponse:
    """Order matters: CSRF (middleware) -> session -> role -> rate limit -> body -> engine."""
    request_id = _trace_id(request)
    # One budget per user and role (hash of the verified e-mail): a new session cannot reset it,
    # and two users of the same role do not share it.
    retry_after = request.app.state.ask_limiter.check(
        f"{request.scope.get('ft_email_hash', '')}:{principal.role.value}"
    )
    if retry_after is not None:
        await run_in_threadpool(
            ask_wiring.record_ask_request,
            conn,
            request_id=request_id,
            role=principal.role,
            status=AskStatus.RATE_LIMITED,
        )
        return JSONResponse(
            {"error": "rate_limited"}, status_code=429, headers={"Retry-After": str(retry_after)}
        )

    raw = await _read_body(request)
    if raw is None:
        return JSONResponse({"error": "payload_too_large"}, status_code=413)
    try:
        body = AskRequest.model_validate_json(raw)
    except ValidationError:  # never echo the submitted text, not even in the error body
        return JSONResponse({"error": "invalid_request"}, status_code=422)

    engine: AskEngine = request.app.state.engine_provider()
    slots: SlotPool = request.app.state.engine_slots
    ticket = slots.try_acquire()
    if ticket is None:  # every slot is held by a running (or abandoned) engine thread
        return JSONResponse({"error": "busy"}, status_code=503, headers={"Retry-After": "5"})
    began = time.perf_counter()
    cancel = threading.Event()
    try:
        with anyio.fail_after(request.app.state.engine_timeout):
            answer = await anyio.to_thread.run_sync(
                functools.partial(
                    _run_engine,
                    request.app.state.db,
                    engine,
                    body,
                    principal,
                    request_id,
                    ticket,
                    cancel,
                ),
                abandon_on_cancel=True,
                limiter=request.app.state.engine_limiter,
            )
    except Exception as exc:  # noqa: BLE001 - the engine must not raise; fail closed if it does
        emit(
            TraceEvent(
                event="error",
                ts=utc_now_iso(),
                request_id=request_id,
                route="/api/ask",
                stage="ask",
                error_type=type(exc).__name__,
            )
        )
        await run_in_threadpool(
            ask_wiring.record_ask_request,
            conn,
            request_id=request_id,
            role=principal.role,
            status=AskStatus.ERROR,
            question_chars=len(body.question),
        )
        return AskAnswer(
            request_id=request_id,
            status=AskStatus.ERROR,
            sentences=[],
            message="Something went wrong while answering. Please try again.",
            steps=0,
            cost_usd=await run_in_threadpool(_recorded_cost, conn, request_id),
            latency_ms=int((time.perf_counter() - began) * 1000),
            cached=False,
            price_known=await run_in_threadpool(_price_known, conn, request_id),
        )
    finally:
        # Also on CancelledError (shutdown, client disconnect), which `except Exception` misses:
        # an abandoned engine must stop spending. Harmless after a normal finish. And a slot whose
        # thread never started (cancelled before anyio ran the job) must not leak.
        cancel.set()
        ticket.release_if_unstarted()

    answer, rejected = await run_in_threadpool(evidence.reverify_answer, conn, answer)
    recorded = await run_in_threadpool(_recorded_cost, conn, request_id)
    if recorded > answer.cost_usd:  # never under-report what llm_calls says was spent
        answer = answer.model_copy(update={"cost_usd": recorded})
    await run_in_threadpool(_quote_rejected, request, conn, rejected, "/api/ask")
    price_known = await run_in_threadpool(_price_known, conn, request_id)
    await run_in_threadpool(_remember_served, request, conn, answer)
    if answer.request_id != request_id or answer.price_known != price_known:
        answer = answer.model_copy(update={"request_id": request_id, "price_known": price_known})
    return answer


def _price_known(conn: sqlite3.Connection, request_id: str) -> bool:
    """False when any model call behind this answer had no price in contracts (SPEC §19)."""
    row = conn.execute(
        "SELECT MIN(price_known) FROM llm_calls WHERE request_id = ?", (request_id,)
    ).fetchone()
    return row is None or row[0] is None or bool(row[0])


def _remember_served(request: Request, conn: sqlite3.Connection, answer: AskAnswer) -> None:
    """Survey answers cited to this session may open in the drawer afterwards (D-67, D-74).

    One `session_spans` row per cited span (a trigger caps a session at 2,000). Reads go through
    `v_spans_safe`, so a span of an erased or non-consenting person is never recorded.
    """
    key = request.scope.get("ft_session_key")
    if key is None:
        return
    with conn:
        for sentence in answer.sentences:
            for citation in sentence.citations:
                conn.execute(
                    "INSERT INTO session_spans (session_hash, span_id)"
                    " SELECT ?, span_id FROM v_spans_safe WHERE span_id = ?"
                    " ON CONFLICT DO NOTHING",
                    (key, citation.span_id),
                )
