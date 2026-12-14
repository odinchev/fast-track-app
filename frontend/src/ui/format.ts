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

/** Gap = leadership mean − team mean, printed with its served sign (+ leaders higher, − team higher). */
export function fmtGap(v: number | null): string {
  if (v === null) return "n/a";
  const r = Math.abs(v).toFixed(1);
  if (v > 0 && r !== "0.0") return `+${r}`;
  if (v < 0 && r !== "0.0") return `−${r}`;
  return "0.0";
}

/** Plain-words version of the gap, for aria-labels and the rank explanation. */
export function gapWords(v: number | null): string {
  if (v === null) return "Gap hidden";
  const r = Math.abs(v).toFixed(1);
  if (v > 0 && r !== "0.0") return `Leaders score ${r} higher than the team`;
  if (v < 0 && r !== "0.0") return `Team scores ${r} higher than leaders`;
  return "No gap: leaders and team score the same";
}

/** Tone for a gap: red at >= 4.5, amber above 0, and neutral when there is no leader-over-team gap. */
export function gapTone(gap: number | null): "red" | "amber" | "none" {
  if (gap === null || gap <= 0) return "none";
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
