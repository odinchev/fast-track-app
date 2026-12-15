"""OIDC login (backend-for-frontend), sessions and logout (SPEC §9, D-31/D-32).

Flow: `GET /auth/login` -> IdP -> `GET /auth/callback` -> session cookie -> redirect to `/`.

Checks performed before a session exists (all must pass, otherwise nothing is created):

1. authorization code + PKCE S256: Authlib generates the verifier and sends the challenge;
2. `state`: bound to the browser by the signed, short-lived `ft_login` cookie (Authlib state store);
3. `nonce`: sent on the authorize request, compared to the ID token's claim by Authlib. Authlib
   SKIPS the nonce check and returns no `userinfo` if the stored state data has no nonce, so we
   treat a missing `userinfo` as failure rather than trusting the skipped check;
4. ID token signature (JWKS of the discovery document), `iss`, `aud`, `exp`, `iat`, `at_hash`;
5. we re-assert `iss` equals the configured issuer and `email_verified` is true;
6. the verified e-mail is in `config/roles.yaml`, else 403 and no session (D-31);
7. a team member gets the person named in THEIR OWN roles.yaml entry (D-36); a missing person
   means no session.
8. /auth/login and /auth/callback are rate-limited per client address.

Tokens never reach the browser, a URL, a log or the database: only the claims we need are read,
and the token response is dropped. Login failures are reported as `{"error": code}` and never
echo anything the IdP or the client sent.
"""

from __future__ import annotations

import sqlite3
from typing import Any

from authlib.integrations.starlette_client import OAuth
from authlib.oidc.core import UserInfo
from fastapi import APIRouter, HTTPException, Request
from fastapi.concurrency import run_in_threadpool
from fastapi.responses import JSONResponse, RedirectResponse, Response

from src.api.clients import client_address
from src.api.middleware import emit
from src.api.roles import RoleEntry
from src.api.sessions import COOKIE_NAME, create_session, delete_session, email_hash
from src.contracts import Principal, Role, Settings, TraceEvent, utc_now_iso

CLIENT_NAME = "idp"
SCOPES = "openid email profile"

router = APIRouter()


def build_oauth(settings: Settings, transport: Any | None) -> OAuth:
    """Authlib client for the configured issuer.

    `transport` (an `httpx2.AsyncBaseTransport`, the client library Authlib uses) lets tests reach
    an in-process IdP without a socket.
    """
    client_kwargs: dict[str, Any] = {
        "scope": SCOPES,
        "code_challenge_method": "S256",  # PKCE, S256 only
        "timeout": 10.0,
    }
    if transport is not None:
        client_kwargs["transport"] = transport
    oauth = OAuth()
    oauth.register(
        name=CLIENT_NAME,
        client_id=settings.oidc_client_id,
        client_secret=settings.oidc_client_secret.get_secret_value(),
        server_metadata_url=settings.oidc_issuer.rstrip("/") + "/.well-known/openid-configuration",
        client_kwargs=client_kwargs,
    )
    return oauth


def _cookie_secure(settings: Settings) -> bool:
    return settings.app_base_url.lower().startswith("https://")


def _fail(request: Request, error_type: str, code: str, status: int) -> JSONResponse:
    trace = request.scope.get("ft_trace") or {}
    emit(
        TraceEvent(
            event="error",
            ts=utc_now_iso(),
            request_id=trace.get("request_id"),
            route="/auth/callback",
            stage="login",
            error_type=error_type,
        )
    )
    request.session.clear()
    return JSONResponse({"error": code}, status_code=status)


def _limit_client(request: Request) -> None:
    """Per-client budget for the login endpoints (keyed on the client address, never on a name)."""
    key = client_address(request.scope, trust_forwarded=request.app.state.trust_forwarded_for)
    retry = request.app.state.auth_limiter.check(key)
    if retry is not None:
        raise HTTPException(
            status_code=429, detail="rate_limited", headers={"Retry-After": str(retry)}
        )


@router.get("/auth/login")
async def login(request: Request) -> Response:
    _limit_client(request)
    settings: Settings = request.app.state.settings
    if not settings.oidc_client_secret.get_secret_value():
        raise HTTPException(status_code=503, detail="auth_not_configured")
    oauth: OAuth = request.app.state.oauth
    redirect_uri = settings.app_base_url.rstrip("/") + "/auth/callback"
    try:
        response: Response = await getattr(oauth, CLIENT_NAME).authorize_redirect(
            request, redirect_uri
        )
    except Exception:  # noqa: BLE001 - IdP unreachable or malformed metadata: fail closed
        raise HTTPException(status_code=503, detail="idp_unavailable") from None
    return response


def _make_session(
    settings: Settings,
    db: Any,
    entry: RoleEntry,
    presented_cookie: str | None,
    email_digest: str,
) -> tuple[str | None, str | None]:
    """Create the session row. Returns (cookie, None) or (None, error code)."""
    conn: sqlite3.Connection = db.connect()
    try:
        person_id: str | None = None
        if entry.role is Role.TEAM_MEMBER:
            person_id = _person_if_present(conn, entry.person_id)
            if person_id is None:
                return None, "team_member_unavailable"
        cookie = create_session(
            conn,
            Principal(role=entry.role, person_id=person_id),
            email_digest=email_digest,
            ttl_minutes=settings.session_ttl_minutes,
            replacing=presented_cookie,
        )
        return cookie, None
    finally:
        conn.close()


def _person_if_present(conn: sqlite3.Connection, person_id: str | None) -> str | None:
    """D-36 (fail closed): the person comes ONLY from this e-mail's own roles.yaml entry, and must
    exist in `v_people_safe`. No default, no fallback to anybody else."""
    if not person_id:
        return None
    row = conn.execute(
        "SELECT person_id FROM v_people_safe WHERE person_id = ?", (person_id,)
    ).fetchone()
    return str(row["person_id"]) if row else None


@router.get("/auth/callback")
async def callback(request: Request) -> Response:
    _limit_client(request)
    settings: Settings = request.app.state.settings
    oauth: OAuth = request.app.state.oauth
    issuer = settings.oidc_issuer.rstrip("/")
    try:
        token = await getattr(oauth, CLIENT_NAME).authorize_access_token(request)
        # Claims come ONLY from the parsed, nonce-checked ID token. Authlib sets `userinfo` just
        # when the token response has an `id_token` and its stored state has a nonce; anything
        # else (no ID token, skipped nonce check) is refused. We never call /userinfo.
        claims = token.get("userinfo") if token.get("id_token") else None
        if not isinstance(claims, UserInfo):  # only Authlib's parsed, validated ID-token claims
            return _fail(request, "MissingIdToken", "login_failed", 400)
        email = claims.get("email")
        if (
            claims.get("iss") != issuer
            or claims.get("email_verified") is not True
            or not isinstance(email, str)
            or not email
        ):
            return _fail(request, "ClaimMismatch", "login_failed", 400)
    except Exception as exc:  # noqa: BLE001 - fail closed; only the class name is logged
        return _fail(request, type(exc).__name__, "login_failed", 400)

    entry = request.app.state.roles.lookup(email)
    if entry is None:
        return _fail(request, "UnknownEmail", "forbidden", 403)

    cookie, error = await run_in_threadpool(
        _make_session,
        settings,
        request.app.state.db,
        entry,
        request.cookies.get(COOKIE_NAME),
        email_hash(request.app.state.session_key, email),
    )
    if cookie is None:
        return _fail(request, "NoTeamMemberPerson", error or "login_failed", 503)

    request.session.clear()  # drop the one-time login state
    redirect = RedirectResponse("/", status_code=303)
    redirect.set_cookie(
        COOKIE_NAME,
        cookie,
        max_age=settings.session_ttl_minutes * 60,
        path="/",
        httponly=True,
        samesite="lax",
        secure=_cookie_secure(settings),
    )
    return redirect


@router.post("/auth/logout")
async def logout(request: Request) -> Response:
    """Delete the server-side session and the cookie. Idempotent; CSRF-checked by middleware."""
    presented = request.cookies.get(COOKIE_NAME)
    if presented:
        db = request.app.state.db

        def _delete() -> None:
            conn = db.connect()
            try:
                delete_session(conn, presented)
            finally:
                conn.close()

        await run_in_threadpool(_delete)
    response = JSONResponse({"status": "signed_out"})
    response.delete_cookie(COOKIE_NAME, path="/", httponly=True, samesite="lax")
    return response
