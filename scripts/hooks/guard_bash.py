"""PreToolUse guard for Bash: blocks commands that would bypass the safety rails.

Everyone: skipping git hooks, force pushes, force-adding ignored files, `git clean -x`
(it would delete the client pack and .env), changing core.hooksPath, reading .env or printing
secrets, enabling Anthropic debug logging, and moving, copying or deleting client data.
Workers additionally: writing outside their paths via redirects or file tools, changing
dependencies, pushing anything but their own branch, and gh beyond `gh pr`.
Heuristic by nature; the SubagentStop gate and CI re-check the diff.
Fails closed.
"""

from __future__ import annotations

import os
import re
import shlex
import sys
from pathlib import Path
from typing import Any

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
from scripts.harness_lib import (
    Ownership,
    deny_tool,
    fail_closed,
    find_repo_root,
    is_worktree,
    load_ownership,
    read_hook_input,
)

OPERATORS = {";", "&&", "||", "|", "&", "|&", "(", ")"}
REDIRECTS = {">", ">>", ">|", "&>", "&>>", "2>", "2>>", "1>", "1>>"}
SECRET_VARS = re.compile(
    r"\$\{?(?:ANTHROPIC_API_KEY|ANTHROPIC_AUTH_TOKEN|FT_SESSION_SECRET|FT_OIDC_CLIENT_SECRET"
    r"|LUMEN_PACK_B64)\b"
)
ENV_FILE = re.compile(r"(?:^|/)\.env(?:\.[^/]+)?$")
FILE_MOVERS = {"cp", "mv", "rsync", "ln", "install", "scp", "tar", "zip", "7z", "curl", "wget"}
DELETERS = {"rm", "shred", "truncate", "unlink", "rmdir"}
WRITERS = {"tee", "touch", "truncate", "dd"}
GIT_OPTS_WITH_VALUE = {"-C", "-c", "--git-dir", "--work-tree", "--namespace", "--exec-path"}


HEREDOC = re.compile(
    r"<<-?[ \t]*(['\"]?)([A-Za-z_][A-Za-z0-9_]*)\1([^\n]*)\n.*?^[ \t]*\2[ \t]*$\n?",
    re.DOTALL | re.MULTILINE,
)
RAW_RULES: tuple[tuple[re.Pattern[str], str], ...] = (
    (re.compile(r"--no-verify\b"), "skipping git hooks (--no-verify) is not allowed."),
    (re.compile(r"hookspath", re.IGNORECASE), "changing core.hooksPath would disable the hooks."),
    (re.compile(r"\bANTHROPIC_LOG\b"), "ANTHROPIC_LOG must stay unset: debug logs hold prompts."),
    (SECRET_VARS, "printing secrets is not allowed."),
    (
        re.compile(r"\bgit\b[^\n;&|]*\bpush\b[^\n;&|]*\s(?:--force\S*|-f\b|\+\S)"),
        "force pushes are not allowed.",
    ),
    (
        re.compile(r"\bgit\b[^\n;&|]*\bclean\b[^\n;&|]*\s-[a-zA-Z]*[xX]"),
        "`git clean -x/-X` deletes ignored files: the client pack and .env. Not allowed.",
    ),
)
RAW_ENV_FILE = re.compile(r"(?:^|[\s'\"=/@])\.env(?:\.(?!example\b)[\w.-]+)?(?=$|[\s'\";|&)<>])")


def strip_heredocs(command: str) -> str:
    """Drop heredoc bodies: they are program input, not shell syntax (and break shlex)."""
    return HEREDOC.sub(lambda m: f"<<HEREDOC{m.group(3)}\n", command)


def tokenize(command: str) -> list[str] | None:
    lexer = shlex.shlex(command, posix=True, punctuation_chars=";&|()<>")
    lexer.whitespace_split = True
    lexer.commenters = ""
    try:
        return list(lexer)
    except ValueError:
        return None


def segments(tokens: list[str]) -> list[list[str]]:
    out: list[list[str]] = [[]]
    for token in tokens:
        if token in OPERATORS:
            out.append([])
        else:
            out[-1].append(token)
    return [s for s in out if s]


def strip_env_prefix(seg: list[str]) -> list[str]:
    i = 0
    while i < len(seg) and re.match(r"^[A-Za-z_][A-Za-z0-9_]*=", seg[i]):
        i += 1
    if i < len(seg) and seg[i] == "env":
        i += 1
        while i < len(seg) and (seg[i].startswith("-") or "=" in seg[i]):
            i += 1
    return seg[i:]


def to_path(token: str, cwd: Path) -> Path:
    match = re.match(r"^/([a-zA-Z])/(.*)$", token)
    if match and os.name == "nt":  # Git Bash path /f/x -> F:/x
        token = f"{match.group(1).upper()}:/{match.group(2)}"
    path = Path(token)
    return (path if path.is_absolute() else cwd / path).resolve()


def repo_rel(token: str, cwd: Path) -> tuple[Path | None, str | None]:
    if not token or token.startswith("-") or "://" in token:
        return None, None
    if "@" in token:  # curl -F name=@file / --data-binary @file
        token = token.rsplit("@", 1)[1]
    try:
        path = to_path(token, cwd)
    except (OSError, ValueError):
        return None, None
    root = find_repo_root(path)
    if root is None:
        return None, None
    try:
        return root, path.relative_to(root).as_posix()
    except ValueError:
        return None, None


def touches_forbidden(rel: str, ownership: Ownership) -> bool:
    """The path is client data / a secret, or a directory that contains the client pack."""
    return (
        rel in {".", ""}
        or ownership.is_forbidden(rel)
        or ownership.is_forbidden(f"{rel}/_")
        or "data/".startswith(rel.rstrip("/") + "/")
    )


def worker_push_ok(args: list[str], agent: str, ownership: Ownership | None) -> bool:
    """A worker may push only `origin <its own branch>` (optionally with -u), never a refspec."""
    branches = (ownership or load_ownership()).branches
    rest = [a for a in args if a not in {"-u", "--set-upstream"}]
    own = {b for b, a in branches.items() if a == agent}
    return len(rest) == 2 and rest[0] == "origin" and rest[1] in own


WORKER_GH_PR = {"create", "view", "checks", "status", "diff", "list"}


def git_problem(
    seg: list[str], agent: str | None, ownership: Ownership | None = None
) -> str | None:
    i = 1
    while i < len(seg) and seg[i].startswith("-"):
        i += 2 if seg[i] in GIT_OPTS_WITH_VALUE else 1
    sub = seg[i] if i < len(seg) else ""
    args = seg[i + 1 :]
    if any("hookspath" in t.casefold() for t in seg):
        return "changing core.hooksPath would disable the commit hooks."
    if "--no-verify" in seg or (
        sub == "commit" and any(re.fullmatch(r"-[a-zA-Z]*n[a-zA-Z]*", a) for a in args)
    ):
        return "skipping git hooks (--no-verify) is not allowed; fix the failing check instead."
    if sub == "push":
        if agent is not None and not worker_push_ok(args, agent, ownership):
            return (
                "workers push only their own branch, by name, to origin: "
                "`git push -u origin <your feat/... branch>`."
            )
        forced = any(
            a in {"-f", "--force", "--mirror", "--delete", "-d", "--force-if-includes"}
            or a.startswith("--force-with-lease")
            or (a.startswith("+") and len(a) > 1)
            for a in args
        )
        if forced:
            return "force pushes, mirror pushes and remote branch deletion are not allowed."
    if sub == "add" and any(a in {"-f", "--force"} for a in args):
        return "force-adding ignored files is not allowed (client data, secrets, databases)."
    if sub == "clean" and any(re.fullmatch(r"-[a-zA-Z]*[xX][a-zA-Z]*", a) for a in args):
        return "`git clean -x/-X` deletes ignored files: the client pack and .env. Not allowed."
    return None


def check(payload: dict[str, Any], ownership: Ownership | None = None) -> str | None:
    command = strip_heredocs(str((payload.get("tool_input") or {}).get("command") or ""))
    agent = payload.get("agent_type") or None
    cwd = Path(str(payload.get("cwd") or Path.cwd()))
    ownership = ownership or load_ownership()

    for pattern, reason in RAW_RULES:
        if pattern.search(command):
            return reason
    if re.search(r"(?:^|[;&|]\s*)printenv\b", command):
        return "printing the environment is not allowed."
    tokens = tokenize(command)
    if tokens is None:  # unusual quoting: the raw rules above still applied
        if RAW_ENV_FILE.search(command):
            return "never read, copy or write .env files; the app loads them itself."
        return None

    agent_root = find_repo_root(cwd.resolve()) if agent else None
    in_worktree = bool(agent_root is not None and is_worktree(agent_root))
    for raw_seg in segments(tokens):
        if len(raw_seg) == 1 and raw_seg[0] in {"env", "printenv", "set", "export", "declare"}:
            return "printing the environment is not allowed."
        seg = strip_env_prefix(raw_seg)
        if not seg:
            continue
        prog = Path(seg[0]).name.casefold()
        if prog == "git":
            problem = git_problem(seg, agent, ownership)
            if problem:
                return problem
        for token in seg:
            if ENV_FILE.search(token) and not token.endswith(".env.example"):
                return "never read, copy or write .env files; the app loads them itself."
        if agent is not None:
            if prog in {"pip", "pip3", "poetry", "pipx"} or (
                prog == "uv" and len(seg) > 1 and seg[1] in {"add", "remove", "lock", "pip"}
            ):
                return "dependencies are orchestrator-owned: request them with a CCR."
            if prog in {"gh", "gh.exe"} and not (
                len(seg) > 2 and seg[1] == "pr" and seg[2] in WORKER_GH_PR
            ):
                return "workers may only run `gh pr create|view|checks|status|diff|list`."
        movers = prog in FILE_MOVERS or prog in DELETERS
        paths = [repo_rel(t, cwd) for t in seg[1:]]
        if movers and any(
            rel is not None and touches_forbidden(rel, ownership) for _, rel in paths
        ):
            return "client data, secrets and databases are never copied, moved, sent or deleted."
        targets: list[tuple[Path | None, str | None]] = []
        for idx, token in enumerate(seg):
            if token in REDIRECTS and idx + 1 < len(seg):
                targets.append(repo_rel(seg[idx + 1], cwd))
        if prog in WRITERS or prog in DELETERS:
            targets.extend(paths)
        if prog in {"sed", "perl"} and any(t == "-i" or t.startswith("-i") for t in seg[1:]):
            targets.extend(
                (r, rel) for r, rel in paths if r is not None and rel and (r / rel).exists()
            )
        if prog in {"cp", "mv", "install", "ln", "rsync"} and paths:
            targets.append(paths[-1])
        for root, rel in targets:
            if root is None or rel is None:
                continue
            decision = ownership.decide(
                agent, rel, in_own_worktree=in_worktree and root == agent_root
            )
            if not decision.allowed:
                return decision.reason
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
