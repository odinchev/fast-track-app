# BUILD TELEMETRY

How the build went, measured. Raw material for AGENT_LOG.md. Zero client data: no names, quotes,
answers or numbers from the real pack; counts and durations only.

## Agent runs
| When (UTC) | Agent | Task | Duration | Tokens / cost | Outcome |
|---|---|---|---|---|---|
| 2026-12-14 | orchestrator (Opus 5.5) | Phase 1: spec, contracts, schema, harness, CI | session | n/a | 123 tests green |
| 2026-12-14 | orchestrator (Opus 5.5) | Phase 1 update: no Docker, local IdP spec, messy pack, run.sh | session | n/a | CI green |
| 2026-12-14 | ui-worker (Sonnet 5.5) | frontend/ build + PR #1 | 11.1 min, 57 tool calls | 142k tokens | PR #1, 51 tests, CI green |
| 2026-12-14 | owasp-reviewer (Opus) | review PR #1 | 5.2 min, 37 tool calls | 144k tokens | changes required: 2 medium, 3 low |
| 2026-12-14 | ui-worker (Sonnet 5.5) | PR #1 review fixes | 3.4 min, 14 tool calls | 159k tokens (cumulative) | 58 tests, CI green, merged |

## Harness catches (bad output stopped before review)
| When | Gate | What it caught | Fixed by |
|---|---|---|---|
| 2026-12-14 | PostToolUse ruff hook | linted a scratch file outside the repo (hook bug) | hook now skips files outside a checkout |
| 2026-12-14 | orchestrator review | synthetic open-question answers had no score (schema requires 1..10) | generator fixed before commit |
| 2026-12-14 | pre-commit gitleaks | 6 hits in the design export (file-cache UUID, not a secret) | narrow allowlist, D-60 |
| 2026-12-14 | pre-push (pre-commit) | git 2.28 lacks `ls-files --deduplicate` | native pre-push hook |
| 2026-12-14 | OWASP reviewer, PR #1 | sensitive non-English quote's translation shown in the drawer while the quote was collapsed | worker fix + test |
| 2026-12-14 | OWASP reviewer, PR #1 | score gap always shown with a minus sign (wrong sign for every finding) | worker fix + test |
| 2026-12-14 | ui-worker report | SubagentStop gate could not run `npm` on Windows (.cmd shim) | gate resolves via shutil.which |

## CI runs
| When | Branch / PR | Result | Notes |
|---|---|---|---|
| 2026-12-14 | main (Phase 1) | green | run 49363090649 |
| 2026-12-14 | PR #1 feat/ui | green ×2 | merged as 4b2c882 |

## Model spend (product runs)
| When | Pack | Stage | Cost USD | Wall time | Notes |
|---|---|---|---|---|---|
