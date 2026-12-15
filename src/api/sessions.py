"""Server-side sessions (SPEC §9).

The browser holds a random 32-byte token in an HttpOnly cookie. The database holds only
`sha256(token)`, the role, the team member's person id and the expiry, so a database read never
yields a usable cookie. Sessions are created fresh on login (the previous one is deleted:
rotation, so a pre-login cookie can never become an authenticated one) and deleted on logout.
"""

from __future__ import annotations

import hashlib
import hmac
import secrets
import sqlite3
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta

from src.contracts import Principal, Role, utc_now_iso

COOKIE_NAME = "ft_session"
TOUCH_INTERVAL_SECONDS = 60  # last_seen_at is rewritten at most this often per session


def email_hash(key: str, email: str) -> str:
    """Hex HMAC-SHA256 of the lower-cased e-mail: identifies a user without storing the address."""
    return hmac.new(
        key.encode("utf-8"), email.strip().lower().encode("utf-8"), hashlib.sha256
    ).hexdigest()


@dataclass(frozen=True, slots=True)
class SessionInfo:
    principal: Principal
    email_hash: str


def hash_token(token: str) -> str:
    return hashlib.sha256(token.encode("utf-8")).hexdigest()


def _iso(moment: datetime) -> str:
    return f"{moment:%Y-%m-%dT%H:%M:%S}.{moment.microsecond // 1000:03d}Z"


def create_session(
    conn: sqlite3.Connection,
    principal: Principal,
    *,
    email_digest: str,
    ttl_minutes: int,
    replacing: str | None = None,
) -> str:
    """Insert a session for `principal` and return the new cookie value.

    `replacing` is the cookie the browser presented before login: its row is deleted (rotation).
    """
    token = secrets.token_urlsafe(32)
    now = datetime.now(UTC)
    with conn:
        if replacing:
            conn.execute("DELETE FROM sessions WHERE session_hash = ?", (hash_token(replacing),))
        conn.execute("DELETE FROM sessions WHERE expires_at <= ?", (utc_now_iso(),))
        conn.execute(
            "INSERT INTO sessions (session_hash, role, person_id, email_hash, created_at,"
            " expires_at, last_seen_at) VALUES (?, ?, ?, ?, ?, ?, ?)",
            (
                hash_token(token),
                principal.role.value,
                principal.person_id,
                email_digest,
                _iso(now),
                _iso(now + timedelta(minutes=ttl_minutes)),
                _iso(now),
            ),
        )
    return token


def lookup_session(
    conn: sqlite3.Connection, token: str, *, idle_minutes: int = 30
) -> SessionInfo | None:
    """The live session for a cookie, or None (unknown, expired, idle too long or malformed).

    A session ends at `expires_at` (absolute) or after `idle_minutes` without a request. Activity
    refreshes `last_seen_at`, but at most once per TOUCH_INTERVAL_SECONDS (limits writes).
    """
    if not token or len(token) > 128:
        return None
    row = conn.execute(
        "SELECT role, person_id, email_hash, expires_at, last_seen_at FROM sessions"
        " WHERE session_hash = ?",
        (hash_token(token),),
    ).fetchone()
    if row is None:
        return None
    now = datetime.now(UTC)
    idle_limit = _iso(now - timedelta(minutes=idle_minutes))
    if row["expires_at"] <= _iso(now) or row["last_seen_at"] <= idle_limit:
        delete_session(conn, token)
        return None
    if row["last_seen_at"] <= _iso(now - timedelta(seconds=TOUCH_INTERVAL_SECONDS)):
        with conn:
            conn.execute(
                "UPDATE sessions SET last_seen_at = ? WHERE session_hash = ?",
                (_iso(now), hash_token(token)),
            )
    return SessionInfo(
        Principal(role=Role(row["role"]), person_id=row["person_id"]), row["email_hash"]
    )


def delete_session(conn: sqlite3.Connection, token: str) -> None:
    with conn:
        conn.execute("DELETE FROM sessions WHERE session_hash = ?", (hash_token(token),))
