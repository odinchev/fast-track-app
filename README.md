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

## Quick start (about 5 minutes on the synthetic pack)

You need [uv](https://docs.astral.sh/uv/), Node 20+ and an Anthropic API key. On Windows, use Git Bash.

```sh
git clone <this repository> && cd fast-track-app
cp .env.example .env          # then open .env and set ANTHROPIC_API_KEY=...
./run.sh tests/packs/messy    # installs, ingests, derives (~$0.05-0.07, about a minute), then serves
```

1. Wait for `Uvicorn running on http://127.0.0.1:8000`. Above it, the terminal prints one
   password per account (`ceo@example.com`, `coach@example.com`, `member1@example.com`,
   `member2@example.com`). They are new at every start.
2. Open http://localhost:8000 and sign in as `ceo@example.com`.
3. Look at **Broken Links**: each finding quotes leadership and the team word for word. Click a
   quote to open its source. Try **Ask**, for example "Did the promised warehouse hires arrive?".
4. Sign out and sign in as `member1@example.com`: a team member sees only their own answers.
5. Stop with Ctrl-C.

If something goes wrong, see [Troubleshooting](#troubleshooting).

## What works, what does not, and what we would not trust yet

**Works** (verified end to end on the synthetic pack and the real pack, 2026-12-15):
- **One command.** `./run.sh <pack>` ingests, derives the findings and serves the app with a local sign-in.
- **Ingest.** Messy CSV exports load: other encodings, delimiters, renamed headers, broken rows. What breaks the contract is quarantined with a reason, and every derived item has lineage to its exact source span.
- **Broken Links.** Ranked, with both sides quoted word for word. Every quote is re-verified when served and opens its source.
- **Ask.** Every sentence cites exact spans; otherwise it says the evidence is not there, or declines.
- **Roles.** CEO, coach and team member, enforced on the server.
- **Erasure.** `uv run python -m src.pipeline erase <person_id>` removes a person's raw data and everything derived from it, and a check verifies the result through lineage.
- **Evals.** The offline eval gate runs in CI on every pull request, plus a live gate when the API key is available.
- **Observability.** A trace id on every request, the cost and latency of every answer, and five paging rules (D-72, D-85, D-86).
- **Measured cost to process one company and time to the first finding:** $0.05-0.07 and 45-60 s on the synthetic pack, about $0.11 and 76-81 s on the real pack (BUILD_TELEMETRY.md).

**Does not work yet:**
- **Judge checked on one small set only.** On the synthetic pack, 5 human verdicts agree with the judge (agreement 1.0). All 5 are passes, so the set has no failure the judge should have caught, and κ = 1.0 says little. The real-pack labels are still drafts (D-91).
- **No outside user test.** Nobody outside the team has used the UI (DESIGN.md).
- **Findings arrive together.** All findings are published at the end of the derive, so the time to the first finding equals the derive time.
- **Messy-data gaps.** Some messy shapes are still rejected or lost; they are listed in D-83 and D-89.
- **Team-member logins on a real pack** need a role file written by hand (see "Run it").
- **No empty-side warning.** When one side of the evidence is empty, Broken Links is empty, with no message.
- **Deployment.** Local only, one worker process.

**What we would not trust yet:**
- **The findings as truth.** They show where leadership's words and the team's answers disagree, not what really happened. Both sides can omit, mislead or not know.
- **A finding whose quotes you have not opened.** The quotes are the evidence; the summary is model text.
- **Owner accuracy and topic recall.** They sit close to their thresholds and vary between runs (EVALS.md).
- **Erasure of mentions by others.** Erasure removes a person's own words and data. Other people's free-text mentions of them stay (policy question open).
- **The run-cost alert.** Its baseline comes from one synthetic pack; re-measure it for a new kind of company.

## Requirements

- [uv](https://docs.astral.sh/uv/) (it installs Python 3.12)
- Node 20+ with npm (to build the UI)
- An Anthropic API key in `ANTHROPIC_API_KEY`, either in the environment or in a `.env` file in
  the repo root (see `.env.example`). Only the Python app reads it (`contracts.Settings`); no shell
  script reads or prints `.env`.
- No Docker.

## Run it

```sh
./run.sh tests/packs/messy               # the synthetic pack; or ./run.sh <path to a real pack>
./run.sh <pack> --rebuild                # start from a fresh database
```

Contributors also run `uv sync` and `sh scripts/install_git_hooks.sh` (pre-commit and pre-push checks).

`run.sh` does, in order:

1. `uv sync --locked`, and builds `frontend/dist` if it is missing.
2. Ingests the pack. It skips when the database already holds this pack. `--rebuild` starts a
   fresh database. A database from the previous schema version is upgraded in place (everyone
   signs in again; erasures stay); a database from an unknown version is refused (D-80).
3. Derives the findings. This step calls the Claude API: $0.05-0.07 and about a minute on the
   synthetic pack, about $0.10 and 80 seconds on a real one.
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

## Troubleshooting

- **`ANTHROPIC_API_KEY` missing:** the derive step fails with no findings. Put the key in `.env` (see `.env.example`)
  or export it in the shell.
- **The run stops with exit code 2 at ingest:** the database holds another pack, or an older copy of this one. Add
  `--rebuild`, or set `FT_DB_PATH` to a new file.
- **Port 8000 or 5556 already in use:** an earlier run is still running (for example after the
  shell was closed). Stop the processes on those ports and start again.
- **"I don't know the password":** passwords are new at every start and printed once, just above
  the `Uvicorn running` line. Set `FT_IDP_PASSWORD_CEO` (and the others) to choose your own.
- **Team members cannot sign in on a real pack:** that is on purpose until you write a role file
  (see "Run it").
- **`run.sh` does not start on Windows:** run it from Git Bash, not PowerShell or cmd.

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
