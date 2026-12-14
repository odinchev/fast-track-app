# STATUS

Updated by the orchestrator after every milestone (CLAUDE.md, Compaction Protocol). No client data here.

**Now:** PR #1 (ui) merged. Phase 1 pushed to `main` (CI green, run 49363090649). 4 workers spawned 2026-12-14 ~18:45Z in background worktrees.
**Next:** on each worker completion: OWASP reviewer + own audit of its PR; send fixes back (SendMessage to the agent id in `.cache/agents.json`, gitignored); merge pipeline/ai-evals/ui when green; leave auth-api open.

## Facts a fresh context needs
- Repo: `odinchev/fast-track-app` (private). `gh` lives at `/c/Program Files/GitHub CLI/gh.exe` (not on PATH).
- GitHub secret `ANTHROPIC_API_KEY` exists. No client data is uploaded to GitHub (D-54).
- uv/npm caches live on F: via `.claude/settings.local.json` (C: is nearly full).
- Real pack: `data/lumen/` (gitignored). Synthetic CI pack: `tests/packs/messy/`.
- Merge policy: merge `feat/pipeline`, `feat/ai-evals`, `feat/ui` once reviewed and green; leave
  `feat/auth-api` open (D-57); then `feat/integration` = `main` + `feat/auth-api`, draft PR.
- Observability (SPEC §19) only after all 7 Core items pass I1.

## Workers
| Worker | Branch | Agent id | PR | State |
|---|---|---|---|---|
| pipeline-worker | feat/pipeline | see .cache/agents.json | #2 | merged b85ab22 (2 rounds) |
| ai-evals-worker | feat/ai-evals | see .cache/agents.json | #4 | round 3 (18a37e4): CI green, messy LIVE GATE PASSED; OWASP re-review: 1 high (record_from_run could copy real text), 3 medium (adversarial recording lost + D-71, Ask deadline, live temp DB kept) -> round 4 sent; lumen out-of-sample fails on drafts (see telemetry); SQUASH-merge after round 4 |
| auth-api-worker | feat/auth-api | see .cache/agents.json | #3 | round 2 fixed (9eb8724; 164 RBAC tests, 400 total), CI green ×4, orchestrator-verified; stays OPEN for Oleg |
| ui-worker | feat/ui | see .cache/agents.json | #1 | merged 4b2c882 (1 review round: 2 medium, 3 low fixed) |

## Open issues
- Lumen out-of-sample live run: safety probes pass; extraction F1 0.59 (any-kind 0.89), owner 0.83, one Ask label disagreement (A6, same pattern as messy A6). Labels are unverified drafts: part of Oleg's morning task 2. The real-pack temp DB it left was deleted by the orchestrator; the gate fix is in round 4.
- **HUMAN DECISION (morning):** branch `feat/ai-evals` (PR #4) history on GitHub contains `evals/golden/lumen/*` with real response ids, meeting file names and one health marker (no quote text). Also `main` history has two real ids in an old test (replaced in 42f4d5f). Purging needs force-push/branch deletion (denied by policy) and GitHub support for `refs/pull/4/*`. Plan: squash-merge PR #4 so `main` never carries the lumen files; then Oleg decides on deleting the branch / asking GitHub to purge PR refs.
- Live eval (first real API run, messy pack, $0.12, 38 calls, p95 15 s): judge too strict → 6/7 findings dropped `judge_failed`; golden A6 label wrong (routing-live question HAS evidence → should be `answered`); offline tier is tautological (recorded outputs authored by the worker). Workers can't run live (no .env in worktrees): orchestrator runs live gate by checking out the merge commit in the main tree.
- git 2.28 on this machine: pre-commit's pre-push stage unusable → native hook `scripts/install_git_hooks.sh` (suggest upgrading git).
