#!/usr/bin/env sh
# One command: ./run.sh <path_to_data_pack> [--rebuild]
#
# 1. uv sync (locked)            4. derive findings (src.ai; needs ANTHROPIC_API_KEY or `ant auth login`)
# 2. build the UI if needed      5. start the local OIDC provider (src.idp, :5556)
# 3. ingest (only if no DB yet,  6. serve the app (src.api, :8000) until Ctrl-C
#    or with --rebuild)
#
# Configuration comes from the environment or `.env`, which ONLY the Python app reads
# (src/contracts.py Settings). This script never reads, prints or writes `.env`.
# Ephemeral secrets (OIDC client secret, session secret) are generated per boot when unset.
set -eu

usage() { echo "usage: ./run.sh <path_to_data_pack> [--rebuild]" >&2; exit 2; }
[ $# -ge 1 ] || usage
PACK=$1
shift
REBUILD=""
for arg in "$@"; do
  case "$arg" in
    --rebuild) REBUILD="--rebuild" ;;
    *) usage ;;
  esac
done
[ -d "$PACK" ] || { echo "run.sh: pack directory not found: $PACK" >&2; exit 2; }
PACK_ABS=$(cd "$PACK" && pwd -P)

cd "$(dirname "$0")"
REPO_ABS=$(pwd -P)

# Roles (D-80). The default config/roles.yaml maps no team members. The demo member logins map to
# people of the SYNTHETIC pack only, so config/roles.demo.yaml is used for tests/packs/messy and
# for nothing else: on any other pack a demo login could otherwise open a real person's answers.
# For member logins on another pack, set FT_ROLE_MAP to a role file outside the repository.
if [ -z "${FT_ROLE_MAP:-}" ]; then
  if [ "$PACK_ABS" = "$REPO_ABS/tests/packs/messy" ]; then
    FT_ROLE_MAP=config/roles.demo.yaml
    export FT_ROLE_MAP
  else
    echo "run.sh: team member logins are off for this pack (set FT_ROLE_MAP to a role file outside the repository)" >&2
  fi
else
  case "$FT_ROLE_MAP" in
    *roles.demo.yaml)
      if [ "$PACK_ABS" != "$REPO_ABS/tests/packs/messy" ]; then
        echo "run.sh: config/roles.demo.yaml is only for tests/packs/messy" >&2
        exit 2
      fi ;;
  esac
fi
command -v uv >/dev/null 2>&1 || { echo "run.sh: uv is required (https://docs.astral.sh/uv/)" >&2; exit 2; }

echo "==> Python environment"
uv sync --locked --quiet

if [ ! -f frontend/dist/index.html ]; then
  if [ -f frontend/package-lock.json ]; then
    command -v npm >/dev/null 2>&1 || { echo "run.sh: npm (Node 20+) is required to build the UI" >&2; exit 2; }
    echo "==> Building the UI"
    (cd frontend && npm ci --no-audit --no-fund --silent && npm run build --silent)
  else
    echo "run.sh: frontend/ is missing; serving the API only" >&2
  fi
fi

gen_secret() { uv run --no-sync python -c "import secrets; print(secrets.token_urlsafe(32))"; }
if [ -z "${FT_OIDC_CLIENT_SECRET:-}" ]; then FT_OIDC_CLIENT_SECRET=$(gen_secret); export FT_OIDC_CLIENT_SECRET; fi
if [ -z "${FT_SESSION_SECRET:-}" ]; then FT_SESSION_SECRET=$(gen_secret); export FT_SESSION_SECRET; fi

echo "==> Ingest"
# Skips when the DB already holds an ingest of this pack; --rebuild forces a fresh DB (D-29).
# A DB at an older known schema version is upgraded in place (D-80).
uv run --no-sync python -m src.pipeline ingest "$PACK_ABS" $REBUILD

echo "==> Derive findings"
uv run --no-sync python -m src.ai derive

PIDS=""
cleanup() {
  for pid in $PIDS; do kill "$pid" 2>/dev/null || true; done
}
trap cleanup EXIT INT TERM

echo "==> Local OIDC provider"
uv run --no-sync python -m src.idp &
PIDS="$PIDS $!"
uv run --no-sync python -m src.idp --wait-ready

echo "==> App on http://localhost:8000"
uv run --no-sync uvicorn src.api.app:app --host 127.0.0.1 --port 8000 --no-access-log &
PIDS="$PIDS $!"

echo "Logins: ceo@example.com, coach@example.com; member1@ and member2@example.com when the role file maps them"
echo "(each account's own password is printed once by the OIDC provider above). Ctrl-C to stop."
wait
