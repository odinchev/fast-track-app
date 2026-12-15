"""The demo role file may only run against the synthetic pack (D-36).

`config/roles.demo.yaml` maps demo logins to person ids that exist in `tests/packs/messy`. Pack
person ids come from each pack's people.csv, so the same ids on a real pack would hand a real
person's answers to a demo login. run.sh gives an early, friendly error; this check is the one
that cannot be bypassed (a `.env` file, or starting uvicorn directly): the app refuses to start
unless the database holds an ingest of `tests/packs/messy`.
"""

from __future__ import annotations

import hashlib
import sqlite3
from pathlib import Path

from src.api.roles import PROJECT_ROOT, resolve_path

DEMO_ROLE_FILE = PROJECT_ROOT / "config" / "roles.demo.yaml"
SYNTHETIC_PACK = PROJECT_ROOT / "tests" / "packs" / "messy"
REFUSAL = (
    "config/roles.demo.yaml is only for the synthetic pack tests/packs/messy; "
    "use FT_ROLE_MAP with a role file outside the repository for any other pack"
)


class DemoRoleFileError(RuntimeError):
    """Fixed message only: nothing from the database or the file system is echoed."""


def is_demo_role_file(path: Path) -> bool:
    """By file name (a copy elsewhere) and by resolved path (a symlink or another spelling)."""
    target = resolve_path(path)
    if path.name == DEMO_ROLE_FILE.name or target.name == DEMO_ROLE_FILE.name:
        return True
    try:
        return target.resolve() == DEMO_ROLE_FILE.resolve()
    except OSError:
        return False


def synthetic_pack_path_hash() -> str:
    """The pipeline's rule (`pack_fingerprint`): sha256 of `str(pack.resolve())`, hex, as is."""
    return hashlib.sha256(str(SYNTHETIC_PACK.resolve()).encode()).hexdigest()


def enforce_demo_role_file(role_map: Path, conn: sqlite3.Connection) -> None:
    """Raise unless the demo role file is paired with an ingest of the synthetic pack."""
    if not is_demo_role_file(role_map):
        return
    try:
        row = conn.execute("SELECT value FROM schema_meta WHERE key = 'pack_path_hash'").fetchone()
    except sqlite3.DatabaseError:
        row = None
    if row is None or row[0] != synthetic_pack_path_hash():
        raise DemoRoleFileError(REFUSAL)
