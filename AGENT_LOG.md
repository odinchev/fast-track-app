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

All Claude Code sessions of this build: the orchestrator, every subagent it started, and the
human-led review sessions. The index below is made from the session files' metadata only (time,
model, tool calls, tokens). It holds no prompts, outputs or client data. It was taken on
2026-12-15 at about 15:20 local; the orchestrator session was still running.

- **Span** is the time from a session's first to its last message. A worker that was resumed for
  several review rounds counts the time between rounds too, so span is not active time. Active
  time per task is in BUILD_TELEMETRY.md.
- **Input tokens** include prompt-cache reads, which make up most of them.

| Start (UTC) | Session | Agent | Task | Model | Span (min) | Tool calls | Output tokens | Input tokens (incl. cache) |
|---|---|---|---|---|---|---|---|---|
| 2026-12-14 15:10 | `bd26d9ef-33b` | orchestrator | build, review, integration, release (this build) | opus-5-5 | 1327.9 | 948 | 2,986,853 | 445,899,002 |
| 2026-12-14 15:21 | `adf5d4797934` | claude-code-guide | Verify Claude Code subagent/hook format | haiku-5-5 | 0.9 | 11 | 14,419 | 503,307 |
| 2026-12-14 18:42 | `a3be59623d41` | ai-evals-worker | AI/evals worker: feat/ai-evals | sonnet-5-5 | 328.3 | 259 | 643,857 | 102,533,897 |
| 2026-12-14 18:42 | `a8b7871ce89d` | pipeline-worker | Pipeline worker: feat/pipeline | sonnet-5-5 | 327.5 | 106 | 331,994 | 38,274,695 |
| 2026-12-14 18:42 | `ac4e036e0bb5` | auth-api-worker | Auth/API worker: feat/auth-api | sonnet-5-5 | 811.2 | 220 | 492,172 | 66,845,054 |
| 2026-12-14 18:42 | `afbc9b3f0f73` | ui-worker | UI worker: feat/ui | sonnet-5-5 | 20.9 | 73 | 237,213 | 11,269,484 |
| 2026-12-14 18:53 | `a2ab3aa3f237` | owasp-reviewer | OWASP review of feat/ui | opus-5-5 | 5.2 | 38 | 94,722 | 6,647,487 |
| 2026-12-14 19:04 | `af0905dd0733` | owasp-reviewer | OWASP review of feat/pipeline | opus-5-5 | 6.6 | 31 | 175,832 | 5,248,185 |
| 2026-12-14 19:06 | `acf85e41dafd` | owasp-reviewer | OWASP review of feat/auth-api | opus-5-5 | 8.3 | 42 | 106,233 | 7,803,770 |
| 2026-12-14 19:16 | `ac7cffd2fa89` | owasp-reviewer | OWASP review of feat/ai-evals | opus-5-5 | 8.7 | 61 | 106,620 | 12,746,279 |
| 2026-12-14 19:23 | `a141eb3944a6` | owasp-reviewer | Re-review PR #3 round 2 delta | opus-5-5 | 3.3 | 26 | 37,189 | 1,745,836 |
| 2026-12-14 20:15 | `af9ca6148b6c` | owasp-reviewer | Re-review PR #4 after fixes | opus-5-5 | 7.0 | 60 | 81,294 | 13,241,925 |
| 2026-12-14 23:05 | `a26b5ca4-9ee` | human-led review | Oleg's strict review of PR #3 | opus-5-5 | 24.7 | 19 | 56,361 | 3,802,277 |
| 2026-12-15 06:15 | `8e820f43-9f6` | human-led review | Oleg's review of PR #3 | opus-5-5 | 129.3 | 68 | 203,221 | 24,293,907 |
| 2026-12-15 08:45 | `a9d1d14c44a1` | general-purpose | PRD compliance review | opus-5-5 | 9.6 | 65 | 97,799 | 13,823,081 |
| 2026-12-15 08:45 | `ab7dc9421f51` | general-purpose | Bug hunt on feat/integration | opus-5-5 | 7.2 | 63 | 67,886 | 17,066,216 |
| 2026-12-15 08:53 | `a9528cb8f38c` | ai-evals-worker | ai-evals fixes on fix/int-ai | sonnet-5-5 | 123.5 | 64 | 47,401 | 10,861,943 |
| 2026-12-15 08:55 | `a7fe348e6181` | pipeline-worker | pipeline messy-data fixes fix/int-pipeline | sonnet-5-5 | 147.9 | 88 | 137,124 | 15,859,562 |
| 2026-12-15 09:53 | `af2f8da486ce` | review subagent | code review of PR #5 (for Oleg's session) | fable-5-2 | 7.8 | 34 | 148,569 | 5,777,023 |
| 2026-12-15 09:53 | `fcd61660-83f` | human-led review | Oleg's review of PR #5 | fable-5-2 | 53.0 | 31 | 100,953 | 5,915,813 |
| 2026-12-15 11:01 | `a3153a6973ca` | general-purpose | PRD compliance re-review on integration | opus-5-5 | 9.2 | 65 | 81,731 | 12,912,543 |
| | **21 sessions** | | | | | **2,372** | **6,249,443** | **823,071,286** |

**Full transcripts are not in the repository.** They contain what the agents read from the real
pack and the PRD, and personal details, so committing them would break rule 2. They were exported
as readable Markdown, one file per session, to a folder outside the repository on the build machine
(`fast-track-sessions-export/`, named by the session ids above). Review them and run the leak scan
before sharing any of them.
