import { splitRedactions } from "../ui/format";

/**
 * Text as served, as React text nodes. The server's "[phone number removed]" marker is
 * wrapped in a chip; the characters themselves are unchanged (textContent is identical).
 */
export function RedactedText({ text }: { text: string }) {
  return (
    <>
      {splitRedactions(text).map((p, i) =>
        p.redacted ? (
          <span
            key={i}
            className="whitespace-nowrap rounded-sm border border-dashed border-line-2 bg-[#eef1f5] px-1 text-[0.82em] font-semibold text-ink-2"
          >
            {p.text}
          </span>
        ) : (
          p.text
        ),
      )}
    </>
  );
}
