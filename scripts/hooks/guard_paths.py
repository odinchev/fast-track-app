"""PreToolUse guard for Edit | Write | MultiEdit | NotebookEdit.

1. Ownership: the main session (orchestrator) may write anything except client data, secrets
   and databases. A worker may write only its own paths, inside its own worktree.
2. Content: new text must not contain client-pack text (7-word sequences, full names, phones).
Fails closed: if the guard itself errors, the write is blocked.
"""

from __future__ import annotations

import sys
from pathlib import Path
from typing import Any

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
from scripts.harness_lib import (
    deny_tool,
    fail_closed,
    find_repo_root,
    is_worktree,
    load_ownership,
    project_dir,
    read_hook_input,
)
from scripts.leakscan import build_corpus, default_pack_roots, scan_text


def new_text(tool_name: str, tool_input: dict[str, Any]) -> str:
    if tool_name == "Write":
        return str(tool_input.get("content") or "")
    if tool_name == "Edit":
        return str(tool_input.get("new_string") or "")
    if tool_name == "MultiEdit":
        edits = tool_input.get("edits") or []
        return "\n".join(str(e.get("new_string") or "") for e in edits if isinstance(e, dict))
    if tool_name == "NotebookEdit":
        return str(tool_input.get("new_source") or "")
    return ""


def check(payload: dict[str, Any]) -> str | None:
    """Return a denial reason, or None to allow."""
    tool_name = str(payload.get("tool_name") or "")
    tool_input = payload.get("tool_input") or {}
    raw_target = tool_input.get("file_path") or tool_input.get("notebook_path")
    if not raw_target:
        return None
    cwd = Path(str(payload.get("cwd") or Path.cwd()))
    target = Path(str(raw_target))
    if not target.is_absolute():
        target = cwd / target
    target = target.resolve()
    repo_root = find_repo_root(target)
    if repo_root is None:
        return None  # outside any repository (scratch files)
    rel = target.relative_to(repo_root).as_posix()
    agent = payload.get("agent_type") or None
    agent_root = find_repo_root(cwd.resolve()) if agent else None
    in_own_worktree = bool(
        agent_root is not None and is_worktree(agent_root) and agent_root == repo_root
    )
    if agent and not in_own_worktree and (agent_root is None or not is_worktree(agent_root)):
        # cwd did not identify a worktree: accept targets inside the project's worktree folder
        # (the diff-ownership gate and CI still attribute every file to its branch).
        worktrees = (project_dir() / ".claude" / "worktrees").resolve()
        in_own_worktree = is_worktree(repo_root) and repo_root.is_relative_to(worktrees)
    decision = load_ownership().decide(agent, rel, in_own_worktree=in_own_worktree)
    if not decision.allowed:
        return decision.reason
    text = new_text(tool_name, tool_input)
    if text.strip():
        corpus = build_corpus(default_pack_roots(project_dir()))
        hits = scan_text(text, corpus)
        if hits.any:
            return (
                f"the new content for '{rel}' contains client data ({hits.describe()}). "
                "Write synthetic text instead (CLAUDE.md rule 2)."
            )
    return None


def main() -> int:
    try:
        reason = check(read_hook_input())
    except Exception as error:  # noqa: BLE001 - any guard failure must block, not allow
        fail_closed(error)
    if reason:
        deny_tool(reason)
    return 0


if __name__ == "__main__":
    sys.exit(main())
