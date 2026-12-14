export function fmtMs(ms: number | null): string {
  if (ms === null) return "n/a";
  if (ms < 1000) return `${ms} ms`;
  return `${(ms / 1000).toFixed(1)}s`;
}

export function fmtUsd(v: number): string {
  return `$${v.toFixed(v < 1 ? 4 : 2)}`;
}

export function fmtScore(v: number | null): string {
  return v === null ? "n/a" : v.toFixed(1);
}

export function fmtGap(v: number | null): string {
  if (v === null) return "n/a";
  return `−${Math.abs(v).toFixed(1)}`; // the prototype's "−4.5" style (minus sign)
}

/** Tone for a gap: the prototype's red at >= 4.5, otherwise amber. */
export function gapTone(gap: number | null): "red" | "amber" | "none" {
  if (gap === null) return "none";
  return gap >= 4.5 ? "red" : "amber";
}

export const GAP_TONE_CLASSES = {
  red: { chip: "text-red bg-red-bg", text: "text-red", cell: "bg-red-bg text-red" },
  amber: { chip: "text-amber bg-amber-bg", text: "text-amber", cell: "bg-amber-bg text-amber" },
  none: { chip: "text-muted bg-soft", text: "text-muted", cell: "bg-soft text-muted" },
} as const;

const REDACTION = "[phone number removed]";

/** Splits text around the phone-redaction marker. Concatenating the parts gives the input back. */
export function splitRedactions(text: string): { text: string; redacted: boolean }[] {
  const parts: { text: string; redacted: boolean }[] = [];
  let i = 0;
  while (i < text.length) {
    const at = text.indexOf(REDACTION, i);
    if (at === -1) {
      parts.push({ text: text.slice(i), redacted: false });
      break;
    }
    if (at > i) parts.push({ text: text.slice(i, at), redacted: false });
    parts.push({ text: REDACTION, redacted: true });
    i = at + REDACTION.length;
  }
  return parts;
}
