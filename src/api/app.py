"""FastAPI application factory (SPEC §8-§9). `uvicorn src.api.app:app`.

Module map: `auth` (OIDC + sessions), `routes` (data routes), `evidence` (findings and drawer),
`middleware` (trace, headers, CSRF), `deps` (RBAC), `sessions`, `roles`, `ratelimit`, `ask`, `db`.

SINGLE WORKER: the rate limiters (login, Ask) and the Ask slot pool live in this process's memory,
so their limits are per process. Run one uvicorn worker (as `run.sh` does). FT_SESSION_SECRET is
required (start-up refuses without it) so that e-mail hashes agree across restarts.
"""

from __future__ import annotations

import logging
import re
import sys
from pathlib import Path
from typing import Any

import anyio
from fastapi import FastAPI, HTTPException, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import FileResponse, JSONResponse, Response
from starlette.exceptions import HTTPException as StarletteHTTPException
from starlette.middleware.sessions import SessionMiddleware

from src.api import auth, routes
from src.api.ask import load_engine
from src.api.db import Database
from src.api.demo_guard import enforce_demo_role_file, is_demo_role_file
from src.api.middleware import (
    ErrorBoundaryMiddleware,
    RequestGuardMiddleware,
    SecurityHeadersMiddleware,
    TraceMiddleware,
)
from src.api.ratelimit import RateLimiter
from src.api.roles import PROJECT_ROOT, RoleDirectory
from src.api.slots import SlotPool
from src.contracts import ASK_RATE_LIMIT_PER_MINUTE, AskEngine, Settings

AUTH_LIMIT_PER_MINUTE = 30  # /auth/login + /auth/callback hits per client address
ENGINE_THREADS = 4
ENGINE_TIMEOUT_SECONDS = 60.0  # outer bound on one Ask answer (LLM06)
FRONTEND_DIST = PROJECT_ROOT / "frontend" / "dist"
_ERROR_CODE = re.compile(r"^[a-z_]{1,40}$")
_STATUS_CODES = {
    400: "bad_request",
    401: "unauthenticated",
    403: "forbidden",
    404: "not_found",
    405: "method_not_allowed",
    413: "payload_too_large",
    429: "rate_limited",
}


def _configure_logging() -> None:
    """One bare-message handler for TraceEvent lines; quiet the libraries that log URLs."""
    ft = logging.getLogger("ft")
    ft.setLevel(logging.INFO)
    if not ft.handlers:
        handler = logging.StreamHandler(sys.stdout)
        handler.setFormatter(logging.Formatter("%(message)s"))
        ft.addHandler(handler)
    for noisy in ("httpx", "httpx2", "httpcore", "authlib"):
        logging.getLogger(noisy).setLevel(logging.WARNING)
    logging.getLogger("uvicorn.access").disabled = True  # we write our own request trace


async def _http_error(_: Request, exc: Exception) -> JSONResponse:
    if not isinstance(exc, StarletteHTTPException):
        return JSONResponse({"error": "internal"}, status_code=500)
    detail = exc.detail if isinstance(exc.detail, str) else ""
    code = detail if _ERROR_CODE.match(detail) else _STATUS_CODES.get(exc.status_code, "error")
    return JSONResponse({"error": code}, status_code=exc.status_code, headers=exc.headers)


async def _validation_error(_: Request, __: Exception) -> JSONResponse:
    # Never echo the input: FastAPI's default body repeats the submitted values.
    return JSONResponse({"error": "invalid_request"}, status_code=422)


def _register_spa(app: FastAPI, dist: Path) -> None:
    """Serve the built UI with an SPA fallback. API and auth paths never fall through to it."""
    root = dist.resolve()

    @app.get("/{path:path}", include_in_schema=False)
    async def spa(path: str) -> Response:
        if path.startswith(("api/", "auth/")) or path in ("api", "auth") or not root.is_dir():
            raise HTTPException(status_code=404, detail="not_found")
        candidate = (root / path).resolve()
        if path and candidate.is_file() and candidate.is_relative_to(root):
            return FileResponse(candidate)
        index = root / "index.html"
        if not index.is_file():
            raise HTTPException(status_code=404, detail="not_found")
        return FileResponse(index, headers={"Cache-Control": "no-cache"})


def _guard_demo_roles(cfg: Settings, db: Database) -> None:
    if not is_demo_role_file(cfg.role_map):
        return
    conn = db.connect()
    try:
        enforce_demo_role_file(cfg.role_map, conn)
    finally:
        conn.close()


def create_app(
    settings: Settings | None = None,
    *,
    ask_engine: AskEngine | None = None,
    oidc_transport: Any | None = None,
    frontend_dist: Path | None = None,
) -> FastAPI:
    """Build the app. Extra keyword arguments exist for tests: an in-process IdP transport and a
    frontend directory."""
    cfg = settings or Settings()
    _configure_logging()
    app = FastAPI(
        title="Fast Track evidence layer",
        docs_url=None,
        redoc_url=None,
        openapi_url=None,
    )
    db = Database(Path(cfg.db_path))
    engine_cache: list[AskEngine] = [ask_engine] if ask_engine is not None else []

    def engine_provider() -> AskEngine:
        if not engine_cache:
            engine_cache.append(load_engine(cfg))
        return engine_cache[0]

    # Key for the e-mail hashes on session rows and for the login-state cookie. It must be the
    # same in every process that serves the same database, so an empty value refuses to start.
    session_secret = cfg.session_secret.get_secret_value()
    if not session_secret:
        raise RuntimeError("FT_SESSION_SECRET must be set (run.sh generates one per boot)")
    app.state.session_key = session_secret
    app.state.settings = cfg
    app.state.db = db
    app.state.roles = RoleDirectory(cfg.role_map)  # refuses to start on a bad file
    _guard_demo_roles(cfg, db)
    app.state.oauth = auth.build_oauth(cfg, oidc_transport)
    app.state.trust_forwarded_for = cfg.trust_forwarded_for
    app.state.auth_limiter = RateLimiter(AUTH_LIMIT_PER_MINUTE)
    app.state.ask_limiter = RateLimiter(ASK_RATE_LIMIT_PER_MINUTE)
    app.state.engine_provider = engine_provider
    app.state.engine_timeout = ENGINE_TIMEOUT_SECONDS
    # Ask runs on its own small thread budget so abandoned engine threads cannot starve the
    # shared pool that serves every other route.
    app.state.engine_slots = SlotPool(ENGINE_THREADS)  # freed by the thread itself
    app.state.engine_limiter = anyio.CapacityLimiter(ENGINE_THREADS)

    app.add_exception_handler(StarletteHTTPException, _http_error)
    app.add_exception_handler(RequestValidationError, _validation_error)
    app.include_router(routes.router)
    app.include_router(auth.router)
    _register_spa(app, frontend_dist or FRONTEND_DIST)

    # Innermost first. The login-state cookie is signed with FT_SESSION_SECRET, scoped to /auth,
    # short-lived and cleared after the callback. It is NOT the session cookie.
    app.add_middleware(
        SessionMiddleware,
        secret_key=session_secret,
        session_cookie="ft_login",
        max_age=600,
        path="/auth",
        same_site="lax",
        https_only=cfg.app_base_url.lower().startswith("https://"),
    )
    app.add_middleware(RequestGuardMiddleware, base_url=cfg.app_base_url)
    app.add_middleware(ErrorBoundaryMiddleware)
    app.add_middleware(SecurityHeadersMiddleware)
    app.add_middleware(TraceMiddleware, db=db)
    return app


def __getattr__(name: str) -> FastAPI:
    """`uvicorn src.api.app:app`: built on first access, so importing this module never needs the
    environment (and a missing FT_SESSION_SECRET stops the server, not every import)."""
    if name == "app":
        built = create_app()
        globals()["app"] = built
        return built
    raise AttributeError(name)
