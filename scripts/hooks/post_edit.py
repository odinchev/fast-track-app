"""PostToolUse hook for Edit | Write | MultiEdit: ruff-format the Python file, report lint issues.

Uses the ruff from the worktree's .venv (or the main checkout's). Skips quietly when ruff is not
installed yet. Lint findings go back to the model as a blocking message so they are fixed now.
"""

from __future__ import annotations

import shutil
import subprocess
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
from scripts.harness_lib import block, find_repo_root, project_dir, read_hook_input


def find_ruff(*roots: Path) -> str | None:
    for root in roots:
        for candidate in (root / ".venv" / "Scripts" / "ruff.exe", root / ".venv" / "bin" / "ruff"):
            if candidate.exists():
                return str(candidate)
    return shutil.which("ruff")


def main() -> int:
    payload = read_hook_input()
    raw = (payload.get("tool_input") or {}).get("file_path")
    if not raw or not str(raw).endswith((".py", ".pyi")):
        return 0
    path = Path(str(raw))
    if not path.is_absolute():
        path = Path(str(payload.get("cwd") or Path.cwd())) / path
    if not path.exists():
        return 0
    path = path.resolve()
    root = find_repo_root(path)
    if root is None:  # scratch files outside any checkout are not ours to lint
        return 0
    ruff = find_ruff(root, project_dir())
    if ruff is None:
        return 0
    # Relative paths: ruff's per-file-ignores do not match when the drive-letter case differs.
    target = path.relative_to(root).as_posix() if path.is_relative_to(root) else str(path)
    subprocess.run([ruff, "format", "--quiet", target], cwd=root, check=False, timeout=60)
    result = subprocess.run(
        [ruff, "check", "--quiet", "--output-format", "concise", target],
        cwd=root,
        capture_output=True,
        text=True,
        encoding="utf-8",
        check=False,
        timeout=60,
    )
    findings = [line for line in result.stdout.splitlines() if line.strip()]
    if result.returncode != 0 and findings:
        shown = "\n".join(findings[:25])
        more = f"\n... and {len(findings) - 25} more" if len(findings) > 25 else ""
        block(f"ruff found issues (file was auto-formatted); fix them now:\n{shown}{more}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
