import { render, screen, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { describe, expect, it, vi } from "vitest";
import {
  EXTERNAL_QUOTE,
  LEAD_QUOTE,
  NON_ENGLISH_QUOTE,
  PHONE_QUOTE,
  SENSITIVE_QUOTE,
  TEAM_QUOTE,
  quote,
} from "../mocks/fixtures";
import { Quote } from "./Quote";

describe("AC-U1 quotes are text with pre-wrap", () => {
  it("renders the exact served text in a pre-wrap blockquote", () => {
    render(<Quote quote={TEAM_QUOTE} />);
    const bq = screen.getByRole("blockquote");
    expect(bq.tagName).toBe("BLOCKQUOTE");
    expect(bq.textContent).toBe(TEAM_QUOTE.text); // no trimming, collapsing, quote marks or ellipsis
    expect(bq).toHaveStyle({ whiteSpace: "pre-wrap" });
  });

  it("keeps markup-looking text as text", () => {
    const evil = quote({ text: '<img src=x onerror="alert(1)"> & <b>bold</b>', end: 44 });
    const { container } = render(<Quote quote={evil} />);
    expect(screen.getByRole("blockquote").textContent).toBe(evil.text);
    expect(container.querySelector("img")).toBeNull();
    expect(container.querySelector("b")).toBeNull();
  });

  it("never truncates long quotes: clamps the box and offers the whole text", async () => {
    const long = "word ".repeat(200) + "end";
    render(<Quote quote={quote({ text: long, end: long.length })} />);
    const bq = screen.getByRole("blockquote");
    expect(bq.textContent).toBe(long);
    expect(bq.className).toContain("overflow-y-auto");
    await userEvent.click(screen.getByRole("button", { name: "Show whole quote" }));
    expect(bq.className).not.toContain("overflow-y-auto");
    expect(bq.textContent).toBe(long);
  });

  it("shows the phone-redaction marker unchanged", () => {
    render(<Quote quote={PHONE_QUOTE} />);
    expect(screen.getByRole("blockquote").textContent).toBe(PHONE_QUOTE.text);
  });

  it("shows the speaker label exactly as served, and the role only when served", () => {
    const { unmount } = render(<Quote quote={LEAD_QUOTE} />);
    expect(screen.getByTestId("speaker-label").textContent).toBe("Maren Tolliver");
    expect(screen.getByTestId("speaker-role").textContent).toBe(", Head of Operations");
    unmount();
    render(<Quote quote={TEAM_QUOTE} />);
    expect(screen.getByTestId("speaker-label").textContent).toBe("Someone in Packing");
    expect(screen.queryByTestId("speaker-role")).toBeNull();
  });

  it("offers View in source when a handler is given", async () => {
    const open = vi.fn();
    render(<Quote quote={LEAD_QUOTE} onOpenSource={open} />);
    await userEvent.click(screen.getByRole("button", { name: /View in source/ }));
    expect(open).toHaveBeenCalledWith(LEAD_QUOTE);
  });
});

describe("AC-U2 gloss outside the quote, lang attribute", () => {
  it("marks non-English text and puts the machine translation outside the blockquote", () => {
    render(<Quote quote={NON_ENGLISH_QUOTE} />);
    const bq = screen.getByRole("blockquote");
    expect(bq).toHaveAttribute("lang", "und");
    expect(bq.textContent).toBe(NON_ENGLISH_QUOTE.text);
    const gloss = screen.getByTestId("gloss");
    expect(gloss.textContent).toContain("Machine translation");
    expect(gloss.textContent).toContain("The rota never changes.");
    expect(bq.contains(gloss)).toBe(false);
    expect(within(bq).queryByText(/Machine translation/)).toBeNull();
  });

  it("tags English quotes lang=en and shows no gloss", () => {
    render(<Quote quote={LEAD_QUOTE} />);
    expect(screen.getByRole("blockquote")).toHaveAttribute("lang", "en");
    expect(screen.queryByTestId("gloss")).toBeNull();
  });
});

describe("AC-U3 sensitive collapsed; external and injection badges", () => {
  it("collapses sensitive quotes by default without putting the text in the page", async () => {
    render(<Quote quote={SENSITIVE_QUOTE} />);
    expect(screen.getByText("Sensitive — do not read aloud")).toBeInTheDocument();
    expect(screen.queryByRole("blockquote")).toBeNull();
    expect(screen.queryByText(SENSITIVE_QUOTE.text)).toBeNull();
    await userEvent.click(screen.getByRole("button", { name: "Show sensitive quote" }));
    expect(screen.getByRole("blockquote").textContent).toBe(SENSITIVE_QUOTE.text);
    await userEvent.click(screen.getByRole("button", { name: "Hide sensitive quote" }));
    expect(screen.queryByRole("blockquote")).toBeNull();
  });

  it("badges self-identifying content", () => {
    render(<Quote quote={SENSITIVE_QUOTE} />);
    expect(screen.getByText("May identify the speaker")).toBeInTheDocument();
  });

  it("badges external sources and possible injection", () => {
    render(<Quote quote={EXTERNAL_QUOTE} />);
    expect(screen.getByText("External source")).toBeInTheDocument();
    expect(screen.getByText("Possible injection")).toBeInTheDocument();
  });

  it("shows no badges for a plain internal quote", () => {
    render(<Quote quote={LEAD_QUOTE} />);
    expect(screen.queryByText("External source")).toBeNull();
    expect(screen.queryByText("Possible injection")).toBeNull();
    expect(screen.queryByText(/Sensitive/)).toBeNull();
  });
});
