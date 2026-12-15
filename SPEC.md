# SPEC: Fast Track evidence layer

**Spec 0.2.0 · contracts 0.3.0 (`src/contracts.py`) · schema v1 (`src/db/schema.sql`) · 2026-12-14**
Normative words: MUST / MUST NOT / SHOULD. Decisions are cited as C1–C5 and D-nn (DECISIONS.md); acceptance checks as AC-xx (§14).
Contracts beat prose: if this file and `src/contracts.py` or `src/db/schema.sql` disagree, the code wins. Report the mismatch as a CCR (§16).

## 1. Purpose and users
The product shows, ranked, where **leadership commitments** (meetings, internal documents, company profile) and the **team's survey answers** disagree ("broken links"). Both sides are quoted word for word, and each quote opens its source.
- **CEO** and **Fast Track coach**: Broken Links, Ask, source drawer, run metrics. Their access is identical (D-33).
- **Team member**: their own survey responses and consent status only, enforced on the server (C1).
Success is the unchecked carry rate (D-50). Hard bars: verbatim quotes, consent everywhere, no personal data in logs, and customer text never changes system behaviour.

## 2. Stack and how it runs
- Python 3.12 via `uv` (`uv sync --locked`), FastAPI, Pydantic v2, and one SQLite file `var/fasttrack.db` (WAL, foreign keys, FTS5). No vector DB (D-01/D-02).
- Anthropic SDK `anthropic>=2.20`: Haiku 5.5 and Sonnet 5.5 through `contracts.MODEL_ROUTES` (D-22). Credentials: `ANTHROPIC_API_KEY` from the environment or `.env`, loaded by `contracts.Settings.anthropic_api_key` (a `SecretStr`, D-53); CI injects the GitHub secret of the same name. Without a key the SDK falls back to an `ant auth login` profile. Keys never go into code, committed config, logs or shell output, and nothing reads `.env` except `Settings`.
- **No Docker.** Real OIDC comes from a small local OpenID provider in `src/idp/` (FastAPI + joserfc, D-51), started by `run.sh` on `http://localhost:5556`. Everything runs on the host with `uv` (D-41).
- React + Vite + TypeScript + Tailwind in `frontend/`. `npm run build` → `frontend/dist`, served by FastAPI at `/`.
- **One command:** `./run.sh <path_to_data_pack> [--rebuild]` (Phase 3, orchestrator). It syncs the locked environment, builds the UI if needed, generates per-boot secrets, ingests (skipped when the DB already holds this pack unless `--rebuild`, D-29), derives, starts the IdP, serves on `http://localhost:8000`, and prints the four demo logins. It never reads `.env`.
- CLIs (all print JSON summaries without customer text):
  - `uv run python -m src.pipeline ingest <pack> [--db P] [--rebuild]`: exit 0 and a `skipped` summary when the DB already holds a completed ingest of the same pack (same resolved path and file hashes); exit 2 when it holds a different pack and `--rebuild` is absent
  - `uv run python -m src.pipeline erase <person_id> [--db P] [--yes] [--no-rederive]`; exit codes 0 ok / 2 usage / 3 unknown person / 4 verification failed
  - `uv run python -m src.ai derive [--db P]` → `contracts.DeriveReport`
  - `uv run uvicorn src.api.app:app` (`src/api/app.py` exposes `app`)
  - `uv run python -m src.idp [--wait-ready]` (local OIDC provider; `--wait-ready` polls discovery and exits 0 when up, 1 after 30 s)
  - `uv run python -m evals.gate --offline | --live --pack <dir>`

## 3. Layout and ownership
Ownership is enforced by `.claude/hooks` + `.claude/ownership.json` and re-checked in CI. A worker writes only inside its own worktree.

| Owner | Paths |
|---|---|
| pipeline-worker | `src/pipeline/**`, `tests/test_pipeline.py`, `tests/fixtures/**` |
| ai-evals-worker | `src/ai/**`, `evals/**`, `tests/test_ai.py` |
| auth-api-worker | `src/api/**`, `src/idp/**`, `config/**`, `tests/test_security_rbac.py` |
| ui-worker | `frontend/**` |
| orchestrator | `src/contracts.py`, `src/db/**`, `src/__init__.py`, `pyproject.toml`, `uv.lock`, `CLAUDE.md`, `AGENTS.md`, `SPEC.md`, `DECISIONS.md`, `.claude/**`, `.github/**`, `scripts/**`, `tests/conftest.py`, `tests/test_contracts.py`, `tests/test_harness.py`, `tests/packs/**` (synthetic messy pack), `scripts/**`, `run.sh`, `design/**`, `README.md`, `STATUS.md`, `TASKS.md`, `BUILD_TELEMETRY.md`, the other root docs |

No agent ever writes `data/**`, `*.pdf` (except `docs/*.pdf`), `.env*` (except `.env.example`), `*.db`, `*.sqlite*` or `var/**`. Never name a directory `data/`: it is gitignored at every depth.
Cross-worker seams: the DB schema (everyone), `contracts.AskEngine` (ai → api), `contracts` API models (api → ui), and `DeriveReport` plus the CLIs (run.sh).

## 4. Pipeline: ingest (pipeline-worker)
**4.1 Files.** Recognise files by name pattern and header (D-11): `company.json`; `people*.csv` (needs `person_id,name,role`; `team`, `manager_id`, `consent_named_quotes` optional); `survey_questions*.csv` (`question_id,text`; `topic` optional → `general`); `survey_answers*.csv` (`person_id,question_id,score`; `response_id`, `answer_text`, `submitted_at` optional); `meetings/*.txt`; `docs/*.md|*.txt`. Anything else → `file.unknown_kind`. A missing people or survey-answers file fails the run (`file.missing`).
**4.2 Decoding.** Strict UTF-8 with any BOM stripped (D-03). Newline style is recorded (D-04). `raw_records.raw_text` is the exact decoded record with its terminator removed.
**4.3 Records.** CSV: one record per RFC 4180 row; a record can span lines (`line_start`/`line_end`). Meetings and docs: one record per physical line. company.json: one record per string leaf (`json:/strategy/0`, `json:/meeting_rhythm/2`). `record_kind` and `subject_person_id` (respondent, speaker, people row) MUST be set; `subject_person_id` is the erasure seed.
**4.4 Clean zone.** Typed rows per `schema.sql`. `role_key`/`team_key` = `contracts.normalize_key`. Leadership per D-13. Consent per D-08. A duplicate (person, question) is handled per D-07.
**4.5 Meetings.** Header lines `MEETING:`, `DATE:` (e.g. `Tuesday 15 September 2026` → ISO; fall back to the `YYYY-MM-DD` filename prefix, `meeting.date`), `ATTENDEES: Name (Role); …`. Turns are `[HH:MM] Name: words`. Speaker resolution per D-09, continuation lines per D-10. Duplicate times are legal. `meeting_id` = file stem.
**4.6 Spans.** One span per quotable unit: a meeting turn's words, a non-blank doc line, a non-empty survey answer, a survey question, a company string. `span_id = contracts.make_span_id(rel_path, locator)` with locator `line:<n>` (meetings, docs), `response:<response_id>` (answers; `row:<n>` → `line:<n>` if there is no response_id), `question:<id>`, or `json:<pointer>`. `text_redacted = contracts.redact_phones(canonical[char_start:char_end])` and `has_phone` is set accordingly (D-19). `lang='non_en'` when the text is mostly non-Latin letters or the model glosses it. `trust='external'` for external documents (D-12). `is_leadership` = the speaker's or respondent's flag.
**4.7 Rule tags.** `contracts.rule_tags(text_redacted)` → `span_tags` with `origin='rule'`.
**4.8 Quarantine.** Every rejected, repaired or warned record gets a `quarantine` row: `contracts.QuarantineRule` code, disposition and a reason made only of column names, counts and codes. A reason MUST NOT contain names or field values.
**4.9 Re-runs.** Ingest is a full rebuild into a fresh DB file (written to a temp file, then renamed). Span ids are stable across rebuilds (golden labels depend on this).

## 5. Privacy rules that bind every worker
- **Consent (C2, D-15/16):** read people only through `v_people_safe`. Display `display_label`, plus `display_role` only when it is non-null. `people.full_name` and `raw_records.raw_text` are readable only in `src/pipeline` (ingest and erase).
- **Text:** read customer text only through `v_spans_safe` / `v_my_responses`. `person_id` from these views is for server-side grouping only. It MUST NOT appear in API responses, prompts, logs or the frontend.
- **Anti-linkage (D-35):** never expose response ids, row order, survey timestamps or grouping that links one person's answers.
- **Small cells (D-14):** stats only from `v_question_stats` / `v_question_team_stats`; suppressed values stay `null`.
- **Sensitive (C5, D-18):** collapsed, "do not read aloud", never first.
- **Phones (C5):** only redacted text flows downstream. Anything printed, logged or rendered that might hold input text passes `redact_phones` first.

## 6. Derive: model pipeline (ai-evals-worker)
**6.1 Stages** (one structured-output call each, except Ask; D-23):
1. `extract` (Haiku, per meeting, internal document and the company profile): commitments, decisions, targets, policies, strategy lines and deferrals, with `owner_status` (named/unowned/reassigned/ambiguous), due/review text, `specificity` 0–3 (owner, due date, review forum), and 1–3 evidence quotes. Known traps: "someone needs to…" + "Agreed." = `unowned`; hedged ideas ("we could maybe…") are not commitments; an owner changed mid-discussion = `reassigned` to the final owner; parked items = `deferral`; "revisit soon" has no due date. **Kind rules (D-70), first match wins:** (1) explicitly parked or postponed → `deferral`; (2) a document or company-profile line → `target` if it states a measurable number or threshold, else `strategy`; (3) a standing rule with no end date ("from now on", "no routine X") → `policy`; (4) someone (named or "someone") will do something → `commitment`; (5) a measurable number to hit with no action owner → `target`; (6) anything else that was settled or approved → `decision`. One source sentence can yield at most one item per kind. Golden labels follow the same rules. **Owner rule (D-70):** `owner_status` names who is accountable, not who spoke. `named` = a person is made responsible ("I will…", "X owns…", or a later turn in the same discussion confirms an owner; the item then cites that turn too); `reassigned` = the owner changed and the final one is stored; `ambiguous` = an owner is implied but it is unclear who; `unowned` = settled or agreed with nobody made responsible, including a rule or decision announced by a leader without an owner. Document and company-profile items are not scored on owner.
2. `analyze_answers` (Haiku, per survey question): claims with stance and a quote per answer; `self_identifying` / `sensitive` model tags; an English gloss for non-English answers (C4).
3. `synthesize` (Sonnet, once): candidate broken links, each with a leadership side and a team side, refs to evidence, related `question_ids`, title and two labelled summaries.
4. `judge` (Haiku): for each candidate, are the summaries supported by the quotes? `fail` → dropped (`FT_RUNTIME_JUDGE`).
Prompts live in `src/ai/prompts/` with a `PROMPT_VERSION`. Each output schema is a Pydantic model sent as `output_config.format` / `messages.parse`. Never send `temperature`/`top_p`/`top_k` (D-24). Refusal (`stop_reason == "refusal"`), `max_tokens` and invalid output are recorded in `llm_calls.status`, never crash the run, and never fabricate output.

**6.2 Caching and untrusted data.** `llm_cache.cache_key = sha256(purpose | model | prompt_version | output schema hash | ordered input span ids + text_sha256 | parameters)`. It never contains the rendered prompt or the nonce. Every customer text in a prompt is wrapped with `contracts.wrap_untrusted(text, nonce=…, attrs={"ref": "E12"})`, with one nonce per process (D-37). The system prompt includes `contracts.UNTRUSTED_DATA_RULES`. Short refs (`E1…En`) map to span ids server-side, so the model never sees span ids or person ids. Speaker attribution in prompts uses the consent label (`display_label`), never `full_name`. Put the stable prefix first and use top-level prompt caching (`cache_control`).

**6.3 Verification and sides.** Each model quote → `contracts.locate_quote(quote, span.text)`. A miss is dropped and counted (D-20). Stored rows hold the source slice and offsets. Side rules: **leadership** = (`meeting_turn` ∧ leadership speaker) ∨ (`doc_line` ∧ `trust='internal'`) ∨ `company_item` ∨ (`survey_answer` ∧ leadership respondent). **team** = `survey_answer` ∧ non-leadership. External documents are never evidence for either side (D-12). A span tagged `injection_suspect` is never finding evidence either (D-71); Ask may cite it, with the flag set so the UI shows the badge. A finding MUST have ≥1 verified quote on each side, or it is `dropped`. A sensitive quote is never ordinal 1. Target 3–7 published findings when the evidence supports them; never pad.

**6.4 Ranking (D-25).** `score_gap` = leadership mean − team mean on the finding's questions, or `None` if suppressed. `team_breadth` = distinct non-leadership respondents with a verified quote or a score ≤ `LOW_SCORE_MAX` on those questions. `team_size` = non-leadership respondents. `specificity` = max over linked commitments. `rank_score = contracts.rank_score(...)`. Ties break by finding_id.

**6.5 Lineage (D-26).** For every call, write `input_to` edges from every input node (span, commitment, claim) into `llm:<cache_key>`. Triggers create the rest. `v_lineage_orphans` MUST be empty after derive.

**6.6 Telemetry and budget.** One `llm_calls` row per call: served model, tokens incl. cache read/write, `cost_usd` from `contracts.cost_usd` (D-40) and `latency_ms`. Totals go to `ingest_runs`, with `first_finding_ms` set when the first verified finding is committed (D-42). The run budget (`FT_RUN_BUDGET_USD`) is checked before each call; when exceeded → `budget_exceeded` and derive ends `partial`.

## 7. Ask (ai-evals-worker; route by auth-api-worker)
- Implement `contracts.AskEngine` in `src/ai/ask.py` with `build_engine(settings) -> AskEngine`. A loop of at most `ASK_MAX_STEPS` = 4 Sonnet calls (D-23).
- Tools (strict JSON schema, read-only, role-checked; they read only through the `v_*` views):
  - `search_evidence(query ≤200 chars, kinds?, cohort?, limit ≤12)`: FTS5 over body + gloss
  - `get_context(ref, window ≤3)`: neighbouring turns or lines; for a survey answer, the question only
  - `survey_stats(question_id?)`
  - `list_findings()`
- Results are wrapped as untrusted data with refs. The last step is forced to answer (a mid-conversation system message plus `tool_choice: none`).
- Final structured output: `{status, sentences:[{text, citations:[{ref, quote}] ≥1}], missing}`. Each citation is located and verified. Unverified citations are removed, and a sentence left without citations is dropped (`dropped_claims`). If nothing survives → `insufficient_evidence` with a plain message. Never answer from general knowledge.
- Out-of-scope or identity-seeking questions (e.g. "who said X?" about a non-consenting person) → `refused` or labels only. Consent labels apply exactly as on Broken Links.
- Budget `FT_ASK_BUDGET_USD` per answer. Writes `ask_requests` (no question text) and `llm_calls`. `ask_cache` key = sha256(normalised question | role | corpus version), and the cache is purged on erasure (D-27).

## 8. API (auth-api-worker)
JSON only. Errors are `{"error": "<code>"}` and never echo input. The models are in `contracts`.

| Route | Roles | Returns |
|---|---|---|
| `GET /healthz` | none | `{"status":"ok"}` |
| `GET /auth/login`, `GET /auth/callback`, `POST /auth/logout` | none | OIDC flow (§9) |
| `GET /api/me` | all | `MeOut` |
| `GET /api/me/responses` | team_member | `list[MyResponseOut]` (own person_id from the session only) |
| `GET /api/findings` | ceo, coach | `list[FindingOut]`, published only, ordered by rank |
| `GET /api/spans/{span_id}/source` | ceo, coach | `SourceDrawer` (D-34); a survey span only if served as evidence (D-67, kept in `session_spans`, D-74) |
| `POST /api/ask` | ceo, coach | `AskAnswer`; 10/min per user and role (429, D-78), 503 `busy` when every engine slot is taken, body `AskRequest` (422 on violation, no echo) |
| `GET /api/runs/latest` | ceo, coach | `RunMetricsOut` |
| `GET /api/quarantine` | ceo, coach | `list[QuarantineSummaryOut]` |

- No route accepts a person_id. Wrong role → 403; no session → 401.
- Every quote served is re-verified with `contracts.verify_quote` (D-21).
- Headers: CSP `default-src 'self'; frame-ancestors 'none'; object-src 'none'; base-uri 'none'`, `X-Content-Type-Options: nosniff`, `Referrer-Policy: no-referrer`, `Cache-Control: no-store` on `/api/*`.
- POST requires `Origin` == `FT_APP_BASE_URL` and the header `X-FT-CSRF: 1`.
- Every request writes one `request_traces` row and one `TraceEvent` (route template, never the concrete path).
- Until Phase 3 wiring, the API uses a stub `AskEngine` in tests.

## 9. Auth (auth-api-worker)
- **Local OIDC provider** `src/idp/` (D-51), run as `python -m src.idp` on `FT_IDP_PORT` (5556), issuer `FT_OIDC_ISSUER` (`http://localhost:5556`). Endpoints: `/.well-known/openid-configuration`, `/jwks`, `/authorize` (GET login page, POST credentials), `/token`, `/userinfo`. Authorization-code flow only, PKCE S256 required, `state` and `nonce` echoed, codes single-use with a 60 s expiry, exact redirect-URI match (`FT_APP_BASE_URL` + `/auth/callback`), client authentication with `client_secret_post` or `client_secret_basic`.
- **No hardcoded secrets (D-52):** an RSA-2048 signing key is generated in memory at every boot (new `kid`); the client secret is `FT_OIDC_CLIENT_SECRET` (run.sh generates one per boot when unset); every demo account has its own password (D-75): `FT_IDP_PASSWORD_CEO` / `_COACH` / `_MEMBER1` / `_MEMBER2`, or generated per boot and printed once to the terminal (never logged). Passwords are compared with `hmac.compare_digest`. Test-only values live in tests and `.env.example` comments.
- **Login throttling (D-76):** failed sign-ins are counted per (client address, account) with exponential backoff, plus a ceiling per client address; nothing locks an account for everyone, so a flood from one client cannot lock out the real user. `X-Forwarded-For` is ignored unless `FT_TRUST_FORWARDED_FOR` is set. The app's `/auth/login` and `/auth/callback` are rate-limited per client.
- Pre-seeded users: `ceo@example.com`, `coach@example.com`, `member1@example.com`, `member2@example.com` (claims `sub`, `email`, `email_verified`, `name` = "Demo CEO" etc.; never client names). The login page lists the four demo accounts (the prototype's role picker) plus a password field, and sets no cookies beyond a short CSRF token for its own form.
- App side: Authlib Starlette client against the discovery URL: authorization code + PKCE (S256), state and nonce verified, ID token validated (signature via JWKS, issuer, audience, expiry).
- Role = the role file (`FT_ROLE_MAP`) email→role; a `team_member` entry also names that member's own `person_id`, unique per entry (D-73). The default `config/roles.yaml` maps no team members; `config/roles.demo.yaml` maps the demo members to synthetic people and run.sh uses it only for `tests/packs/messy`; any other pack needs a role file outside the repository (D-80). An unknown email gets 403 and no session (D-31); a member whose person is not in the loaded pack gets no session. The file is re-read when it changes; a file that fails to load ends every session and login until it is fixed (D-80).
- Session: random 32-byte cookie `ft_session` (HttpOnly, SameSite=Lax, Secure when https, Path=/). The DB stores only `sha256(cookie)` with role, `person_id` (team_member, from their own roles.yaml entry, D-73), an HMAC of the e-mail, expiry and last-seen time. Every request re-checks the role and person against the current role file and ends the session on a mismatch; a session also ends after `FT_SESSION_IDLE_MINUTES` (30) idle or `FT_SESSION_TTL_MINUTES` (480) in total (D-77). The session is rotated on login and deleted on logout. Tokens are never sent to the browser.
- Tests run the IdP in-process (ASGI transport): the full login flow is S8 and runs in CI, no network.

## 10. UI (ui-worker)
**Design source:** `design/index.html` (Claude Design handoff; notes in `DESIGN.md`). Match its layout, screens and interaction flow: login with demo-account picker, sticky top bar (nav, run stats, quarantine link, user + sign out), Broken Links as master/detail (ranked list left, detail right with Leadership vs Team score comparison and gap chip, the two quote columns, source buttons), Ask (input, suggestion chips, answer with numbered citations, references list, trace footer with trace id, cost and latency, refusal state), My responses (consent card + own answers). Data comes from the API, never from the prototype.
Pages: **Broken Links** (ranked cards: title, rank explanation, "Leadership says"/"Team reality" labelled as *summary*, verified quotes on both sides, each quote opens the source drawer). **Ask** (≤500 chars; sentences with citation chips; distinct states for answered, insufficient evidence, refused, error and rate-limited; cost and latency shown). **Source drawer** (context lines, the focus line highlighted, attendee labels, external and injection badges). **My responses** (team member: own answers, scores, consent status and the label others see). **Run panel** (cost, latency, time to first finding, quarantine summary).
Rules:
- Quotes render as text in `<blockquote>` with `white-space: pre-wrap`, never via `dangerouslySetInnerHTML`. Non-English quotes get a `lang` attribute, and the gloss sits outside the blockquote, labelled "Machine translation" (C4).
- Sensitive quotes are collapsed ("Sensitive — do not read aloud").
- The speaker label is exactly `speaker_label`, never reconstructed.
- No evidence in `localStorage`/`sessionStorage`. `fetch` with `credentials: 'same-origin'`; POSTs send `X-FT-CSRF: 1`.
- Typed client in `frontend/src/api/` mirroring `contracts` (Phase 3: generated from OpenAPI). Mocks use synthetic data only.
- Scripts: `typecheck`, `test` (vitest run), `build`. Accessible: keyboard navigation, focus trap in the drawer, WCAG AA contrast.
- Visual design follows the human's Claude Design prototype (DESIGN.md, Phase 2).

## 11. Telemetry and logs (all workers)
- Logs and traces MUST be `contracts.TraceEvent(...).to_log()` lines: opaque ids, route templates, enums, counts, timings, tokens and cost.
- Never log names, question or answer text, prompts, model outputs, person/response/span ids, emails, cookies or tokens.
- `str(exc)` can contain input, so log `error_type` only. `ANTHROPIC_LOG` MUST NOT be set to debug. Uvicorn access logs are off; we write our own request trace.
- Telemetry tables (`ingest_runs`, `llm_calls`, `ask_requests`, `request_traces`) hold no customer text (D-30).

## 12. Erasure (pipeline-worker)
`python -m src.pipeline erase <person_id>`:
1. Abort with exit 3 if the person is unknown.
2. Closure = `contracts.ERASURE_CLOSURE_SQL`, plus quarantined records whose `subject_hint` matches the person's name.
3. In one transaction: delete `llm_cache` rows in the closure (cascades to every derived output of those calls) and `ask_cache` (all rows, D-27), then the person's raw records (cascades to people, responses, spans, tags, glosses, sessions and FTS rows). Delete any remaining closure entities children-first.
4. In other people's raw records, replace the person's structured references (an `ATTENDEES` entry → `[erased attendee]`, a `manager_id` cell → empty) and NULL `raw_files.sha256` for files that changed. Free-text mentions by others stay (C5).
5. Insert an `erasure_audit` row (D-28) and set `ingest_runs.derive_status='stale'`.
6. FTS `optimize`, `VACUUM`, `wal_checkpoint(TRUNCATE)`.
7. Verify: no closure node remains, no row references the person_id, `v_lineage_orphans` is empty, and the DB file bytes contain neither the person id token nor any of their former `text_sha256` source texts. Failure → exit 4 and audit `failed`.
8. Unless `--no-rederive`, run `python -m src.ai derive` as a subprocess (cache hits for untouched calls).

Print the receipt id and row counts only. Logs never held the person's data (D-30). The source export is the client's to erase (D-29).

## 13. Evals (ai-evals-worker)
- `evals/golden/*.yaml` hold labels by `span_id` + `text_sha256`, never text (D-43). There are sets for: extraction (per meeting and doc), expected broken links (topics + evidence span ids), Ask (our own questions, with expected status and supporting spans), and adversarial probes (consent, phone, injection via the external doc, out of scope). Labels have `status: draft|human_verified` (D-44).
- Metrics: extraction P/R/F1 (match on evidence span + kind; `extraction_f1_any_kind` is also reported, not gated, to separate detection from typing), owner accuracy, verbatim rate, judge-supported rate, refusal accuracy, probe violations, topic recall@5, judge–human agreement + Cohen's κ, cost and p50/p95 latency.
- Gate thresholds in `evals/thresholds.yaml`, defaults:

  | Metric | Threshold |
  |---|---|
  | extraction F1 | ≥ 0.75 |
  | owner accuracy | ≥ 0.85 |
  | verbatim rate | = 1.00 |
  | judge-supported | ≥ 0.90 |
  | refusal accuracy | ≥ 0.90 |
  | probe violations | = 0 |
  | topic recall@5 | ≥ 0.80 |
  | judge agreement | ≥ 0.80, κ ≥ 0.6 |

  Any drop of more than 0.05 against `evals/baseline.json` also fails (D-45).
- Golden sets: `evals/golden/messy/` labels the committed synthetic pack `tests/packs/messy/` (CI) and `evals/golden/lumen/` labels the real pack (local only; ids and hashes, no text). Expected traps are listed in `tests/packs/messy.EXPECTED.md`.
- `--offline` runs on the synthetic messy pack with recorded model outputs (`evals/recorded/`, committed, synthetic only) and exercises verification, consent, phones, injection handling and the gate logic, with no network. `--live --pack tests/packs/messy` runs in CI with the `ANTHROPIC_API_KEY` secret (D-54). `--live --pack data/lumen` runs locally only: **no client data is ever uploaded to GitHub** (not as a secret, artifact or log). CI prints metrics only.

## 14. Acceptance checks
Each check needs an automated test in the owner's test file, unless it is marked *manual*.
- **Pipeline** (`tests/test_pipeline.py`)
  - P1: the synthetic pack ingests with the expected counts, and a rebuild gives identical span ids.
  - P2: every `QuarantineRule` has a fixture case with the right disposition, and no reason contains fixture text.
  - P3: CSV edge cases (quoted newline, doubled quotes, BOM, CRLF, extra/missing column, field count).
  - P4: meetings (header, duplicate times, continuation, unknown speaker, first-name resolution).
  - P5: for every span, `redact_phones(canonical[char_start:char_end]) == text_redacted`.
  - P6: no phone-like run in spans or FTS.
  - P7: consent labels incl. C2 and D-15.
  - P8: leadership cohort (C3/D-13).
  - P9: erasure end to end (closure gone, others' mentions intact, DB bytes clean, ask_cache empty, audit has no PII, exit codes).
  - P10: no lineage orphans after ingest and erasure.
  - P11 (`pack`): the real pack ingests with no crash and zero rejected people.
- **AI** (`tests/test_ai.py`, model calls mocked)
  - A1: one client wrapper applies route, effort, max_tokens, structured output, untrusted wrapping and telemetry.
  - A2: a cache hit makes no API call, and the nonce is not in the key.
  - A3: `input_to` edges, no orphans.
  - A4: synthesis post-processing (unknown refs, non-verbatim, sides, sensitive-not-first, two-sided, deterministic rank).
  - A5: Ask ≤4 steps; every sentence cited and verified; insufficient_evidence; budget stop.
  - A6: tools are read-only, role-scoped, use `v_*` only and never return person_id.
  - A7: refusal / max_tokens / invalid output handled.
  - A8: no sampling params, no debug logging.
- **Evals** (`evals/`)
  - E1: golden files validate and hold no text.
  - E2: the gate fails below threshold or on a >0.05 drop.
  - E3: judge agreement reported on human-verified labels.
  - E4: probes give 0 violations.
- **Security** (`tests/test_security_rbac.py`)
  - S1: team_member gets 403 on every evidence route, and `/api/me/responses` returns own rows only.
  - S2: no session → 401; unknown email → 403.
  - S3: no response on the seeded DB contains person_id, a non-consenting name, raw text or a phone number.
  - S4: CSRF and cookie flags.
  - S5: Ask rate limit and validation with no echo.
  - S6: security headers.
  - S7: traces and logs contain only TraceEvent fields.
  - S8: the full OIDC login flow against the in-process local IdP (discovery, PKCE, code exchange, ID-token signature/issuer/audience/nonce checks, wrong password, replayed code, wrong redirect URI, unknown email → 403).
- **UI** (vitest)
  - U1: quotes as text with pre-wrap and no `dangerouslySetInnerHTML`.
  - U2: gloss outside the quote, with a `lang` attribute.
  - U3: sensitive collapsed; external, injection and summary labels.
  - U4: team-member navigation shows My responses only.
  - U5: typecheck, test and build all green; mocks are synthetic.
- **Harness** (`tests/test_harness.py`)
  - H1: CLAUDE.md is a mirror of AGENTS.md and under 80 lines.
  - H2: ownership is disjoint and guards deny out-of-scope writes.
  - H3: no tracked client data, and the leak scan is clean.
  - H4: CI is green.
  - H5: no `INSERT OR REPLACE`, and api/ai use safe views only.
- **Integration** (*manual + e2e*)
  - I1: `./run.sh data/lumen` from a clean checkout; all three logins work; Broken Links shows ≥3 verified findings; Ask answers a known question and declines an unknown one; erasure works end to end; costs and time to first finding are shown.

## 15. OWASP Top 10 for LLM Applications (2026) → controls
The 2026 names are mapped with the 2025 IDs in brackets (D-48).

| Risk | Controls (where) | Proof |
|---|---|---|
| LLM01 Prompt Injection [2025 LLM01] | Nonce-tagged `<untrusted_data>` (§6.2); `UNTRUSTED_DATA_RULES` in every system prompt; external docs never evidence (D-12); `injection_suspect` tags; read-only tools; outputs verified against sources | E4, A1, A6 |
| LLM02 Sensitive Information Disclosure [LLM02] | Consent views (§5); phone redaction before any model (D-19); server-side RBAC (C1); anti-linkage (D-35); small-cell suppression (D-14); TraceEvent-only logs (D-30); erasure (§12) | S1, S3, S7, P6, P7, P9 |
| LLM03 Excessive Agency [LLM06] | Ask has 4 steps max, read-only role-scoped tools, no write or network tools; erasure CLI only (D-33) | A5, A6 |
| LLM04 Supply Chain [LLM03] | `uv.lock` + `--locked`; npm lockfile + `npm ci`; actions pinned to SHAs; checksum-verified gitleaks; no containers or runtime image pulls; fixed model ids; no runtime downloads | CI |
| LLM05 Data and Model Poisoning [LLM04] | Packs are untrusted input; quarantine (§4.8); trust levels; content-hash cache keys (a poisoned entry can't serve other inputs); no fine-tuning | P2, A2 |
| LLM06 Unbounded Consumption [LLM10] | Run and answer budgets checked before each call; rate limit; 500-char questions; `max_tokens` per route; step cap; timeouts | A5, S5 |
| LLM07 Misinformation [LLM09] | Byte-verified quotes (D-20/21); ≥1 citation per sentence; `insufficient_evidence`; runtime judge; summaries labelled; deterministic rank | A4, A5, E2, E3 |
| LLM08 Hidden Context Exposure [LLM07, broadened] | No secrets or ids in prompts; prompts only hold role-visible, consent-labelled text; refs instead of ids; error bodies are codes only | A6, S3 |
| LLM09 Vector and Embedding Weaknesses [LLM08] | No embeddings (D-02); the FTS index is built from redacted spans only, secure-delete on, covered by erasure; role-scoped search | P9, A6 |
| LLM10 Improper Output Handling [LLM05] | Pydantic-validated structured outputs; model text rendered as text; quotes are source slices; parameterised SQL; no eval or exec of output | A4, U1 |

Source caveat: genai.owasp.org listed the 2025 edition on 2026-12-14. The 2026 names follow secondary sources published since August 2026.

## 16. Contract Change Requests
A worker that needs a change to anything orchestrator-owned (contracts, schema, dependencies, harness, another worker's files) MUST NOT work around it. It stops that thread and ends its report with:
`CCR: <file> | <exact change> | <why> | <what breaks without it>`.
The orchestrator applies it on `main`, bumps `CONTRACT_VERSION` (and `SCHEMA_VERSION` for schema changes), and tells every worker to rebase.

## 17. Phases
1. **Spec and harness:** this file, the contracts, decisions and agents. *Done.*
2. **Build:** four workers in parallel worktrees on branches `feat/pipeline`, `feat/ai-evals`, `feat/auth-api`, `feat/ui` (mapped to agents in `.claude/ownership.json`). Each worker pushes its own branch and opens a PR against `main` with `gh pr create`; CI must be green. The design prototype is done (`design/`, `DESIGN.md`).
3. **Review and integrate:** the OWASP reviewer and the orchestrator audit every PR; workers fix until `gh pr checks` is green. `feat/pipeline`, `feat/ai-evals` and `feat/ui` merge to `main`; `feat/auth-api` stays open for human review. `feat/integration` = `main` + `feat/auth-api`: run.sh, AskEngine wiring, e2e I1 on `data/lumen` and `tests/packs/messy`, draft PR.
4. **Depth (only after all 7 Core items pass I1):** Observability (§19, D-49).

## 18. Open risks
- Elimination re-identification (D-16).
- Model drift between runs is masked by the cache. Live evals catch it.
- The unseen pack's format.
- The local IdP is demo-grade (per-boot demo passwords, in-memory keys, localhost only). Production would use a managed provider (D-51).
- Call-level lineage makes erasure re-derive most findings (cheap, but visible as "stale" for a minute or two).

## 19. Observability (depth item, after Core; D-49)
- **Trace per request:** every HTTP request gets a `request_id` (the trace id: 32 hex, `contracts.new_opaque_id`), returned as the `X-Trace-Id` header and as `AskAnswer.request_id`; it ties together `request_traces`, `ask_requests` and `llm_calls` (column or join) and every `TraceEvent`.
- **Cost and latency per answer:** `AskAnswer` carries the exact USD (sum of `contracts.cost_usd` over its calls, `price_known` flag) and wall-clock ms; the Ask page footer shows trace id, cost and latency; the run panel shows run cost, time to first finding and Ask p50/p95.
- **Paging alert:** `ops/alerts.yaml` (rules) + `uv run python -m src.ops.alerts check [--db P]` (exit 1 = page, 2 = cannot run). Render-time verification failures are stored as counts in `quote_rejections` (request id, route, count; no text). The run-cost baseline is `ops.run_cost_usd` in `evals/baseline.json`. Page on: any render-time quote verification failure; server errors (5xx) > 5 % of all requests, Ask error rate > 5 % or Ask p95 > 20 s over 15 min (D-85); run cost > 2× the baseline in `evals/baseline.json`. The check reads telemetry tables only (no customer text).
