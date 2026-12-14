"""Local OpenID Connect provider for demos and tests (SPEC §9, D-51/D-52).

Scope: authorization-code flow only, one registered client, three demo users. It is NOT a
production IdP (shared per-boot demo password, in-memory state, localhost only): production swaps
it for a managed provider by changing `FT_OIDC_ISSUER`.

Security decisions, in one place:

* PKCE with S256 is mandatory. `plain` and a missing challenge are refused.
* `redirect_uri` must equal `FT_APP_BASE_URL + /auth/callback` exactly. On a mismatch we render an
  error page and NEVER redirect (no open redirect); every other validation failure also renders
  an error page instead of redirecting.
* `state` and `nonce` are required and echoed (state in the redirect, nonce in the ID token).
* Authorization codes are random, single use and expire after 60 s. Once the client has
  authenticated at `/token`, the code is consumed whatever the outcome, so a stolen code cannot be
  used to brute-force the PKCE verifier.
* Secrets (client secret, demo password, PKCE challenge) are compared with `hmac.compare_digest`.
* The RSA-2048 signing key is generated in memory at every boot (new `kid`); nothing secret is
  hardcoded or written to disk. The client secret must be supplied (`FT_OIDC_CLIENT_SECRET`).
* The login form carries a double-submit CSRF token (its only cookie, `Path=/authorize`).
* Pages echo no user input: parameters are escaped, error pages show fixed messages only.
* Nothing is logged: this module never calls a logger.
"""

from __future__ import annotations

import base64
import hashlib
import hmac
import re
import secrets
import time
from collections import deque
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from typing import Any
from urllib.parse import unquote_plus, urlencode

from fastapi import FastAPI, Request
from fastapi.responses import HTMLResponse, JSONResponse, RedirectResponse, Response
from joserfc import jwt
from joserfc.jwk import KeySet, RSAKey

from src.contracts import Settings
from src.idp.page import CARRIED, error_page, login_page
from src.idp.users import USERS_BY_EMAIL, DemoUser

CODE_TTL_SECONDS = 60
ACCESS_TOKEN_TTL_SECONDS = 300
ID_TOKEN_TTL_SECONDS = 300
CSRF_COOKIE = "ft_idp_csrf"
MAX_FAILED_PER_ACCOUNT = 5  # failures per account per minute before it is locked
MAX_FAILED_GLOBAL = 300  # high ceiling across all accounts per minute
LOCK_BASE_SECONDS = 30  # first lock; doubles with every further lock, capped
LOCK_MAX_SECONDS = 300

_CHALLENGE = re.compile(r"^[A-Za-z0-9_-]{43}$")  # base64url(sha256), no padding
_VERIFIER = re.compile(r"^[A-Za-z0-9\-._~]{43,128}$")  # RFC 7636 section 4.1
_MAX_PARAM = 256

Clock = Callable[[], float]


class IdpConfigError(RuntimeError):
    """Raised at start-up when the provider cannot run safely (e.g. no client secret)."""


def resolve_demo_password(settings: Settings) -> tuple[str, bool]:
    """Pinned `FT_IDP_DEMO_PASSWORD`, or a fresh per-boot value. Returns (password, generated)."""
    pinned = settings.idp_demo_password.get_secret_value()
    if pinned:
        return pinned, False
    return secrets.token_urlsafe(12), True


@dataclass(frozen=True, slots=True)
class _AuthzRequest:
    client_id: str
    redirect_uri: str
    scope: str
    state: str
    nonce: str
    code_challenge: str


@dataclass(slots=True)
class _Code:
    request: _AuthzRequest
    user: DemoUser
    expires_at: float
    auth_time: int


@dataclass(frozen=True, slots=True)
class _AccessToken:
    user: DemoUser
    expires_at: float


def _equal(a: str, b: str) -> bool:
    """Constant-time comparison that does not leak the length either."""
    return hmac.compare_digest(
        hashlib.sha256(a.encode()).digest(), hashlib.sha256(b.encode()).digest()
    )


def _b64url(raw: bytes) -> str:
    return base64.urlsafe_b64encode(raw).rstrip(b"=").decode("ascii")


def _no_store(response: Response) -> Response:
    response.headers["Cache-Control"] = "no-store"
    response.headers["Pragma"] = "no-cache"
    return response


def create_idp(
    settings: Settings | None = None,
    *,
    demo_password: str | None = None,
    clock: Clock = time.time,
    id_token_ttl: int = ID_TOKEN_TTL_SECONDS,
    mutate_claims: Callable[[dict[str, Any]], dict[str, Any]] | None = None,
) -> FastAPI:
    """Build the provider. `clock`, `id_token_ttl` and `mutate_claims` are TEST SEAMS (expired or
    malformed ID tokens); production never passes them."""
    cfg = settings or Settings()
    client_secret = cfg.oidc_client_secret.get_secret_value()
    if not client_secret:
        raise IdpConfigError("FT_OIDC_CLIENT_SECRET must be set (run.sh generates one per boot)")
    password = demo_password if demo_password is not None else resolve_demo_password(cfg)[0]
    if not password:
        raise IdpConfigError("the demo password must not be empty")

    issuer = cfg.oidc_issuer.rstrip("/")
    client_id = cfg.oidc_client_id
    redirect_uri = cfg.app_base_url.rstrip("/") + "/auth/callback"

    key = RSAKey.generate_key(
        2048, parameters={"kid": secrets.token_hex(8), "use": "sig", "alg": "RS256"}
    )
    key_set = KeySet([key])
    codes: dict[str, _Code] = {}
    access_tokens: dict[str, _AccessToken] = {}
    failed_global: deque[float] = deque()
    failed_by_account: dict[str, deque[float]] = {}
    locked_until: dict[str, float] = {}
    strikes: dict[str, int] = {}

    app = FastAPI(
        title="Fast Track local identity provider",
        docs_url=None,
        redoc_url=None,
        openapi_url=None,
    )

    # ------------------------------------------------------------------ helpers

    def purge(now: float) -> None:
        for store in (codes, access_tokens):
            for token in [t for t, v in store.items() if v.expires_at <= now]:
                del store[token]

    def page(html_body: Callable[[str], str], status: int = 200) -> HTMLResponse:
        """HTML under a strict CSP. `form-action` is deliberately absent: Chrome applies it to the
        redirect that follows the form POST, which must reach the app's origin."""
        nonce = secrets.token_urlsafe(16)
        response = HTMLResponse(html_body(nonce), status_code=status)
        response.headers["Content-Security-Policy"] = (
            f"default-src 'none'; style-src 'nonce-{nonce}'; frame-ancestors 'none'; "
            "base-uri 'none'"
        )
        response.headers["X-Content-Type-Options"] = "nosniff"
        response.headers["Referrer-Policy"] = "no-referrer"
        return _no_store(response)  # type: ignore[return-value]

    def problem(message: str, status: int = 400) -> HTMLResponse:
        return page(lambda nonce: error_page(nonce, message), status)

    def throttled_globally(now: float) -> bool:
        while failed_global and failed_global[0] <= now - 60:
            failed_global.popleft()
        return len(failed_global) >= MAX_FAILED_GLOBAL

    def register_failure(account: str, now: float) -> None:
        """Per-account lockout with exponential backoff (30 s, 60 s, ... 5 min), plus the global
        ceiling above. Keys are the submitted e-mail, so guessing at many names is bounded too."""
        failed_global.append(now)
        recent = failed_by_account.setdefault(account, deque())
        while recent and recent[0] <= now - 60:
            recent.popleft()
        recent.append(now)
        if len(recent) >= MAX_FAILED_PER_ACCOUNT:
            strikes[account] = strikes.get(account, 0) + 1
            wait = min(LOCK_MAX_SECONDS, LOCK_BASE_SECONDS * 2 ** (strikes[account] - 1))
            locked_until[account] = now + wait
            recent.clear()
        if len(locked_until) > 256:  # forget expired locks (strikes survive for backoff)
            for name in [n for n, t in locked_until.items() if t <= now]:
                del locked_until[name]
        if len(failed_by_account) > 1024:  # bound memory: forget idle, unlocked accounts
            for name in [n for n, d in failed_by_account.items() if not d or d[-1] <= now - 60]:
                if locked_until.get(name, 0.0) <= now:
                    failed_by_account.pop(name, None)
                    strikes.pop(name, None)

    def parse_authz(params: Mapping[str, str]) -> _AuthzRequest | None:
        """Validate an authorization request. None means: refuse (never redirect)."""
        get = {k: params.get(k, "") for k in CARRIED}
        if any(len(v) > _MAX_PARAM for v in get.values()):
            return None
        if not _equal(get["client_id"], client_id) or not _equal(get["redirect_uri"], redirect_uri):
            return None
        if get["response_type"] != "code" or get["code_challenge_method"] != "S256":
            return None
        if "openid" not in get["scope"].split():
            return None
        if not get["state"] or not get["nonce"] or not _CHALLENGE.match(get["code_challenge"]):
            return None
        return _AuthzRequest(
            client_id=get["client_id"],
            redirect_uri=get["redirect_uri"],
            scope=get["scope"],
            state=get["state"],
            nonce=get["nonce"],
            code_challenge=get["code_challenge"],
        )

    def token_error(error: str, status: int = 400) -> JSONResponse:
        response = JSONResponse({"error": error}, status_code=status)
        if status == 401:
            response.headers["WWW-Authenticate"] = 'Basic realm="token"'
        return _no_store(response)  # type: ignore[return-value]

    def authenticate_client(request: Request, form: Mapping[str, Any]) -> bool:
        presented_id, presented_secret = "", ""
        header = request.headers.get("authorization", "")
        if header.lower().startswith("basic "):
            try:
                decoded = base64.b64decode(header[6:], validate=True).decode()
            except ValueError:
                return False
            user, _, secret = decoded.partition(":")
            presented_id, presented_secret = unquote_plus(user), unquote_plus(secret)
        else:
            presented_id = str(form.get("client_id") or "")
            presented_secret = str(form.get("client_secret") or "")
        ok_id = _equal(presented_id, client_id)
        ok_secret = _equal(presented_secret, client_secret)
        return ok_id and ok_secret

    # ------------------------------------------------------------------ discovery

    @app.get("/.well-known/openid-configuration")
    async def discovery() -> Response:
        return JSONResponse(
            {
                "issuer": issuer,
                "authorization_endpoint": f"{issuer}/authorize",
                "token_endpoint": f"{issuer}/token",
                "userinfo_endpoint": f"{issuer}/userinfo",
                "jwks_uri": f"{issuer}/jwks",
                "response_types_supported": ["code"],
                "grant_types_supported": ["authorization_code"],
                "subject_types_supported": ["public"],
                "id_token_signing_alg_values_supported": ["RS256"],
                "scopes_supported": ["openid", "email", "profile"],
                "token_endpoint_auth_methods_supported": [
                    "client_secret_post",
                    "client_secret_basic",
                ],
                "code_challenge_methods_supported": ["S256"],
                "claims_supported": [
                    "sub",
                    "iss",
                    "aud",
                    "exp",
                    "iat",
                    "nonce",
                    "email",
                    "email_verified",
                    "name",
                    "auth_time",
                    "at_hash",
                ],
            }
        )

    @app.get("/jwks")
    async def jwks() -> Response:
        return JSONResponse(key_set.as_dict(private=False))

    # ------------------------------------------------------------------ authorize

    @app.get("/authorize")
    async def authorize_form(request: Request) -> Response:
        authz = parse_authz(request.query_params)
        if authz is None:
            return problem("The sign-in request is not valid.")
        csrf = secrets.token_urlsafe(24)
        response = page(
            lambda nonce: login_page(nonce, params=dict(request.query_params), csrf=csrf)
        )
        response.set_cookie(
            CSRF_COOKIE,
            csrf,
            max_age=600,
            path="/authorize",
            httponly=True,
            samesite="lax",
            secure=issuer.startswith("https://"),
        )
        return response

    @app.post("/authorize")
    async def authorize_submit(request: Request) -> Response:
        form = {k: str(v) for k, v in (await request.form()).items()}
        authz = parse_authz(form)
        cookie = request.cookies.get(CSRF_COOKIE, "")
        if authz is None or not cookie or not _equal(cookie, form.get("csrf", "")):
            return problem("The sign-in request is not valid.")
        now = clock()
        account = form.get("email", "")[:100].lower()
        if locked_until.get(account, 0.0) > now or throttled_globally(now):
            return problem("Too many attempts. Wait a while and try again.", 429)
        user = USERS_BY_EMAIL.get(form.get("email", ""))
        # Always run the password comparison so unknown accounts and bad passwords look alike.
        password_ok = _equal(form.get("password", ""), password)
        if user is None or not password_ok:
            register_failure(account, now)
            csrf = secrets.token_urlsafe(24)
            response = page(
                lambda nonce: login_page(
                    nonce, params=form, csrf=csrf, error="Wrong account or password."
                ),
                401,
            )
            response.set_cookie(
                CSRF_COOKIE,
                csrf,
                max_age=600,
                path="/authorize",
                httponly=True,
                samesite="lax",
                secure=issuer.startswith("https://"),
            )
            return response
        purge(now)
        code = secrets.token_urlsafe(32)
        codes[code] = _Code(
            request=authz, user=user, expires_at=now + CODE_TTL_SECONDS, auth_time=int(now)
        )
        location = authz.redirect_uri + "?" + urlencode({"code": code, "state": authz.state})
        redirect = RedirectResponse(location, status_code=303)
        redirect.delete_cookie(CSRF_COOKIE, path="/authorize")
        return _no_store(redirect)

    # ------------------------------------------------------------------ token

    @app.post("/token")
    async def token(request: Request) -> Response:
        form = {k: str(v) for k, v in (await request.form()).items()}
        if not authenticate_client(request, form):
            return token_error("invalid_client", 401)
        if form.get("grant_type") != "authorization_code":
            return token_error("unsupported_grant_type")
        now = clock()
        # Consume first: single use whatever happens next.
        record = codes.pop(form.get("code", ""), None)
        if record is None or record.expires_at <= now:
            return token_error("invalid_grant")
        if not _equal(form.get("redirect_uri", ""), record.request.redirect_uri):
            return token_error("invalid_grant")
        verifier = form.get("code_verifier", "")
        if not _VERIFIER.match(verifier):
            return token_error("invalid_grant")
        challenge = _b64url(hashlib.sha256(verifier.encode("ascii")).digest())
        if not _equal(challenge, record.request.code_challenge):
            return token_error("invalid_grant")

        purge(now)
        access_token = secrets.token_urlsafe(32)
        access_tokens[access_token] = _AccessToken(record.user, now + ACCESS_TOKEN_TTL_SECONDS)
        at_hash = _b64url(hashlib.sha256(access_token.encode("ascii")).digest()[:16])
        claims: dict[str, Any] = {
            "iss": issuer,
            "sub": record.user.sub,
            "aud": client_id,
            "iat": int(now),
            "exp": int(now) + id_token_ttl,
            "auth_time": record.auth_time,
            "nonce": record.request.nonce,
            "at_hash": at_hash,
            "email": record.user.email,
            "email_verified": True,
            "name": record.user.name,
        }
        if mutate_claims is not None:
            claims = mutate_claims(claims)
        id_token = jwt.encode({"alg": "RS256", "kid": key.kid}, claims, key)
        return _no_store(
            JSONResponse(
                {
                    "access_token": access_token,
                    "token_type": "Bearer",
                    "expires_in": ACCESS_TOKEN_TTL_SECONDS,
                    "id_token": id_token,
                    "scope": record.request.scope,
                }
            )
        )

    # ------------------------------------------------------------------ userinfo

    @app.get("/userinfo")
    async def userinfo(request: Request) -> Response:
        header = request.headers.get("authorization", "")
        presented = header[7:] if header.lower().startswith("bearer ") else ""
        record = access_tokens.get(presented)
        if record is None or record.expires_at <= clock():
            response = JSONResponse({"error": "invalid_token"}, status_code=401)
            response.headers["WWW-Authenticate"] = 'Bearer error="invalid_token"'
            return _no_store(response)
        return _no_store(
            JSONResponse(
                {
                    "sub": record.user.sub,
                    "email": record.user.email,
                    "email_verified": True,
                    "name": record.user.name,
                }
            )
        )

    return app


__all__ = ["IdpConfigError", "create_idp", "resolve_demo_password"]
