"""Loads `config/roles.yaml`: the e-mail -> role allowlist (D-31)."""

from __future__ import annotations

from pathlib import Path

import yaml

from src.contracts import Role

PROJECT_ROOT = Path(__file__).resolve().parents[2]


class RoleMapError(RuntimeError):
    """The role file is missing or malformed. Fixed messages only."""


def resolve_path(path: Path) -> Path:
    """A relative `FT_ROLE_MAP` is resolved against the project root, not the cwd."""
    return path if path.is_absolute() else PROJECT_ROOT / path


def load_role_map(path: Path) -> dict[str, Role]:
    target = resolve_path(path)
    try:
        data = yaml.safe_load(target.read_text(encoding="utf-8"))
    except (OSError, yaml.YAMLError) as exc:
        raise RoleMapError("role map is unreadable") from exc
    entries = data.get("roles") if isinstance(data, dict) else None
    if not isinstance(entries, dict) or not entries:
        raise RoleMapError("role map must contain a non-empty 'roles' mapping")
    mapping: dict[str, Role] = {}
    for email, role in entries.items():
        try:
            mapping[str(email).strip().lower()] = Role(str(role))
        except ValueError as exc:
            raise RoleMapError("role map contains an unknown role") from exc
    return mapping


def role_for(mapping: dict[str, Role], email: str) -> Role | None:
    return mapping.get(email.strip().lower())
