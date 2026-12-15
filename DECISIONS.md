# DECISIONS

One line per call, with the reason. **C** = a clarification you decided; **D** = a judgment call made while writing the spec.
Never rewrite or renumber a decision. To change one, add a new decision at the bottom and append a pointer (→ D-xx) to the old line, so the old reasoning stays readable (from 2026-12-15).

## Clarifications (decided by the product owner, 2026-12-14)

- **C1 · Team member role scope:** Block `team_member` on the server from Broken Links and Ask; they only see their own survey responses and consent status. *How:* every evidence route checks the role on the server (403); `/api/me` and `/api/me/responses` are the only data routes a team member can reach.
- **C2 · Unique non-consenting roles:** When `consent_named_quotes=no` and only 1 person in `people.csv` holds that `role` title on a generic company dataset, generalize to a broader label like "someone in <team>" (or "a team member" if `team` is absent) so they aren't trivially identified by job title alone; keep exact `role` when multiple people share that role. *How:* `v_people_safe` computes the label live, so it stays correct after an erasure changes who shares a role.
- **C3 · Leadership vs. team in survey data:** Keep `team=Leadership` separate from the team's survey baseline/scores, while allowing leadership survey answers to be surfaced for comparison against the team's answers. *How:* `v_question_stats` returns a `leadership` cohort and a `team` cohort. Leadership answers can be leadership-side evidence, never team-side evidence.
- **C4 · Non-English verbatim quotes:** Keep non-English quotes (such as Bulgarian text) word-for-word in the quote field; place any optional English translation outside the quote block. *How:* the quote field is the exact source slice. The model's gloss lives in `span_glosses`, is labelled "machine translation", and is never verified or cited.
- **C5 · Erasure, third-party mentions, phone numbers & sensitive content:** Erasure removes only that person's own data and everything derived from it—leave other people's answers that mention their name intact. Strip phone numbers from all logs/traces and replace inline phone numbers on screen with `[phone number removed]`. Flag answers mentioning burnout or sick leave as `sensitive`. *How:* erasure is seeded by the person's own records and follows lineage edges down (`contracts.ERASURE_CLOSURE_SQL`). Phone numbers are redacted at ingest, before any model, index or log sees them. `sensitive` = rule keywords (English and Bulgarian) ∪ a model flag.

## Judgment calls

### Data & pipeline
- **D-01** One SQLite file (WAL, foreign keys, FTS5), no vector DB. *Reason:* the corpus is hundreds of spans. A single file can be shown to be fully erased (secure_delete + VACUUM + a byte check), and it runs with one command.
- **D-02** Retrieval is FTS5 BM25 over spans plus their English glosses, with no embeddings. *Reason:* nothing extra to erase or leak (OWASP LLM09), results are repeatable, and glosses make Bulgarian answers findable in English.
- **D-03** Input must be strict UTF-8 (a BOM is stripped). A file that isn't valid UTF-8 is quarantined whole (`file.encoding`). *Reason:* guessing a codepage would corrupt word-for-word quotes, so a visible rejection is the honest outcome.
- **D-04** CRLF, CR and mixed newlines are accepted and recorded per file. Offsets index the decoded record without its terminator. *Reason:* the hour-24 pack is messier, and quotes must still match.
- **D-05** CSV is parsed as RFC 4180 (quoted newlines, doubled quotes). An extra column is warned and ignored. A missing required column rejects the file. A wrong field count rejects the row. *Reason:* fail loudly at the right granularity, and never shift columns silently.
- **D-06** Quarantine works per record, with stable rule codes and a disposition of rejected, repaired or warned. Reasons never contain names or free text. *Reason:* every dropped or changed record stays visible without copying personal data somewhere else.
- **D-07** For duplicate answers to the same (person, question), the latest `submitted_at` wins (ties: the later row). The older one is quarantined as `survey.superseded`. *Reason:* a resubmission is the respondent's current view.
- **D-08** Consent values are normalised: yes/y/true/1 → yes and no/n/false/0 → no. Empty or unknown is treated as **no** (repaired). *Reason:* missing consent is not consent.
- **D-09** Speakers resolve by exact full name, then a unique first or last name among the attendees, then a unique name in people. Otherwise the turn is quarantined (`meeting.unknown_speaker`). *Reason:* a wrong attribution is worse than a missing quote.
- **D-10** A non-turn line after a turn becomes a continuation span (warned). Duplicate timestamps are legal, and IDs never use times. *Reason:* transcripts wrap lines and repeat minutes.
- **D-11** Files are recognised by name pattern plus header, not by fixed names. Unknown files are quarantined (`file.unknown_kind`). *Reason:* the unseen pack will not match this one exactly.
- **D-12** Documents become line spans. A document from a vendor or another organisation is `trust=external`. It is never leadership evidence and is shown with a badge. *Reason:* an outside party's claims are not the company's commitments (OWASP LLM01/LLM05).
- **D-13** Leadership means the team matches leadership/executive/management/SLT/C-suite. If no team matches, it falls back to role titles (chief, CxO, VP, director, head of, founder). *Reason:* C3 needs a cohort on any pack.
- **D-14** Survey stats are computed when read, and any group under 3 respondents is suppressed. Stats group by team, never by role. *Reason:* small cells and per-role stats re-identify people.
- **D-15** A non-consenting person who is the only member of their team is labelled "a team member" (an extension of C2). *Reason:* "someone in <team>" would name them.
- **D-16** Residual risk, accepted under C2: a role or team label can still be narrowed by elimination when every other holder of that role or team consented and is named. *Reason:* we disclose it rather than claim full anonymity. The stricter rule (count only non-consenting holders) is on the roadmap.
- **D-17** Content that identifies its author ("I'm the only one who…") gets a model flag, `self_identifying`, and a badge. It is not auto-suppressed. *Reason:* labels can't fix re-identification by content, so a human decides.
- **D-18** Sensitive quotes are collapsed by default, marked "do not read aloud", and are never the first quote of a finding or an Ask answer. *Reason:* C5, and coaches show findings in live sessions.
- **D-19** Phone numbers are redacted at ingest into `spans.text_redacted`, the only text that reaches models, the index, the API and the screen. The marker is the only allowed difference from the source. *Reason:* a number that never enters a prompt or log cannot leak from one. The detector errs towards redacting.

### Quotes, models, ranking
- **D-20** A quote is shown only if it is an exact substring of the cited span at word boundaries, compared byte for byte. One deterministic relocation is allowed (typographic quotes, dashes, whitespace; a unique match only), and it returns the source slice, never the model's text. Ellipsis splicing is not allowed. Length is 4–600 characters. *Reason:* "word for word" has to mean bytes, and models normalise punctuation.
- **D-21** Quotes are verified when created and again when rendered. A failure is dropped and counted (`quote_rejected`), never shown. *Reason:* defence in depth against drift and hand edits.
- **D-22** Haiku 5.5 handles extraction, answer analysis and the judge. Sonnet 5.5 handles Broken Links synthesis and Ask. *Reason:* cheap, high-volume structured work versus cross-source reasoning.
- **D-23** Every stage is one structured-output call, except Ask, which is a loop of at most 4 steps with strict read-only tools. *Reason:* cost and latency stay predictable, and agency is used only where questions are open (OWASP LLM03).
- **D-24** No sampling parameters (the current API rejects them). Repeatability comes from `llm_cache`, keyed on semantic inputs, plus deterministic verification and ranking. *Reason:* the same pack gives the same findings, and a re-run costs nothing.
- **D-25** Rank is computed in Python, not by the model: 0.45·score gap + 0.35·team breadth + 0.20·commitment specificity. The inputs are shown next to the rank. *Reason:* explainable and stable, and the model can't reorder findings.
- **D-26** Lineage is tracked per model call: every output of a call descends from every input of that call. *Reason:* which span shaped which sentence inside a call can't be proven. Over-deleting is safe; under-deleting is not.
- **D-27** Erasure deletes all outputs of calls that read the person, then re-derives. Calls that didn't read them are cache hits. It also purges the whole Ask cache. *Reason:* cached answers may paraphrase the person, and rebuilding costs cents.
- **D-28** The erasure audit row holds no person id, hash, name or text: only a receipt id, the time, row counts per table and the verification result. *Reason:* a hash of a person id is still personal data.
- **D-29** The original export stays the client's. `run.sh` never re-ingests an existing database unless `--rebuild` is passed, and erasure tells the operator to erase at the source too. *Reason:* re-ingesting the old export would bring an erased person back. A suppression list is on the roadmap. → *An older schema version is now upgraded in place, never rebuilt: D-80.*

### Security & operations
- **D-30** Logs and traces are allowlisted `TraceEvent`s only: opaque ids, route templates, enums, counts, timings and cost. No person, response or span ids, no text, and SDK debug logging is off. *Reason:* personal data stays out of logs by construction, not by care. So there is nothing to erase from logs.
- **D-31** Roles come from a server-side email→role allowlist (`config/roles.yaml`), and unknown emails get 403. The local OIDC provider (D-51) issues identities for the pre-seeded ceo, coach and member users. *Reason:* login is real OIDC, and authorisation stays in our code. → *Updated by D-73 (team members map to their own person) and D-77 (sessions re-check the role file).*
- **D-32** The frontend talks to a backend-for-frontend: Authlib authorization code + PKCE, server-side sessions, an HttpOnly SameSite=Lax cookie, and Origin + header checks on POST. Tokens never reach the browser. *Reason:* the smallest token attack surface. → *Updated by D-77 (per-request role re-check, idle timeout).*
- **D-33** CEO and coach have identical evidence access. Erasure is CLI-only, with no HTTP route. *Reason:* the PRD gives both the same jobs, and erasure is an operator action.
- **D-34** The source drawer is rebuilt from redacted spans and consent labels, never from raw file bytes. A survey drawer shows only the question and that one answer. *Reason:* the drawer must not bypass consent or anti-linkage.
- **D-35** Anti-linkage: span ids are opaque hashes, and survey answers expose no response id, row order or timestamp. *Reason:* otherwise one person's answers could be joined together, which defeats role-only quoting.
- **D-36** The team member's person comes from `FT_TEAM_MEMBER_PERSON_ID` (default: the first non-leadership person). *Reason:* the demo IdP users carry no person id, and this mapping is explicit. → *Superseded by D-73 (2026-12-15).*
- **D-37** Retrieved text is wrapped in `<untrusted_data nonce="…">` with one nonce per process. Cache keys exclude the nonce. *Reason:* a document can't fake the closing tag, and caching still works.
- **D-38** Injection-suspect spans are flagged and badged, never deleted. *Reason:* deleting them would hide evidence and invite suppression attacks.
- **D-39** Spend is capped at $2.00 per derive run and $0.25 per Ask answer, checked before every call. Ask is limited to 10 per minute per session and 500 characters. *Reason:* OWASP LLM06, plus a predictable demo bill. → *Ask limit updated by D-78 (per user and role; a timed-out Ask stops spending).*
- **D-40** Costs use `contracts.PRICES` (published rates as of 2026-11-03). A model we have no price for is costed at the top tier and flagged. *Reason:* the reported cost must never be an under-estimate.
- **D-41** Everything runs on the host via `uv` (and npm for the UI build): no Docker anywhere. *Reason:* one command on any laptop, no container runtime, and no issuer-hostname mismatch between browser and container (supersedes the earlier Dex-in-Docker plan, D-51).
- **D-42** Time to first finding is measured from ingest start to the first verified finding committed. *Reason:* that is the wait a coach actually feels. → *A re-derive no longer replaces it: D-84.*

### Evals, agents, delivery
- **D-43** Client data never enters the repo. Golden labels reference spans by id + sha256. Tests use synthetic fixtures. CI restores the pack from a secret. Hooks, pre-commit and CI scan for copied client text. *Reason:* "treat it as real client data". → *"CI restores the pack from a secret" was replaced by D-54; see D-79.*
- **D-44** A model drafts golden labels (`status: draft`). Only labels a human marks `human_verified` count, and judge agreement is measured only on those. *Reason:* checking a model judge against model labels proves nothing.
- **D-45** The eval gate fails CI on any threshold miss or any drop of more than 0.05 against the stored baseline. Every PR runs the offline tier (synthetic data, no API). The live tier runs on main and on demand. *Reason:* quality gates every merge, without paying for the API on every push. → *Live-tier schedule updated by D-79.*
- **D-46** Four Sonnet workers, each in its own git worktree with disjoint file ownership, are enforced by hooks and re-checked in CI. A read-only Opus reviewer audits each diff before merge. *Reason:* parallel speed without merge fights or self-review.
- **D-47** Workers never edit contracts, schema, dependencies or the harness. They raise a Contract Change Request instead. *Reason:* one owner per seam keeps parallel branches mergeable.
- **D-48** The OWASP mapping uses the 2026 LLM Top 10 names with the 2025 IDs alongside. *Reason:* the official list page still showed 2025 on 2026-12-14, and auditors may use either.
- **D-49** Depth option: **Observability** (a trace id per request, exact USD cost and latency per answer, and a paging rule: any render-time quote failure, Ask p95 > 20 s or errors > 5 % over 15 min, run cost > 2× baseline). Built only after all 7 Core items pass the end-to-end check. *Reason:* the PRD's hard bars are trust bars: a quote nobody said, an answer that hangs or a run that costs 10× are the failures that lose a coach first, and only telemetry shows them in production. Most of the plumbing (request ids, `llm_calls` cost, `ask_requests` latency) is already required by Core, so this depth item costs least for the most protection. The MCP server, EU deployment and a live connector are each a larger new surface with new auth and data-flow risk; they go on the roadmap.
- **D-50** North-star metric: the **unchecked carry rate**, the share of findings a coach takes into a client session without opening the sources that need no correction afterwards. *Reason:* it measures earned trust, which is the product.

## Changes after Phase 1 review (2026-12-14)
- **D-51** No Docker, no Dex. Real OIDC comes from a ~300-line local OpenID provider in `src/idp/` (discovery, JWKS, authorization code + PKCE S256, nonce, single-use 60 s codes, exact redirect URIs), started by `run.sh`. *Reason:* the PRD allows a local provider, and a container runtime is one more thing to break on the evaluator's machine. Production would swap in a managed IdP by changing `FT_OIDC_ISSUER`.
- **D-52** No hardcoded secrets: the IdP signing key is generated in memory per boot, run.sh generates the OIDC client secret and session secret per boot when unset, and the demo password is per boot unless `FT_IDP_DEMO_PASSWORD` pins it. Test-only values live in tests and `.env.example` comments. *Reason:* nothing secret in git, so gitleaks stays green, and a restart invalidates every session and token. → *Demo password updated by D-75 (one per account).*
- **D-53** `ANTHROPIC_API_KEY` is loaded only by `contracts.Settings` (pydantic-settings reads `.env`; real env vars win) and used only by `src/ai/client.py`. Shell scripts and agents never read `.env` (a bash hook blocks it). CI injects the GitHub secret. *Reason:* one audited path for the key; never printed or logged.
- **D-54** CI evals (offline and live) run on the committed synthetic messy pack `tests/packs/messy/`, with its own golden set. The Lumen pack and its golden set are used locally only. No client data is uploaded to GitHub in any form (secret, artifact, log). *Reason:* the PRD says treat the pack as real client data; a repository secret is still a copy of it outside our control.
- **D-55** The synthetic messy pack is orchestrator-owned and committed byte-for-byte (`tests/packs/** -text`), with planted traps listed in `tests/packs/messy.EXPECTED.md`. *Reason:* both the pipeline and evals workers depend on it in parallel, and "the second pack is messier" needs a reproducible stand-in.
- **D-56** Worker branches are `feat/pipeline`, `feat/ai-evals`, `feat/auth-api`, `feat/ui`. Workers may push only their own branch (never force) and may only run `gh pr create|view|checks|status|diff|list`; merging is the orchestrator's job. *Reason:* each worker opens its own PR, but nobody can merge their own work.
- **D-57** `feat/auth-api` stays open after review for a human code review; `feat/integration` (= `main` + `feat/auth-api`) carries the end-to-end test as a draft PR. *Reason:* the PRD asks for one agent PR reviewed as hard as a colleague's, and auth is where a miss costs most. → *Where the open PR's own changes land: D-81.*
- **D-58** The design handoff is `design/index.html` (the brief named `index_2.html`, which is not in the bundle). The UI follows its layout and flow, with data from the API only. *Reason:* the export holds a single page; it is the v2 described in `DESIGN.md`.
- **D-59** The IdP prints the per-boot demo password once to the run.sh terminal, never to a log or trace. *Reason:* the evaluator needs to log in; a terminal banner is not a log, and the value dies with the process. → *Updated by D-75 (one password per account).*
- **D-60** gitleaks runs with the default rules plus one allowlist (`.gitleaks.toml`): the Claude Design export's file-cache UUID, only under `design/`, only in its `data-key="…"` / `s.fileKey === '…'` shape. *Reason:* it is a loader key, not a credential, and a narrow allowlist beats editing a vendor export or skipping the scan.
- **D-61** Frontend dev dependencies beyond the SPEC's named stack (`@testing-library/*`, `jsdom`, `@types/*`) are accepted: test-only, exact-pinned, registry-only, no install scripts. *Reason:* component tests need a DOM; recorded so the supply-chain surface is a decision, not drift (PR #1 review).
- **D-62** `SourceLine` carries `sensitive` and `lang` (contracts 0.2.1). *Reason:* the PR #1 review found sensitive or non-English context turns in the source drawer would otherwise render uncollapsed and untagged.
- **D-63** `httpx2` is a direct dependency (CCR from PR #3). *Reason:* Authlib's Starlette client and the in-process OIDC test transport use it; it was only transitive (via the Anthropic SDK), so a resolver change could silently break login.
- **D-64** Erasure errs towards over-deleting: a raw record whose speaker hint matches the erased person's full name, comma-reversed name, or first or last name token is erased even when the token is ambiguous. *Reason:* D-26: losing another person's turn costs evidence; keeping the erased person's words breaks the PRD. Rows quarantined at ingest keep their person_id as the erasure seed, so people known only from rejected rows can still be erased.
- **D-65** Pack input caps: files over `MAX_PACK_FILE_BYTES` (20 MiB) are quarantined unread as `file.too_large`; JSON deeper than `MAX_JSON_DEPTH` is `json.invalid`; symlinks and paths resolving outside the pack are `file.unknown_kind` and never read. *Reason:* the pack is untrusted input (LLM05/LLM06), and a symlink could pull `.env` into the evidence.
- **D-66** Every text column that can reach the API or a model (question text, meeting and document titles, company name), not only spans, is phone-redacted at ingest. Titles and file names may still contain a person's name; that is accepted residual risk, as the titles are leadership-authored labels. *Reason:* D-19 says redacted text is the only text that leaves the pipeline.
- **D-13 (amended)** The leadership team match is an exact allowlist on `team_key` (leadership, leadership team, senior leadership, executive, executive team, management team, slt, c-suite, exec), not a substring search. *Reason:* "Account Management" is not leadership.
- **D-67** The source drawer serves a `survey_answer` span only if it was served as evidence: cited by a published finding, or returned in an Ask answer to the same session (server-side, per-session allowlist). Any other survey span id gets 404. Meeting and document spans stay openable. *Reason:* span ids are deterministic and guessable, so an unscoped drawer would let a CEO walk the survey row by row and link one person's answers (D-35). → *Fixed by D-74 (the allowlist lives in the database).*
- **D-68** Ask answers: a non-`answered` status never carries sentences; an `answered` result with no verified sentences becomes `insufficient_evidence`; within an answer a sensitive citation is never first. *Reason:* D-18 and D-21 apply to Ask as much as to Broken Links.
- **D-69** Client *identifiers* are client data too: person/response ids and dated meeting file names from the real pack never enter git. The Lumen golden set lives in `evals/golden/lumen/` (gitignored, local only); the leak scan (hooks, CI, guard) now also matches the real pack's person/response ids and dated file stems. *Reason:* PR #4 pushed lumen labels with real response ids and file names, including a health marker on one response; Phase 1 tests also used two real ids as examples. Both caught on review; branch-history purge of the PR is a human decision (force-push is denied by policy).

## D-70 · One precedence rule for commitment kinds
**Context.** The first live eval after the judge fix found 29 of 30 labelled leadership statements, but extraction F1 was 0.59 because kinds disagreed on 12 items. The six kinds overlap (a document line with a number is both strategy and target; "two roles are approved, offers go out this week" is both decision and commitment), and the labels and the prompt each resolved the overlap differently. A few real commitments were also missing from the draft labels.
**Decision.** SPEC §6.2 gets an ordered kind rule (first match wins). The extraction prompt states it in generic terms (no pack-specific phrases) and the golden labels are re-checked against it. The gate keeps strict span + kind matching; `extraction_f1_any_kind` is reported alongside it so detection and typing failures are told apart.
**Why not loosen the gate.** Kind drives which findings get built (targets vs survey scores, deferrals excluded). Matching on span only would hide a real typing error behind good detection.
**Amendment (owner rule).** The next live run passed extraction (F1 0.92, any-kind 1.0) but owner accuracy fell to 0.60: labels marked rules and decisions `named` after the speaker, the model marked them `unowned` because nobody was made responsible. SPEC §6.2 now says owner = accountable person, not speaker, and an owner confirmed in a later turn counts (that turn is cited). For the product the model's reading is the useful one: "a leader announced it but nobody owns it" is exactly the gap Broken Links should surface.
**Risk.** The messy pack is small, so tuning to it can overfit. Mitigation: the rule is written before re-labelling, labels stay `draft` until a human verifies them (Oleg, morning task 2), and the lumen set is the out-of-sample check.

## D-71 · Injection-suspect spans are not finding evidence
**Context.** The PR #4 re-review found that a survey answer tagged `injection_suspect` could become team evidence for a published finding. A probe passed only because the recorded run happened not to cite it.
**Decision.** Synthesis verification rejects `injection_suspect` spans on both sides, and a candidate left without a verified quote on a side is dropped as usual. Ask may still cite such a span (the person did write it), with `injection_suspect` set so the UI badge shows. The offline recording keeps a hand-authored candidate that cites one, so the probe fails if the rule regresses.
**Trade-off.** A genuine complaint that happens to contain instruction-like text is left out of Broken Links. That is the safer error: findings are what leadership acts on.

## D-72 · How the Observability item is built
**Context.** Core passed the end-to-end check on both packs (draft PR #5), so the depth item from D-49 was built on `feat/integration`. Trace ids, `X-Trace-Id` and the Ask footer (trace, cost, latency) already existed.
**Decision.** → *Updated by D-85 (the error rule covers every request) and D-86 (run cost per loaded record).*
- Contracts 0.3.0, additive only: `AskAnswer.price_known` (false when any call behind the answer had no price: the cost shown is a lower bound) and `RunMetricsOut.ask_answers / ask_p50_ms / ask_p95_ms` (nearest-rank, rate-limited requests excluded).
- A new telemetry table `quote_rejections` (counts only) so the alert can see render-time verification failures. It is created with `CREATE TABLE IF NOT EXISTS`, so existing databases gain it without a schema version bump.
- `src/ops/alerts.py` reads `ingest_runs`, `ask_requests` and `quote_rejections` only. Four rules in `ops/alerts.yaml`, 15-minute window. Run-cost baseline: $0.065, the derive-only cost of the synthetic pack (`ingest_runs.cost_usd`). A first draft used $0.13 from eval-gate runs, which include Ask calls; the end-to-end check showed the mismatch (it would only page at about 4× the real cost).
**Trade-offs.** One cost baseline for every pack: a much larger pack will page on cost until the baseline is re-measured for it. Low Ask volume makes the error-rate rule sensitive (1 error in 10 requests pages); that is acceptable for a pager that must catch "Ask is broken".

## Changes after the PR #3 human review (2026-12-15)

## D-73 · A team member's person comes from their own e-mail (replaces D-36)
**Context.** D-36 gave the one demo team-member login the person in `FT_TEAM_MEMBER_PERSON_ID`, or, when it was unset, the first non-leadership person. The PR #3 human review found three problems. The default showed a real employee's answers to whoever signed in as the demo member. One process-wide setting means every member login sees the same person, so two members would read each other's answers. And it cannot describe more than one team member. Round 3 removed the default (fail closed); round 4 removed the setting.
**Decision.** `config/roles.yaml` maps each team-member e-mail to that member's own `person_id`. No two entries may share a person, a member entry needs one and no other role may have one; a role file that breaks these rules stops start-up. A member whose person is not in the loaded pack gets no session (503 `team_member_unavailable`), never someone else's answers. `FT_TEAM_MEMBER_PERSON_ID` is gone (contracts 0.4.0). The committed file names only synthetic messy-pack ids; for a real pack, `FT_ROLE_MAP` points at a file outside the repository (D-69). → *Updated by D-80: the committed default maps no team members.*
**Trade-off.** Every member must be mapped before they can sign in. An unmapped member sees nothing, which is the safe failure.

## D-74 · The source-drawer allowlist lives in the database (fixes D-67)
**Context.** D-67's rule is right, but its per-session allowlist lived in process memory. It was lost on restart, not shared between server processes (a valid citation could 404 on another one), not cleared on logout and unbounded in size.
**Decision.** Table `session_spans (session_hash, span_id)` (schema 2) holds one row per span an Ask answer cited to this session, written only through `v_spans_safe`. Rows go with the session (logout, expiry) and with the span (erasure) by foreign-key cascade, and a trigger ignores inserts past 2,000 rows per session. The drawer serves a survey span only if a published finding cites it or this session has the row. Which spans may open is unchanged from D-67.

## D-75 · One password per demo account (updates D-52 and D-59)
**Context.** One shared per-boot password meant anyone handed the team-member login could also sign in as the CEO.
**Decision.** The demo accounts are ceo, coach, member1 and member2, and each has its own password: `FT_IDP_PASSWORD_CEO`, `_COACH`, `_MEMBER1`, `_MEMBER2`, or a fresh random one per boot when unset. A generated password is printed once in the run.sh terminal (D-59); a pinned one is never printed; none is logged. Passwords are compared with `hmac.compare_digest`. `FT_IDP_DEMO_PASSWORD` is gone.

## D-76 · Login throttling per client, never a global lockout
**Context.** The local IdP locked an account for everyone after 5 failed sign-ins a minute, plus a global ceiling. Anyone could lock the CEO out by typing wrong passwords, and enough failures locked out every account (PR #3 review, critical).
**Decision.** Failures count per (client address, account): 5 in a minute locks that pair, for 30 s doubling up to 5 min. There is also a ceiling per client address (30 a minute, 60 s lock). Nothing is global and nothing is per account alone, so a flood from one address locks only that address. The app's `/auth/login` and `/auth/callback` are limited to 30 a minute per client. `X-Forwarded-For` is ignored unless `FT_TRUST_FORWARDED_FOR` is set (any client can send the header). → *Updated by D-80 (last `X-Forwarded-For` entry, global backstop restored).*
**Trade-off.** An attacker with many addresses gets 5 guesses per address per minute per account. Acceptable for the demo IdP: the generated passwords are random 96-bit values per boot, and production uses a managed provider (D-51).

## D-77 · Sessions follow access changes (updates D-31 and D-32)
**Context.** A role was fixed at login for the whole 8-hour session. Removing an e-mail from the role file needed a restart and still left live sessions working, and there was no idle timeout.
**Decision.** The role file is re-read when it changes (a malformed edit keeps the last good map and logs only the error class). Every request re-checks the session's role and person against the current file; on a mismatch or removal the session is deleted and the request gets 401. Sessions end after 30 minutes idle (`FT_SESSION_IDLE_MINUTES`; the last-seen time is written at most once a minute) or 8 hours in total. For the re-check the session stores an HMAC of the e-mail keyed with `FT_SESSION_SECRET` (schema 2), never the e-mail itself. → *Updated by D-80 (a role file that fails to load closes every session; session secret required; idle minimum 5 min).* → *Reload made fail-closed on every error and race-free by D-82.*
**Note.** run.sh sets `FT_SESSION_SECRET` per boot. Several server processes must share it, or each one rejects the others' sessions.

## D-78 · Ask limits follow the user, and a timed-out Ask stops spending (updates D-39)
**Context.** D-39 limited Ask per session, so signing in again reset the limit; round 3 keyed it on role, so all CEOs shared one limit. A timed-out Ask returned to the user, but its thread kept calling the model and its slot was freed, so more engines ran than the cap allowed.
**Decision.** Ask is limited to 10 a minute per user and role (e-mail HMAC + role). There are 4 engine slots, and a slot is freed only when its engine thread really ends; a fifth concurrent Ask gets 503 `busy` with `Retry-After`. When the API gives up on a request (timeout or error) it sets a cancel signal, and the engine makes no further model call or tool step (`AskEngine.answer(cancel=…)`, contracts 0.4.0). A model call already in flight still finishes and is billed. The spend caps in D-39 are unchanged. → *Updated by D-80 (cancel set in `finally`, slot tickets).*
**Limit.** The Ask limiter and engine slots are per process (in memory). With several processes the limits apply to each one.

## D-79 · CI, the pack and the live tier today (updates D-43 and D-45)
**Context.** Two older lines no longer describe CI. D-43 says "CI restores the pack from a secret"; D-54 replaced that, and no client data reaches GitHub in any form. D-45 says the live tier "runs on main and on demand"; it now runs on more than that.
**Decision.** CI runs only on the committed synthetic messy pack (D-54). The live gate runs on every push to main and on every pull request from this repository when the `ANTHROPIC_API_KEY` secret is set (pull requests from forks never get the secret), with a $1.00 run budget. A prompt or model change is exactly what a pull request changes, so live quality gates the merge instead of being found after it. A run on the synthetic pack costs about $0.11.

## D-80 · Fail closed by default (PR #3 human review, round 5)
**Context.** Oleg's second review of round 4 found defaults that failed open or could fail in production.
- **Role files (updates D-73).** The committed `config/roles.yaml` mapped the demo members to person ids, and it is the default role file. On a real pack with the same ids, a demo login would have opened a real employee's answers: the risk D-36 was replaced to remove.
- **Upgrades (updates D-29).** Schema 2 could only be reached with `--rebuild`, which re-ingests the pack and brings erased people back.
- **Role reload (updates D-77).** A role file that stopped parsing kept the last good map, so a user just removed kept access.
- **Throttling behind a proxy (updates D-76).** The leftmost `X-Forwarded-For` entry, which the client writes, was trusted, and the IdP had no global ceiling left.
- **Sessions and Ask (updates D-77, D-78).** Each process made its own session key when none was set, so sessions failed on every other process. The idle limit could be shorter than the one-minute refresh of the last-seen time. A cancelled request could skip setting the cancel signal or leak an engine slot.
**Decision.** → *Updated by D-82 (reload fails closed on any error; the app itself enforces the demo-file rule).*
- `config/roles.yaml` maps no team members. `config/roles.demo.yaml` maps the demo members to synthetic people, and `run.sh` uses it only for `tests/packs/messy` and refuses it for any other pack. Member logins on another pack need a role file outside the repository.
- `contracts.open_db` upgrades a schema-1 database in place, in one transaction: it drops the disposable sessions table, applies the schema and bumps the version. An unknown version is refused before anything is written.
- A role file that fails to load becomes an empty map: every session gets 401 and every login 403 until the file is fixed.
- Only the last `X-Forwarded-For` entry is trusted, and only with `FT_TRUST_FORWARDED_FOR`. The IdP's global ceiling of 300 failures a minute is back as a backstop.
- The app refuses to start without `FT_SESSION_SECRET`, and one worker process is the supported deployment. The idle limit is at least 5 minutes. The Ask cancel signal is set in `finally`, and a slot ticket is released exactly once.
- `request_traces` keeps 30 days. The quarantine view shows a folder and an opaque file number, never a file name.
**Trade-off.** Member logins now need deliberate setup on any real pack, and a broken role file locks everyone out until it is fixed. Both failures are visible and safe.

## D-81 · Changes an open PR needs land on feat/integration, not main (updates D-57)
**Context.** During review rounds 4 and 5 of PR #3, the contract and schema changes the auth worker requested were committed to `main`, along with the worker fixes that PR needed (#6, #7). The worker branch picked them up by merging `main`. That left `main` with contracts for code Oleg had not approved (schema 2, per-account passwords, `session_spans`, the in-place migration). If PR #3 were rejected, `main` would keep a schema and settings that nothing uses.
**Decision (Oleg, 2026-12-15).**
- `main` holds approved work: the app without the open auth PR.
- `feat/integration` = `main` + the open PR. It is the only branch where the full app runs, and it merges into `main` only after the PR is approved.
- From now on, contract and schema changes, and other changes requested because of an open PR, land on `feat/integration`.
- Work that does not depend on the open PR may still go straight to `main`.
- What already landed on `main` stays: it is tested and green, and rewriting history needs a force push, which is denied.

## D-82 · The role file fails closed on every error, and the app enforces the demo-file rule (updates D-77, D-80)
**Context.** Oleg's review of round 5 found two gaps in D-80.
- A role file re-saved in another encoding raised an error that the reload didn't catch, and every later request used the old map, so a removed user kept access.
- The demo-file rule lived only in `run.sh`, so `FT_ROLE_MAP` set in `.env`, or uvicorn started directly, loaded the demo person ids on any pack.

The first fix for the reload then emptied the map before loading. A request on another thread during an ordinary edit could see no users and lose its session (orchestrator review).
**Decision.**
- **Reload.** It loads first and publishes after, inside the lock. Any exception publishes an empty map and logs only the error class. A reader during a reload sees the old map or the new one, never an empty or half-loaded one.
- **Demo-file check.** `create_app` refuses to start when the role file is the demo file, by name or by resolved path, unless the database's stored pack path hash equals the pipeline's hash of `tests/packs/messy`. The check in `run.sh` stays as the earlier, friendlier error.
**Limit.** The check compares the pack's location, not its content: a different pack placed at `tests/packs/messy` itself would pass.
**Branch (D-81).** This decision is recorded on `feat/integration`, because its code is in the open PR #3.

## D-83 · Known gaps after the integration bug hunt and PRD review (2026-12-15)
**Context.** Before the submission, a read-only bug hunt and a PRD compliance review ran on `feat/integration`. Gaps in the 7 core items with a code fix went to `fix/int-*` branches (D-84). The gaps below are recorded, not fixed: each needs a person, or falls outside the 7 core items.
**Need a person (core items).**
- **Evals (Core 6).** Every golden label is still `draft`, and `evals/golden/messy/judge.yaml` has no items, so the gate reports judge agreement and κ as skipped. Measuring them needs human labels of judge verdicts, passing and failing ones. Once those exist, agreement and κ should move out of the gate's optional list. Until then, SPEC §14 E3 is not met. → labels verified and judge agreement measured: D-91.
- **Design (Core 7).** No one outside the team has used the UI for five minutes yet. `DESIGN.md` records only an internal critique.
**Hand-in files.** `PLAN.md` and `AGENT_LOG.md` are still templates, and the README has no "what works / what does not / what we would not trust yet" section.
**Messy data not handled yet (beyond the D-84 fixes).**
- Numeric meeting dates are not parsed, and without a dated file name the meeting is quarantined.
- Meeting header keys other than `MEETING` are not accepted.
- A capitalised `Meetings/` folder, Markdown meeting notes, subfolders of `docs/`, and `.pdf` or `.docx` documents are classed `file.unknown_kind`.
- Nothing stops derive when one side has no spans: Broken Links is then empty, with no message.
- External-document detection uses the file name and the first lines. A vendor document without those cues would count as leadership evidence.
- Derive batches answers by count, not size. One very large answer or document can exceed a call's context, and that content is then lost to an error.
**Operations.**
- A second pack on an existing database stops `run.sh` (exit 2). `--rebuild` is required.
- Time to first finding equals the derive wall time, because findings are published together at the end.
- Owner accuracy and topic recall@5 sit near their floors and vary between runs (EVALS.md).
- Erasure leaves other people's free-text mentions of the erased person (TASKS.md item 5, policy open).
- Old remote branches and PR refs may still hold real-pack identifiers (TASKS.md item 4, needs a human decision).

## D-84 · Fixes from the integration bug hunt and PRD review (updates D-42)
**Context.** The gaps in the 7 core items that had a code fix (D-83 lists the rest) were fixed on `fix/int-*` branches, each with a proving test, and merged into `feat/integration` (PRs #8–#12).
**Decision.**
- **Run measurements (ai-evals).** `ingest_runs` keeps the cost, calls, tokens, wall time and time to first finding of the run's first complete derive. A complete derive is one that succeeded, or was later marked stale by an erasure, and published a finding. A re-derive at boot or after an erasure updates only `derive_status`, and every call is still logged in `llm_calls`. A failed or partial first derive stays open, and the next derive completes it, measured from ingest start.
- **Erasure (ai-evals, pipeline).**
  - The extract prompt names the meeting's participants, so each participant is now a lineage input of that call. Erasing an attendee who never spoke removes the call's cache row.
  - A person id written in another case resolves to the `people.csv` spelling. This covers loaded rows, quarantined rows and manager cells, so erasure reaches them all.
- **Messy exports (pipeline).**
  - CSV files fall back from UTF-8 to UTF-16 (with a BOM) and then to Windows-1252, with a warning each time.
  - The delimiter is detected (`,` `;` tab) and an Excel `sep=` line is honoured. Header names are normalised, then matched exactly.
  - One unterminated quote costs one row, not the file. → *Holds in every case since D-87.*
  - Scores like `7.0` and `7/10` are accepted.
  - A missing questions file is reported, and a run with answers but none loaded is `partial`.
  - 12-hour turn times, `Name (Role):` speaker labels and three more meeting date formats are accepted.
- **Derive CLI (ai-evals).** An unexpected error prints its type only, never its text, and exits 1.
- **Harness (orchestrator).** `run.sh` passes the absolute pack path to ingest. The subagent gate diffs `fix/int-*` branches against `feat/integration`. A harness test that ran git under the pre-push hook's `GIT_DIR` changed the real repository's config; it now clears `GIT_*` first.
**Limit.** A re-derive that fails after a measured run sets `failed`, so the next derive re-measures that run. This is rare, since re-derives replay from the cache. A score that is not a whole number from 1 to 10 still rejects its row, because the schema needs a score. → *Fixed by D-87.*

## D-85 · Observability: the error rule covers every request (updates D-72)
**Context.** The PRD's paging rule says "errors over 5% in 15 minutes". D-72 measured errors on Ask requests only.
**Decision.** A new rule, `error_rate`, pages when more than 5% of all HTTP requests in the window ended in a server error (5xx). It reads `request_traces`, which holds route templates and status codes only. Refusals (4xx) are the server working, so they do not count. The Ask error rule stays alongside it. The other parts of the item were already in place from D-72:
- a trace id on every request (`X-Trace-Id`, `request_traces`);
- the exact USD cost and latency of every answer, with a flag when a price is unknown;
- a page on any render-time quote failure, an Ask p95 over 20 s, and a run cost over twice the baseline.
**Status.** Observability is complete as specified. The run-cost baseline is still the synthetic pack's, so a larger pack can page on cost until its own baseline is measured (D-72).

## D-86 · The run-cost alert compares cost per loaded record (updates D-72)
**Context.** Oleg's review of PR #5 asked whether the run-cost rule should page on every check for any pack that costs more than twice the synthetic pack's derive. D-72 accepted that trade-off. It is not what the rule is for: a larger company costs more because it has more evidence, not because something broke.
**Decision.** The rule compares the latest run's cost per loaded record (`ingest_runs.cost_usd / records_loaded`) with the baseline's (`ops.run_cost_usd / ops.run_records` in `evals/baseline.json`: $0.065 over 207 records of the synthetic pack). It pages above 2×. A runaway loop, retries or a price change still raise the cost per record; a bigger pack does not. A baseline without `run_records` falls back to the plain cost ratio.
**Trade-off.** Records are a rough measure of size: a pack of few but very long documents costs more per record and could page. The real-pack run on 2026-12-15 measured 0.57× by this rule (1.61× by the old one).

## D-87 · Fixes from Oleg's review of PR #5 (updates D-84, D-86)
**Context.** Oleg reviewed `feat/integration` at 9888b96 and asked for changes. There was one blocker and two regressions, all in the D-84 CSV changes, plus a gap D-84 claimed to close and two questions. Each fix has a test that fails without it (PRs #14–#16). The run-cost question is answered by D-86 (#15).
**Decision.**
- **Erasure never re-parses into a crash.** Stored rows are re-read in isolating mode and malformed ones are skipped. A malformed row is still removed through its erasure subject.
- **Header width.** The width used to spot stray quotes comes from the first record that is neither blank nor a `sep=` line. Multi-line answers after a leading blank line load again.
- **Damaged UTF-8 is rejected.** The Windows-1252 fallback applies only when the file holds no valid UTF-8 multi-byte sequence. Otherwise `file.encoding` rejects it, as before D-84.
- **No silent merge.** A multi-line record is also split when one of its later lines is a whole record of the header's width on its own. The stray-quote line is quarantined, and the row it swallowed loads with its own person.
- **Run measurements.** A run is measured once a derive has succeeded: only a succeeded derive writes `first_finding_ms`, and a later failure cannot undo it. A run completed after a failed or partial derive is measured as the ingest's duration plus the completing derive's own time, so idle time between attempts is never counted.
**Limits.**
- A genuine multi-line answer whose continuation line has exactly the header's number of fields is quarantined: loud, never merged.
- A Windows-1252 file whose bytes happen to form a UTF-8 sequence is rejected. → *Relaxed by D-88.*
- A first derive that ends `partial` gets its time to first finding from the derive that completes it. If that derive mostly replays the cache, the figure is lower than the real wait. → *Replaced by D-88.*

## D-88 · Follow-ups from Oleg's approval of PR #5 (updates D-87)
**Context.** Oleg approved PR #5 at 3dce9fe and merged it into `main`. He left three non-blocking items, fixed in PRs #17 and #18, each with a test that fails without the fix.
**Decision.**
- **Erasure reaches malformed rows (privacy).** When an erased person's id sits in another person's malformed people row, it is now blanked. The row's cell offsets cannot be trusted, so every cell equal to the id is blanked; normal rows keep the exact cell edit.
- **A more forgiving Windows-1252 fallback.** A file is refused as damaged UTF-8 only when at least half of its bytes ≥ 0x80 form valid UTF-8 sequences. A cp1252 file with an accidental pair (`ß` before a closing curly quote) now loads, with a warning. A UTF-8 file with a stray byte is still rejected.
- **Partial runs are measured.** A derive that ends `partial` and published a finding records the run's measurements: the company did get its first verified finding then (D-42). A failed derive never records them. Measured still means `first_finding_ms` is set, and no later derive overwrites it.
**Limits.**
- A UTF-8 file in which more than half of the high bytes are damaged is read as cp1252, with a warning.
- In a malformed row, a free-text cell that is exactly the erased id is blanked too.

## D-89 · Known gaps from the PRD compliance re-review (updates D-83)
**Context.** A second read-only PRD compliance review ran on `feat/integration` at b386e3f, with 43 synthetic stress variants and 170 erasure runs. The gaps in core items went to the pipeline worker (D-90). Core 6 (human judge labels) and Core 7 (an outside tester) still need a person; Oleg is labelling. The rest are recorded here, not fixed.
**Known gaps.**
- Meetings and documents are strict UTF-8 only. A cp1252 or UTF-16 meeting file is rejected whole, unlike the CSVs.
- One damaged UTF-8 byte rejects the whole answers file, so the run fails. This is loud, and deliberate (D-87, D-88).
- `question_id` case is not normalised: an answer to `q-1` for a question `Q-1` is rejected.
- At ingest, a manager id written in another case is dropped as an unknown manager. Erasure already handles that case.
- Meeting dates in words with an ordinal, or with a time, are rejected when the file name has no date.
- A decimal-comma score (`9,0`) is rejected.
- A run completed after a failed derive counts the failed attempt's cost but not its time.

## D-90 · Core gaps from the PRD compliance re-review (updates D-10, D-89)
**Context.** The re-review (D-89) found five gaps in Core 1 and Core 5. In three of them, erasure verification passed while a person's own words stayed in `raw_records`. All five are fixed in PR #19, each with a test that fails without the fix.
**Decision.**
- **Erasure finds the name in a malformed own row.** When a person's own people row is malformed, erasure takes their name from the row's naive split. The speaker and attendee scrubs then run.
- **Turn-like lines are never credited to the previous speaker** (updates D-10). A line that starts like a turn but is not one (`09:03 Name:`, `(09:04) Name:`, `[09:06] Name -`) is quarantined with the name as its erasure hint.
- **Lines after an uncredited turn follow it.** They carry that turn's name hint, so erasing the person removes them.
- **A renamed answer text column is loud.** An answers file with no `answer_text` column but with unknown columns raises a `csv.missing_column` warning, and the run is `partial`.
- **Junk above a CSV header is skipped.** Whitespace-only and delimiter-only lines above the header count as structure.
**Limits.**
- A turn-like line is quarantined, not resolved as a turn, so its words are not evidence.
- A genuine continuation line that starts with a time and a short phrase ending in `:` is quarantined: loud, never misattributed.
- A title line above a header still fails that file.

## D-91 · Golden labels verified, judge agreement measured (updates D-83)
**Context.** Oleg verified the synthetic golden labels in `evals/golden/messy/` (extraction, Broken Links, Ask, probes) and gave judge verdicts. For the verdicts he checked all six judged findings of a fresh messy run (judge v2 passed 6 of 6), with the quotes and both summaries side by side.
**Decision.**
- `judge.yaml` holds 5 verdicts, one per golden link (BL1…BL5), all `pass`. A verdict judges the highest-ranked finding that matches its link. The overtime finding shares BL2 with the hires finding, so it has no verdict of its own.
- Two earlier verdicts were entered against placeholder ids without the candidate content. They were dropped, not mapped to links.
- Two extraction labels moved from `strategy` to `target`. The recorded model output still says `strategy`, so offline strict-kind F1 is 0.94 (any-kind 1.0). The offline baseline was re-taken with `python -m evals.gate --offline --update-baseline`, because the ground truth changed, not the model. The baseline now also holds judge agreement 1.0 and κ 1.0.
- One leadership turn in the operations review (routing on track, training soon) stays a negative for now. Oleg judged it a leadership statement, but it has no item label yet: open labelling question.
**Limits.**
- All 5 verdicts are passes, so the set holds no failure the judge should catch. κ = 1.0 here only means "no disagreement", not that the judge can tell pass from fail.
- On BL3, Oleg noted the training finding's leadership summary states as done ("circulated and reviewed") what the quote only promises. He passed it, because it describes the promise.
- Judge agreement and κ remain in the gate's OPTIONAL set: a run with no verified matches still skips them instead of failing. Making them required is follow-up work for the ai-evals owner.
- The real-pack labels are local only (D-69) and still drafts.
