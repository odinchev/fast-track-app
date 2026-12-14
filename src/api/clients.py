"""Who is calling: the client address used for per-client limits."""

from __future__ import annotations

from starlette.types import Scope


def client_address(scope: Scope, *, trust_forwarded: bool = False) -> str:
    """The peer address. `X-Forwarded-For` is IGNORED unless explicitly trusted (it is a header
    any client can set, so honouring it by default would let one client pose as many)."""
    if trust_forwarded:
        for name, value in scope.get("headers", []):
            if name == b"x-forwarded-for":
                first = str(value.decode("latin-1")).split(",")[0].strip()
                if first:
                    return first[:64]
    client = scope.get("client")
    return str(client[0]) if client else "unknown"
