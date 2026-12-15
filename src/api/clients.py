"""Who is calling: the client address used for per-client limits."""

from __future__ import annotations

from starlette.types import Scope


def client_address(scope: Scope, *, trust_forwarded: bool = False) -> str:
    """The peer address. `X-Forwarded-For` is IGNORED unless explicitly trusted (it is a header
    any client can set, so honouring it by default would let one client pose as many).

    Behind a reverse proxy every request arrives from the proxy's own address, so a proxy
    deployment MUST set FT_TRUST_FORWARDED_FOR=true (and the proxy must append the real address)."""
    if trust_forwarded:
        for name, value in scope.get("headers", []):
            if name == b"x-forwarded-for":
                # The LAST entry is the one our trusted proxy appended; everything to its left was
                # written by the client and can be anything.
                last = str(value.decode("latin-1")).split(",")[-1].strip()
                if last:
                    return last[:64]
    client = scope.get("client")
    return str(client[0]) if client else "unknown"
