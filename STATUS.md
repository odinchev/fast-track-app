# STATUS

Updated by the orchestrator after every milestone (CLAUDE.md, Compaction Protocol). No client data here.

**Now:** Phase 1 foundation updated (no Docker, local IdP spec, synthetic messy pack, run.sh). Committing to `main`.
**Next:** spawn the 4 workers on `feat/pipeline`, `feat/ai-evals`, `feat/auth-api`, `feat/ui`.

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
| pipeline-worker | feat/pipeline | | | not started |
| ai-evals-worker | feat/ai-evals | | | not started |
| auth-api-worker | feat/auth-api | | | not started |
| ui-worker | feat/ui | | | not started |

## Open issues
- (none yet)
