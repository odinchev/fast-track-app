/**
 * Synthetic mock data for tests and local previews. Every name and sentence here is
 * invented. Never paste real or prototype text into this file.
 */
import type {
  AskAnswer,
  FindingOut,
  MeOut,
  MyResponseOut,
  QuarantineSummaryOut,
  QuoteOut,
  RunMetricsOut,
  SourceDrawer,
} from "../api/types";

export function quote(over: Partial<QuoteOut> = {}): QuoteOut {
  return {
    span_id: "sp_aaaa0001",
    text: "We will stagger the harvest shifts so nobody works two closes in a row.",
    start: 0,
    end: 71,
    speaker_label: "Maren Tolliver",
    speaker_role: "Head of Operations",
    label_kind: "name",
    source_kind: "meeting_turn",
    source_title: "Orchard planning sync",
    occurred_on: "2026-03-02",
    score: null,
    lang: "en",
    gloss_en: null,
    sensitive: false,
    self_identifying: false,
    injection_suspect: false,
    trust: "internal",
    ...over,
  };
}

export const LEAD_QUOTE = quote();

export const TEAM_QUOTE = quote({
  span_id: "sp_bbbb0002",
  text: "Closing twice in a row\n  is the normal rota   here.",
  start: 0,
  end: 49,
  speaker_label: "Someone in Packing",
  speaker_role: null,
  label_kind: "team",
  source_kind: "survey_answer",
  source_title: "What makes it hard to do your best work?",
  occurred_on: null,
  score: 3,
});

export const SENSITIVE_QUOTE = quote({
  span_id: "sp_cccc0003",
  text: "I was off sick for a fortnight and nothing was reassigned.",
  start: 0,
  end: 58,
  speaker_label: "A team member",
  speaker_role: null,
  label_kind: "generic",
  source_kind: "survey_answer",
  source_title: "Anything leadership should hear?",
  occurred_on: null,
  score: 2,
  sensitive: true,
  self_identifying: true,
});

export const NON_ENGLISH_QUOTE = quote({
  span_id: "sp_dddd0004",
  text: "Rota-ta ne se promenia.",
  start: 0,
  end: 23,
  speaker_label: "Packing lead",
  speaker_role: null,
  label_kind: "role",
  source_kind: "survey_answer",
  source_title: "What makes it hard to do your best work?",
  occurred_on: null,
  score: 4,
  lang: "non_en",
  gloss_en: "The rota never changes.",
});

export const EXTERNAL_QUOTE = quote({
  span_id: "sp_eeee0005",
  text: "Our vendor promises smooth shifts.",
  start: 0,
  end: 34,
  speaker_label: "Vendor proposal",
  speaker_role: null,
  label_kind: null,
  source_kind: "doc_line",
  source_title: "Scheduling vendor proposal",
  occurred_on: "2026-02-10",
  trust: "external",
  injection_suspect: true,
});

export const PHONE_QUOTE = quote({
  span_id: "sp_ffff0006",
  text: "Call the duty line on [phone number removed] if the van fails.",
  start: 0,
  end: 62,
  speaker_label: "Someone in Dispatch",
  speaker_role: null,
  label_kind: "team",
  source_kind: "survey_answer",
  source_title: "What makes it hard to do your best work?",
  occurred_on: null,
  score: 5,
});

export const FINDINGS: FindingOut[] = [
  {
    finding_id: "f_1",
    rank: 1,
    title: "Shift fairness was promised and the rota still repeats closes",
    topic: "Scheduling",
    leadership_position: "Leaders say shifts will be staggered fairly.",
    team_reality: "Team members say the same people close every night.",
    leadership_quotes: [LEAD_QUOTE],
    team_quotes: [TEAM_QUOTE, SENSITIVE_QUOTE, NON_ENGLISH_QUOTE],
    stats: [
      {
        question_id: "q1",
        question_text: "The rota is fair.",
        topic: "Scheduling",
        leadership_n: 5,
        leadership_mean: 8.6,
        team_n: 40,
        team_mean: 3.2,
        gap: 5.4,
      },
    ],
    rank_explanation: {
      score: 0.81,
      score_gap: 5.4,
      team_breadth: 9,
      team_size: 40,
      specificity: 2,
      weights: { gap: 0.45, breadth: 0.35, specificity: 0.2 },
    },
  },
  {
    finding_id: "f_2",
    rank: 2,
    title: "Vehicle checks are owned on paper only",
    topic: "Fleet",
    leadership_position: "Leaders say every van gets a weekly check.",
    team_reality: "Team members say checks are skipped.",
    leadership_quotes: [EXTERNAL_QUOTE],
    team_quotes: [PHONE_QUOTE],
    stats: [
      {
        question_id: "q2",
        question_text: "Vehicles are checked often enough.",
        topic: "Fleet",
        leadership_n: 2,
        leadership_mean: null,
        team_n: 38,
        team_mean: 4.1,
        gap: null,
      },
    ],
    rank_explanation: {
      score: 0.4,
      score_gap: null,
      team_breadth: 5,
      team_size: 38,
      specificity: 1,
      weights: { gap: 0.45, breadth: 0.35, specificity: 0.2 },
    },
  },
];

export const ME_CEO: MeOut = {
  role: "ceo",
  can_use_evidence: true,
  display_label: null,
  consent_named_quotes: null,
};
export const ME_COACH: MeOut = { ...ME_CEO, role: "coach" };
export const ME_MEMBER: MeOut = {
  role: "team_member",
  can_use_evidence: false,
  display_label: "Someone in Packing",
  consent_named_quotes: false,
};

export const MY_RESPONSES: MyResponseOut[] = [
  {
    question_id: "q1",
    question_text: "What makes it hard to do your best work?",
    topic: "Scheduling",
    score: 3,
    answer_text: "Closing twice in a row\n  is the normal rota   here.",
    sensitive: false,
  },
  {
    question_id: "q9",
    question_text: "Anything leadership should hear?",
    topic: "General",
    score: 2,
    answer_text: "Ring me on [phone number removed] after hours.",
    sensitive: true,
  },
  {
    question_id: "q4",
    question_text: "Do you have the tools you need?",
    topic: "Tools",
    score: 6,
    answer_text: null,
    sensitive: false,
  },
];

export const DRAWER: SourceDrawer = {
  focus_span_id: "sp_aaaa0001",
  source_kind: "meeting_turn",
  title: "Orchard planning sync",
  subtitle: "2026-03-02",
  attendees: ["Maren Tolliver", "Someone in Packing"],
  lines: [
    { span_id: "sp_x1", label: "Pell Archer", time: "09:01", text: "Let's start with the rota.", is_focus: false, sensitive: false, lang: "en" },
    { span_id: "sp_aaaa0001", label: "Maren Tolliver", time: "09:02", text: LEAD_QUOTE.text, is_focus: true, sensitive: false, lang: "en" },
    { span_id: "sp_x2", label: "Pell Archer", time: "09:03", text: "Agreed.", is_focus: false, sensitive: false, lang: "en" },
  ],
  trust: "internal",
  injection_suspect: false,
};

export const RUN: RunMetricsOut = {
  run_id: "r_1",
  status: "complete",
  derive_status: "complete",
  started_at: "2026-12-14T09:00:00Z",
  wall_ms: 61200,
  first_finding_ms: 11200,
  cost_usd: 0.1412,
  llm_calls: 31,
  input_tokens: 120000,
  output_tokens: 15000,
  cache_read_tokens: 40000,
  cache_write_tokens: 9000,
  records_loaded: 211,
  records_quarantined: 3,
  ask_answers: 12,
  ask_p50_ms: 4200,
  ask_p95_ms: 11800,
};

export const QUARANTINE: QuarantineSummaryOut[] = [
  { rule: "survey.superseded", disposition: "rejected", count: 2, locators: ["survey_answers.csv row:57", "survey_answers.csv row:61"] },
  { rule: "meeting.unknown_speaker", disposition: "rejected", count: 1, locators: ["meetings/sync.txt line:14"] },
];

export const ANSWER: AskAnswer = {
  request_id: "0123456789abcdef0123456789abcdef",
  status: "answered",
  sentences: [
    { text: "Leaders committed to staggered shifts.", citations: [LEAD_QUOTE] },
    { text: "Team members report repeated closes.", citations: [TEAM_QUOTE, LEAD_QUOTE] },
  ],
  message: null,
  steps: 2,
  cost_usd: 0.006,
  latency_ms: 2400,
  cached: false,
  price_known: true,
};

export const ANSWER_INSUFFICIENT: AskAnswer = {
  ...ANSWER,
  status: "insufficient_evidence",
  sentences: [],
  message: "No source mentions this topic.",
};

export const ANSWER_REFUSED: AskAnswer = {
  ...ANSWER,
  status: "refused",
  sentences: [],
  message: "That question asks who said something about a person who did not consent.",
};
