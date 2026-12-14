# BUILD TELEMETRY

How the build went, measured. Raw material for AGENT_LOG.md. Zero client data: no names, quotes,
answers or numbers from the real pack; counts and durations only.

## Agent runs
| When (UTC) | Agent | Task | Duration | Tokens / cost | Outcome |
|---|---|---|---|---|---|
| 2026-12-14 | orchestrator (Opus 5.5) | Phase 1: spec, contracts, schema, harness, CI | session | n/a | 123 tests green |
| 2026-12-14 | orchestrator (Opus 5.5) | Phase 1 update: no Docker, local IdP spec, messy pack, run.sh | session | n/a | see CI |

## Harness catches (bad output stopped before review)
| When | Gate | What it caught | Fixed by |
|---|---|---|---|
| 2026-12-14 | PostToolUse ruff hook | linted a scratch file outside the repo (hook bug) | hook now skips files outside a checkout |
| 2026-12-14 | orchestrator review | synthetic open-question answers had no score (schema requires 1..10) | generator fixed before commit |

## CI runs
| When | Branch / PR | Result | Notes |
|---|---|---|---|

## Model spend (product runs)
| When | Pack | Stage | Cost USD | Wall time | Notes |
|---|---|---|---|---|---|
