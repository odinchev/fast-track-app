import { useRef } from "react";
import type { QuarantineSummaryOut, RunMetricsOut } from "../api/types";
import { errorText, type Remote } from "../api/useApi";
import { fmtMs, fmtUsd } from "../ui/format";
import { Spinner } from "../ui/Icon";
import { useFocusTrap } from "../ui/useFocusTrap";

/** The bar's run stats: cost, time to first finding, and the quarantine link. */
export function RunStats({
  run,
  onOpenRun,
  onOpenQuarantine,
}: {
  run: Remote<RunMetricsOut>;
  onOpenRun: () => void;
  onOpenQuarantine: () => void;
}) {
  if (run.status !== "ok")
    return (
      <div className="ml-auto flex items-center gap-3.5 text-xs text-muted">
        {run.status === "loading" ? "Loading run…" : "Run stats unavailable"}
      </div>
    );
  const m = run.data;
  return (
    <div className="ml-auto flex items-center gap-3.5 text-xs text-muted" data-testid="run-stats">
      <span>
        Run cost <b className="font-semibold text-ink-2 tabular-nums">{fmtUsd(m.cost_usd)}</b>
      </span>
      <span aria-hidden="true" className="size-[3px] rounded-full bg-line-2" />
      <span>
        First finding <b className="font-semibold text-ink-2 tabular-nums">{fmtMs(m.first_finding_ms)}</b>
      </span>
      <span aria-hidden="true" className="size-[3px] rounded-full bg-line-2" />
      <button type="button" onClick={onOpenRun} aria-haspopup="dialog" className="rounded-md px-1.5 py-1 font-semibold text-link hover:underline">
        Run details
      </button>
      <button
        type="button"
        onClick={onOpenQuarantine}
        aria-haspopup="dialog"
        className="rounded-md px-1.5 py-1 text-xs font-semibold text-amber underline underline-offset-2 hover:bg-amber-bg"
      >
        {m.records_quarantined} quarantined {m.records_quarantined === 1 ? "record" : "records"}
      </button>
    </div>
  );
}

function Dialog({
  title,
  lede,
  onClose,
  children,
}: {
  title: string;
  lede: string;
  onClose: () => void;
  children: React.ReactNode;
}) {
  const ref = useRef<HTMLDivElement>(null);
  const closeRef = useRef<HTMLButtonElement>(null);
  useFocusTrap(ref, onClose, closeRef);
  return (
    <div
      className="fixed inset-0 z-30 grid place-items-center bg-ink/40 p-5"
      onClick={(e) => {
        if (e.target === e.currentTarget) onClose();
      }}
    >
      <div
        ref={ref}
        role="dialog"
        aria-modal="true"
        aria-labelledby="dlg-title"
        className="max-h-[90vh] w-[min(680px,100%)] overflow-auto rounded-xl bg-white px-6 py-[22px] shadow-[0_20px_48px_rgba(15,23,42,0.25)]"
      >
        <h2 id="dlg-title" className="text-[19px]">
          {title}
        </h2>
        <p className="mb-3.5 mt-1 text-sm text-muted">{lede}</p>
        {children}
        <div className="mt-4 flex justify-end">
          <button
            ref={closeRef}
            type="button"
            onClick={onClose}
            className="rounded-lg border border-line-2 bg-white px-4 py-2.5 text-sm font-semibold hover:bg-soft"
          >
            Close
          </button>
        </div>
      </div>
    </div>
  );
}

function Loading() {
  return (
    <p className="flex items-center gap-2 text-sm text-muted" role="status">
      <Spinner /> Loading…
    </p>
  );
}

export function RunDialog({ run, onClose }: { run: Remote<RunMetricsOut>; onClose: () => void }) {
  return (
    <Dialog title="Run details" lede="Cost and timing of the analysis that produced what you see." onClose={onClose}>
      {run.status === "loading" && <Loading />}
      {run.status === "error" && (
        <p role="alert" className="text-sm font-semibold text-red">
          {errorText(run.error)}
        </p>
      )}
      {run.status === "ok" && (
        <dl className="m-0 grid grid-cols-[auto_1fr] gap-x-6 gap-y-1.5 text-[13px]" data-testid="run-metrics">
          {(
            [
              ["Run cost", fmtUsd(run.data.cost_usd)],
              ["Wall time", fmtMs(run.data.wall_ms)],
              ["Time to first finding", fmtMs(run.data.first_finding_ms)],
              ["Model calls", String(run.data.llm_calls)],
              ["Input tokens", run.data.input_tokens.toLocaleString("en")],
              ["Output tokens", run.data.output_tokens.toLocaleString("en")],
              ["Cache read tokens", run.data.cache_read_tokens.toLocaleString("en")],
              ["Cache write tokens", run.data.cache_write_tokens.toLocaleString("en")],
              ["Ask answers", String(run.data.ask_answers)],
              ["Ask latency p50", fmtMs(run.data.ask_p50_ms)],
              ["Ask latency p95", fmtMs(run.data.ask_p95_ms)],
              ["Records loaded", String(run.data.records_loaded)],
              ["Records quarantined", String(run.data.records_quarantined)],
              ["Run status", run.data.status],
              ["Analysis status", run.data.derive_status],
              ["Started", run.data.started_at],
            ] as const
          ).map(([k, v]) => (
            <div key={k} className="contents">
              <dt className="font-medium text-muted">{k}</dt>
              <dd className="m-0 font-semibold tabular-nums text-ink-2">{v}</dd>
            </div>
          ))}
        </dl>
      )}
    </Dialog>
  );
}

export function QuarantineDialog({
  rows,
  onClose,
}: {
  rows: Remote<QuarantineSummaryOut[]>;
  onClose: () => void;
}) {
  const total = rows.status === "ok" ? rows.data.reduce((n, r) => n + r.count, 0) : null;
  return (
    <Dialog
      title={total === null ? "Quarantined records" : `${total} quarantined ${total === 1 ? "record" : "records"}`}
      lede="Set aside before analysis. None of these feed any finding or answer."
      onClose={onClose}
    >
      {rows.status === "loading" && <Loading />}
      {rows.status === "error" && (
        <p role="alert" className="text-sm font-semibold text-red">
          {errorText(rows.error)}
        </p>
      )}
      {rows.status === "ok" && rows.data.length === 0 && <p className="text-sm text-muted">Nothing was quarantined.</p>}
      {rows.status === "ok" && rows.data.length > 0 && (
        <table className="w-full border-collapse text-[13px]">
          <thead>
            <tr>
              {["Rule", "Outcome", "Count", "Where"].map((h) => (
                <th
                  key={h}
                  scope="col"
                  className="border-b border-line-2 p-2 text-left text-[11px] font-bold uppercase tracking-[0.06em] text-muted"
                >
                  {h}
                </th>
              ))}
            </tr>
          </thead>
          <tbody>
            {rows.data.map((r) => (
              <tr key={`${r.rule}:${r.disposition}`}>
                <td className="whitespace-nowrap border-b border-line px-2 py-2.5 align-top font-semibold">{r.rule}</td>
                <td className="border-b border-line px-2 py-2.5 align-top text-ink-2">{r.disposition}</td>
                <td className="border-b border-line px-2 py-2.5 align-top tabular-nums text-ink-2">{r.count}</td>
                <td className="border-b border-line px-2 py-2.5 align-top text-ink-2">
                  {r.locators.length === 0 ? (
                    "n/a"
                  ) : (
                    <ul className="m-0 list-none p-0">
                      {r.locators.map((l, i) => (
                        <li key={i}>{l}</li>
                      ))}
                    </ul>
                  )}
                  {r.count > r.locators.length && r.locators.length > 0 && (
                    <span className="text-muted">and {r.count - r.locators.length} more</span>
                  )}
                </td>
              </tr>
            ))}
          </tbody>
        </table>
      )}
    </Dialog>
  );
}
