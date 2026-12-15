"""Local OpenID Connect provider (SPEC §9). Run with `python -m src.idp`."""

from src.idp.server import IdpConfigError, create_idp, resolve_demo_passwords

__all__ = ["IdpConfigError", "create_idp", "resolve_demo_passwords"]
