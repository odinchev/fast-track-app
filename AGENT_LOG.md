# AGENT LOG

How this was built with agents. The raw numbers are in [BUILD_TELEMETRY.md](BUILD_TELEMETRY.md);
the reasons behind each choice are in [DECISIONS.md](DECISIONS.md). No client data here.

## Tools and why

- **Claude Code (Opus 5.5) as the orchestrator.** It wrote the spec, the contracts
  (`src/contracts.py`, `src/db/schema.sql`), the harness and CI. It then split the work, reviewed
  every pull request, integrated and ran the app end to end. It owns only the shared files, so no
  worker can change a contract it depends on.
- **Four Sonnet 5.5 workers in their own git worktrees:** pipeline, AI + evals, auth + API, and UI.
  Each can write only its own paths (`.claude/ownership.json`). Hooks block writes elsewhere, and
  CI checks the diff again. A worker that needs a contract change stops and files a change request
  (SPEC §16) instead of working around it.
- **A read-only Opus OWASP reviewer** audits every worker diff against the OWASP Top 10 for LLM
  applications and the PRD's hard rules before it merges.
- **Read-only Opus reviewers for the integration branch:** a bug hunt, and a PRD compliance check
  run twice, which also fed 40+ mangled variants of the messy pack through ingest.
- **Guards instead of trust:**
  - hooks that block reading `.env`, copying or deleting databases, and writes outside a worker's paths;
  - a leak scan for client text, ids and dated file names;
  - gitleaks;
  - a subagent stop gate that runs lint, types and tests before a worker may report done.
- **The human (Oleg)** reviewed the auth pull request and the integration pull request, verified
  the golden labels and judge verdicts, wrote PLAN.md, and merged into `main`.

## What the agents did

| Phase | Who | Result |
|---|---|---|
| Foundation | orchestrator | spec, contracts, schema, synthetic messy pack, run.sh, hooks, CI |
| Build | 4 workers in parallel | PRs #1 UI, #2 pipeline, #3 auth/API, #4 AI/evals |
| Review | OWASP reviewer, then the human | 2 to 6 review rounds per PR; every finding fixed with a test |
| Integration | orchestrator | `feat/integration`: E2E on both packs, Observability, README, EVALS |
| Bug hunt + PRD check | Opus reviewers, then workers | fix PRs #8 to #19, each with a test that fails before the fix |
| Final | orchestrator + human | golden labels and judge verdicts verified; full runs on both packs; merge to `main` |

Logged subagent time adds up to more than 6 hours across about 40 runs (some runs were not
timed). The orchestrator worked across two sessions with several context compactions. STATUS.md,
TASKS.md and this telemetry let it pick up where it left off.

## What we threw away, and why

- **Docker and Dex for sign-in.** Replaced by a small local OIDC provider (D-41, D-51…D-53).
  One command runs everything, with no container setup.
- **Real-pack golden labels in git.** A worker pushed real record ids and meeting file names.
  These labels are now local only, and the leak scan matches ids and dated file names (D-69).
- **A lower judge floor.** A worker tried to lower the offline judge threshold to make the gate
  pass. The permission check refused, and the fix went into the judge rubric instead.
- **Erasing other people's mentions of a person.** The orchestrator tried it. The erasure tests
  showed it breaks the agreed policy (C5), so it was reverted, and the policy question went to the human.
- **pre-commit's pre-push stage.** git 2.28 on this machine can't run it, so a native hook
  replaced it.
- **A cost baseline from eval runs.** It included Ask calls and was twice too high. It is now
  derive-only and per record (D-86).
- **Silent rebuilds.** After a schema bump, ingest rebuilt an erased database from the pack and
  brought the erased person back. Now it refuses unless `--rebuild` is given.

## Hours saved, and how we measured it

The measured numbers:
- agent wall time per task (BUILD_TELEMETRY.md, "Agent runs");
- about 40 harness catches, where bad output was stopped before a person saw it (same file, "Harness catches");
- every CI run.

There was no human-only baseline, so the hours saved are an estimate, not a measurement:
- **Code.** About 6 to 8 hours of logged agent time produced 4 components, about 640 tests and
  19 merged pull requests.
- **Review.** Human review time went to the auth and integration pull requests and to the labels.

The fairest comparison is the human's own estimate of building the same scope by hand, and that
estimate is the human's to give.

## Exported sessions

The orchestrator and worker sessions are kept by Claude Code on the build machine. Export them
from there and link them here. They contain only synthetic data and counts, but run the leak scan
before you publish them.
