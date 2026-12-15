# STATUS

Updated by the orchestrator after every milestone (CLAUDE.md, Compaction Protocol). No client data here.

**Now (2026-12-15):** PR #3 round 4 (Oleg's 7-item review): first half pushed (91227d7, CI green). Its CCRs are on `main` (503c300: contracts 0.4.0, schema 2), with #6 (pipeline: refuse a DB at another schema version unless `--rebuild`) and #7 (Ask engine cancel signal). The auth worker is finishing items 2–6 on the new contracts. After it finishes: DECISIONS.md D-73…D-79 + pointers in the old lines (Oleg's request; draft ready), then integration (README, `.env.example`, smoke) catches up.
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
- End-to-end check: `./run.sh <pack>`, then `FT_IDP_PASSWORD_CEO=... FT_IDP_PASSWORD_COACH=... FT_IDP_PASSWORD_MEMBER1=... FT_IDP_PASSWORD_MEMBER2=... uv run python scripts/e2e_smoke.py` (one password per account from 0.4.0). Schema 2: an existing DB needs `--rebuild` once (an erased person comes back on rebuild, D-29). Stop child processes by port on Windows if the shell is killed.

## Workers
| Worker | Branch | Agent id | PR | State |
|---|---|---|---|---|
| pipeline-worker | feat/pipeline | see .cache/agents.json | #2 | merged b85ab22 (2 rounds) |
| ai-evals-worker | feat/ai-evals | see .cache/agents.json | #4 | MERGED (squash, 3dd6091) after 5 rounds; live gate passed on final head |
| auth-api-worker | feat/auth-api | see .cache/agents.json | #3 | round 4 (Oleg's 2nd review, 7 items): part 1 at 91227d7 (CI green); part 2 on contracts 0.4.0 in progress; stays OPEN |
| ui-worker | feat/ui | see .cache/agents.json | #1 | merged 4b2c882 (1 review round: 2 medium, 3 low fixed) |

## Integration (draft PR #5)
- E2E both packs: 3 logins via local OIDC, Broken Links ≥ 3 with drawer-verified quotes, Ask answered + out-of-scope refused, member 403 on evidence, logout, wrong password, erasure while serving, UI + CSP.
- Fixes: key-isolation test too broad; derive CLI logged httpx lines (rule 6); frontend type parity test; cost baseline was taken from eval runs (incl. Ask) -> derive-only.
- Orchestrator mistake caught by tests: tried to make erasure delete third-party full-name mentions; C5 / SPEC §12 say they stay. Reverted; listed in PR #5 open risks.

## Open issues
- DECISIONS.md: Oleg asked (2026-12-15) for new decisions at the bottom (D-36 update, D-67 fix, other outdated lines) with only a pointer added to each old line, written AFTER the auth worker finishes. Draft: D-73 person per e-mail, D-74 drawer allowlist in DB, D-75 password per account, D-76 per-client login throttling, D-77 session re-check + idle timeout, D-78 Ask limit per user + cancel, D-79 CI/pack/live tier (D-43, D-45).
- Pre-existing: re-running `./run.sh` on an existing DB re-derives from cache and overwrites the run's cost (to $0) and time to first finding. Not fixed.
- Lumen out-of-sample live run: safety probes pass; extraction F1 0.59 (any-kind 0.89), owner 0.83, one Ask label disagreement (A6, same pattern as messy A6). Labels are unverified drafts: part of Oleg's morning task 2. The real-pack temp DB it left was deleted by the orchestrator; the gate fix is in round 4.
- **HUMAN DECISION (morning):** PR #4 was squash-merged, so `main` does not contain commit ad7296f; the remote branch `feat/ai-evals` (and PR #4's refs) on GitHub contains `evals/golden/lumen/*` with real response ids, meeting file names and one health marker (no quote text). Also `main` history has two real ids in an old test (replaced in 42f4d5f). Purging needs force-push/branch deletion (denied by policy) and GitHub support for `refs/pull/4/*`. Plan: squash-merge PR #4 so `main` never carries the lumen files; then Oleg decides on deleting the branch / asking GitHub to purge PR refs.
- Live eval history and the failures it caught: EVALS.md on `feat/integration`. Topic recall@5 and owner accuracy sit close to their floors and vary between runs.
- git 2.28 on this machine: pre-commit's pre-push stage unusable → native hook `scripts/install_git_hooks.sh` (suggest upgrading git).
