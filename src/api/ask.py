"""Wiring for POST /api/ask: engine loading, the stand-in engine and `ask_requests` rows."""

from __future__ import annotations

import importlib
import sqlite3
import threading

from src.contracts import (
    AskAnswer,
    AskEngine,
    AskRequest,
    AskStatus,
    Principal,
    Role,
    Settings,
    utc_now_iso,
)


class StubAskEngine:
    """Used until `src.ai` is wired in (Phase 3): always `insufficient_evidence`, no model call."""

    def answer(
        self,
        conn: sqlite3.Connection,
        request: AskRequest,
        principal: Principal,
        *,
        request_id: str,
        cancel: threading.Event | None = None,
    ) -> AskAnswer:
        return AskAnswer(
            request_id=request_id,
            status=AskStatus.INSUFFICIENT_EVIDENCE,
            sentences=[],
            message="Ask is not available in this build.",
            steps=0,
            cost_usd=0.0,
            latency_ms=0,
            cached=False,
        )


def load_engine(settings: Settings) -> AskEngine:
    """`src.ai.ask.build_engine(settings)` when the AI package exists, else the stand-in.

    Imported lazily so the API starts (and is tested) without `src.ai` on the branch. Only a
    missing `src.ai` is tolerated; an import error inside it is a real bug and propagates.
    """
    try:
        module = importlib.import_module("src.ai.ask")
    except ModuleNotFoundError as exc:
        if exc.name is not None and exc.name.startswith("src.ai"):
            return StubAskEngine()
        raise
    engine: AskEngine = module.build_engine(settings)
    return engine


def record_ask_request(
    conn: sqlite3.Connection,
    *,
    request_id: str,
    role: Role,
    status: AskStatus,
    question_chars: int = 0,
) -> None:
    """One `ask_requests` row for requests the engine never saw (rate limited, engine failure).

    No question text and no user identity: only counts and enums (D-30).
    """
    if role not in (Role.CEO, Role.COACH):
        return
    with conn:
        conn.execute(
            "INSERT INTO ask_requests (request_id, asked_at, role, question_chars, status)"
            " VALUES (?, ?, ?, ?, ?) ON CONFLICT (request_id) DO NOTHING",
            (request_id, utc_now_iso(), role.value, question_chars, status.value),
        )
