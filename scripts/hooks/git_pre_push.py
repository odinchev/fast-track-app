"""Git pre-push hook body: the full test suite and the offline eval gate, in the pushing checkout.

Installed into .git/hooks/pre-push by scripts/install_git_hooks.sh (shared by every worktree).
Replaces pre-commit's pre-push stage, which needs git >= 2.31. Exit 1 blocks the push.
"""

from __future__ import annotations

import subprocess
import sys
from pathlib import Path


def run(cmd: list[str], root: Path) -> int:
    print("pre-push:", " ".join(cmd), flush=True)
    return subprocess.run(cmd, cwd=root, check=False).returncode


def main() -> int:
    root = Path.cwd()
    steps = [[sys.executable, "-m", "pytest", "-q", "-x", "-p", "no:cacheprovider"]]
    if (root / "evals" / "gate.py").is_file():
        steps.append([sys.executable, "-m", "evals.gate", "--offline"])
    for cmd in steps:
        if run(cmd, root) != 0:
            print("pre-push: blocked; fix the failure (never --no-verify).", flush=True)
            return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
