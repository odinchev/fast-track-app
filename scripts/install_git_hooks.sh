#!/usr/bin/env sh
# Installs the git hooks for this clone (worktrees share them):
#   pre-commit: the pre-commit framework (.pre-commit-config.yaml)
#   pre-push:   scripts/hooks/git_pre_push.py (tests + offline eval gate) in the pushing checkout
set -eu
cd "$(git rev-parse --show-toplevel)"
uv run --locked pre-commit install --hook-type pre-commit
hooks_dir=$(git rev-parse --git-common-dir)/hooks
cat > "$hooks_dir/pre-push" <<'HOOK'
#!/bin/sh
# Installed by scripts/install_git_hooks.sh. Runs in the checkout being pushed (worktree-aware).
root=$(git rev-parse --show-toplevel) || exit 1
cd "$root" || exit 1
exec uv run --locked python scripts/hooks/git_pre_push.py
HOOK
chmod +x "$hooks_dir/pre-push"
echo "git hooks installed: pre-commit, pre-push"
