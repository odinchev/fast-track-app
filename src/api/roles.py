"""Loads `config/roles.yaml`: the e-mail -> role (+ person) allowlist (D-31, D-36).

Format::

    roles:
      ceo@example.com: ceo
      coach@example.com: coach
      member1@example.com: {role: team_member, person_id: K-12}

Every `team_member` entry MUST carry its own `person_id`, and no two entries may share one, so two
team members can never see the same person's answers. The default file has NO team
members; `config/roles.demo.yaml` (ids of the synthetic pack `tests/packs/messy` only) is for
that pack; for a real pack point `FT_ROLE_MAP` at a file outside the repository.

The file is re-read when its modification time changes (`RoleDirectory`), so removing an e-mail or
changing a role takes effect without a restart. A file that becomes unreadable, invalid or
deleted switches to an EMPTY map (fail closed: every session ends, every login is refused) and is
reported (class name only); a later fix reloads normally. Start-up with a bad file refuses to run.
"""

from __future__ import annotations

import hmac
import threading
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import yaml

from src.contracts import Role, TraceEvent, utc_now_iso

PROJECT_ROOT = Path(__file__).resolve().parents[2]


class RoleMapError(RuntimeError):
    """The role file is missing or malformed. Fixed messages only (never the file's content)."""


@dataclass(frozen=True, slots=True)
class RoleEntry:
    role: Role
    person_id: str | None = None  # team_member only


def resolve_path(path: Path) -> Path:
    """A relative `FT_ROLE_MAP` is resolved against the project root, not the cwd."""
    return path if path.is_absolute() else PROJECT_ROOT / path


def _entry(raw: Any) -> RoleEntry:
    if isinstance(raw, dict):
        extra = set(raw) - {"role", "person_id"}
        if extra or "role" not in raw:
            raise RoleMapError("role map entry must have 'role' and optionally 'person_id'")
        role_value, person = raw["role"], raw.get("person_id")
    else:
        role_value, person = raw, None
    try:
        role = Role(str(role_value))
    except ValueError as exc:
        raise RoleMapError("role map contains an unknown role") from exc
    person_id = str(person).strip() if person is not None else None
    if role is Role.TEAM_MEMBER and not person_id:
        raise RoleMapError("every team_member entry needs a person_id")
    if role is not Role.TEAM_MEMBER and person_id:
        raise RoleMapError("only team_member entries carry a person_id")
    return RoleEntry(role, person_id)


def load_role_map(path: Path) -> dict[str, RoleEntry]:
    target = resolve_path(path)
    try:
        data = yaml.safe_load(target.read_text(encoding="utf-8"))
    except (OSError, ValueError, yaml.YAMLError) as exc:  # ValueError: UnicodeDecodeError
        raise RoleMapError("role map is unreadable") from exc
    entries = data.get("roles") if isinstance(data, dict) else None
    if not isinstance(entries, dict) or not entries:
        raise RoleMapError("role map must contain a non-empty 'roles' mapping")
    mapping: dict[str, RoleEntry] = {}
    for email, raw in entries.items():
        key = str(email).strip().lower()
        if key in mapping:
            raise RoleMapError("role map lists an e-mail twice")
        mapping[key] = _entry(raw)
    people = [e.person_id for e in mapping.values() if e.person_id]
    if len(people) != len(set(people)):
        raise RoleMapError("two team members map to the same person_id")
    return mapping


def role_for(mapping: dict[str, RoleEntry], email: str) -> RoleEntry | None:
    return mapping.get(email.strip().lower())


class RoleDirectory:
    """The current role map, reloaded when the file's mtime changes."""

    def __init__(self, path: Path) -> None:
        self._path = resolve_path(path)
        self._lock = threading.Lock()
        self._mapping = load_role_map(self._path)  # raises on a bad file: refuse to start
        self._stamp = self._mtime()

    def _mtime(self) -> int | None:
        try:
            return self._path.stat().st_mtime_ns
        except OSError:
            return None

    def lookup(self, email: str) -> RoleEntry | None:
        self._refresh()
        return role_for(self._mapping, email)

    def find_by_hash(self, key: str, digest: str) -> RoleEntry | None:
        """The CURRENT entry of the user whose e-mail hashes to `digest` (None if removed)."""
        from src.api.sessions import email_hash

        self._refresh()
        for email, entry in self._mapping.items():
            if hmac.compare_digest(email_hash(key, email), digest):
                return entry
        return None

    def _refresh(self) -> None:
        stamp = self._mtime()
        if stamp == self._stamp:
            return
        with self._lock:
            if stamp == self._stamp:
                return
            # Load FIRST, publish after: a reader that sees the stale stamp blocks on this lock and
            # then uses the published map, so nobody ever sees a half-done reload (an empty map
            # during an ordinary edit would sign out users who have a request in flight).
            try:
                new = load_role_map(self._path)
                self._mapping = new
            except Exception as exc:  # noqa: BLE001 - ANY failure fails closed; class name only
                # FAIL CLOSED: a file that no longer parses (or is gone) must not keep a user you
                # just removed signed in. An empty map: live sessions get 401 on their next
                # request and logins get 403 until the file is fixed (the next edit reloads).
                self._mapping = {}
                from src.api.middleware import emit

                emit(
                    TraceEvent(
                        event="error",
                        ts=utc_now_iso(),
                        stage="role_reload",
                        error_type=type(exc).__name__,
                    )
                )
            finally:
                self._stamp = stamp  # only now, whatever happened: every path published a map
