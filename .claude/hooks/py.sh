#!/bin/sh
# Run scripts/hooks/<name>.py with a working Python 3.10+ (the project venv first; Windows ships a
# broken `python3` Store stub, so each candidate is probed). Guards fail closed: exit 2 blocks.
dir="${CLAUDE_PROJECT_DIR:-$(cd "$(dirname "$0")/../.." && pwd)}"
name="$1"
script="$dir/scripts/hooks/$name.py"
for py in "$dir/.venv/Scripts/python.exe" "$dir/.venv/bin/python"; do
  if [ -x "$py" ]; then exec "$py" "$script"; fi
done
for py in python python3; do
  if "$py" -c "import sys; sys.exit(0 if sys.version_info >= (3, 10) else 1)" >/dev/null 2>&1; then
    exec "$py" "$script"
  fi
done
case "$name" in
  guard_*) echo "[harness] no working Python 3.10+ found; blocking for safety" >&2; exit 2 ;;
esac
exit 0
