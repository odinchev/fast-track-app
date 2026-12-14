import { render, screen, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { afterEach, describe, expect, it, vi } from "vitest";
import type { SourceDrawer } from "../api/types";
import { DRAWER, NON_ENGLISH_QUOTE, SENSITIVE_QUOTE, quote } from "../mocks/fixtures";
import { mockFetch } from "../test/mockFetch";
import { SourceDrawerPanel } from "./SourceDrawerPanel";

afterEach(() => vi.unstubAllGlobals());

const drawer = (over: Partial<SourceDrawer>): SourceDrawer => ({ ...DRAWER, ...over });

describe("source drawer sensitivity and language", () => {
  it("hides the machine translation of a sensitive non-English quote until revealed", async () => {
    const q = { ...NON_ENGLISH_QUOTE, sensitive: true };
    mockFetch({
      [`GET /api/spans/${q.span_id}/source`]: drawer({
        focus_span_id: q.span_id,
        lines: [
          { span_id: q.span_id, label: null, time: null, text: q.text, is_focus: true, sensitive: true, lang: "non_en" },
        ],
      }),
    });
    render(<SourceDrawerPanel quote={q} onClose={() => undefined} />);
    const dialog = await screen.findByRole("dialog");
    await within(dialog).findByText("Sensitive — do not read aloud", { selector: "p" });
    expect(screen.queryByText(/The rota never changes/)).toBeNull();
    expect(screen.queryByText(q.text)).toBeNull();
    await userEvent.click(within(dialog).getByRole("button", { name: "Show sensitive text" }));
    expect(screen.getByText(/The rota never changes/)).toBeInTheDocument();
    expect(dialog.querySelector("mark")!.closest("p")).toHaveAttribute("lang", "und");
  });

  it("collapses sensitive context lines and marks non-English ones", async () => {
    const q = quote();
    mockFetch({
      [`GET /api/spans/${q.span_id}/source`]: drawer({
        lines: [
          { span_id: "a", label: "X", time: null, text: "Private health detail.", is_focus: false, sensitive: true, lang: "en" },
          { span_id: "b", label: "Y", time: null, text: "Dobur den.", is_focus: false, sensitive: false, lang: "non_en" },
          { span_id: q.span_id, label: "Z", time: null, text: q.text, is_focus: true, sensitive: false, lang: "en" },
        ],
      }),
    });
    render(<SourceDrawerPanel quote={q} onClose={() => undefined} />);
    const dialog = await screen.findByRole("dialog");
    await within(dialog).findByText("Sensitive — do not read aloud", { selector: "p" });
    expect(screen.queryByText("Private health detail.")).toBeNull();
    expect(screen.getByText("Dobur den.")).toHaveAttribute("lang", "und");
    await userEvent.click(within(dialog).getByRole("button", { name: "Show sensitive text" }));
    expect(screen.getByText("Private health detail.")).toBeInTheDocument();
  });

  it("collapses the focus line when the opened quote is sensitive", async () => {
    mockFetch({
      [`GET /api/spans/${SENSITIVE_QUOTE.span_id}/source`]: drawer({
        lines: [
          { span_id: SENSITIVE_QUOTE.span_id, label: null, time: null, text: SENSITIVE_QUOTE.text, is_focus: true, sensitive: false, lang: "en" },
        ],
      }),
    });
    render(<SourceDrawerPanel quote={SENSITIVE_QUOTE} onClose={() => undefined} />);
    await screen.findByText("Sensitive — do not read aloud", { selector: "p" });
    expect(screen.queryByText(SENSITIVE_QUOTE.text)).toBeNull();
  });
});

describe("source drawer offsets are code points", () => {
  it("highlights the exact quote when an emoji precedes it", async () => {
    const lineText = "Ok 😀 we will stagger shifts.";
    const text = "we will stagger shifts.";
    const start = Array.from("Ok 😀 ").length; // 5 code points, 6 UTF-16 units
    const q = quote({ text, start, end: start + Array.from(text).length });
    mockFetch({
      [`GET /api/spans/${q.span_id}/source`]: drawer({
        lines: [{ span_id: q.span_id, label: "A", time: null, text: lineText, is_focus: true, sensitive: false, lang: "en" }],
      }),
    });
    render(<SourceDrawerPanel quote={q} onClose={() => undefined} />);
    const dialog = await screen.findByRole("dialog");
    await within(dialog).findByText(/exact match/i);
    expect(dialog.querySelector("mark")!.textContent).toBe(text);
  });
});
