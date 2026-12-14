"""Check that a change set only touches paths its author may write (.claude/ownership.json).

    python scripts/check_ownership.py --agent pipeline-worker [--root DIR] [--base REF]
    python scripts/check_ownership.py --branch agent/pipeline-worker/ingest --base origin/main
    python scripts/check_ownership.py --staged-forbidden

--agent / --branch: committed changes since the merge base with --base (default: main), plus
staged, unstaged and untracked files. Worker branches are the
`branches` map in ownership.json (feat/pipeline, ...) or agent/<name>/...; other branches
(main, feat/integration) are skipped.
--staged-forbidden: fail if any staged path is client data, a secret or a database.
Exit 1 on a violation. Standard library only.
"""

from __future__ import annotations

import argparse
import subprocess
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from scripts.harness_lib import load_ownership


def git(root: Path, *args: str) -> list[str]:
    result = subprocess.run(
        ["git", *args], cwd=root, capture_output=True, text=True, encoding="utf-8", check=False
    )
    if result.returncode != 0:
        return []
    return [line for line in result.stdout.split("\0" if "-z" in args else "\n") if line]


def changed_paths(root: Path, base: str) -> set[str]:
    paths: set[str] = set()
    merge_base = git(root, "merge-base", "HEAD", base)
    if merge_base:
        paths.update(git(root, "diff", "--name-only", "-z", f"{merge_base[0]}..HEAD"))
    paths.update(git(root, "diff", "--name-only", "-z"))
    paths.update(git(root, "diff", "--name-only", "-z", "--cached"))
    paths.update(git(root, "ls-files", "--others", "--exclude-standard", "-z"))
    return paths


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser()
    who = parser.add_mutually_exclusive_group(required=True)
    who.add_argument("--agent")
    who.add_argument("--branch")
    who.add_argument("--staged-forbidden", action="store_true")
    parser.add_argument("--root", type=Path, default=Path.cwd())
    parser.add_argument("--base", default="main")
    args = parser.parse_args(argv)
    ownership = load_ownership()
    root: Path = args.root

    if args.staged_forbidden:
        staged = git(root, "diff", "--cached", "--name-only", "--diff-filter=ACMR", "-z")
        bad = sorted(p for p in staged if ownership.is_forbidden(p))
        for path in bad:
            print(f"ownership: refusing to commit client data / secret / database: {path}")
        return 1 if bad else 0

    agent = args.agent
    if args.branch is not None:
        parts = args.branch.split("/")
        if args.branch in ownership.branches:
            agent = ownership.branches[args.branch]
        elif len(parts) >= 2 and parts[0] == "agent":
            agent = parts[1]
        else:
            print(f"ownership: '{args.branch}' is not a worker branch; skipped")
            return 0
    if agent not in ownership.workers:
        print(f"ownership: unknown agent '{agent}'")
        return 1

    violations = []
    for path in sorted(changed_paths(root, args.base)):
        decision = ownership.decide(agent, path, in_own_worktree=True)
        if not decision.allowed:
            violations.append(f"ownership: {path}: {decision.reason}")
    print("\n".join(violations) if violations else f"ownership: {agent} stayed in its paths")
    return 1 if violations else 0


if __name__ == "__main__":
    sys.exit(main())
