/**
 * Hand-written mirror of the API models in src/contracts.py (contracts 0.2.0).
 * Phase 3 swaps these for OpenAPI-generated types. If this file and contracts.py
 * disagree, contracts.py wins.
 */

export type Role = "ceo" | "coach" | "team_member";
export type LabelKind = "name" | "role" | "team" | "generic";
export type SourceKind =
  | "meeting_turn"
  | "survey_answer"
  | "survey_question"
  | "doc_line"
  | "company_item";
export type Trust = "internal" | "external";
export type Disposition = "rejected" | "repaired" | "warned";
export type AskStatus =
  | "answered"
  | "insufficient_evidence"
  | "refused"
  | "error"
  | "rate_limited";

/** One verified quote. `text` is an exact source slice: render it untouched. */
export interface QuoteOut {
  span_id: string;
  text: string;
  start: number;
  end: number;
  /** Consent-resolved label, shown exactly as served. */
  speaker_label: string;
  speaker_role: string | null;
  label_kind: LabelKind | null;
  source_kind: SourceKind;
  source_title: string;
  occurred_on: string | null;
  score: number | null;
  lang: "en" | "non_en";
  /** Machine translation: render OUTSIDE the quote block (C4). */
  gloss_en: string | null;
  sensitive: boolean;
  self_identifying: boolean;
  injection_suspect: boolean;
  trust: Trust;
}

export interface QuestionStat {
  question_id: string;
  question_text: string;
  topic: string;
  leadership_n: number;
  leadership_mean: number | null;
  team_n: number;
  team_mean: number | null;
  gap: number | null;
}

export interface RankExplanation {
  score: number;
  score_gap: number | null;
  team_breadth: number;
  team_size: number;
  specificity: number;
  weights: Record<string, number>;
}

export interface FindingOut {
  finding_id: string;
  rank: number;
  title: string;
  topic: string;
  /** Model-written summary: label it as a summary, never style it as a quote. */
  leadership_position: string;
  /** Model-written summary: label it as a summary, never style it as a quote. */
  team_reality: string;
  leadership_quotes: QuoteOut[];
  team_quotes: QuoteOut[];
  stats: QuestionStat[];
  rank_explanation: RankExplanation;
}

export interface SourceLine {
  span_id: string | null;
  label: string | null;
  time: string | null;
  text: string;
  is_focus: boolean;
  /** Added in contracts 0.2.1: collapse like a sensitive quote (D-18). */
  sensitive: boolean;
  lang: "en" | "non_en";
}

export interface SourceDrawer {
  focus_span_id: string;
  source_kind: SourceKind;
  title: string;
  subtitle: string | null;
  attendees: string[];
  lines: SourceLine[];
  trust: Trust;
  injection_suspect: boolean;
}

export interface AskRequest {
  question: string;
}

export interface AskSentence {
  /** Model-written sentence, shown with its citations. Not a quote. */
  text: string;
  citations: QuoteOut[];
}

export interface AskAnswer {
  /** The trace id (32 hex). */
  request_id: string;
  status: AskStatus;
  sentences: AskSentence[];
  message: string | null;
  steps: number;
  cost_usd: number;
  latency_ms: number;
  cached: boolean;
  /** False when a model call behind the answer had no known price: the cost is a lower bound. */
  price_known: boolean;
}

export interface MeOut {
  role: Role;
  can_use_evidence: boolean;
  display_label: string | null;
  consent_named_quotes: boolean | null;
}

export interface MyResponseOut {
  question_id: string;
  question_text: string;
  topic: string;
  score: number;
  answer_text: string | null;
  sensitive: boolean;
}

export interface RunMetricsOut {
  run_id: string;
  status: string;
  derive_status: string;
  started_at: string;
  wall_ms: number | null;
  first_finding_ms: number | null;
  cost_usd: number;
  llm_calls: number;
  input_tokens: number;
  output_tokens: number;
  cache_read_tokens: number;
  cache_write_tokens: number;
  records_loaded: number;
  records_quarantined: number;
  /** Ask requests the engine finished (rate-limited ones excluded). */
  ask_answers: number;
  ask_p50_ms: number | null;
  ask_p95_ms: number | null;
}

export interface QuarantineSummaryOut {
  rule: string;
  disposition: Disposition;
  count: number;
  /** e.g. "survey_answers.csv row:57". Never content. */
  locators: string[];
}

/** Limit from contracts.ASK_MAX_QUESTION_CHARS (SPEC section 10: at most 500 chars). */
export const ASK_MAX_QUESTION_CHARS = 500;
export const ASK_MIN_QUESTION_CHARS = 3;
