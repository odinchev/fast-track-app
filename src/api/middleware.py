"""Pure-ASGI middleware: trace, security headers, CSRF and request-size guard (SPEC §8, §11).

Stack, outermost first: `TraceMiddleware` -> `SecurityHeadersMiddleware` ->
`ErrorBoundaryMiddleware` -> `RequestGuardMiddleware` -> the app. Trace is outermost so that every
response, including a CSRF rejection or an unhandled error, gets an `X-Trace-Id`, a
`request_traces` row and one `TraceEvent` log line.

Log hygiene: only `contracts.TraceEvent(...).to_log()` is ever written. The route is the matched
template (`/api/spans/{span_id}/source`), never the concrete path, and exceptions are reported by
class name only, because `str(exc)` can contain customer text.
"""

from __future__ import annotations

import logging
import threading
import time
from datetime import UTC, datetime, timedelta
from urllib.parse import urlsplit

import anyio
from starlette.datastructures import MutableHeaders
from starlette.responses import JSONResponse
from starlette.types import ASGIApp, Message, Receive, Scope, Send

from src.api.db import Database
from src.contracts import Role, TraceEvent, new_opaque_id, utc_now_iso

LOGGER = logging.getLogger("ft.trace")

CSP = "default-src 'self'; frame-ancestors 'none'; object-src 'none'; base-uri 'none'"
UNSAFE_METHODS = frozenset({"POST", "PUT", "PATCH", "DELETE"})
CSRF_HEADER = "x-ft-csrf"
MAX_BODY_BYTES = 16_384
_NO_STORE_PREFIXES = ("/api/", "/auth/")
_TRACE_METHODS = frozenset({"GET", "POST", "PUT", "PATCH", "DELETE", "HEAD", "OPTIONS"})


def emit(event: TraceEvent) -> None:
    LOGGER.info(event.to_log())


def origin_of(url: str) -> str:
    parts = urlsplit(url)
    return f"{parts.scheme}://{parts.netloc}".lower()


TRACE_RETENTION_DAYS = 30
TRACE_PURGE_EVERY = 500  # inserts between retention sweeps (the first insert also sweeps)


class TraceMiddleware:
    """One `request_traces` row per request. Retention: rows older than 30 days are deleted on the
    first insert after start-up and then every 500 inserts, so anonymous traffic (404s, scans)
    cannot grow the table without bound."""

    def __init__(self, app: ASGIApp, *, db: Database) -> None:
        self.app = app
        self.db = db
        self._inserts = 0
        self._count_lock = threading.Lock()

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return
        trace: dict[str, str | None] = {"request_id": new_opaque_id(), "role": None}
        scope["ft_trace"] = trace
        started_at = utc_now_iso()
        began = time.perf_counter()
        status = 500

        async def send_traced(message: Message) -> None:
            nonlocal status
            if message["type"] == "http.response.start":
                status = message["status"]
                MutableHeaders(scope=message)["X-Trace-Id"] = str(trace["request_id"])
            await send(message)

        try:
            await self.app(scope, receive, send_traced)
        finally:
            duration_ms = int((time.perf_counter() - began) * 1000)
            route = route_template(scope)
            method = str(scope.get("method", "GET")).upper()
            with anyio.CancelScope(shield=True):  # still record when the client disconnects
                # SQLite is blocking: keep it off the event loop.
                await anyio.to_thread.run_sync(
                    self._record, route, method, trace, started_at, status, duration_ms
                )

    def _route_template(self, scope: Scope) -> str:
        route = scope.get("route")
        path = getattr(route, "path", None)
        return path if isinstance(path, str) and path else "unmatched"

    def _record(
        self,
        route: str,
        method: str,
        trace: dict[str, str | None],
        started_at: str,
        status: int,
        duration_ms: int,
    ) -> None:
        role = Role(trace["role"]) if trace["role"] else None
        try:
            event = TraceEvent(
                event="http_request",
                ts=utc_now_iso(),
                request_id=trace["request_id"],
                route=route,
                method=method if method in _TRACE_METHODS else None,  # type: ignore[arg-type]
                status_code=status,
                role=role,
                duration_ms=duration_ms,
            )
            conn = self.db.connect()
            try:
                with self._count_lock:
                    sweep = self._inserts % TRACE_PURGE_EVERY == 0
                    self._inserts += 1
                with conn:
                    if sweep:
                        cutoff = datetime.now(UTC) - timedelta(days=TRACE_RETENTION_DAYS)
                        conn.execute(
                            "DELETE FROM request_traces WHERE started_at < ?",
                            (f"{cutoff:%Y-%m-%dT%H:%M:%S}.000Z",),
                        )
                    conn.execute(
                        "INSERT INTO request_traces (request_id, started_at, method, route,"
                        " status_code, role, latency_ms) VALUES (?, ?, ?, ?, ?, ?, ?)",
                        (
                            trace["request_id"],
                            started_at,
                            method if method in _TRACE_METHODS else "OTHER",
                            route,
                            status,
                            role.value if role else None,
                            duration_ms,
                        ),
                    )
            finally:
                conn.close()
            emit(event)
        except Exception as exc:  # noqa: BLE001 - tracing must never break a response
            # A trace failure must never break the response; report the class only.
            LOGGER.warning(
                TraceEvent(
                    event="error",
                    ts=utc_now_iso(),
                    request_id=trace["request_id"],
                    error_type=type(exc).__name__,
                ).to_log()
            )


def route_template(scope: Scope) -> str:
    """The matched route template (`/api/spans/{span_id}/source`), never the concrete path."""
    path = getattr(scope.get("route"), "path", None)
    return path if isinstance(path, str) and path else "unmatched"


class ErrorBoundaryMiddleware:
    """Turns an unhandled exception into a generic `{"error": "internal"}` 500.

    It sits inside `SecurityHeadersMiddleware`, so even the 500 carries the security headers and
    the trace id. Only the exception class name is logged (`str(exc)` can hold customer text),
    and the exception is NOT re-raised, so no server traceback is ever printed either.
    """

    def __init__(self, app: ASGIApp) -> None:
        self.app = app

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return
        started = False

        async def send_tracked(message: Message) -> None:
            nonlocal started
            if message["type"] == "http.response.start":
                started = True
            await send(message)

        try:
            await self.app(scope, receive, send_tracked)
        except Exception as exc:  # noqa: BLE001 - fail closed; only the class name is recorded
            trace = scope.get("ft_trace") or {}
            emit(
                TraceEvent(
                    event="error",
                    ts=utc_now_iso(),
                    request_id=trace.get("request_id"),
                    route=route_template(scope),
                    error_type=type(exc).__name__,
                )
            )
            if not started:
                await JSONResponse({"error": "internal"}, status_code=500)(scope, receive, send)


class SecurityHeadersMiddleware:
    def __init__(self, app: ASGIApp) -> None:
        self.app = app

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return
        path = str(scope.get("path", ""))

        async def send_secured(message: Message) -> None:
            if message["type"] == "http.response.start":
                headers = MutableHeaders(scope=message)
                headers["Content-Security-Policy"] = CSP
                headers["X-Content-Type-Options"] = "nosniff"
                headers["Referrer-Policy"] = "no-referrer"
                if path.startswith(_NO_STORE_PREFIXES):
                    headers["Cache-Control"] = "no-store"
            await send(message)

        await self.app(scope, receive, send_secured)


class RequestGuardMiddleware:
    """CSRF for state-changing requests plus a hard cap on declared body size.

    A cross-site form or fetch cannot set a custom header without a CORS preflight (which we never
    approve), and cannot forge a same-origin `Origin`. Both must hold: `Origin` equals
    `FT_APP_BASE_URL`'s origin and `X-FT-CSRF: 1` is present.
    """

    def __init__(self, app: ASGIApp, *, base_url: str) -> None:
        self.app = app
        self.allowed_origin = origin_of(base_url)

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return
        headers = {k.decode("latin-1").lower(): v.decode("latin-1") for k, v in scope["headers"]}
        if str(scope.get("method", "GET")).upper() in UNSAFE_METHODS:
            origin = headers.get("origin", "")
            if origin.rstrip("/").lower() != self.allowed_origin or headers.get(CSRF_HEADER) != "1":
                await JSONResponse({"error": "csrf"}, status_code=403)(scope, receive, send)
                return
        declared = headers.get("content-length", "")
        if declared.isdigit() and int(declared) > MAX_BODY_BYTES:
            await JSONResponse({"error": "payload_too_large"}, status_code=413)(
                scope, receive, send
            )
            return
        await self.app(scope, receive, send)
