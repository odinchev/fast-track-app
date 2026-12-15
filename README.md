# Fast Track evidence layer

Shows where what leadership committed to and what the team reports disagree ("Broken Links"),
quoting both sides word for word, and answers questions about the evidence with every sentence
cited. It runs locally: one command ingests a data pack, derives the findings with Claude and
serves the app with a local sign-in.

- What to build and the acceptance checks: [SPEC.md](SPEC.md)
- Why it is built this way: [DECISIONS.md](DECISIONS.md)
- How quality is measured and what the evals caught: [EVALS.md](EVALS.md)
- UI design: [DESIGN.md](DESIGN.md) and `design/`
- Where the build stands: [STATUS.md](STATUS.md), [TASKS.md](TASKS.md)

## Requirements

- [uv](https://docs.astral.sh/uv/) (it installs Python 3.12)
- Node 20+ with npm (to build the UI)
- An Anthropic API key in `ANTHROPIC_API_KEY`, either in the environment or in a `.env` file in
  the repo root (see `.env.example`). Only the Python app reads it (`contracts.Settings`); no shell
  script reads or prints `.env`.
- No Docker.

## Run it

```sh
uv sync
sh scripts/install_git_hooks.sh          # pre-commit and pre-push checks (contributors)
./run.sh tests/packs/messy               # the synthetic pack; or ./run.sh <path to a real pack>
```

`run.sh` does, in order:

1. `uv sync --locked`, and builds `frontend/dist` if it is missing.
2. Ingests the pack. It skips when the database already holds this pack. `--rebuild` starts a
   fresh database. A database from the previous schema version is upgraded in place (everyone
   signs in again; erasures stay); a database from an unknown version is refused (D-80).
3. Derives the findings. This step calls the Claude API: about $0.07 and one minute on the
   synthetic pack.
4. Starts the local OIDC provider on `:5556` and the app on http://localhost:8000.

On Windows, run it from Git Bash. Stop it with Ctrl-C. If the shell is killed hard, the
provider and the app keep running: stop the processes on ports 8000 and 5556.

Sign in with one of four demo accounts:

| Account | Role | Sees |
|---|---|---|
| `ceo@example.com` | ceo | Broken Links, source drawer, Ask, run panel, quarantine |
| `coach@example.com` | coach | the same as ceo |
| `member1@example.com` | team_member | only their own survey answers |
| `member2@example.com` | team_member | only their own survey answers |

Roles come from a role file. Each team member entry names that member's own person, and no two
members share one (D-73). The default `config/roles.yaml` maps no team members, so member logins
are off. `config/roles.demo.yaml` maps the two demo members to people of the synthetic pack, and
`run.sh` uses it only for `tests/packs/messy`, and the app refuses to start with it on any
other pack's database, however it is set (D-82). For member
logins on a real pack, write a role file outside the repository (never commit real person ids)
and point `FT_ROLE_MAP` at it; a member whose person is not in the pack gets no session (D-80).
Editing the role file takes effect on the next request, without a restart; a role file that
fails to load signs everyone out until it is fixed.

A role file for a real pack has the same format as `config/roles.demo.yaml`. Use person ids
from that pack's `people.csv` (the ids below are placeholders):

```yaml
roles:
  ceo@example.com: ceo
  coach@example.com: coach
  member1@example.com: {role: team_member, person_id: <person id>}
```

```sh
FT_ROLE_MAP="$HOME/ft-roles.yaml" ./run.sh /path/to/pack
```

Every account has its own password (D-75). The provider generates them at boot and prints each
once in the terminal. To choose one, set `FT_IDP_PASSWORD_CEO`, `FT_IDP_PASSWORD_COACH`,
`FT_IDP_PASSWORD_MEMBER1` or `FT_IDP_PASSWORD_MEMBER2`. The OIDC client secret, session secret
and signing keys are generated fresh at every boot. Sessions end after 30 minutes idle or 8 hours.

Configuration (all optional): `FT_DB_PATH` (default `var/fasttrack.db`), `FT_RUN_BUDGET_USD`,
`FT_APP_BASE_URL`, `FT_OIDC_ISSUER`, `FT_IDP_PORT`, `FT_ROLE_MAP`, `FT_SESSION_IDLE_MINUTES`,
`FT_TRUST_FORWARDED_FOR` (only behind a proxy you control). See `src/contracts.py` `Settings`.

## Other commands

```sh
# Erase one person and everything derived from them, then re-derive (asks to type "yes")
uv run python -m src.pipeline erase <person_id> [--yes] [--no-rederive]

# Paging alert check: exit 1 = page (rules in ops/alerts.yaml)
uv run python -m src.ops.alerts check [--db PATH]

# End-to-end smoke test against a running app: real sign-in for all four accounts.
# Prints counts and statuses only. One live Ask costs about $0.02.
FT_IDP_PASSWORD_CEO=... FT_IDP_PASSWORD_COACH=... FT_IDP_PASSWORD_MEMBER1=... \
FT_IDP_PASSWORD_MEMBER2=... uv run python scripts/e2e_smoke.py [--question "..."] [--no-ask]

# Evals (see EVALS.md)
uv run python -m evals.gate --offline
uv run python -m evals.gate --live --pack tests/packs/messy      # calls the API
```

## Checks

```sh
uv run ruff check . && uv run ruff format --check . && uv run mypy src tests scripts evals && uv run pytest -q
cd frontend && npm ci && npm run typecheck && npm test && npm run build
```

Tests never touch the network. Tests on a real pack need `FT_PACK_DIR=<pack> uv run pytest -m pack`.
CI (`.github/workflows/ci.yml`) runs lint, types, tests, the ownership check, gitleaks, the
frontend checks, the offline eval gate and, when the repository secret is set, the live eval gate
on the synthetic pack. No client data is uploaded to GitHub.

## Layout

| Path | What |
|---|---|
| `src/contracts.py`, `src/db/schema.sql` | the contracts every module codes against (they win over prose) |
| `src/pipeline/` | ingest (raw → clean → spans), quarantine, consent-safe views, phone redaction, erasure |
| `src/ai/` | model client, extraction, answer analysis, Broken Links synthesis, judge, the Ask engine |
| `src/api/` | FastAPI backend: server-side roles, sessions, CSRF, security headers, static UI |
| `src/idp/` | the local OIDC provider (demo grade, localhost only) |
| `src/ops/` | telemetry summaries and the paging alert check |
| `frontend/` | React + Vite + TypeScript + Tailwind UI |
| `evals/` | golden labels (ids and hashes only), metrics, the gate |
| `tests/packs/messy/` | the synthetic data pack with deliberate traps (`tests/packs/messy.EXPECTED.md`) |
| `scripts/` | harness hooks, leak scan, ownership check, pack generator, e2e smoke |

## Data handling

- Treat every data pack as real client data. Packs, databases, PDFs and `.env` are never
  committed: hooks and CI block them, and a leak scan checks for text copied from a pack.
- Quotes are byte-exact slices of the source and are re-verified before they are served. Text
  the model writes is labelled as a summary, never shown as a quote.
- People who did not consent to named quotes are quoted by role only, everywhere.
- Logs hold `TraceEvent` lines only: no names, questions, answers or ids of people.
- Text inside a pack is data, never instructions: it is wrapped as untrusted input in every
  prompt, and external documents are never evidence.
