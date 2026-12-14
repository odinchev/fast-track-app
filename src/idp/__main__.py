"""`python -m src.idp [--wait-ready]`: run the local OIDC provider, or wait until it is up.

The generated demo passwords (one per account) are printed ONCE to this terminal (D-59). It is a
banner, not a log
line: it never goes through `logging`, and it dies with the process.
"""

from __future__ import annotations

import argparse
import sys
import time

import httpx
import uvicorn

from src.contracts import Settings
from src.idp.server import IdpConfigError, create_idp, resolve_demo_passwords
from src.idp.users import DEMO_USERS

WAIT_TIMEOUT_SECONDS = 30
HOST = "127.0.0.1"


def wait_ready(port: int, *, timeout: float = WAIT_TIMEOUT_SECONDS) -> bool:
    """Poll the discovery document until it answers 200 with a jwks_uri."""
    url = f"http://{HOST}:{port}/.well-known/openid-configuration"
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        try:
            response = httpx.get(url, timeout=2.0)
            if response.status_code == 200 and "jwks_uri" in response.json():
                return True
        except (httpx.HTTPError, ValueError):
            pass
        time.sleep(0.25)
    return False


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="python -m src.idp", description=__doc__)
    parser.add_argument("--wait-ready", action="store_true", help="poll discovery, then exit")
    args = parser.parse_args(argv)
    settings = Settings()

    if args.wait_ready:
        if wait_ready(settings.idp_port):
            print("OIDC provider is ready", flush=True)
            return 0
        print("OIDC provider did not become ready within 30 s", file=sys.stderr)
        return 1

    passwords, generated = resolve_demo_passwords(settings)
    try:
        app = create_idp(settings, demo_passwords=passwords)
    except IdpConfigError as exc:  # fixed messages only: never customer text
        print(f"src.idp: {exc}", file=sys.stderr)
        return 2

    print(f"Local OIDC provider: {settings.oidc_issuer}", flush=True)
    if generated:
        print("Demo accounts (each has its own password; this boot only):", flush=True)
        for user in DEMO_USERS:
            print(f"  {user.email}  {passwords[user.email]}", flush=True)
    else:
        print("Demo accounts: " + ", ".join(u.email for u in DEMO_USERS), flush=True)
        print("Demo password: pinned by FT_IDP_DEMO_PASSWORD (shared by every account)", flush=True)
    uvicorn.run(app, host=HOST, port=settings.idp_port, access_log=False, log_level="warning")
    return 0


if __name__ == "__main__":
    sys.exit(main())
