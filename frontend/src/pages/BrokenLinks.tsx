import { useEffect, useState } from "react";
import { api } from "../api/client";
import type { FindingOut, QuestionStat, RankExplanation } from "../api/types";
import { errorText, useRemote } from "../api/useApi";
import { Quote } from "../components/Quote";
import { useOpenSource } from "../components/SourceContext";
import { Icon, Spinner } from "../ui/Icon";
import { fmtGap, fmtScore, GAP_TONE_CLASSES, gapTone, gapWords } from "../ui/format";

function sevName(gap: number | null): string {
  if (gap === null) return "Gap hidden";
  const tone = gapTone(gap);
  return tone === "red" ? "Critical" : tone === "amber" ? "Significant" : "No gap against leaders";
}

function PageHead() {
  return (
    <div>
      <h1 className="text-[26px] font-extrabold">Where leaders and teams disagree most</h1>
      <p className="mt-1 max-w-[70ch] text-sm text-muted">
        Leaders and team members answered the same survey questions. These are the biggest gaps, biggest
        first. Each is backed by quotes from both sides, word for word.
      </p>
    </div>
  );
}

function StatCompare({ stat, tone }: { stat: QuestionStat; tone: "red" | "amber" | "none" }) {
  const hidden = "Hidden";
  return (
    <div className="mt-5 overflow-hidden rounded-[10px] border border-line" data-testid="stat">
      <div className="border-b border-line bg-soft px-4 py-2.5 text-[13px] text-muted">
        Survey statement, answered by both groups: <b className="font-semibold text-ink">{stat.question_text}</b>
      </div>
      <div className="grid grid-cols-[1fr_1fr_auto]">
        <div className="border-r border-line px-[18px] py-3.5">
          <div className="text-xs font-semibold text-muted">Leaders</div>
          <div className="mt-0.5 text-[34px] font-extrabold leading-[1.05] tabular-nums">
            {stat.leadership_mean === null ? hidden : fmtScore(stat.leadership_mean)}
            {stat.leadership_mean !== null && <small className="text-[15px] font-semibold text-muted"> / 10</small>}
          </div>
          <div className="text-xs text-muted tabular-nums">{stat.leadership_n} leaders answered</div>
        </div>
        <div className="border-r border-line px-[18px] py-3.5">
          <div className="text-xs font-semibold text-muted">Team</div>
          <div className="mt-0.5 text-[34px] font-extrabold leading-[1.05] tabular-nums">
            {stat.team_mean === null ? hidden : fmtScore(stat.team_mean)}
            {stat.team_mean !== null && <small className="text-[15px] font-semibold text-muted"> / 10</small>}
          </div>
          <div className="text-xs text-muted tabular-nums">{stat.team_n} team members answered</div>
        </div>
        <div className={`flex min-w-[120px] flex-col items-center justify-center px-[22px] py-3.5 ${GAP_TONE_CLASSES[tone].cell}`}>
          <b className="text-[30px] font-extrabold leading-none tabular-nums">{fmtGap(stat.gap)}</b>
          <span className="mt-1 text-[11px] font-bold uppercase tracking-[0.06em]">Gap</span>
        </div>
      </div>
      {(stat.leadership_mean === null || stat.team_mean === null) && (
        <p className="border-t border-line bg-soft px-4 py-2 text-xs text-muted">
          Too few respondents to show this average without identifying people.
        </p>
      )}
    </div>
  );
}

export function RankWhy({ rank, position }: { rank: RankExplanation; position: number }) {
  const w = rank.weights;
  return (
    <details className="mt-4 rounded-[10px] border border-line bg-soft px-4 py-2.5 text-[13px]" data-testid="rank-why">
      <summary className="cursor-pointer font-semibold text-ink-2">Why it is ranked #{position}</summary>
      <dl className="m-0 mt-2 grid grid-cols-[auto_1fr] gap-x-4 gap-y-1 text-muted">
        <dt className="font-semibold text-ink-2">Gap</dt>
        <dd className="m-0 tabular-nums">
          {rank.score_gap === null ? "hidden (too few respondents)" : `${fmtGap(rank.score_gap)} points · ${gapWords(rank.score_gap)}`}
          {w.gap !== undefined && <> · weight {w.gap}</>}
        </dd>
        <dt className="font-semibold text-ink-2">Breadth</dt>
        <dd className="m-0 tabular-nums">
          {rank.team_breadth} of {rank.team_size} team members corroborate
          {w.breadth !== undefined && <> · weight {w.breadth}</>}
        </dd>
        <dt className="font-semibold text-ink-2">Specificity</dt>
        <dd className="m-0 tabular-nums">
          {rank.specificity} of 3 (owner, due date, review)
          {w.specificity !== undefined && <> · weight {w.specificity}</>}
        </dd>
        <dt className="font-semibold text-ink-2">Score</dt>
        <dd className="m-0 tabular-nums">{rank.score.toFixed(2)}</dd>
      </dl>
    </details>
  );
}

function Summary({ text }: { text: string }) {
  return (
    <div
      className="mb-4 rounded-lg border border-dashed border-line-2 bg-soft px-3 py-2.5"
      data-testid="summary"
    >
      <p className="text-[11px] font-bold uppercase tracking-[0.07em] text-muted">
        Summary · written by the system, not a quote
      </p>
      <p className="mt-1 text-sm italic text-ink-2">{text}</p>
    </div>
  );
}

function Detail({
  finding,
  index,
  total,
  onSelect,
}: {
  finding: FindingOut;
  index: number;
  total: number;
  onSelect: (i: number) => void;
}) {
  const openSource = useOpenSource();
  const tone = gapTone(finding.rank_explanation.score_gap);
  return (
    <article className="rounded-xl border border-line bg-white" aria-live="polite" data-testid="detail">
      <div className="border-b border-line px-[30px] pb-[22px] pt-[26px]">
        <div className="flex items-center gap-2.5 text-xs font-semibold text-muted">
          <span className="tabular-nums">
            #{finding.rank} · {index + 1} of {total}
          </span>
          <span aria-hidden="true">·</span>
          <span>{finding.topic}</span>
          <span aria-hidden="true">·</span>
          <span className={`inline-flex items-center gap-1.5 font-bold ${GAP_TONE_CLASSES[tone].text}`}>
            <span aria-hidden="true" className="size-2 rounded-full bg-current" />
            {sevName(finding.rank_explanation.score_gap)}
          </span>
        </div>
        <h2 className="mt-2 max-w-[34ch] text-[26px] font-extrabold leading-tight">{finding.title}</h2>
        {finding.stats.map((s) => (
          <StatCompare key={s.question_id} stat={s} tone={gapTone(s.gap)} />
        ))}
        <RankWhy rank={finding.rank_explanation} position={finding.rank} />
      </div>
      <div className="grid grid-cols-1 md:grid-cols-2">
        <section className="px-[30px] pb-2.5 pt-[22px]" aria-labelledby={`lead-${finding.finding_id}`}>
          <h3
            id={`lead-${finding.finding_id}`}
            className="mb-3.5 text-[11px] font-bold uppercase tracking-[0.07em] text-muted"
          >
            What you promised
          </h3>
          <Summary text={finding.leadership_position} />
          {finding.leadership_quotes.map((q) => (
            <Quote key={`${q.span_id}:${q.start}:${q.end}`} quote={q} emphasis onOpenSource={openSource} />
          ))}
        </section>
        <section
          className="border-line px-[30px] pb-2.5 pt-[22px] md:border-l"
          aria-labelledby={`team-${finding.finding_id}`}
        >
          <h3
            id={`team-${finding.finding_id}`}
            className="mb-3.5 text-[11px] font-bold uppercase tracking-[0.07em] text-muted"
          >
            What the team lives
          </h3>
          <Summary text={finding.team_reality} />
          {finding.team_quotes.map((q) => (
            <Quote key={`${q.span_id}:${q.start}:${q.end}`} quote={q} onOpenSource={openSource} />
          ))}
        </section>
      </div>
      <div className="flex items-center justify-between rounded-b-xl border-t border-line bg-soft px-[30px] py-3.5 text-[13px] text-muted">
        <span>All quotes are word for word and link to their source.</span>
        <span className="flex gap-2">
          <NavButton disabled={index === 0} onClick={() => onSelect(index - 1)} dir="prev" />
          <NavButton disabled={index === total - 1} onClick={() => onSelect(index + 1)} dir="next" />
        </span>
      </div>
    </article>
  );
}

function NavButton({ dir, disabled, onClick }: { dir: "prev" | "next"; disabled: boolean; onClick: () => void }) {
  return (
    <button
      type="button"
      disabled={disabled}
      onClick={onClick}
      className="inline-flex items-center justify-center gap-2 rounded-lg border border-line-2 bg-white px-3.5 py-2 text-sm font-semibold hover:bg-soft disabled:cursor-default disabled:opacity-45"
    >
      {dir === "prev" && <Icon name="prev" />}
      {dir === "prev" ? "Previous" : "Next"}
      {dir === "next" && <Icon name="next" />}
    </button>
  );
}

export function BrokenLinks() {
  const remote = useRemote((signal) => api.findings({ signal }), []);
  const [cur, setCur] = useState(0);
  const count = remote.status === "ok" ? remote.data.length : 0;

  useEffect(() => {
    // j / k step through findings, like the prototype (never while typing or in a dialog)
    function onKey(e: KeyboardEvent): void {
      const t = e.target as HTMLElement | null;
      if (t && /^(input|textarea|select)$/i.test(t.tagName)) return;
      if (document.querySelector('[role="dialog"]')) return;
      if (e.metaKey || e.ctrlKey || e.altKey) return;
      if (e.key === "j") setCur((c) => Math.min(c + 1, Math.max(count - 1, 0)));
      if (e.key === "k") setCur((c) => Math.max(c - 1, 0));
    }
    document.addEventListener("keydown", onKey);
    return () => document.removeEventListener("keydown", onKey);
  }, [count]);

  return (
    <main className="mx-auto max-w-[1240px] px-6 pb-12 pt-7" id="main" tabIndex={-1}>
      <PageHead />
      {remote.status === "loading" && (
        <p className="mt-8 flex items-center gap-2.5 text-sm text-muted" role="status">
          <Spinner /> Loading findings…
        </p>
      )}
      {remote.status === "error" && (
        <p role="alert" className="mt-8 rounded-lg border border-red bg-red-bg px-4 py-3 text-sm font-semibold text-red">
          {errorText(remote.error)}
        </p>
      )}
      {remote.status === "ok" && remote.data.length === 0 && (
        <p className="mt-8 rounded-lg border border-line bg-white px-4 py-3 text-sm text-muted">
          No findings have been published yet.
        </p>
      )}
      {remote.status === "ok" && remote.data.length > 0 && (
        <div className="mt-[22px] grid grid-cols-1 items-start gap-6 lg:grid-cols-[340px_1fr]">
          <nav
            aria-label="Disagreements"
            className="top-[76px] overflow-hidden rounded-xl border border-line bg-white lg:sticky"
          >
            <div className="flex justify-between border-b border-line px-4 py-3 text-[11px] font-bold uppercase tracking-[0.06em] text-muted">
              <span>Top disagreements</span>
              <span>Gap</span>
            </div>
            {remote.data.map((f, i) => {
              const tone = gapTone(f.rank_explanation.score_gap);
              return (
                <button
                  key={f.finding_id}
                  type="button"
                  aria-current={i === cur}
                  onClick={() => setCur(i)}
                  className={`grid w-full grid-cols-[28px_1fr_auto] items-start gap-2.5 border-b border-l-[3px] border-line px-4 py-3.5 text-left last:border-b-0 hover:bg-soft ${
                    i === cur ? "border-l-ink bg-link-bg" : "border-l-transparent bg-white"
                  }`}
                >
                  <span className="text-xl font-extrabold leading-[1.1] tabular-nums">{f.rank}</span>
                  <span>
                    <span className="text-[11px] font-semibold uppercase tracking-[0.05em] text-muted">{f.topic}</span>
                    <span className="mt-0.5 block text-sm font-semibold leading-snug">{f.title}</span>
                  </span>
                  <span
                    className={`whitespace-nowrap rounded-md px-2 py-0.5 text-[13px] font-extrabold tabular-nums ${GAP_TONE_CLASSES[tone].chip}`}
                    aria-label={gapWords(f.rank_explanation.score_gap)}
                  >
                    {fmtGap(f.rank_explanation.score_gap)}
                  </span>
                </button>
              );
            })}
            <div className="border-t border-line bg-soft px-4 py-3 text-xs text-muted">
              Gap = leaders' score minus team score on the same question (out of 10).
            </div>
          </nav>
          <Detail
            finding={remote.data[Math.min(cur, remote.data.length - 1)]!}
            index={Math.min(cur, remote.data.length - 1)}
            total={remote.data.length}
            onSelect={setCur}
          />
        </div>
      )}
    </main>
  );
}
