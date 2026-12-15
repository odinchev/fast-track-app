-- =============================================================================
-- Fast Track evidence layer: SQLite schema, contract v1.
--
-- Owner: orchestrator. Workers read it and never edit it; changes go through a
-- Contract Change Request (SPEC.md §16) plus a SCHEMA_VERSION bump in
-- src/contracts.py.
--
-- Zones: raw (exact records as received) -> clean (typed, validated) -> spans
-- (quotable units, phone-redacted) -> derived (LLM outputs); plus lineage,
-- telemetry, audit and sessions. Every non-raw row is reachable from
-- raw_records through lineage_edges; erasure deletes a person's descendant
-- closure (SPEC.md §12).
--
-- Connection contract (src/contracts.py CONNECTION_PRAGMAS, on EVERY connection):
--   foreign_keys=ON  secure_delete=ON  busy_timeout=5000  trusted_schema=OFF
--   file databases additionally: journal_mode=WAL  synchronous=NORMAL
-- Requires SQLite >= 3.44 (FTS5 'secure-delete'). Every statement is idempotent.
--
-- Writer rules (checked in review and by tests/test_harness.py):
--   * Never INSERT OR REPLACE into entity tables: REPLACE deletes rows without
--     firing the lineage triggers. Use INSERT ... ON CONFLICT DO UPDATE.
--   * src/api and src/ai read customer text ONLY through the v_* views.
--     raw_records.raw_text and people.full_name are pipeline/erasure-only.
--   * Offsets (char_start/char_end, quote_start/quote_end) are Python str
--     indices (Unicode code points), never bytes.
-- =============================================================================

PRAGMA foreign_keys = ON;

CREATE TABLE IF NOT EXISTS schema_meta (
  key   TEXT PRIMARY KEY,
  value TEXT NOT NULL
) STRICT;
INSERT INTO schema_meta (key, value) VALUES ('schema_version', '2')
  ON CONFLICT (key) DO NOTHING;

-- ============================================================ ops / telemetry
-- Telemetry tables hold NO customer text and NO person identifiers (SPEC §11).

CREATE TABLE IF NOT EXISTS ingest_runs (
  run_id              TEXT PRIMARY KEY,               -- uuid4 hex
  pack_label          TEXT NOT NULL,                  -- pack directory name only, never a path
  started_at          TEXT NOT NULL,                  -- ISO-8601 UTC; t0 for time-to-first-finding
  finished_at         TEXT,
  status              TEXT NOT NULL CHECK (status IN ('running','succeeded','partial','failed')),
  files_seen          INTEGER NOT NULL DEFAULT 0,
  records_loaded      INTEGER NOT NULL DEFAULT 0,
  records_quarantined INTEGER NOT NULL DEFAULT 0,
  derive_status       TEXT NOT NULL DEFAULT 'pending'
                      CHECK (derive_status IN ('pending','running','succeeded','partial','failed','stale')),
  llm_calls           INTEGER NOT NULL DEFAULT 0,
  input_tokens        INTEGER NOT NULL DEFAULT 0,
  output_tokens       INTEGER NOT NULL DEFAULT 0,
  cache_write_tokens  INTEGER NOT NULL DEFAULT 0,
  cache_read_tokens   INTEGER NOT NULL DEFAULT 0,
  cost_usd            REAL    NOT NULL DEFAULT 0,
  wall_ms             INTEGER,                        -- ingest start -> derive end
  first_finding_ms    INTEGER                         -- ingest start -> first verified finding committed
) STRICT;

CREATE TABLE IF NOT EXISTS llm_calls (
  call_id            TEXT PRIMARY KEY,                -- uuid4 hex
  run_id             TEXT REFERENCES ingest_runs (run_id) ON DELETE SET NULL,
  request_id         TEXT,                            -- ask_requests.request_id for Ask steps
  purpose            TEXT NOT NULL
                     CHECK (purpose IN ('extract','analyze_answers','synthesize','judge','ask_step')),
  model              TEXT NOT NULL,                   -- model that actually served (after any fallback)
  step               INTEGER CHECK (step IS NULL OR step BETWEEN 1 AND 4),
  input_tokens       INTEGER NOT NULL DEFAULT 0,
  output_tokens      INTEGER NOT NULL DEFAULT 0,
  cache_write_tokens INTEGER NOT NULL DEFAULT 0,
  cache_read_tokens  INTEGER NOT NULL DEFAULT 0,
  cost_usd           REAL    NOT NULL DEFAULT 0,      -- contracts.cost_usd(model, usage)
  price_known        INTEGER NOT NULL DEFAULT 1 CHECK (price_known IN (0,1)),
  latency_ms         INTEGER NOT NULL,
  served_from_cache  INTEGER NOT NULL DEFAULT 0 CHECK (served_from_cache IN (0,1)),  -- llm_cache hit, no API call
  status             TEXT NOT NULL
                     CHECK (status IN ('ok','refusal','max_tokens','error','budget_exceeded','invalid_output')),
  created_at         TEXT NOT NULL
) STRICT;
CREATE INDEX IF NOT EXISTS ix_llm_calls_run     ON llm_calls (run_id);
CREATE INDEX IF NOT EXISTS ix_llm_calls_request ON llm_calls (request_id);

CREATE TABLE IF NOT EXISTS ask_requests (             -- no question text, no user identity
  request_id     TEXT PRIMARY KEY,
  asked_at       TEXT NOT NULL,
  role           TEXT NOT NULL CHECK (role IN ('ceo','coach')),
  question_chars INTEGER NOT NULL,
  status         TEXT NOT NULL
                 CHECK (status IN ('answered','insufficient_evidence','refused','error','rate_limited')),
  steps          INTEGER NOT NULL DEFAULT 0,
  citations      INTEGER NOT NULL DEFAULT 0,
  dropped_claims INTEGER NOT NULL DEFAULT 0,            -- sentences removed by quote verification
  cost_usd       REAL    NOT NULL DEFAULT 0,
  latency_ms     INTEGER NOT NULL DEFAULT 0,
  ttft_ms        INTEGER,
  cached         INTEGER NOT NULL DEFAULT 0 CHECK (cached IN (0,1))
) STRICT;

CREATE TABLE IF NOT EXISTS request_traces (           -- one row per HTTP request; route TEMPLATE only
  request_id  TEXT PRIMARY KEY,
  started_at  TEXT NOT NULL,
  method      TEXT NOT NULL,
  route       TEXT NOT NULL,                            -- e.g. /api/spans/{span_id}/source
  status_code INTEGER NOT NULL,
  role        TEXT CHECK (role IS NULL OR role IN ('ceo','coach','team_member')),
  latency_ms  INTEGER NOT NULL
) STRICT;

CREATE TABLE IF NOT EXISTS quote_rejections (          -- render-time quote verification failures (SPEC §19)
  request_id  TEXT NOT NULL,                            -- request_traces.request_id; counts only, no text
  rejected_at TEXT NOT NULL,
  route       TEXT NOT NULL,
  count       INTEGER NOT NULL CHECK (count > 0)
) STRICT;
CREATE INDEX IF NOT EXISTS ix_quote_rejections_at ON quote_rejections (rejected_at);

-- ============================================================ raw zone

CREATE TABLE IF NOT EXISTS raw_files (
  file_id        TEXT PRIMARY KEY,                      -- 'F-' || sha256(rel_path)[:12]
  run_id         TEXT NOT NULL REFERENCES ingest_runs (run_id),
  rel_path       TEXT NOT NULL,                         -- POSIX path relative to the pack root
  kind           TEXT NOT NULL
                 CHECK (kind IN ('company','people','survey_questions','survey_answers','meeting','doc','unknown')),
  sha256         TEXT,                                  -- of the bytes as received; NULLed when erasure edits the file's records
  byte_size      INTEGER NOT NULL,
  had_bom        INTEGER NOT NULL CHECK (had_bom IN (0,1)),
  newline        TEXT NOT NULL CHECK (newline IN ('lf','crlf','cr','mixed','none')),
  status         TEXT NOT NULL CHECK (status IN ('loaded','partial','quarantined')),
  erased_records INTEGER NOT NULL DEFAULT 0,
  received_at    TEXT NOT NULL,
  UNIQUE (run_id, rel_path)
) STRICT;

-- One row per record: CSV row (may span lines), physical line (meetings, docs)
-- or JSON item (company.json). raw_text is the exact decoded text of the record
-- with the line terminator removed and nothing else changed.
CREATE TABLE IF NOT EXISTS raw_records (
  record_id         TEXT PRIMARY KEY,                   -- file_id || ':' || ordinal
  file_id           TEXT NOT NULL REFERENCES raw_files (file_id) ON DELETE CASCADE,
  ordinal           INTEGER NOT NULL,                   -- 1-based record number within the file
  locator           TEXT NOT NULL,                      -- 'line:7' | 'row:12' | 'json:/strategy/0'
  line_start        INTEGER,                            -- 1-based physical lines covered
  line_end          INTEGER,
  raw_text          TEXT NOT NULL,                      -- PIPELINE/ERASURE ONLY
  record_kind       TEXT NOT NULL
                    CHECK (record_kind IN ('csv_header','csv_row','meeting_header','meeting_turn',
                                           'meeting_continuation','meeting_other','doc_line',
                                           'json_item','blank')),
  subject_person_id TEXT,                               -- whose data this is (respondent, speaker,
                                                        -- people row); erasure seed. Not an FK.
  subject_hint      TEXT,                               -- unresolved name text of a quarantined
                                                        -- speaker or attendee; erasure matching only
  status            TEXT NOT NULL CHECK (status IN ('loaded','quarantined','structural')),
  UNIQUE (file_id, ordinal)
) STRICT;
CREATE INDEX IF NOT EXISTS ix_raw_records_subject ON raw_records (subject_person_id);

CREATE TABLE IF NOT EXISTS quarantine (
  issue_id    INTEGER PRIMARY KEY,
  run_id      TEXT NOT NULL REFERENCES ingest_runs (run_id),
  file_id     TEXT REFERENCES raw_files (file_id) ON DELETE CASCADE,
  record_id   TEXT REFERENCES raw_records (record_id) ON DELETE CASCADE,
  rel_path    TEXT NOT NULL,
  locator     TEXT,
  rule        TEXT NOT NULL,                            -- contracts.QuarantineRule value
  disposition TEXT NOT NULL CHECK (disposition IN ('rejected','repaired','warned')),
  reason      TEXT NOT NULL,                            -- MUST NOT contain names or free-text values
  created_at  TEXT NOT NULL
) STRICT;
CREATE INDEX IF NOT EXISTS ix_quarantine_record ON quarantine (record_id);

-- ============================================================ clean zone

CREATE TABLE IF NOT EXISTS company (
  company_id TEXT PRIMARY KEY CHECK (company_id = 'company'),
  name       TEXT NOT NULL,
  record_id  TEXT REFERENCES raw_records (record_id) ON DELETE SET NULL
) STRICT;

CREATE TABLE IF NOT EXISTS people (
  person_id            TEXT PRIMARY KEY,
  full_name            TEXT NOT NULL,                   -- PIPELINE/ERASURE ONLY; others use v_people_safe
  role                 TEXT NOT NULL,
  role_key             TEXT NOT NULL,                   -- casefolded, whitespace-collapsed role
  team                 TEXT,                            -- NULL when absent
  team_key             TEXT,
  manager_id           TEXT REFERENCES people (person_id) ON DELETE SET NULL DEFERRABLE INITIALLY DEFERRED,
  consent_named_quotes INTEGER NOT NULL CHECK (consent_named_quotes IN (0,1)),
  is_leadership        INTEGER NOT NULL CHECK (is_leadership IN (0,1)),
  record_id            TEXT NOT NULL REFERENCES raw_records (record_id) ON DELETE CASCADE
) STRICT;
CREATE INDEX IF NOT EXISTS ix_people_role_key ON people (role_key);
CREATE INDEX IF NOT EXISTS ix_people_team_key ON people (team_key);

CREATE TABLE IF NOT EXISTS survey_questions (
  question_id TEXT PRIMARY KEY,
  text        TEXT NOT NULL,
  topic       TEXT NOT NULL,                            -- slug: [a-z0-9_-]+
  record_id   TEXT REFERENCES raw_records (record_id) ON DELETE SET NULL
) STRICT;

CREATE TABLE IF NOT EXISTS survey_responses (
  response_id  TEXT PRIMARY KEY,
  person_id    TEXT NOT NULL REFERENCES people (person_id) ON DELETE CASCADE,
  question_id  TEXT NOT NULL REFERENCES survey_questions (question_id),
  score        INTEGER NOT NULL CHECK (score BETWEEN 1 AND 10),
  has_text     INTEGER NOT NULL CHECK (has_text IN (0,1)), -- the text itself lives in spans
  submitted_at TEXT,                                    -- ISO-8601 as given; NULL if repaired
  record_id    TEXT NOT NULL REFERENCES raw_records (record_id) ON DELETE CASCADE,
  UNIQUE (person_id, question_id)
) STRICT;
CREATE INDEX IF NOT EXISTS ix_survey_responses_question ON survey_responses (question_id);

CREATE TABLE IF NOT EXISTS meetings (
  meeting_id       TEXT PRIMARY KEY,                    -- slug of the file stem
  file_id          TEXT NOT NULL REFERENCES raw_files (file_id) ON DELETE CASCADE,
  title            TEXT NOT NULL,
  meeting_date     TEXT NOT NULL,                       -- YYYY-MM-DD
  header_record_id TEXT REFERENCES raw_records (record_id) ON DELETE SET NULL
) STRICT;

CREATE TABLE IF NOT EXISTS meeting_attendees (
  meeting_id TEXT NOT NULL REFERENCES meetings (meeting_id) ON DELETE CASCADE,
  person_id  TEXT NOT NULL REFERENCES people (person_id) ON DELETE CASCADE,
  ordinal    INTEGER NOT NULL,
  PRIMARY KEY (meeting_id, person_id)
) STRICT;

CREATE TABLE IF NOT EXISTS documents (
  doc_id   TEXT PRIMARY KEY,                            -- slug of the file stem
  file_id  TEXT NOT NULL REFERENCES raw_files (file_id) ON DELETE CASCADE,
  title    TEXT NOT NULL,
  doc_kind TEXT NOT NULL CHECK (doc_kind IN ('strategy','plan','external','other')),
  trust    TEXT NOT NULL CHECK (trust IN ('internal','external'))
) STRICT;

-- ============================================================ spans (quotable units)
-- A span is the unit a quote must come from. text_redacted is the canonical
-- field text with phone numbers replaced by contracts.PHONE_REDACTION; it is the
-- ONLY text given to the LLM, the FTS index, the API and the screen. char_start /
-- char_end locate the span inside the record's canonical text for `field`:
--   'turn','line'        -> raw_records.raw_text (the physical line)
--   'answer_text','text' -> the RFC 4180-decoded CSV cell
--   JSON pointer         -> the decoded JSON string (company.json)

CREATE TABLE IF NOT EXISTS spans (
  span_pk       INTEGER PRIMARY KEY,                    -- stable rowid alias (survives VACUUM); FTS rowid
  span_id       TEXT NOT NULL UNIQUE,                   -- contracts.make_span_id(rel_path, locator)
  source_kind   TEXT NOT NULL
                CHECK (source_kind IN ('meeting_turn','survey_answer','survey_question','doc_line','company_item')),
  record_id     TEXT NOT NULL REFERENCES raw_records (record_id) ON DELETE CASCADE,
  field         TEXT NOT NULL,
  char_start    INTEGER NOT NULL CHECK (char_start >= 0),
  char_end      INTEGER NOT NULL CHECK (char_end > char_start),
  text_redacted TEXT NOT NULL,
  text_sha256   TEXT NOT NULL,                          -- sha256 of text_redacted (UTF-8)
  person_id     TEXT REFERENCES people (person_id) ON DELETE CASCADE,  -- speaker / respondent
  is_leadership INTEGER NOT NULL DEFAULT 0 CHECK (is_leadership IN (0,1)),
  meeting_id    TEXT REFERENCES meetings (meeting_id) ON DELETE CASCADE,
  turn_time     TEXT,                                   -- 'HH:MM' as written
  doc_id        TEXT REFERENCES documents (doc_id) ON DELETE CASCADE,
  response_id   TEXT REFERENCES survey_responses (response_id) ON DELETE CASCADE,
  question_id   TEXT REFERENCES survey_questions (question_id),
  seq           INTEGER NOT NULL,                       -- order within its source
  lang          TEXT NOT NULL DEFAULT 'en' CHECK (lang IN ('en','non_en')),
  trust         TEXT NOT NULL CHECK (trust IN ('internal','external')),
  has_phone     INTEGER NOT NULL DEFAULT 0 CHECK (has_phone IN (0,1)),
  occurred_at   TEXT                                    -- ISO date or datetime when known
) STRICT;
CREATE INDEX IF NOT EXISTS ix_spans_record   ON spans (record_id);
CREATE INDEX IF NOT EXISTS ix_spans_person   ON spans (person_id);
CREATE INDEX IF NOT EXISTS ix_spans_meeting  ON spans (meeting_id, seq);
CREATE INDEX IF NOT EXISTS ix_spans_doc      ON spans (doc_id, seq);
CREATE INDEX IF NOT EXISTS ix_spans_response ON spans (response_id);
CREATE INDEX IF NOT EXISTS ix_spans_question ON spans (question_id);

-- Flags. origin='rule' rows are written by the pipeline (contracts.rule_tags);
-- origin='llm' rows by src/ai and carry lineage to the producing call.
CREATE TABLE IF NOT EXISTS span_tags (
  span_id          TEXT NOT NULL REFERENCES spans (span_id) ON DELETE CASCADE,
  tag              TEXT NOT NULL CHECK (tag IN ('sensitive','injection_suspect','self_identifying')),
  origin           TEXT NOT NULL CHECK (origin IN ('rule','llm')),
  source_cache_key TEXT REFERENCES llm_cache (cache_key) ON DELETE CASCADE,
  PRIMARY KEY (span_id, tag, origin),
  CHECK ((origin = 'rule') = (source_cache_key IS NULL))
) STRICT;

-- Machine translation of non-English spans. Shown OUTSIDE the quote block and
-- never verified or quoted as source (C4).
CREATE TABLE IF NOT EXISTS span_glosses (
  span_id          TEXT PRIMARY KEY REFERENCES spans (span_id) ON DELETE CASCADE,
  gloss_en         TEXT NOT NULL,
  detected_lang    TEXT NOT NULL,                       -- BCP-47 primary subtag, e.g. 'bg'
  source_cache_key TEXT NOT NULL REFERENCES llm_cache (cache_key) ON DELETE CASCADE,
  created_at       TEXT NOT NULL
) STRICT;

CREATE VIRTUAL TABLE IF NOT EXISTS spans_fts USING fts5(
  span_id UNINDEXED,
  body,                                                 -- spans.text_redacted
  gloss,                                                -- span_glosses.gloss_en ('' until glossed)
  tokenize = 'porter unicode61 remove_diacritics 2'
);
-- Deleted rows are removed from the index immediately instead of tombstoned.
INSERT INTO spans_fts (spans_fts, rank) VALUES ('secure-delete', 1);

-- ============================================================ derived zone (LLM outputs)

-- Validated structured output of one model call. Contains customer text, so it
-- is derived personal data: every row MUST have 'input_to' lineage edges from
-- every span/commitment/claim in that call's input (call-level lineage).
CREATE TABLE IF NOT EXISTS llm_cache (
  cache_key      TEXT PRIMARY KEY,                      -- sha256 of semantic inputs (SPEC §6.2), never the rendered prompt
  purpose        TEXT NOT NULL
                 CHECK (purpose IN ('extract','analyze_answers','synthesize','judge','ask_step')),
  model          TEXT NOT NULL,
  prompt_version TEXT NOT NULL,
  response_json  TEXT NOT NULL,
  created_at     TEXT NOT NULL
) STRICT;

CREATE TABLE IF NOT EXISTS commitments (
  commitment_id    TEXT PRIMARY KEY,
  run_id           TEXT REFERENCES ingest_runs (run_id) ON DELETE SET NULL,
  source_cache_key TEXT NOT NULL REFERENCES llm_cache (cache_key) ON DELETE CASCADE,
  kind             TEXT NOT NULL
                   CHECK (kind IN ('commitment','decision','target','policy','strategy','deferral')),
  statement        TEXT NOT NULL,                       -- English paraphrase: a label, never shown as a quote
  topic            TEXT NOT NULL,
  owner_person_id  TEXT REFERENCES people (person_id) ON DELETE CASCADE,
  owner_status     TEXT NOT NULL CHECK (owner_status IN ('named','unowned','reassigned','ambiguous')),
  due_text         TEXT,
  due_date         TEXT,                                -- YYYY-MM-DD when resolvable
  review_text      TEXT,
  specificity      INTEGER NOT NULL CHECK (specificity BETWEEN 0 AND 3),
  confidence       REAL    NOT NULL CHECK (confidence BETWEEN 0 AND 1),
  created_at       TEXT NOT NULL
) STRICT;

CREATE TABLE IF NOT EXISTS commitment_evidence (
  commitment_id TEXT NOT NULL REFERENCES commitments (commitment_id) ON DELETE CASCADE,
  ordinal       INTEGER NOT NULL,
  span_id       TEXT NOT NULL REFERENCES spans (span_id) ON DELETE CASCADE,
  quote_start   INTEGER NOT NULL,                       -- offsets into spans.text_redacted
  quote_end     INTEGER NOT NULL CHECK (quote_end > quote_start),
  quote_text    TEXT NOT NULL,                          -- == text_redacted[quote_start:quote_end]
  PRIMARY KEY (commitment_id, ordinal)
) STRICT;
CREATE INDEX IF NOT EXISTS ix_commitment_evidence_span ON commitment_evidence (span_id);

CREATE TABLE IF NOT EXISTS team_claims (
  claim_id         TEXT PRIMARY KEY,
  run_id           TEXT REFERENCES ingest_runs (run_id) ON DELETE SET NULL,
  source_cache_key TEXT NOT NULL REFERENCES llm_cache (cache_key) ON DELETE CASCADE,
  span_id          TEXT NOT NULL REFERENCES spans (span_id) ON DELETE CASCADE,  -- the survey answer
  topic            TEXT NOT NULL,
  claim            TEXT NOT NULL,                       -- English paraphrase: a label only
  stance           TEXT NOT NULL CHECK (stance IN ('problem','neutral','positive')),
  quote_start      INTEGER NOT NULL,
  quote_end        INTEGER NOT NULL CHECK (quote_end > quote_start),
  quote_text       TEXT NOT NULL,
  created_at       TEXT NOT NULL
) STRICT;
CREATE INDEX IF NOT EXISTS ix_team_claims_span ON team_claims (span_id);

CREATE TABLE IF NOT EXISTS findings (
  finding_id          TEXT PRIMARY KEY,
  run_id              TEXT REFERENCES ingest_runs (run_id) ON DELETE SET NULL,
  source_cache_key    TEXT NOT NULL REFERENCES llm_cache (cache_key) ON DELETE CASCADE,
  status              TEXT NOT NULL CHECK (status IN ('published','dropped')),
  drop_reason         TEXT,
  rank                INTEGER,                          -- 1 = most severe among published
  rank_score          REAL NOT NULL,                    -- contracts.rank_score(RankInputs)
  score_gap           REAL,
  team_breadth        INTEGER NOT NULL DEFAULT 0,
  team_size           INTEGER NOT NULL DEFAULT 0,
  specificity         INTEGER NOT NULL DEFAULT 0,
  title               TEXT NOT NULL,
  topic               TEXT NOT NULL,
  leadership_position TEXT NOT NULL,                    -- model summary, labelled as such in the UI
  team_reality        TEXT NOT NULL,                    -- model summary, labelled as such in the UI
  question_ids        TEXT NOT NULL DEFAULT '[]',       -- JSON array of related survey question_ids
  faithfulness        TEXT NOT NULL DEFAULT 'unchecked'
                      CHECK (faithfulness IN ('pass','fail','unchecked')),
  created_at          TEXT NOT NULL,
  CHECK (status = 'dropped' OR rank IS NOT NULL)
) STRICT;

CREATE TABLE IF NOT EXISTS finding_evidence (
  finding_id    TEXT NOT NULL REFERENCES findings (finding_id) ON DELETE CASCADE,
  side          TEXT NOT NULL CHECK (side IN ('leadership','team')),
  ordinal       INTEGER NOT NULL,
  span_id       TEXT NOT NULL REFERENCES spans (span_id) ON DELETE CASCADE,
  commitment_id TEXT REFERENCES commitments (commitment_id) ON DELETE CASCADE,
  quote_start   INTEGER NOT NULL,
  quote_end     INTEGER NOT NULL CHECK (quote_end > quote_start),
  quote_text    TEXT NOT NULL,
  PRIMARY KEY (finding_id, side, ordinal)
) STRICT;
CREATE INDEX IF NOT EXISTS ix_finding_evidence_span ON finding_evidence (span_id);

-- Verified Ask answers. The question text is NOT stored (only inside the key hash).
-- Every row needs 'input_to' edges from all spans the loop read. Purged entirely
-- on any erasure (D-26).
CREATE TABLE IF NOT EXISTS ask_cache (
  cache_key   TEXT PRIMARY KEY,                         -- sha256(normalised question | role | corpus version)
  role        TEXT NOT NULL CHECK (role IN ('ceo','coach')),
  answer_json TEXT NOT NULL,                            -- contracts.AskAnswer
  created_at  TEXT NOT NULL
) STRICT;

-- ============================================================ lineage
-- node_key = '<type>:<id>' (contracts.NodeType): raw, person, response, span,
-- gloss, tag, llm, commitment, claim, finding, ask. Nodes and the structural
-- edges are created by the triggers below; writers add only the call-level
-- 'input_to' edges into llm:* and ask:* nodes. Deleting an entity row deletes
-- its node, and edges cascade.

CREATE TABLE IF NOT EXISTS lineage_nodes (
  node_key TEXT PRIMARY KEY
) STRICT, WITHOUT ROWID;

CREATE TABLE IF NOT EXISTS lineage_edges (
  parent   TEXT NOT NULL REFERENCES lineage_nodes (node_key) ON DELETE CASCADE,
  child    TEXT NOT NULL REFERENCES lineage_nodes (node_key) ON DELETE CASCADE,
  relation TEXT NOT NULL
           CHECK (relation IN ('parsed_from','span_of','glossed_from','tagged_from',
                               'input_to','produced','cites','owner')),
  PRIMARY KEY (parent, child, relation)
) STRICT, WITHOUT ROWID;
CREATE INDEX IF NOT EXISTS ix_lineage_edges_child ON lineage_edges (child);

-- ============================================================ audit, sessions

-- One row per erasure. Holds NO personal data: no person_id, no hash of it, no
-- names, no text. The erasure_id is the receipt handed to the requester.
CREATE TABLE IF NOT EXISTS erasure_audit (
  erasure_id     TEXT PRIMARY KEY,                      -- uuid4
  executed_at    TEXT NOT NULL,                         -- ISO-8601 UTC
  actor          TEXT NOT NULL CHECK (actor IN ('cli')),
  rows_deleted   TEXT NOT NULL,                         -- JSON {"<table>": <int>}; table names and integers only
  nodes_deleted  INTEGER NOT NULL,
  verification   TEXT NOT NULL CHECK (verification IN ('passed','failed')),
  schema_version TEXT NOT NULL
) STRICT;

CREATE TABLE IF NOT EXISTS sessions (
  session_hash TEXT PRIMARY KEY,                        -- sha256 of the random cookie value
  role         TEXT NOT NULL CHECK (role IN ('ceo','coach','team_member')),
  person_id    TEXT REFERENCES people (person_id) ON DELETE CASCADE,  -- team_member only
  -- hex HMAC-SHA256 of the lower-cased verified e-mail, keyed with FT_SESSION_SECRET (never the
  -- e-mail itself): per-user Ask limits and the per-request role re-check (schema 2, D-73)
  email_hash   TEXT NOT NULL CHECK (length(email_hash) = 64),
  created_at   TEXT NOT NULL,
  expires_at   TEXT NOT NULL,                           -- absolute limit (FT_SESSION_TTL_MINUTES)
  last_seen_at TEXT NOT NULL,                           -- idle limit (FT_SESSION_IDLE_MINUTES)
  CHECK ((role = 'team_member') = (person_id IS NOT NULL))
) STRICT;

-- D-67 → D-74: survey spans this session was served as evidence (Ask citations), so the source
-- drawer may open them. In the DB, not in process memory: works with several workers, goes with
-- the session (logout, expiry) and with the span (erasure). At most 2,000 spans per session:
-- further inserts are silently ignored, so one session cannot grow the table without bound.
CREATE TABLE IF NOT EXISTS session_spans (
  session_hash TEXT NOT NULL REFERENCES sessions (session_hash) ON DELETE CASCADE,
  span_id      TEXT NOT NULL REFERENCES spans (span_id) ON DELETE CASCADE,
  PRIMARY KEY (session_hash, span_id)
) STRICT, WITHOUT ROWID;
CREATE INDEX IF NOT EXISTS ix_session_spans_span ON session_spans (span_id);

CREATE TRIGGER IF NOT EXISTS trg_session_spans_cap BEFORE INSERT ON session_spans
WHEN (SELECT COUNT(*) FROM session_spans WHERE session_hash = new.session_hash) >= 2000
BEGIN
  SELECT RAISE(IGNORE);
END;

-- ============================================================ triggers: lineage nodes + structural edges

CREATE TRIGGER IF NOT EXISTS trg_raw_records_ai AFTER INSERT ON raw_records BEGIN
  INSERT OR IGNORE INTO lineage_nodes (node_key) VALUES ('raw:' || new.record_id);
END;
CREATE TRIGGER IF NOT EXISTS trg_raw_records_ad AFTER DELETE ON raw_records BEGIN
  DELETE FROM lineage_nodes WHERE node_key = 'raw:' || old.record_id;
END;

CREATE TRIGGER IF NOT EXISTS trg_people_ai AFTER INSERT ON people BEGIN
  INSERT OR IGNORE INTO lineage_nodes (node_key) VALUES ('person:' || new.person_id);
  INSERT OR IGNORE INTO lineage_edges (parent, child, relation)
    VALUES ('raw:' || new.record_id, 'person:' || new.person_id, 'parsed_from');
END;
CREATE TRIGGER IF NOT EXISTS trg_people_ad AFTER DELETE ON people BEGIN
  DELETE FROM lineage_nodes WHERE node_key = 'person:' || old.person_id;
END;

CREATE TRIGGER IF NOT EXISTS trg_survey_responses_ai AFTER INSERT ON survey_responses BEGIN
  INSERT OR IGNORE INTO lineage_nodes (node_key) VALUES ('response:' || new.response_id);
  INSERT OR IGNORE INTO lineage_edges (parent, child, relation)
    VALUES ('raw:' || new.record_id, 'response:' || new.response_id, 'parsed_from');
END;
CREATE TRIGGER IF NOT EXISTS trg_survey_responses_ad AFTER DELETE ON survey_responses BEGIN
  DELETE FROM lineage_nodes WHERE node_key = 'response:' || old.response_id;
END;

CREATE TRIGGER IF NOT EXISTS trg_spans_ai AFTER INSERT ON spans BEGIN
  INSERT OR IGNORE INTO lineage_nodes (node_key) VALUES ('span:' || new.span_id);
  INSERT OR IGNORE INTO lineage_edges (parent, child, relation)
    VALUES ('raw:' || new.record_id, 'span:' || new.span_id, 'span_of');
  INSERT INTO spans_fts (rowid, span_id, body, gloss)
    VALUES (new.span_pk, new.span_id, new.text_redacted, '');
END;
CREATE TRIGGER IF NOT EXISTS trg_spans_au AFTER UPDATE OF text_redacted ON spans BEGIN
  UPDATE spans_fts SET body = new.text_redacted WHERE rowid = old.span_pk;
END;
CREATE TRIGGER IF NOT EXISTS trg_spans_ad AFTER DELETE ON spans BEGIN
  DELETE FROM lineage_nodes WHERE node_key = 'span:' || old.span_id;
  DELETE FROM spans_fts WHERE rowid = old.span_pk;
END;

CREATE TRIGGER IF NOT EXISTS trg_llm_cache_ai AFTER INSERT ON llm_cache BEGIN
  INSERT OR IGNORE INTO lineage_nodes (node_key) VALUES ('llm:' || new.cache_key);
END;
CREATE TRIGGER IF NOT EXISTS trg_llm_cache_ad AFTER DELETE ON llm_cache BEGIN
  DELETE FROM lineage_nodes WHERE node_key = 'llm:' || old.cache_key;
END;

CREATE TRIGGER IF NOT EXISTS trg_span_tags_ai AFTER INSERT ON span_tags
WHEN new.origin = 'llm' BEGIN
  INSERT OR IGNORE INTO lineage_nodes (node_key)
    VALUES ('tag:' || new.span_id || '|' || new.tag);
  INSERT OR IGNORE INTO lineage_edges (parent, child, relation)
    VALUES ('span:' || new.span_id, 'tag:' || new.span_id || '|' || new.tag, 'tagged_from');
  INSERT OR IGNORE INTO lineage_edges (parent, child, relation)
    VALUES ('llm:' || new.source_cache_key, 'tag:' || new.span_id || '|' || new.tag, 'produced');
END;
CREATE TRIGGER IF NOT EXISTS trg_span_tags_ad AFTER DELETE ON span_tags
WHEN old.origin = 'llm' BEGIN
  DELETE FROM lineage_nodes WHERE node_key = 'tag:' || old.span_id || '|' || old.tag;
END;

CREATE TRIGGER IF NOT EXISTS trg_span_glosses_ai AFTER INSERT ON span_glosses BEGIN
  INSERT OR IGNORE INTO lineage_nodes (node_key) VALUES ('gloss:' || new.span_id);
  INSERT OR IGNORE INTO lineage_edges (parent, child, relation)
    VALUES ('span:' || new.span_id, 'gloss:' || new.span_id, 'glossed_from');
  INSERT OR IGNORE INTO lineage_edges (parent, child, relation)
    VALUES ('llm:' || new.source_cache_key, 'gloss:' || new.span_id, 'produced');
  UPDATE spans_fts SET gloss = new.gloss_en
    WHERE rowid = (SELECT span_pk FROM spans WHERE span_id = new.span_id);
END;
CREATE TRIGGER IF NOT EXISTS trg_span_glosses_ad AFTER DELETE ON span_glosses BEGIN
  DELETE FROM lineage_nodes WHERE node_key = 'gloss:' || old.span_id;
  UPDATE spans_fts SET gloss = ''
    WHERE rowid = (SELECT span_pk FROM spans WHERE span_id = old.span_id);
END;

CREATE TRIGGER IF NOT EXISTS trg_commitments_ai AFTER INSERT ON commitments BEGIN
  INSERT OR IGNORE INTO lineage_nodes (node_key) VALUES ('commitment:' || new.commitment_id);
  INSERT OR IGNORE INTO lineage_edges (parent, child, relation)
    VALUES ('llm:' || new.source_cache_key, 'commitment:' || new.commitment_id, 'produced');
  INSERT OR IGNORE INTO lineage_edges (parent, child, relation)
    SELECT 'person:' || new.owner_person_id, 'commitment:' || new.commitment_id, 'owner'
    WHERE new.owner_person_id IS NOT NULL;
END;
CREATE TRIGGER IF NOT EXISTS trg_commitments_ad AFTER DELETE ON commitments BEGIN
  DELETE FROM lineage_nodes WHERE node_key = 'commitment:' || old.commitment_id;
END;

CREATE TRIGGER IF NOT EXISTS trg_commitment_evidence_ai AFTER INSERT ON commitment_evidence BEGIN
  INSERT OR IGNORE INTO lineage_edges (parent, child, relation)
    VALUES ('span:' || new.span_id, 'commitment:' || new.commitment_id, 'cites');
END;

CREATE TRIGGER IF NOT EXISTS trg_team_claims_ai AFTER INSERT ON team_claims BEGIN
  INSERT OR IGNORE INTO lineage_nodes (node_key) VALUES ('claim:' || new.claim_id);
  INSERT OR IGNORE INTO lineage_edges (parent, child, relation)
    VALUES ('llm:' || new.source_cache_key, 'claim:' || new.claim_id, 'produced');
  INSERT OR IGNORE INTO lineage_edges (parent, child, relation)
    VALUES ('span:' || new.span_id, 'claim:' || new.claim_id, 'cites');
END;
CREATE TRIGGER IF NOT EXISTS trg_team_claims_ad AFTER DELETE ON team_claims BEGIN
  DELETE FROM lineage_nodes WHERE node_key = 'claim:' || old.claim_id;
END;

CREATE TRIGGER IF NOT EXISTS trg_findings_ai AFTER INSERT ON findings BEGIN
  INSERT OR IGNORE INTO lineage_nodes (node_key) VALUES ('finding:' || new.finding_id);
  INSERT OR IGNORE INTO lineage_edges (parent, child, relation)
    VALUES ('llm:' || new.source_cache_key, 'finding:' || new.finding_id, 'produced');
END;
CREATE TRIGGER IF NOT EXISTS trg_findings_ad AFTER DELETE ON findings BEGIN
  DELETE FROM lineage_nodes WHERE node_key = 'finding:' || old.finding_id;
END;

CREATE TRIGGER IF NOT EXISTS trg_finding_evidence_ai AFTER INSERT ON finding_evidence BEGIN
  INSERT OR IGNORE INTO lineage_edges (parent, child, relation)
    VALUES ('span:' || new.span_id, 'finding:' || new.finding_id, 'cites');
  INSERT OR IGNORE INTO lineage_edges (parent, child, relation)
    SELECT 'commitment:' || new.commitment_id, 'finding:' || new.finding_id, 'cites'
    WHERE new.commitment_id IS NOT NULL;
END;

CREATE TRIGGER IF NOT EXISTS trg_ask_cache_ai AFTER INSERT ON ask_cache BEGIN
  INSERT OR IGNORE INTO lineage_nodes (node_key) VALUES ('ask:' || new.cache_key);
END;
CREATE TRIGGER IF NOT EXISTS trg_ask_cache_ad AFTER DELETE ON ask_cache BEGIN
  DELETE FROM lineage_nodes WHERE node_key = 'ask:' || old.cache_key;
END;

-- ============================================================ consent-safe read views
-- The ONLY way src/api and src/ai read people and customer text.

-- Consent-resolved display label (C2, D-15), computed live so it stays correct
-- after erasure changes who shares a role:
--   consented                         -> full name        (label_kind 'name')
--   not consented, role shared (>= 2) -> role title       (label_kind 'role')
--   not consented, unique role,
--     team has >= 2 people            -> 'someone in <team>' (label_kind 'team')
--   otherwise                         -> 'a team member'  (label_kind 'generic')
CREATE VIEW IF NOT EXISTS v_people_safe AS
SELECT
  p.person_id,
  CASE
    WHEN p.consent_named_quotes = 1 THEN p.full_name
    WHEN (SELECT COUNT(*) FROM people r WHERE r.role_key = p.role_key) >= 2 THEN p.role
    WHEN p.team_key IS NOT NULL
         AND (SELECT COUNT(*) FROM people t WHERE t.team_key = p.team_key) >= 2
      THEN 'someone in ' || p.team
    ELSE 'a team member'
  END AS display_label,
  CASE
    WHEN p.consent_named_quotes = 1 THEN 'name'
    WHEN (SELECT COUNT(*) FROM people r WHERE r.role_key = p.role_key) >= 2 THEN 'role'
    WHEN p.team_key IS NOT NULL
         AND (SELECT COUNT(*) FROM people t WHERE t.team_key = p.team_key) >= 2
      THEN 'team'
    ELSE 'generic'
  END AS label_kind,
  CASE WHEN p.consent_named_quotes = 1 THEN p.role END AS display_role,
  p.team,
  p.is_leadership,
  p.consent_named_quotes
FROM people p;

-- Quotable text for evidence features. Survey answers expose no row order and no
-- timestamp: both would link one respondent's answers together (D-41).
-- person_id is for server-side grouping only and is NEVER serialised to clients
-- or put in prompts.
CREATE VIEW IF NOT EXISTS v_spans_safe AS
SELECT
  s.span_id,
  s.source_kind,
  s.text_redacted AS text,
  s.text_sha256,
  s.lang,
  s.trust,
  s.is_leadership,
  s.has_phone,
  s.person_id,
  CASE WHEN s.source_kind = 'survey_answer' THEN NULL ELSE s.seq END         AS seq,
  CASE WHEN s.source_kind = 'survey_answer' THEN NULL ELSE s.occurred_at END AS occurred_at,
  pp.display_label AS speaker_label,
  pp.label_kind    AS speaker_label_kind,
  pp.display_role  AS speaker_role,
  pp.team          AS speaker_team,
  s.meeting_id,
  m.title          AS meeting_title,
  m.meeting_date,
  s.turn_time,
  s.doc_id,
  d.title          AS doc_title,
  d.doc_kind,
  s.question_id,
  q.text           AS question_text,
  q.topic          AS question_topic,
  r.score,
  g.gloss_en,
  g.detected_lang,
  EXISTS (SELECT 1 FROM span_tags t WHERE t.span_id = s.span_id AND t.tag = 'sensitive')         AS sensitive,
  EXISTS (SELECT 1 FROM span_tags t WHERE t.span_id = s.span_id AND t.tag = 'injection_suspect') AS injection_suspect,
  EXISTS (SELECT 1 FROM span_tags t WHERE t.span_id = s.span_id AND t.tag = 'self_identifying')  AS self_identifying
FROM spans s
LEFT JOIN v_people_safe    pp ON pp.person_id  = s.person_id
LEFT JOIN meetings         m  ON m.meeting_id  = s.meeting_id
LEFT JOIN documents        d  ON d.doc_id      = s.doc_id
LEFT JOIN survey_questions q  ON q.question_id = s.question_id
LEFT JOIN survey_responses r  ON r.response_id = s.response_id
LEFT JOIN span_glosses     g  ON g.span_id     = s.span_id;

-- Team-member self-view (C1). The API MUST filter WHERE person_id = the
-- session's person_id; no route accepts a person_id parameter.
CREATE VIEW IF NOT EXISTS v_my_responses AS
SELECT
  r.person_id,
  r.question_id,
  q.text  AS question_text,
  q.topic AS question_topic,
  r.score,
  s.text_redacted AS answer_text,
  EXISTS (SELECT 1 FROM span_tags t WHERE t.span_id = s.span_id AND t.tag = 'sensitive') AS sensitive
FROM survey_responses r
JOIN survey_questions q ON q.question_id = r.question_id
LEFT JOIN spans s ON s.response_id = r.response_id AND s.source_kind = 'survey_answer';

-- Survey statistics with small-cell suppression (D-14): means are NULL when the
-- group has fewer than 3 respondents (contracts.K_ANON_MIN_GROUP). Leadership is
-- its own cohort, never part of the team baseline (C3).
CREATE VIEW IF NOT EXISTS v_question_stats AS
SELECT
  r.question_id,
  CASE WHEN p.is_leadership = 1 THEN 'leadership' ELSE 'team' END AS cohort,
  COUNT(*) AS n,
  CASE WHEN COUNT(*) >= 3 THEN ROUND(AVG(r.score), 2) END AS mean_score,
  CASE WHEN COUNT(*) >= 3
       THEN ROUND(AVG(CASE WHEN r.score <= 4 THEN 1.0 ELSE 0.0 END), 3) END AS share_low
FROM survey_responses r
JOIN people p ON p.person_id = r.person_id
GROUP BY r.question_id, cohort;

CREATE VIEW IF NOT EXISTS v_question_team_stats AS
SELECT
  r.question_id,
  p.team,
  COUNT(*) AS n,
  CASE WHEN COUNT(*) >= 3 THEN ROUND(AVG(r.score), 2) END AS mean_score
FROM survey_responses r
JOIN people p ON p.person_id = r.person_id
WHERE p.is_leadership = 0
GROUP BY r.question_id, p.team;

-- Lineage completeness: every non-raw node must have at least one parent.
-- Must be empty after ingest, after derive, and after erasure (AC-P10).
CREATE VIEW IF NOT EXISTS v_lineage_orphans AS
SELECT n.node_key
FROM lineage_nodes n
WHERE n.node_key NOT LIKE 'raw:%'
  AND NOT EXISTS (SELECT 1 FROM lineage_edges e WHERE e.child = n.node_key);
