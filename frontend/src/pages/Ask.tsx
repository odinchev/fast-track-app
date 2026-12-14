import { useRef, useState } from "react";
import { api, ApiError } from "../api/client";
import {
  ASK_MAX_QUESTION_CHARS,
  ASK_MIN_QUESTION_CHARS,
  type AskAnswer,
  type QuoteOut,
} from "../api/types";
import { errorText } from "../api/useApi";
import { Quote } from "../components/Quote";
import { useOpenSource } from "../components/SourceContext";
import { Icon, Spinner } from "../ui/Icon";
import { fmtMs, fmtUsd } from "../ui/format";

/** Generic starters. They name no company, person or number. */
export const SUGGESTIONS = [
  "Where do leaders and the team disagree most?",
  "Which commitments have no named owner?",
  "What does the team say about workload?",
];

type State =
  | { kind: "idle" }
  | { kind: "thinking"; question: string }
  | { kind: "answer"; question: string; answer: AskAnswer }
  | { kind: "failed"; question: string; error: ApiError };

const citeKey = (q: QuoteOut) => `${q.span_id}:${q.start}:${q.end}`;

function TraceFooter({ answer }: { answer: AskAnswer }) {
  return (
    <div
      className="flex flex-wrap gap-x-[18px] gap-y-1 rounded-b-xl border-t border-line bg-soft px-7 py-2.5 text-xs text-muted"
      data-testid="trace"
    >
      <span>
        Cost <b className="font-semibold text-ink-2 tabular-nums">{fmtUsd(answer.cost_usd)}</b>
        {!answer.price_known && " (at least: a model price is unknown)"}
      </span>
      <span>
        Latency <b className="font-semibold text-ink-2 tabular-nums">{fmtMs(answer.latency_ms)}</b>
      </span>
      <span>
        Trace <code className="text-xs text-ink-2">{answer.request_id}</code>
      </span>
      {answer.cached && <span>Served from cache</span>}
    </div>
  );
}

function Answered({ question, answer }: { question: string; answer: AskAnswer }) {
  const openSource = useOpenSource();
  // number citations in order of first use; the same quote keeps its number
  const order: QuoteOut[] = [];
  const numbers = new Map<string, number>();
  for (const s of answer.sentences)
    for (const c of s.citations)
      if (!numbers.has(citeKey(c))) {
        numbers.set(citeKey(c), order.length + 1);
        order.push(c);
      }
  return (
    <div className="mt-[26px] rounded-xl border border-line bg-white" data-testid="answer">
      <div className="px-7 py-6">
        <p className="mb-2.5 text-[13px] font-semibold text-muted">{question}</p>
        <p className="mb-2 text-[11px] font-bold uppercase tracking-[0.06em] text-muted">
          Answer · written by the system, with sources
        </p>
        <p className="mb-3 text-base leading-[1.6]">
          {answer.sentences.map((s, i) => (
            <span key={i}>
              {i > 0 && " "}
              {s.text}
              {s.citations.map((c) => {
                const n = numbers.get(citeKey(c))!;
                return (
                  <button
                    key={citeKey(c)}
                    type="button"
                    onClick={() => openSource(c)}
                    aria-label={`Citation ${n}: open source`}
                    className="ml-0.5 rounded border border-[#c7d7fe] bg-link-bg px-[5px] py-px align-super text-[11px] font-bold leading-none text-link tabular-nums hover:bg-[#dbe6ff]"
                  >
                    {n}
                  </button>
                );
              })}
            </span>
          ))}
        </p>
        <div className="mt-1.5 border-t border-line pt-3">
          <h3 className="mb-1.5 text-[11px] font-bold uppercase tracking-[0.06em] text-muted">Sources</h3>
          <ol className="m-0 list-decimal space-y-3 pl-[1.4em] text-[13px]">
            {order.map((q) => (
              <li key={citeKey(q)} data-testid="reference">
                <button
                  type="button"
                  onClick={() => openSource(q)}
                  className="p-0 text-left text-link hover:underline"
                >
                  {q.speaker_label}: {q.source_title}
                  {q.occurred_on !== null && <>, {q.occurred_on}</>}
                </button>
                <div className="mt-1.5">
                  <Quote quote={q} />
                </div>
              </li>
            ))}
          </ol>
        </div>
      </div>
      <TraceFooter answer={answer} />
    </div>
  );
}

function Notice({
  question,
  heading,
  body,
  answer,
  tone = "amber",
}: {
  question: string;
  heading: string;
  body: string;
  answer?: AskAnswer;
  tone?: "amber" | "red";
}) {
  return (
    <div className="mt-[26px] rounded-xl border border-line bg-white" data-testid="notice">
      <div className={`rounded-tl-xl border-l-4 px-7 py-6 ${tone === "amber" ? "border-amber" : "border-red"}`}>
        <p className="mb-2.5 text-[13px] font-semibold text-muted">{question}</p>
        <h2 className={`mb-2 flex items-center gap-2 text-[20px] ${tone === "amber" ? "text-amber" : "text-red"}`}>
          <Icon name="alert" size={20} />
          {heading}
        </h2>
        <p className="text-base leading-[1.6]" role="status">
          {body}
        </p>
      </div>
      {answer && <TraceFooter answer={answer} />}
    </div>
  );
}

export function Ask() {
  const [value, setValue] = useState("");
  const [state, setState] = useState<State>({ kind: "idle" });
  const seq = useRef(0);

  const trimmed = value.trim();
  const valid = trimmed.length >= ASK_MIN_QUESTION_CHARS && value.length <= ASK_MAX_QUESTION_CHARS;

  async function run(question: string): Promise<void> {
    const q = question.trim();
    if (q.length < ASK_MIN_QUESTION_CHARS || q.length > ASK_MAX_QUESTION_CHARS) return;
    const mine = ++seq.current;
    setState({ kind: "thinking", question: q });
    try {
      const answer = await api.ask({ question: q });
      if (mine === seq.current) setState({ kind: "answer", question: q, answer });
    } catch (err) {
      if (mine !== seq.current) return;
      setState({
        kind: "failed",
        question: q,
        error: err instanceof ApiError ? err : new ApiError("unexpected", null, null),
      });
    }
  }

  return (
    <main className="mx-auto max-w-[1240px] px-6 pb-12 pt-7" id="main" tabIndex={-1}>
      <div className="mx-auto max-w-[800px]">
        <h1 className="text-[26px] font-extrabold">Ask the evidence</h1>
        <p className="mt-1 max-w-[70ch] text-sm text-muted">
          Answers use only this company's own sources: meetings, documents and the survey. Every claim is
          cited. If the sources don't cover your question, you'll be told.
        </p>
        <form
          className="mt-5 flex gap-2"
          onSubmit={(e) => {
            e.preventDefault();
            void run(value);
          }}
        >
          <label htmlFor="ask-input" className="sr-only">
            Your question
          </label>
          <input
            id="ask-input"
            className="flex-1 rounded-[10px] border border-line-2 bg-white px-4 py-3 text-base text-ink focus-visible:border-link focus-visible:outline-offset-0"
            placeholder="Ask a question about the evidence…"
            autoComplete="off"
            maxLength={ASK_MAX_QUESTION_CHARS}
            value={value}
            onChange={(e) => setValue(e.target.value)}
            aria-describedby="ask-count"
          />
          <button
            type="submit"
            disabled={!valid || state.kind === "thinking"}
            className="inline-flex items-center justify-center rounded-lg bg-ink px-4 py-2.5 text-sm font-semibold text-white hover:bg-[#1e293b] disabled:cursor-default disabled:opacity-45"
          >
            Ask
          </button>
        </form>
        <p id="ask-count" className="mt-1 text-right text-xs text-muted tabular-nums">
          {value.length} / {ASK_MAX_QUESTION_CHARS}
        </p>
        <div className="mt-3 flex flex-wrap gap-2" role="group" aria-label="Suggested questions">
          {SUGGESTIONS.map((s) => (
            <button
              key={s}
              type="button"
              className="rounded-full border border-line-2 bg-white px-3.5 py-1.5 text-[13px] font-medium hover:border-ink"
              onClick={() => {
                setValue(s);
                void run(s);
              }}
            >
              {s}
            </button>
          ))}
        </div>

        <div aria-live="polite">
          {state.kind === "thinking" && (
            <p className="mt-6 flex items-center gap-2.5 text-sm text-muted" role="status">
              <Spinner /> Searching the company sources…
            </p>
          )}
          {state.kind === "answer" && <AnswerView state={state} />}
          {state.kind === "failed" && <FailedView state={state} />}
        </div>
      </div>
    </main>
  );
}

function AnswerView({ state }: { state: Extract<State, { kind: "answer" }> }) {
  const { question, answer } = state;
  switch (answer.status) {
    case "answered":
      return <Answered question={question} answer={answer} />;
    case "insufficient_evidence":
      return (
        <Notice
          question={question}
          heading="The evidence is not there"
          body={answer.message ?? "The sources do not cover this question. Nothing has been guessed."}
          answer={answer}
        />
      );
    case "refused":
      return (
        <Notice
          question={question}
          heading="This question can't be answered"
          body={answer.message ?? "This question is outside what the evidence tool can answer."}
          answer={answer}
        />
      );
    case "rate_limited":
      return (
        <Notice
          question={question}
          heading="Too many questions"
          body={answer.message ?? "Wait a minute, then ask again."}
          answer={answer}
        />
      );
    case "error":
      return (
        <Notice
          question={question}
          heading="Something went wrong"
          body={answer.message ?? "The answer could not be produced. Try again."}
          answer={answer}
          tone="red"
        />
      );
  }
}

function FailedView({ state }: { state: Extract<State, { kind: "failed" }> }) {
  const { error, question } = state;
  if (error.kind === "rate_limited")
    return (
      <Notice question={question} heading="Too many questions" body="You can ask 10 questions a minute. Wait a moment, then ask again." />
    );
  if (error.kind === "validation")
    return (
      <Notice
        question={question}
        heading="That question can't be sent"
        body={`Questions must be ${ASK_MIN_QUESTION_CHARS} to ${ASK_MAX_QUESTION_CHARS} characters, with no control characters.`}
      />
    );
  return <Notice question={question} heading="Something went wrong" body={errorText(error)} tone="red" />;
}
