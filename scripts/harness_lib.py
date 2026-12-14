"""Shared helpers for the Claude Code hooks and the CI ownership checks.

Standard library only, Python >= 3.10, so hooks run with any interpreter the shim finds.
"""

from __future__ import annotations

import json
import os
import re
import sys
from dataclasses import dataclass, field
from functools import lru_cache
from pathlib import Path, PurePosixPath
from typing import Any, NoReturn

REPO_ROOT = Path(__file__).resolve().parents[1]
OWNERSHIP_FILE = REPO_ROOT / ".claude" / "ownership.json"
ORCHESTRATOR = "orchestrator"


@lru_cache(maxsize=512)
def glob_to_regex(pattern: str) -> re.Pattern[str]:
    """Translate a repo glob: '**/' any depth (incl. none), '**' anything, '*' one segment."""
    out: list[str] = []
    i = 0
    while i < len(pattern):
        if pattern.startswith("**/", i):
            out.append("(?:.*/)?")
            i += 3
        elif pattern.startswith("**", i):
            out.append(".*")
            i += 2
        elif pattern[i] == "*":
            out.append("[^/]*")
            i += 1
        elif pattern[i] == "?":
            out.append("[^/]")
            i += 1
        else:
            out.append(re.escape(pattern[i]))
            i += 1
    return re.compile("^" + "".join(out) + "$")


def matches_any(rel: str, patterns: tuple[str, ...]) -> bool:
    return any(glob_to_regex(p).match(rel) for p in patterns)


@dataclass(frozen=True)
class Decision:
    allowed: bool
    reason: str = ""


@dataclass(frozen=True)
class Ownership:
    never_write: tuple[str, ...]
    never_write_except: tuple[str, ...]
    orchestrator_only: tuple[str, ...]
    workers: dict[str, tuple[str, ...]] = field(default_factory=dict)
    read_only_agents: tuple[str, ...] = ()
    branches: dict[str, str] = field(default_factory=dict)

    def is_forbidden(self, rel: str) -> bool:
        return matches_any(rel, self.never_write) and not matches_any(rel, self.never_write_except)

    def owner_of(self, rel: str) -> str:
        for name, globs in self.workers.items():
            if matches_any(rel, globs):
                return name
        return ORCHESTRATOR

    def decide(self, agent: str | None, rel: str, *, in_own_worktree: bool) -> Decision:
        """May `agent` (None = main session = orchestrator) write repo-relative path `rel`?"""
        rel = normalize_rel(rel)
        if self.is_forbidden(rel):
            return Decision(
                False,
                f"'{rel}' is client data, a secret or runtime state: agents never write it "
                "(CLAUDE.md rule 3).",
            )
        if agent is None or agent == ORCHESTRATOR:
            return Decision(True)
        if agent in self.read_only_agents:
            return Decision(False, f"{agent} is read-only.")
        globs = self.workers.get(agent)
        if globs is None:
            return Decision(
                False,
                f"agent type '{agent}' has no write ownership in this repo; ask the orchestrator.",
            )
        if not in_own_worktree:
            return Decision(False, f"{agent} must write inside its own git worktree only.")
        if matches_any(rel, globs):
            return Decision(True)
        return Decision(
            False,
            f"'{rel}' is owned by {self.owner_of(rel)}, not {agent}. Do not work around it: "
            "end your report with a CCR (SPEC.md §16).",
        )


def normalize_rel(rel: str) -> str:
    posix = rel.replace("\\", "/")
    while posix.startswith("./"):
        posix = posix[2:]
    return str(PurePosixPath(posix))


def load_ownership(path: Path = OWNERSHIP_FILE) -> Ownership:
    data: dict[str, Any] = json.loads(path.read_text(encoding="utf-8"))
    return Ownership(
        never_write=tuple(data["never_write"]),
        never_write_except=tuple(data.get("never_write_except", [])),
        orchestrator_only=tuple(data["orchestrator_only"]),
        workers={k: tuple(v) for k, v in data["workers"].items()},
        read_only_agents=tuple(data.get("read_only_agents", [])),
        branches=dict(data.get("branches", {})),
    )


def find_repo_root(start: Path) -> Path | None:
    """Nearest ancestor holding a .git entry (a directory in the main checkout, a file in a
    worktree)."""
    for candidate in (start, *start.parents):
        if (candidate / ".git").exists():
            return candidate
    return None


def is_worktree(root: Path) -> bool:
    return (root / ".git").is_file()


def project_dir() -> Path:
    """The main checkout (Claude Code sets CLAUDE_PROJECT_DIR; it does not follow worktrees)."""
    raw = os.environ.get("CLAUDE_PROJECT_DIR")
    return Path(raw).resolve() if raw else REPO_ROOT


def read_hook_input() -> dict[str, Any]:
    if hasattr(sys.stdin, "reconfigure"):
        sys.stdin.reconfigure(encoding="utf-8")
    raw = sys.stdin.read()
    payload = json.loads(raw) if raw.strip() else {}
    if not isinstance(payload, dict):
        raise ValueError("hook input is not a JSON object")
    return payload


def emit(payload: dict[str, Any]) -> NoReturn:
    sys.stdout.write(json.dumps(payload))
    sys.stdout.flush()
    sys.exit(0)


def deny_tool(reason: str) -> NoReturn:
    emit(
        {
            "hookSpecificOutput": {
                "hookEventName": "PreToolUse",
                "permissionDecision": "deny",
                "permissionDecisionReason": f"[harness] {reason}",
            }
        }
    )


def block(reason: str) -> NoReturn:
    """Stop / SubagentStop / PostToolUse: hand the reason back to the model."""
    emit({"decision": "block", "reason": f"[harness] {reason}"})


def fail_closed(error: BaseException) -> NoReturn:
    """A guard that cannot decide blocks (exit 2 = deny with stderr shown to the model)."""
    sys.stderr.write(f"[harness] guard error ({type(error).__name__}); blocking for safety.\n")
    sys.exit(2)
