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
from src.api.sessions import COOKIE_NAME, hash_token, lookup_session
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
    """401 without a live session; otherwise the session's principal."""
    token = request.cookies.get(COOKIE_NAME, "")
    principal = lookup_session(conn, token)
    if principal is None:
        raise HTTPException(status_code=401, detail="unauthenticated")
    trace = request.scope.get("ft_trace")
    if isinstance(trace, dict):
        trace["role"] = principal.role.value
    request.scope["ft_session_key"] = hash_token(token)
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
