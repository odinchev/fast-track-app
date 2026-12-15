# STATUS

Updated by the orchestrator after every milestone (CLAUDE.md, Compaction Protocol). No client data here.

**Now (2026-12-15, ~15:05 local):** Final round: Oleg verified the messy golden labels and 5 judge verdicts (agreement 1.0, κ 1.0 on 5 passes; D-91); offline baseline re-taken for his label fixes. README quick start + troubleshooting; AGENT_LOG.md written. Final full runs on fresh DBs: messy $0.0668 derive in 58 s, smoke 0 failed, no pages; real pack $0.109 derive in 81 s, members fail closed (no role file), all other smoke checks pass, no pages. Real-pack DB `m12_lumen.db` awaits deletion by Oleg. Next: PR `feat/integration` → `main` (Oleg authorised the merge).
**Earlier (2026-12-15, ~13:35 local):** PRD compliance re-run DONE (Core 2/3/4 met; 5 core gaps fixed in #19, D-90; non-core gaps in D-89; Core 6/7 need a person, and Oleg is labelling). README has the works / does not / would not trust section. Messy E2E 0 failed; real-pack ingest unchanged (DB `m11_lumen_ingest.db` awaits Oleg). Next: PR `feat/integration` → `main` with Oleg's PLAN.md.
**Now (2026-12-15, ~13:20 local):** Oleg's three follow-ups merged into `feat/integration` (#17 ai-evals, #18 pipeline; D-88). Next: a PRD-compliance re-run and full E2E on both packs (pending Oleg's go), then a PR `feat/integration` → `main` including Oleg's PLAN.md.
**Now (2026-12-15, ~13:00 local):** Oleg APPROVED PR #5 at 3dce9fe and merged it into `main` (48df838); `feat/integration` fast-forwarded to `main`. Oleg's 3 non-blocking items are with the workers: pipeline (erased id in a malformed row's manager cell; a more forgiving cp1252 fallback), ai-evals (a run that ends `partial` records its time to first finding). They land on `feat/integration`, then a new PR goes to `main` for Oleg.
**Now (2026-12-15, ~12:50 local):** Oleg's PR #5 review (6 items) DONE: #14 ai-evals (measurements), #15 orchestrator (run-cost per record, D-86), #16 pipeline (erasure crash, header width, damaged UTF-8, no silent merge); D-87. Local 625 passed; messy E2E 0 failed, no pages; real-pack ingest unchanged. Awaiting Oleg's re-review of PR #5. A real-pack ingest-only DB (`m9_lumen_ingest.db`, session scratchpad) awaits deletion by Oleg.
**Now (2026-12-15, 11:50 local):** PR #3 merged by Oleg; `main` merged into `feat/integration`. Integration bug hunt + PRD review DONE. Fixes merged into `feat/integration` via PRs #8 (orchestrator), #9 (ai-evals), #10 (pipeline), #11/#12 (harness), then Observability #13 (D-85). All CI green on head 54b359c (PR #5). Step-8 measurements on fresh DBs in BUILD_TELEMETRY. Known gaps recorded in D-83, fixes in D-84. **Next:** Oleg reviews PR #5 and promotes `feat/integration` to `main`; human tasks in TASKS.md.
**Now (2026-12-15):** PR #3 round 4 (Oleg's 7-item review) DONE: 1cddfd9, CI green, summary comment posted, PR stays OPEN. CCRs on `main` (503c300: contracts 0.4.0, schema 2), #6 and #7 merged. DECISIONS.md D-73…D-79 + pointers in the old lines (26c6a85).
**Now (2026-12-15, later):** PR #3 round 5 (Oleg's 11 items) DONE: 556ba1c, CI green, summary comment posted, PR OPEN. Round-5 CCRs on `main` (a673e3a, contracts 0.4.1: in-place schema 1->2 migration, roles.demo.yaml for the messy pack only, idle >= 5 min). D-80 + pointers (d9faae9). `feat/integration` re-merged (103f8cb); E2E: an erased schema-1 DB upgrades without `--rebuild` and stays erased; members fail closed on the real pack without a role file.
**Decided (Oleg):** real-pack DB deleted; branch model D-81. **PR #3 round 6 DONE:** 372f17a (Oleg's 2 fixes + a reload-race fix from orchestrator review; race test verified to fail on 57dc4fe), CI green, summary posted, PR OPEN. `feat/integration` 3e380c3: round 6 + D-82 (recorded there per D-81); app-side demo-file check verified live; smoke 0 failed; CI green incl. live gate.
**Earlier (2026-12-14 ~22:00Z):** PRs #1, #2 and #4 merged into `main`. PR #3 (`feat/auth-api`) left OPEN for Oleg. Draft PR #5 (`feat/integration` = `main` + `feat/auth-api`) runs end to end on both packs, has the Observability depth item, README and EVALS, and CI is green, including the live eval gate.
**Next:** morning human tasks (TASKS.md). Optional follow-ups: re-measure owner accuracy/topic recall over repeated runs; judge labels for agreement and kappa.

## Facts a fresh context needs
- Repo: `odinchev/fast-track-app` (private). `gh` lives at `/c/Program Files/GitHub CLI/gh.exe` (not on PATH).
- GitHub secret `ANTHROPIC_API_KEY` exists. No client data is uploaded to GitHub (D-54).
- uv/npm caches live on F: via `.claude/settings.local.json` (C: is nearly full).
- Real pack: `data/lumen/` (gitignored). Synthetic CI pack: `tests/packs/messy/`.
- Merge policy: merge `feat/pipeline`, `feat/ai-evals`, `feat/ui` once reviewed and green; leave
  `feat/auth-api` open (D-57); then `feat/integration` = `main` + `feat/auth-api`, draft PR.
- Observability (SPEC §19) only after all 7 Core items pass I1. Done on `feat/integration` (D-72).
- End-to-end check: `./run.sh <pack>`, then `FT_IDP_PASSWORD_CEO=... FT_IDP_PASSWORD_COACH=... FT_IDP_PASSWORD_MEMBER1=... FT_IDP_PASSWORD_MEMBER2=... uv run python scripts/e2e_smoke.py` (one password per account from 0.4.0). A schema-1 DB is upgraded in place on first open (D-80); an unknown version is refused. Stop child processes by port on Windows if the shell is killed.

## Workers
| Worker | Branch | Agent id | PR | State |
|---|---|---|---|---|
| pipeline-worker | feat/pipeline | see .cache/agents.json | #2 | merged b85ab22 (2 rounds) |
| ai-evals-worker | feat/ai-evals | see .cache/agents.json | #4 | MERGED (squash, 3dd6091) after 5 rounds; live gate passed on final head |
| auth-api-worker | feat/auth-api | see .cache/agents.json | #3 | round 4 (Oleg's 2nd review, 7 items) done at 1cddfd9; 202 RBAC tests, 518 total; CI green; stays OPEN |
| ui-worker | feat/ui | see .cache/agents.json | #1 | merged 4b2c882 (1 review round: 2 medium, 3 low fixed) |

## Integration (draft PR #5)
- E2E both packs: 3 logins via local OIDC, Broken Links ≥ 3 with drawer-verified quotes, Ask answered + out-of-scope refused, member 403 on evidence, logout, wrong password, erasure while serving, UI + CSP.
- Fixes: key-isolation test too broad; derive CLI logged httpx lines (rule 6); frontend type parity test; cost baseline was taken from eval runs (incl. Ask) -> derive-only.
- Orchestrator mistake caught by tests: tried to make erasure delete third-party full-name mentions; C5 / SPEC §12 say they stay. Reverted; listed in PR #5 open risks.

## Open issues
- DECISIONS.md rule (Oleg, 2026-12-15): never rewrite an old decision; add a new one at the bottom and append a pointer to the old line. Done for D-73…D-79. D-72 lives on `feat/integration` until PR #5 merges.
- FIXED (D-84): re-running `./run.sh` no longer overwrites a run's measured cost and time to first finding (verified live: re-derive replayed at $0, stored figures unchanged).
- Git hooks export `GIT_DIR`: any test that runs git in a temp folder must clear `GIT_*` first (a harness test set `core.bare=true` on the real repo once; repaired, PR #12).
- Real-pack DB from the step-8 run (`m8_lumen.db` in the session scratchpad) awaits deletion by Oleg (the hook blocks the agent).
- Lumen out-of-sample live run: safety probes pass; extraction F1 0.59 (any-kind 0.89), owner 0.83, one Ask label disagreement (A6, same pattern as messy A6). Labels are unverified drafts: part of Oleg's morning task 2. The real-pack temp DB it left was deleted by the orchestrator; the gate fix is in round 4.
- **HUMAN DECISION (morning):** PR #4 was squash-merged, so `main` does not contain commit ad7296f; the remote branch `feat/ai-evals` (and PR #4's refs) on GitHub contains `evals/golden/lumen/*` with real response ids, meeting file names and one health marker (no quote text). Also `main` history has two real ids in an old test (replaced in 42f4d5f). Purging needs force-push/branch deletion (denied by policy) and GitHub support for `refs/pull/4/*`. Plan: squash-merge PR #4 so `main` never carries the lumen files; then Oleg decides on deleting the branch / asking GitHub to purge PR refs.
- Live eval history and the failures it caught: EVALS.md on `feat/integration`. Topic recall@5 and owner accuracy sit close to their floors and vary between runs.
- git 2.28 on this machine: pre-commit's pre-push stage unusable → native hook `scripts/install_git_hooks.sh` (suggest upgrading git).
