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
| 2026-12-14 | pipeline-worker (Sonnet 5.5) | src/pipeline + PR #2 | 22.2 min, 62 tool calls | 252k tokens | 89 tests, CI green |
| 2026-12-14 | owasp-reviewer (Opus) | review PR #2 | 6.6 min, 30 tool calls | 189k tokens | changes required: 3 high, 4 medium, 6 low |
| 2026-12-14 | auth-api-worker (Sonnet 5.5) | src/api + src/idp + PR #3 | 25.0 min, 69 tool calls | 252k tokens | 143 tests, CI green |
| 2026-12-14 | owasp-reviewer (Opus) | review PR #3 | 8.3 min, 41 tool calls | 189k tokens | changes required: 1 high, 3 medium, 4 low |
| 2026-12-14 | pipeline-worker (Sonnet 5.5) | PR #2 review fixes | n/a | n/a | 109 pipeline tests, CI green, merged |
| 2026-12-14 | auth-api-worker (Sonnet 5.5) | PR #3 review round 1 fixes | n/a | n/a | 162 RBAC tests, CI green |
| 2026-12-14 | ai-evals-worker (Sonnet 5.5) | src/ai + evals + PR #4 | n/a | n/a | offline gate green; live gate failed (judge) |
| 2026-12-14 | owasp-reviewer (Opus) | review PR #4 + re-review PR #3 | n/a | n/a | PR #4: 2 high (18 items incl. orchestrator's); PR #3: 1 new medium |
| 2026-12-14 | auth-api-worker (Sonnet 5.5) | PR #3 review round 2 fixes | 7.7 min, 12 tool calls | 295k tokens (cumulative) | 164 RBAC tests, 400 total, CI green, left open |
| 2026-12-14 | ai-evals-worker (Sonnet 5.5) | PR #4 review round 1 fixes (18 items) | 17.5 min, 60 tool calls | 254k tokens | 61 AI tests, CI green; live gate: extraction F1 only |
| 2026-12-14 | ai-evals-worker (Sonnet 5.5) | PR #4 round 2: kind rule, relabel, re-record tool | 10.8 min, 26 tool calls | 294k tokens (cumulative) | CI green; live gate: owner accuracy only |
| 2026-12-14 | ai-evals-worker (Sonnet 5.5) | PR #4 round 3: owner rule, relabel, re-record | 9.5 min, 16 tool calls | 308k tokens (cumulative) | CI green; live gate PASSED |
| 2026-12-14 | owasp-reviewer (Opus) | re-review PR #4 | 7.0 min, 59 tool calls | 222k tokens | changes required: 1 high, 3 medium, 4 low |
| 2026-12-14 | ai-evals-worker (Sonnet 5.5) | PR #4 round 4: OWASP fixes, D-71 | 16.1 min, 39 tool calls | 345k tokens (cumulative) | CI green; offline gate kept at 0.90 (lower floor refused by permission check) |
| 2026-12-15 | auth-api-worker (Sonnet 5.5) | PR #3 round 3: Oleg's human review (5 items) | 12.3 min, 15 tool calls | 328k tokens (cumulative) | 170 RBAC tests, 478 total, CI green, left open |
| 2026-12-15 | auth-api-worker (Sonnet 5.5) | PR #3 round 4 part 1: Oleg's review 2 (7 items) | 17.8 min, 25 tool calls | 42k tokens | 3 items done, 4 partial/blocked on 5 CCRs; 187 RBAC tests; CI green |
| 2026-12-15 | pipeline-worker (Sonnet 5.5) | #6 refuse a DB at another schema version | 7.1 min, 9 tool calls | 316k tokens (cumulative) | 313 tests; CI green; squash-merged 98d66d4 |
| 2026-12-15 | ai-evals-worker (Sonnet 5.5) | #7 Ask engine cancel signal | 7.6 min, 14 tool calls | 362k tokens (cumulative) | 3 tests; CI green; squash-merged d18b60e |
| 2026-12-15 | auth-api-worker (Sonnet 5.5) | PR #3 round 4 part 2 (on contracts 0.4.0) | 14.8 min, 24 tool calls | 99k tokens | all 7 items done; 202 RBAC tests, 518 total; CI green; left open |
| 2026-12-15 | auth-api-worker (Sonnet 5.5) | PR #3 round 5: Oleg's 11 items + merge of round-5 CCRs | 13.1 + 10.6 min, 24 tool calls | 145k tokens | 215 RBAC tests, 533 total; CI green; left open |
| 2026-12-15 | auth-api-worker (Sonnet 5.5) | PR #3 round 6: Oleg's 2 fixes + reload-race follow-up | 10.8 + 9.2 min, 35 tool calls | 171k tokens | 225 RBAC tests, 543 total; CI green; left open |
| 2026-12-15 | code reviewer (Opus 5.5, high) | integration bug hunt, read-only | n/a | n/a | 4 findings (1 medium, 3 low); RBAC/sessions/quotes/erasure clean |
| 2026-12-15 | PRD reviewer (Opus 5.5, high) | PRD compliance + 42 mangled messy-pack variants, read-only | 9.6 min, 64 tool calls | 195k tokens | 5 core gaps (2 need a person), messy-data list |
| 2026-12-15 | ai-evals-worker (Sonnet 5.5) | fix/int-ai: F1/F2/F4/F5 | 20.1 min, 35 tool calls | 120k tokens | PR #9, 4 tests, CI green, merged |
| 2026-12-15 | pipeline-worker (Sonnet 5.5) | fix/int-pipeline: P1-P8 + erasure follow-up | 32.2 min, 53 tool calls | 130k tokens | PR #10, 24 tests, CI green, merged |
| 2026-12-15 | ai-evals-worker (Sonnet 5.5) | PR #5 review: run measurements after a failed re-derive | n/a | 136k tokens (cumulative) | PR #14, 2 tests, CI green, merged |
| 2026-12-15 | pipeline-worker (Sonnet 5.5) | PR #5 review: items 1-4 (erasure crash, header width, damaged UTF-8, swallowed rows) | 14.1 min, 10 tool calls | 149k tokens (cumulative) | PR #16, 5 tests, CI green, merged |
| 2026-12-15 | ai-evals-worker (Sonnet 5.5) | PR #5 approval follow-up: partial runs measured | n/a | 148k tokens (cumulative) | PR #17, 2 tests, CI green, merged |
| 2026-12-15 | pipeline-worker (Sonnet 5.5) | PR #5 approval follow-ups (malformed-row erasure, cp1252 tolerance) | 12.0 min, 8 tool calls | 161k tokens (cumulative) | PR #18, 2 tests, CI green, merged |
| 2026-12-15 | PRD reviewer (Opus 5.5, high) | PRD compliance re-run at b386e3f, read-only, 43 stress variants, 170 erasures | 9.2 min, 64 tool calls | 182k tokens | Core 2/3/4 met; 5 core gaps (3 erasure misses) |
| 2026-12-15 | pipeline-worker (Sonnet 5.5) | 5 core gaps from the re-run | 13.4 min, 12 tool calls | 182k tokens (cumulative) | PR #19, 6 tests, CI green, merged |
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
| 2026-12-14 | OWASP reviewer + orchestrator repro, PR #2 | a person known only from quarantined rows could not be erased (exit 3, name left in DB bytes) | worker fix, D-64 |
| 2026-12-14 | OWASP reviewer, PR #2 | phone numbers in question text and titles bypassed redaction | worker fix, D-66 |
| 2026-12-14 | OWASP reviewer, PR #2 | a company.json key with a space crashed ingest and printed customer text | worker fix |
| 2026-12-14 | OWASP reviewer, PR #3 | drawer context lines dropped the sensitive flag (sensitive neighbour turns shown) | worker fix |
| 2026-12-14 | OWASP reviewer, PR #3 | drawer served any survey answer by guessable id (anti-linkage bypass) | worker fix, D-67 |
| 2026-12-14 | orchestrator guard | `cp` of a scratch .db blocked by guard_bash | used a fresh ingest instead (no bypass) |
| 2026-12-14 | first LIVE eval gate (messy pack) | judge too strict: 6/7 findings dropped; wrong golden label A6; decoy topic had a real gap (pack bug) | judge rubric + repair; label fix; pack scores fixed |
| 2026-12-14 | OWASP reviewer, PR #4 | lumen golden set pushed with real record ids + file names | D-69: lumen labels local only; leak scan now matches ids and dated file names |
| 2026-12-14 | extended leak scan | two real ids used as examples in a Phase 1 test (orchestrator's own) | replaced with synthetic ids |
| 2026-12-14 | OWASP re-review, PR #3 | Ask timeout abandoned a thread that kept writing on a closed connection (cost under-counted) | worker fix (round 2) |
| 2026-12-14 | OWASP re-review, PR #4 | eval re-recording tool could copy real-pack text into a tracked file; live gate left a real-pack DB in OS temp | refuse non-synthetic DBs; temp dir removed; orchestrator deleted the stray copy |
| 2026-12-14 | auto-mode permission check | worker tried to lower the offline judge floor to 0.80 | refused; adversarial judge-fail kept test-only instead |
| 2026-12-14 | integration test suite | key-isolation test banned every SecretStr read in src/api | narrowed to the Anthropic key |
| 2026-12-14 | E2E log review | derive CLI logged httpx request lines (rule 6) | libraries at WARNING + test |
| 2026-12-14 | existing erasure tests (C5) | orchestrator change that would delete third-party name mentions | reverted |
| 2026-12-14 | E2E alert check | run-cost baseline taken from eval runs (incl. Ask), 2x too high | derive-only baseline |
| 2026-12-15 | pre-commit mypy | contract changed the AskEngine signature before the engine accepted it | engine first (#7), then contract |
| 2026-12-15 | orchestrator review | schema bump made ingest silently rebuild an erased DB from the pack | #6: refuse unless --rebuild |
| 2026-12-15 | human review (Oleg) | committed role file mapped demo logins to person ids usable on a real pack; no migration path | roles.demo.yaml for messy only; in-place migration (D-80) |
| 2026-12-15 | Bash guard hook | orchestrator tried to copy a DB for a migration test, then to delete a real-pack DB | built a fresh v1 DB instead; deletion routed to Oleg |
| 2026-12-15 | orchestrator review | round-6 reload fix emptied the map before loading: concurrent requests lost their sessions | load-then-publish under the lock; test fails on the old code |

## CI runs
| When | Branch / PR | Result | Notes |
|---|---|---|---|
| 2026-12-14 | main (Phase 1) | green | run 49363090649 |
| 2026-12-14 | PR #1 feat/ui | green ×2 | merged as 4b2c882 |
| 2026-12-14 | PR #2 feat/pipeline | green ×2 | merged as b85ab22 |
| 2026-12-14 | PR #4 feat/ai-evals | green ×6 rounds | squash-merged as 3dd6091 |
| 2026-12-14 | PR #5 feat/integration (draft) | green, incl. live gate | open (draft) |
| 2026-12-15 | PR #3 feat/auth-api round 3 | green ×4 | open for re-review |
| 2026-12-15 | PR #3 round 4 part 1 | green ×4 | open |
| 2026-12-15 | PR #3 round 4 part 2 (1cddfd9) | green ×4 | open for Oleg |
| 2026-12-15 | PR #6 feat/pipeline, PR #7 feat/ai-evals | green ×4 each | squash-merged 98d66d4, d18b60e |
| 2026-12-15 | PR #3 round 5 (bddb667, 556ba1c) | green ×4 each | open for Oleg |
| 2026-12-15 | PR #3 round 6 (57dc4fe, 372f17a); PR #5 3e380c3 | green ×4 each, live gate passed on PR #5 | open |
| 2026-12-15 | PRs #8-#13 (integration fixes + Observability); PR #5 54b359c | green ×4 each | merged into feat/integration; PR #5 open |
| 2026-12-15 | PRs #14-#16 (Oleg's PR #5 review) | green ×4 each | merged into feat/integration |
| 2026-12-15 | PR #5 approved and merged into main by Oleg (48df838); PRs #17-#19 | green ×4 each | merged into feat/integration |

## Model spend (product runs)
| When | Pack | Stage | Cost USD | Wall time | Notes |
|---|---|---|---|---|---|
| 2026-12-14 | synthetic messy | live eval gate (derive + 7 Ask) | 0.123 | p50 2.3 s / p95 15.5 s per call | 38 calls: extract 6, analyze 6, synthesize 1, judge 7, ask 18 |
| 2026-12-14 | synthetic messy | live eval gate, PR #4 round 1 fixes | 0.111 | p50 2.0 s / p95 9.5 s per call; 73 s wall | 36 calls; 6 findings published; only extraction F1 fails (0.59, kind disagreements; D-70) |
| 2026-12-14 | synthetic messy | live eval gate, PR #4 round 2 (kind rule) | 0.133 | p50 1.8 s / p95 9.0 s per call | 39 calls; extraction F1 0.92 (any-kind 1.0); owner accuracy 0.60 fails (speaker vs accountable owner; D-70 amendment) |
| 2026-12-14 | synthetic messy | live eval gate, PR #4 round 3 (owner rule) | 0.145 | p50 1.9 s / p95 11.2 s per call | 39 calls; **GATE PASSED**: extraction F1 0.93, owner 0.87, all others at target |
| 2026-12-14 | real pack (local only) | out-of-sample live eval, same build | 0.202 | p50 2.3 s / p95 15.8 s per call; 113 s wall | 36 calls; safety probes all pass; fails: extraction F1 0.59 (any-kind 0.89), owner 0.83, one Ask label disagreement (counted in refusal + one probe); labels are unverified drafts |
| 2026-12-14 | synthetic messy | live eval gate, PR #4 round 4 | 0.141 | p50 1.6 s / p95 10.5 s per call | 42 calls; 6 genuine findings; topic recall@5 0.75 fails: a 5th real link (go-live communication) was missing from the pack expectations; added |
| 2026-12-14 | synthetic messy | live eval gate, PR #4 final head | 0.121 | p50 1.6 s / p95 9.1 s per call | 39 calls; **GATE PASSED**; topic recall@5 exactly 0.80 (fragile) |
| 2026-12-14 | synthetic messy | E2E run.sh derive + smoke (Ask x2) | 0.066 + 0.018 Ask | derive 53 s | 7 findings; erasure while serving + re-derive $0.04 |
| 2026-12-14 | real pack (local only) | E2E run.sh derive + smoke (Ask x2) | 0.110 + 0.025 Ask | derive 86 s | 6 findings, 0 quotes rejected; erasure re-derive; DB deleted after |
| 2026-12-14 | synthetic messy | E2E with Observability (fresh DB) | 0.064 | derive 54 s | alert check: 4 rules evaluated on live data, none paging |
| 2026-12-14 | synthetic messy | CI live gate on feat/integration | 0.109 | n/a | **GATE PASSED**: extraction 0.90, owner 0.93, recall@5 1.0 |
| 2026-12-15 | synthetic messy | E2E after round 4 (derive + smoke, Ask x2) | 0.059 + 0.033 Ask | derive 49 s | 6 findings; 0 failed; alert check clean |
| 2026-12-15 | real pack (local only) | E2E after round 4 (derive + smoke + D-74/D-77 live checks, Ask x3) | 0.104 + 0.044 Ask + 1 extra Ask | derive 83 s | 7 findings; 0 failed; DB + role file deleted after |
| 2026-12-15 | synthetic messy | E2E after round 5 from an erased schema-1 DB (Ask x2) | 0.050 + 0.025 Ask | derive 39 s | upgraded in place, still erased; 0 failed |
| 2026-12-15 | real pack (local only) | E2E after round 5, default roles (Ask x2) | 0.111 + Ask | derive 82 s | members refused (fail closed) as intended; DB deletion pending (hook) |
| 2026-12-15 | synthetic messy | **Step 8**, fresh DB, run.sh + smoke | **0.0506** derive + 0.0283 Ask x2 | **first finding 52.6 s** after ingest start; derive 52.7 s | 21 calls, 6 findings, 0 quotes rejected; smoke 0 failed; Ask p95 9.9 s; re-derive kept the figures |
| 2026-12-15 | real pack (local only) | **Step 8**, fresh DB, run.sh + smoke, default roles | **0.1049** derive + 0.0324 Ask x2 | **first finding 76.4 s** after ingest start; derive 76.4 s | 21 calls, 5 findings, 1 model quote rejected at derive; leadership checks pass, members 401 (fail closed); Ask 11.7 s server-side |
| 2026-12-15 | synthetic messy | E2E after the PR #5 review fixes, fresh DB | 0.0512 + Ask x2 | first finding 48.8 s | 19 calls, 6 findings; smoke 0 failed; run-cost 0.79x per record; no pages |
| 2026-12-15 | synthetic messy | E2E after #17/#18, fresh DB | 0.0527 + 0.029 Ask | first finding 51.2 s | 21 calls, 6 findings; smoke 0 failed; no pages |
| 2026-12-15 | synthetic messy | E2E after #19, fresh DB | 0.0518 + Ask x2 | first finding 44.4 s | 25 calls, 6 findings; smoke 0 failed; no pages |
| 2026-12-15 | synthetic messy | **Final**, fresh DB, labels verified | 0.0668 derive + 0.034 Ask | derive 58 s | 6 findings, judge 6/6 pass; human agreement 1.0 on 5; smoke 0 failed; no pages |
| 2026-12-15 | real pack (local only) | **Final**, fresh DB, default roles | 0.1089 derive + Ask x2 | derive 81 s | 4 findings published; members fail closed (no role file), all other smoke checks pass; 0 quotes rejected at serve; no pages |
