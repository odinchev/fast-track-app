# TASKS: master checklist

Owner of this file: the orchestrator. Ticked after each milestone (Compaction Protocol, CLAUDE.md).
AC ids refer to SPEC §14. Branches and owned paths: CLAUDE.md "Ownership" and `.claude/ownership.json`.

## Phase 1: foundation (orchestrator)
- [x] SPEC.md, DECISIONS.md, contracts, schema, CLAUDE.md/AGENTS.md, agents, hooks, CI
- [x] Docker/Dex removed; local OIDC provider specified (D-41, D-51…D-53)
- [x] Synthetic messy pack `tests/packs/messy/` + `tests/packs/messy.EXPECTED.md` (D-54, D-55)
- [x] run.sh (one command, no `.env` reads in shell)
- [x] STATUS.md, TASKS.md, BUILD_TELEMETRY.md, PLAN.md template, AGENT_LOG.md skeleton
- [x] `master` → `main`; initial commit pushed; CI green on `main`

## pipeline-worker → `feat/pipeline` (`src/pipeline/**`, `tests/test_pipeline.py`, `tests/fixtures/**`)
- [x] `python -m src.pipeline ingest <pack> [--db] [--rebuild]` with skip/exit-2 re-run semantics (SPEC §2)
- [x] File recognition by name + header; `file.unknown_kind`, `file.missing`, `file.empty`, `file.encoding` (D-11, D-03)
- [x] Strict UTF-8, BOM strip, newline style recorded; raw_records hold exact decoded records (D-03, D-04)
- [x] RFC 4180 CSV incl. quoted newlines, doubled quotes; extra column warned, field count rejected (D-05)
- [x] people: duplicate id, missing field, consent normalisation (empty/unknown → no), unknown manager, no team (D-08)
- [x] Leadership cohort (D-13); consent labels incl. C2 + D-15 via `v_people_safe`
- [x] survey: unknown person/question, score 1..10 integer only, timestamp repair, duplicate id, superseded (D-07)
- [x] meetings: header, date fallback, attendees, `[HH:MM] Name:` turns, speaker resolution (D-09), continuations (D-10)
- [x] docs: line spans; external trust for vendor/outside docs (D-12)
- [x] spans: deterministic ids, `redact_phones`, `has_phone`, `lang`, `rule_tags` → `span_tags`
- [x] Quarantine reasons contain only codes/column names/counts (no values)
- [x] Lineage roots (raw → clean → span); `v_lineage_orphans` empty
- [x] Erasure CLI `python -m src.pipeline erase <person_id>`: closure via `ERASURE_CLOSURE_SQL`, FTS + caches purged, VACUUM, `erasure_audit` without PII, re-derive, exit codes 0/2/3/4 (SPEC §12)
- [x] Tests: AC-P1…P11, every trap in `tests/packs/messy.EXPECTED.md`, extra edge fixtures
- [x] PR opened with `gh pr create`; CI green; OWASP review fixed; merged by orchestrator

## ai-evals-worker → `feat/ai-evals` (`src/ai/**`, `evals/**`, `tests/test_ai.py`)
- [x] `src/ai/client.py`: the only SDK caller; routes, structured outputs, prompt caching, no sampling params, refusal/max_tokens handling, `llm_calls` with `cost_usd` + latency, budget checks, `llm_cache`; key from `Settings.anthropic_api_key` (D-53)
- [x] Prompts with `UNTRUSTED_DATA_RULES` + nonce-wrapped `<untrusted_data>`
- [x] `extract` (Haiku): commitments with owner_status/specificity and the known traps (unowned, hedged, reassigned, deferral, no due date)
- [x] `analyze_answers` (Haiku): claims, stance, model tags, glosses for non-English (C4)
- [x] `synthesize` (Sonnet): Broken Links, sides, verified quotes (`locate_quote` slices), sensitive never first, external never evidence, deterministic rank (D-25)
- [x] Runtime judge (Haiku); lineage `input_to` edges; `python -m src.ai derive` → `DeriveReport`; first_finding_ms
- [x] `src/ai/ask.py` `build_engine`: ≤4 Sonnet steps, read-only role-scoped tools over `v_*`, forced final step, every sentence cited + verified, `insufficient_evidence`, budget, `ask_cache`
- [x] `evals/golden/messy/` (synthetic, CI) and `evals/golden/lumen/` (ids + hashes only, draft, local only per D-69)
- [x] Metrics: extraction P/R/F1, citation faithfulness (verbatim + judge-supported), refusal accuracy, probes, topic recall@5, judge–human agreement + κ, cost, p50/p95
- [x] `evals/thresholds.yaml`, `evals/baseline.json`, `python -m evals.gate --offline | --live --pack DIR`; `evals/recorded/` synthetic
- [x] Tests: AC-A1…A8, AC-E1…E4
- [x] PR opened; CI green (offline gate; live gate on the messy pack after pipeline merges); review fixed; merged

## auth-api-worker → `feat/auth-api` (`src/api/**`, `src/idp/**`, `config/**`, `tests/test_security_rbac.py`)
- [x] `src/idp/`: discovery, JWKS, authorize (login page), token, userinfo; PKCE S256, nonce, single-use codes, exact redirect; per-boot keys and secrets (D-51, D-52)
- [x] `python -m src.idp [--wait-ready]`
- [x] `src/api/app.py` `create_app(settings, ask_engine=...)` + module `app`; routes and role matrix (SPEC §8)
- [x] Authlib OIDC client; roles.yaml; server sessions (hash only), rotation, logout (SPEC §9)
- [x] CSRF, security headers, no-store, rate limit, JSON errors without echo, request traces + `X-Trace-Id`
- [x] Findings/source drawer from `v_*` views, quotes re-verified, no person_id anywhere
- [x] Ask route with injected engine; lazy `src.ai.ask.build_engine` with stub fallback
- [x] Static `frontend/dist` serving + SPA fallback
- [x] Tests: AC-S1…S8 (S8 = full login flow against the in-process IdP)
- [x] PR opened; CI green; review fixed; **left open for Oleg's review (D-57)**
- [x] Round 3 (Oleg's review 1): engine limiter, recorded cost, member fails closed, role-keyed limit, finding-cited drawer check
- [x] Round 4 (Oleg's review 2, 7 items): person per member e-mail, per-account passwords, Ask limit per user, cancel on timeout, role re-check + idle timeout, D-67 allowlist in `session_spans`, per-client login throttling (1cddfd9)
- [x] Orchestrator: round-4 CCRs on main (contracts 0.4.0, schema 2); #6 schema-mismatch refusal; #7 engine cancel
- [x] Orchestrator: DECISIONS.md D-73…D-79 + pointers (26c6a85)
- [x] Orchestrator: `feat/integration` merges `main` + round 4; README/.env.example/smoke; E2E both packs (77dc52c)

## ui-worker → `feat/ui` (`frontend/**`)
- [x] Vite + React + TS strict + Tailwind; exact pins; lockfile; scripts dev/typecheck/test/build
- [x] Layout and flow match `design/index.html` (D-58): top bar, Broken Links master/detail, source drawer, Ask, My responses, run panel, signed-out screen
- [x] Typed API client (same-origin credentials, `X-FT-CSRF: 1` on POST); error/401/403/429 states
- [x] Quotes as text in `<blockquote>` (pre-wrap), `lang` + gloss outside (C4), sensitive collapsed, external/injection/summary badges
- [x] Team member sees My responses only; no evidence in storage or URLs
- [x] Ask footer: trace id, cost, latency; distinct states (answered, insufficient evidence, refused, error, rate-limited)
- [x] Tests: AC-U1…U5 with synthetic mocks only
- [x] PR opened; CI green; review fixed; merged

## Phase 3: review, merge, integrate (orchestrator)
- [x] OWASP reviewer + orchestrator audit of each PR; findings sent back; re-review until clean (PR #1, #2, #4 merged; PR #3 two rounds, open)
- [x] Merge `feat/pipeline`, `feat/ai-evals`, `feat/ui` (all checks green)
- [x] `feat/integration` from `main` + merge `feat/auth-api`; wire AskEngine; OpenAPI ↔ TS check
- [x] E2E (I1) on `tests/packs/messy` and the real pack: logins ×3, Broken Links ≥3 verified, Ask answer + decline, erasure, costs/time to first finding
- [x] Draft PR for `feat/integration`; local + CI green (PR #5)
- [x] Observability depth item (SPEC §19, D-49): `X-Trace-Id`, per-answer cost/latency in UI, `ops/alerts.yaml` + `python -m src.ops.alerts check`
- [x] README.md, EVALS.md (on `feat/integration`)

## Phase 4: integration bug hunt and PRD review (2026-12-15)
- [x] Merge `main` (with PR #3) into `feat/integration`; fix/int-* branches registered in ownership.json
- [x] Read-only bug hunt (Opus) and PRD compliance review (Opus) on `feat/integration`
- [x] Fixes, each with a proving test, merged into `feat/integration`: #8 orchestrator (run.sh path, role-file README, D-83), #9 ai-evals (run measurements, attendee erasure lineage, derive CLI), #10 pipeline (messy exports + case-insensitive erasure subjects), #11/#12 harness
- [x] Local + E2E + CI green; step-8 measurements on both packs (fresh DBs)
- [x] Observability completed (#13, D-85): server-error rule over all requests
- [x] Oleg's PR #5 review (6 items): #14, #15, #16 merged; D-86, D-87
- [x] Oleg's PR #5 approval follow-ups: #17, #18 (D-88)
- [x] PRD compliance re-run: 5 core gaps fixed in #19 (D-90); known gaps D-89; README works / does not / would not trust
- [x] Judge labels verified by Oleg (D-91); PLAN.md (Oleg), AGENT_LOG.md, README quick start + "what works"
- [ ] Known gap that needs a person (D-83): an outside tester
- [x] Final full runs on both packs (fresh DBs); PR `feat/integration` → `main`

## Human Tasks for Oleg (Morning)
1. [ ] Review and approve the open `feat/auth-api` PR on GitHub (it was left open on purpose, D-57). Leave your review comments in the PR.
2. [x] Verify the golden eval labels (messy done, D-91; lumen drafts stay local) in `evals/` (`evals/golden/messy/` and `evals/golden/lumen/`): flip `status: draft` → `human_verified` where you agree, fix the rest, then re-run the gate.
   - `evals/golden/lumen/` is local only (gitignored, D-69). It is in the main checkout and in the ai-evals worktree.
   - `evals/golden/messy/judge.yaml` is empty: judge agreement and κ stay unmeasured until you add verdicts (see EVALS.md "Where the judge disagreed").
   - Real-pack question A6 ("is every commitment finished?"): the model answered it with citations; the draft label says insufficient evidence. Your call.
3. [ ] Export the agent sessions and link them in AGENT_LOG.md (PLAN.md done; AGENT_LOG.md written). Finalize `PLAN.md` (template in the repo) and `AGENT_LOG.md` (skeleton + data in `BUILD_TELEMETRY.md`), and export the agent sessions for AGENT_LOG.
4. [ ] Decide on history that still holds client identifiers (no text). Purging needs a force push or a branch deletion, which the agents may not do:
   - The remote branch `feat/ai-evals` (and the `refs/pull/4/*` refs of PR #4) contains commit ad7296f with real-pack record ids and meeting file names. `main` does not (squash merge).
   - `main` history contains two real record ids in an early version of `tests/test_contracts.py` (replaced in 42f4d5f).
5. [ ] Policy question on erasure (C5): third-party free-text mentions stay, so on the real pack an erased person's full name remains in two company-document lines that name them. Confirm that company documents count as "other people's text", or ask for them to be redacted.
6. [x] Review draft PR #5 (`feat/integration`): approved and merged into `main` by Oleg (48df838).
8. [x] Delete the real-pack DB the guard hook would not let the agent delete: `e2e_r5_real.db`, `-wal`, `-shm` in the session scratchpad (path in STATUS.md / chat).
10. [x] Delete the step-8 real-pack DB `m8_lumen.db` (and any `-wal`/`-shm`) in the session scratchpad.
11. [x] Delete the real-pack ingest-only DB `m9_lumen_ingest.db`.
12. [x] Delete the real-pack ingest-only DB `m11_lumen_ingest.db` (and any `-wal`/`-shm`) in the session scratchpad.
13. [ ] Delete the final real-pack DB `m12_lumen.db` (and any `-wal`/`-shm`) in the session scratchpad.
9. [x] Branch model decided (D-81): changes an open PR needs land on `feat/integration`; it merges into `main` after approval.
7. [ ] Machine housekeeping: git 2.28 is too old for pre-commit's pre-push stage (a native hook is used instead); upgrade it. C: has about 4 GB free; the uv and npm caches were moved to F:.
