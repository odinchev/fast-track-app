"""Server-side sessions (SPEC §9).

The browser holds a random 32-byte token in an HttpOnly cookie. The database holds only
`sha256(token)`, the role, the team member's person id and the expiry, so a database read never
yields a usable cookie. Sessions are created fresh on login (the previous one is deleted:
rotation, so a pre-login cookie can never become an authenticated one) and deleted on logout.
"""

from __future__ import annotations

import hashlib
import secrets
import sqlite3
from datetime import UTC, datetime, timedelta

from src.contracts import Principal, Role, utc_now_iso

COOKIE_NAME = "ft_session"


def hash_token(token: str) -> str:
    return hashlib.sha256(token.encode("utf-8")).hexdigest()


def _iso(moment: datetime) -> str:
    return f"{moment:%Y-%m-%dT%H:%M:%S}.{moment.microsecond // 1000:03d}Z"


def create_session(
    conn: sqlite3.Connection,
    principal: Principal,
    *,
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
            "INSERT INTO sessions (session_hash, role, person_id, created_at, expires_at)"
            " VALUES (?, ?, ?, ?, ?)",
            (
                hash_token(token),
                principal.role.value,
                principal.person_id,
                _iso(now),
                _iso(now + timedelta(minutes=ttl_minutes)),
            ),
        )
    return token


def lookup_session(conn: sqlite3.Connection, token: str) -> Principal | None:
    """The principal for a live session cookie, or None (unknown, expired or malformed)."""
    if not token or len(token) > 128:
        return None
    row = conn.execute(
        "SELECT role, person_id, expires_at FROM sessions WHERE session_hash = ?",
        (hash_token(token),),
    ).fetchone()
    if row is None:
        return None
    if row["expires_at"] <= utc_now_iso():
        delete_session(conn, token)
        return None
    return Principal(role=Role(row["role"]), person_id=row["person_id"])


def delete_session(conn: sqlite3.Connection, token: str) -> None:
    with conn:
        conn.execute("DELETE FROM sessions WHERE session_hash = ?", (hash_token(token),))
