import { useId, useState } from "react";
import type { QuoteOut } from "../api/types";
import { Icon } from "../ui/Icon";
import { RedactedText } from "./RedactedText";

/** Quotes longer than this are clamped in the card (scroll or expand); the text is never cut. */
export const CLAMP_CHARS = 280;

export const SENSITIVE_LABEL = "Sensitive — do not read aloud";

export function Badge({
  children,
  tone = "neutral",
}: {
  children: React.ReactNode;
  tone?: "neutral" | "amber" | "red";
}) {
  const tones = {
    neutral: "border-line-2 text-muted",
    amber: "border-amber text-amber bg-amber-bg",
    red: "border-red text-red bg-red-bg",
  } as const;
  return (
    <span className={`rounded-full border px-2 text-[11px] font-medium ${tones[tone]}`}>
      {children}
    </span>
  );
}

export function Badges({ quote, showSensitive = true }: { quote: QuoteOut; showSensitive?: boolean }) {
  return (
    <>
      {quote.sensitive && showSensitive && <Badge>{SENSITIVE_LABEL}</Badge>}
      {quote.trust === "external" && <Badge tone="amber">External source</Badge>}
      {quote.injection_suspect && <Badge tone="red">Possible injection</Badge>}
      {quote.self_identifying && <Badge tone="amber">May identify the speaker</Badge>}
    </>
  );
}

const LABEL_HINT: Record<string, string> = {
  name: "Named with consent",
  role: "Consent withheld · role shown",
  team: "Consent withheld · team shown",
  generic: "Consent withheld · generic label",
};

export function Speaker({ quote }: { quote: QuoteOut }) {
  const named = quote.label_kind === "name";
  const hint = quote.label_kind ? LABEL_HINT[quote.label_kind] : undefined;
  return (
    <span className="inline-flex items-center gap-1 font-semibold text-ink-2" title={hint}>
      <span className={named ? "text-green" : ""}>
        <Icon name={named ? "check" : quote.label_kind ? "hide" : "user"} size={13} />
      </span>
      <span>
        <span data-testid="speaker-label">{quote.speaker_label}</span>
        {quote.speaker_role !== null && (
          <span className="font-normal" data-testid="speaker-role">
            {", "}
            {quote.speaker_role}
          </span>
        )}
      </span>
    </span>
  );
}

export interface QuoteProps {
  quote: QuoteOut;
  /** Larger type for the leadership column. */
  emphasis?: boolean;
  /** Called when "View in source" is pressed. Omit to hide the button. */
  onOpenSource?: (quote: QuoteOut) => void;
}

export function Quote({ quote, emphasis = false, onOpenSource }: QuoteProps) {
  const bodyId = useId();
  const [revealed, setRevealed] = useState(!quote.sensitive); // sensitive: collapsed by default (D-18)
  const [expanded, setExpanded] = useState(false);
  const long = quote.text.length > CLAMP_CHARS;
  const clamped = long && !expanded;
  const size = emphasis ? "text-[20px] font-semibold leading-[1.4]" : "text-[17px] font-medium leading-normal";

  return (
    <figure className="m-0 mb-[18px] border-b border-line pb-[18px] last:mb-0 last:border-b-0" data-testid="quote">
      {revealed ? (
        <>
          <blockquote
            id={bodyId}
            lang={quote.lang === "non_en" ? "und" : "en"}
            style={{ whiteSpace: "pre-wrap" }}
            tabIndex={clamped ? 0 : undefined}
            aria-label={clamped ? "Quote, scrollable" : undefined}
            className={`quote-text m-0 border-l-[3px] border-line-2 pl-3 text-ink ${size} ${clamped ? "max-h-40 overflow-y-auto" : ""}`}
          >
            <RedactedText text={quote.text} />
          </blockquote>
          {quote.gloss_en !== null && (
            <p className="mt-1.5 text-[13px] text-muted" data-testid="gloss">
              <b className="font-semibold text-ink-2">Machine translation:</b>{" "}
              <span lang="en">{quote.gloss_en}</span>
            </p>
          )}
          {(long || quote.sensitive) && (
            <div className="mt-1 flex gap-3">
              {long && (
                <button
                  type="button"
                  className="text-xs font-semibold text-link hover:underline"
                  aria-expanded={expanded}
                  aria-controls={bodyId}
                  onClick={() => setExpanded((v) => !v)}
                >
                  {expanded ? "Collapse quote" : "Show whole quote"}
                </button>
              )}
              {quote.sensitive && (
                <button
                  type="button"
                  className="text-xs font-semibold text-link hover:underline"
                  onClick={() => setRevealed(false)}
                >
                  Hide sensitive quote
                </button>
              )}
            </div>
          )}
        </>
      ) : (
        <div className="rounded-lg border border-dashed border-line-2 bg-soft px-3 py-2.5 text-sm text-ink-2">
          <p className="font-semibold">{SENSITIVE_LABEL}</p>
          <button
            type="button"
            className="mt-1 text-xs font-semibold text-link hover:underline"
            aria-expanded={false}
            onClick={() => setRevealed(true)}
          >
            Show sensitive quote
          </button>
        </div>
      )}
      <figcaption className="mt-2.5 flex flex-wrap items-center gap-x-2.5 gap-y-1.5 text-xs text-muted">
        <Speaker quote={quote} />
        <span data-testid="quote-source">
          {quote.source_title}
          {quote.occurred_on !== null && <> · {quote.occurred_on}</>}
        </span>
        {quote.score !== null && <span className="tabular-nums">Score {quote.score}/10</span>}
        <Badges quote={quote} showSensitive={revealed} />
        {onOpenSource && (
          <button
            type="button"
            onClick={() => onOpenSource(quote)}
            className="ml-auto inline-flex items-center gap-1 text-xs font-semibold text-link hover:underline"
          >
            <Icon name="doc" size={13} />
            View in source
            <span className="sr-only"> for {quote.speaker_label}</span>
          </button>
        )}
      </figcaption>
    </figure>
  );
}
