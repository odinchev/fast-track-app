"""FastAPI dependencies: database connection and server-side authorisation.

Authorisation depends ONLY on the session's role, looked up from the server-side session table.
Nothing the client sends (header, query, body) can select a role or a person (C1, D-31).
"""

from __future__ import annotations

import sqlite3
from collections.abc import Callable, Iterator
from typing import Annotated

from fastapi import Depends, HTTPException, Request

from src.api.db import Database
from src.api.sessions import COOKIE_NAME, delete_session, hash_token, lookup_session
from src.contracts import EVIDENCE_ROLES, Principal, Role


def get_conn(request: Request) -> Iterator[sqlite3.Connection]:
    db: Database = request.app.state.db
    conn = db.connect()
    try:
        yield conn
    finally:
        conn.close()


Conn = Annotated[sqlite3.Connection, Depends(get_conn)]


def get_principal(request: Request, conn: Conn) -> Principal:
    """401 without a live session; otherwise the session's principal.

    Every request re-checks the session against the CURRENT role file: a changed role or person,
    or a removed user, ends the session (deleted, 401) without waiting for it to expire.
    """
    token = request.cookies.get(COOKIE_NAME, "")
    cfg = request.app.state.settings
    info = lookup_session(conn, token, idle_minutes=cfg.session_idle_minutes)
    if info is None:
        raise HTTPException(status_code=401, detail="unauthenticated")
    entry = request.app.state.roles.find_by_hash(request.app.state.session_key, info.email_hash)
    if (
        entry is None
        or entry.role is not info.principal.role
        or (entry.person_id or None) != info.principal.person_id
    ):
        delete_session(conn, token)
        raise HTTPException(status_code=401, detail="unauthenticated")
    principal = info.principal
    trace = request.scope.get("ft_trace")
    if isinstance(trace, dict):
        trace["role"] = principal.role.value
    request.scope["ft_session_key"] = hash_token(token)
    request.scope["ft_email_hash"] = info.email_hash
    return principal


Authenticated = Annotated[Principal, Depends(get_principal)]


def require_roles(*allowed: Role) -> Callable[[Principal], Principal]:
    """Dependency factory: 403 unless the session's role is one of `allowed`."""
    permitted = frozenset(allowed)

    def check(principal: Authenticated) -> Principal:
        if principal.role not in permitted:
            raise HTTPException(status_code=403, detail="forbidden")
        return principal

    return check


require_evidence = require_roles(*sorted(EVIDENCE_ROLES))
require_team_member = require_roles(Role.TEAM_MEMBER)
EvidencePrincipal = Annotated[Principal, Depends(require_evidence)]
TeamMemberPrincipal = Annotated[Principal, Depends(require_team_member)]
