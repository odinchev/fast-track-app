"""SubagentStop quality gate for the four coding workers.

Runs the worker's scoped checks inside its worktree: ownership of the diff, client-text leak scan,
then ruff + mypy + pytest (Python workers) or typecheck + test + build (ui-worker). On failure it
blocks the stop and hands the tail of the output back, up to MAX_ATTEMPTS times; after that the
worker may stop and the orchestrator reads .cache/gate/<agent>.last.json.
"""

from __future__ import annotations

import json
import shutil
import subprocess
import sys
from dataclasses import dataclass
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
from scripts.check_ownership import changed_paths
from scripts.harness_lib import block, find_repo_root, is_worktree, project_dir, read_hook_input

MAX_ATTEMPTS = 3
STEP_TIMEOUT_S = 300

PY_GATES: dict[str, dict[str, list[str]]] = {
    "pipeline-worker": {
        "lint": ["src/pipeline", "tests/test_pipeline.py"],
        "tests": ["tests/test_pipeline.py", "tests/test_contracts.py"],
    },
    "ai-evals-worker": {
        "lint": ["src/ai", "evals", "tests/test_ai.py"],
        "tests": ["tests/test_ai.py", "tests/test_contracts.py"],
    },
    "auth-api-worker": {
        "lint": ["src/api", "tests/test_security_rbac.py"],
        "tests": ["tests/test_security_rbac.py", "tests/test_contracts.py"],
    },
}
WORKERS = {*PY_GATES, "ui-worker"}


@dataclass(frozen=True)
class Step:
    name: str
    ok: bool
    tail: str


def base_ref(root: Path) -> str:
    """fix/int-* branches start from feat/integration; other worker branches from main."""
    branch = subprocess.run(
        ["git", "branch", "--show-current"], cwd=root, capture_output=True, text=True, check=False
    ).stdout.strip()
    return "origin/feat/integration" if branch.startswith("fix/int-") else "main"


def run(name: str, cmd: list[str], cwd: Path) -> Step:
    # Windows: npm/uv are .cmd/.exe shims that CreateProcess cannot find without the suffix.
    resolved = shutil.which(cmd[0])
    if resolved is not None:
        cmd = [resolved, *cmd[1:]]
    try:
        result = subprocess.run(
            cmd,
            cwd=cwd,
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            check=False,
            timeout=STEP_TIMEOUT_S,
        )
    except FileNotFoundError:
        return Step(name, False, f"{cmd[0]} not found on PATH")
    except subprocess.TimeoutExpired:
        return Step(name, False, f"timed out after {STEP_TIMEOUT_S}s")
    output = (result.stdout + "\n" + result.stderr).strip().splitlines()
    return Step(name, result.returncode == 0, "\n".join(output[-30:]))


def python_steps(agent: str, root: Path) -> list[Step]:
    gate = PY_GATES[agent]
    lint = [p for p in gate["lint"] if (root / p).exists()]
    tests = [p for p in gate["tests"] if (root / p).exists()]
    if not lint:
        return [Step("scope", False, f"none of {gate['lint']} exist yet: nothing was built")]
    uv = ["uv", "run", "--frozen"]
    steps = [
        run("ruff check", [*uv, "ruff", "check", *lint], root),
        run("ruff format", [*uv, "ruff", "format", "--check", *lint], root),
        run("mypy", [*uv, "mypy", *lint], root),
        run("pytest", [*uv, "pytest", "-q", "-p", "no:cacheprovider", *tests], root),
    ]
    if agent == "ai-evals-worker" and (root / "evals" / "gate.py").exists():
        steps.append(run("eval gate", [*uv, "python", "-m", "evals.gate", "--offline"], root))
    return steps


def ui_steps(root: Path) -> list[Step]:
    frontend = root / "frontend"
    if not (frontend / "package.json").exists():
        return [Step("scope", False, "frontend/package.json does not exist yet")]
    steps = []
    if not (frontend / "node_modules").exists():
        steps.append(run("npm ci", ["npm", "ci", "--no-audit", "--no-fund"], frontend))
    for script in ("typecheck", "test", "build"):
        steps.append(run(f"npm {script}", ["npm", "run", script], frontend))
    return steps


def main() -> int:
    payload = read_hook_input()
    agent = str(payload.get("agent_type") or "")
    if agent not in WORKERS:
        return 0
    root = find_repo_root(Path(str(payload.get("cwd") or ".")).resolve())
    if root is None or not is_worktree(root):
        sys.stderr.write(f"[harness] gate: {agent} is not in a worktree; skipped (CI re-checks)\n")
        return 0

    scripts = project_dir() / "scripts"
    base = base_ref(root)
    changed = sorted(p for p in changed_paths(root, base) if (root / p).is_file())
    steps = [
        run(
            "ownership",
            [
                sys.executable,
                str(scripts / "check_ownership.py"),
                "--agent",
                agent,
                "--root",
                str(root),
                "--base",
                base,
            ],
            root,
        ),
        run("leakscan", [sys.executable, str(scripts / "leakscan.py"), *changed], root),
    ]
    steps += ui_steps(root) if agent == "ui-worker" else python_steps(agent, root)
    failed = [s for s in steps if not s.ok]

    state_dir = project_dir() / ".cache" / "gate"
    state_dir.mkdir(parents=True, exist_ok=True)
    key = str(payload.get("agent_id") or payload.get("session_id") or agent)
    state_file = state_dir / f"{agent}.{key}.json"
    attempts = json.loads(state_file.read_text())["attempts"] if state_file.exists() else 0
    summary = {
        "agent": agent,
        "worktree": str(root),
        "passed": [s.name for s in steps if s.ok],
        "failed": [s.name for s in failed],
        "attempts": attempts + (1 if failed else 0),
    }
    (state_dir / f"{agent}.last.json").write_text(json.dumps(summary, indent=2))
    state_file.write_text(json.dumps({"attempts": summary["attempts"]}))

    if failed and attempts < MAX_ATTEMPTS:
        details = "\n\n".join(f"## {s.name} FAILED\n{s.tail}" for s in failed)
        block(
            f"Quality gate failed ({len(failed)} of {len(steps)} checks, attempt "
            f"{attempts + 1}/{MAX_ATTEMPTS}). Fix these, then finish:\n\n{details[:6000]}"
        )
    if failed:
        sys.stderr.write(f"[harness] gate still failing for {agent}; allowing stop.\n")
    return 0


if __name__ == "__main__":
    sys.exit(main())
