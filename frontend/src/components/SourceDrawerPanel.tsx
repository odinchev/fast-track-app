import { useRef, useState } from "react";
import { api } from "../api/client";
import type { QuoteOut, SourceKind, SourceLine } from "../api/types";
import { errorText, useRemote } from "../api/useApi";
import { Icon, Spinner } from "../ui/Icon";
import { useFocusTrap } from "../ui/useFocusTrap";
import { Badge, SENSITIVE_LABEL } from "./Quote";
import { RedactedText } from "./RedactedText";

const KIND_LABEL: Record<SourceKind, string> = {
  meeting_turn: "Meeting",
  survey_answer: "Survey answer",
  survey_question: "Survey question",
  doc_line: "Document",
  company_item: "Company profile",
};

const MARK =
  "rounded-[2px] bg-[#fef08a] px-[3px] font-semibold text-ink shadow-[0_2px_0_#ca8a04]";

/** Collapsed stand-in for sensitive text (D-18). The text is not in the DOM. */
function SensitiveGate({ onShow, what }: { onShow: () => void; what: string }) {
  return (
    <div className="rounded-md border border-dashed border-line-2 bg-white px-3 py-2 text-sm">
      <p className="font-semibold text-ink-2">{SENSITIVE_LABEL}</p>
      <button type="button" className="mt-1 text-xs font-semibold text-link hover:underline" onClick={onShow}>
        {what}
      </button>
    </div>
  );
}

/** Offsets are Python code points, so slice by code point, not UTF-16 unit. */
function sliceCp(text: string, start: number, end?: number): string {
  return Array.from(text).slice(start, end).join("");
}

function ContextLine({ line }: { line: SourceLine }) {
  const [shown, setShown] = useState(!line.sensitive);
  if (!shown) return <SensitiveGate what="Show sensitive text" onShow={() => setShown(true)} />;
  return (
    <p
      style={{ whiteSpace: "pre-wrap" }}
      lang={line.lang === "non_en" ? "und" : undefined}
      className="quote-text text-sm leading-[1.65] text-muted"
    >
      <RedactedText text={line.text} />
    </p>
  );
}

function FocusLine({
  line,
  quote,
  shown,
  onShow,
}: {
  line: SourceLine;
  quote: QuoteOut;
  shown: boolean;
  onShow: () => void;
}) {
  if (!shown) return <SensitiveGate what="Show sensitive text" onShow={onShow} />;
  const slice = sliceCp(line.text, quote.start, quote.end);
  const exact = slice === quote.text && slice.length > 0;
  return (
    <>
      <p
        style={{ whiteSpace: "pre-wrap" }}
        lang={quote.lang === "non_en" || line.lang === "non_en" ? "und" : undefined}
        className="quote-text text-sm leading-[1.65] text-ink-2"
      >
        {exact ? (
          <>
            {sliceCp(line.text, 0, quote.start)}
            <mark className={MARK}>
              <RedactedText text={slice} />
            </mark>
            {sliceCp(line.text, quote.end)}
          </>
        ) : (
          <mark className={MARK}>
            <RedactedText text={line.text} />
          </mark>
        )}
      </p>
      {exact && (
        <p className="mt-1 flex items-center gap-1.5 text-xs font-semibold text-green">
          <Icon name="shield" size={13} />
          The highlighted words are an exact match with the source line.
        </p>
      )}
    </>
  );
}

export function SourceDrawerPanel({ quote, onClose }: { quote: QuoteOut; onClose: () => void }) {
  const ref = useRef<HTMLElement>(null);
  const closeRef = useRef<HTMLButtonElement>(null);
  useFocusTrap(ref, onClose, closeRef);
  const remote = useRemote((signal) => api.source(quote.span_id, { signal }), [quote.span_id]);
  const [focusShown, setFocusShown] = useState<boolean | null>(null); // null = not chosen yet

  return (
    <>
      <div className="fixed inset-0 z-20 bg-ink/40" onClick={onClose} aria-hidden="true" />
      <aside
        ref={ref}
        role="dialog"
        aria-modal="true"
        aria-labelledby="drawer-title"
        className="fixed inset-y-0 right-0 z-[21] flex w-[min(540px,100%)] flex-col bg-white shadow-[-12px_0_32px_rgba(15,23,42,0.18)]"
      >
        <div className="flex items-start gap-3 border-b border-line px-6 py-[18px]">
          <div>
            <div className="text-[11px] font-bold uppercase tracking-[0.06em] text-muted">
              {remote.status === "ok"
                ? `${KIND_LABEL[remote.data.source_kind]}${remote.data.subtitle ? ` · ${remote.data.subtitle}` : ""}`
                : "Source"}
            </div>
            <h2 id="drawer-title" className="mt-0.5 text-[19px] font-bold">
              {remote.status === "ok" ? remote.data.title : "Source"}
            </h2>
          </div>
          <button
            ref={closeRef}
            type="button"
            aria-label="Close source"
            onClick={onClose}
            className="ml-auto grid size-[34px] flex-none place-items-center rounded-lg border border-line-2 bg-white hover:bg-soft"
          >
            <Icon name="close" />
          </button>
        </div>
        <div className="flex-1 overflow-auto px-6 py-5">
          {remote.status === "loading" && (
            <p className="flex items-center gap-2 text-sm text-muted" role="status">
              <Spinner /> Loading source…
            </p>
          )}
          {remote.status === "error" && (
            <p role="alert" className="rounded-lg bg-red-bg px-3 py-2 text-sm font-semibold text-red">
              {errorText(remote.error)}
            </p>
          )}
          {remote.status === "ok" && (
            <>
              <div className="mb-4 flex flex-wrap gap-2">
                {quote.sensitive && <Badge>{SENSITIVE_LABEL}</Badge>}
                {remote.data.trust === "external" && <Badge tone="amber">External source</Badge>}
                {remote.data.injection_suspect && <Badge tone="red">Possible injection</Badge>}
                {quote.self_identifying && <Badge tone="amber">May identify the speaker</Badge>}
              </div>
              {remote.data.attendees.length > 0 && (
                <section className="mb-4 text-[13px]">
                  <h3 className="text-xs font-semibold text-muted">Attendees</h3>
                  <ul className="m-0 mt-1 flex list-none flex-wrap gap-1.5 p-0">
                    {remote.data.attendees.map((a, i) => (
                      <li key={i} className="rounded-full border border-line px-2 py-0.5 font-medium">
                        {a}
                      </li>
                    ))}
                  </ul>
                </section>
              )}
              <div className="rounded-lg border border-line bg-soft px-5 py-[18px]">
                {remote.data.lines.map((line, i) => (
                  <div
                    key={i}
                    className={`mb-2.5 last:mb-0 ${line.is_focus ? "" : "text-muted"}`}
                    data-focus={line.is_focus ? "true" : undefined}
                  >
                    {(line.label !== null || line.time !== null) && (
                      <div className="text-xs font-semibold text-ink-2">
                        {line.time !== null && <span className="tabular-nums">{line.time} </span>}
                        {line.label}
                      </div>
                    )}
                    {line.is_focus ? (
                      <FocusLine
                        line={line}
                        quote={quote}
                        shown={focusShown ?? !(quote.sensitive || line.sensitive)}
                        onShow={() => setFocusShown(true)}
                      />
                    ) : (
                      <ContextLine line={line} />
                    )}
                  </div>
                ))}
              </div>
              {quote.gloss_en !== null && (focusShown ?? !(quote.sensitive || remote.data.lines.some((l) => l.is_focus && l.sensitive))) && (
                <p className="mt-3 text-[13px] text-muted">
                  <b className="font-semibold text-ink-2">Machine translation of the highlighted text:</b>{" "}
                  <span lang="en">{quote.gloss_en}</span>
                </p>
              )}
            </>
          )}
        </div>
      </aside>
    </>
  );
}
