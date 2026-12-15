import { render, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import App from "./App";
import { setNavigate } from "./api/client";
import {
  ANSWER,
  ANSWER_INSUFFICIENT,
  ANSWER_REFUSED,
  DRAWER,
  FINDINGS,
  ME_CEO,
  ME_COACH,
  ME_MEMBER,
  MY_RESPONSES,
  QUARANTINE,
  RUN,
} from "./mocks/fixtures";
import { mockFetch } from "./test/mockFetch";

const EVIDENCE_ROUTES = {
  "GET /api/findings": FINDINGS,
  "GET /api/runs/latest": RUN,
  "GET /api/quarantine": QUARANTINE,
  "GET /api/spans/sp_aaaa0001/source": DRAWER,
};

beforeEach(() => {
  window.location.hash = "";
});
afterEach(() => {
  vi.unstubAllGlobals();
});

describe("AC-U4 role-aware navigation", () => {
  it("team member sees My Responses only and never requests evidence routes", async () => {
    const calls = mockFetch({ "GET /api/me": ME_MEMBER, "GET /api/me/responses": MY_RESPONSES, ...EVIDENCE_ROUTES });
    render(<App />);
    const nav = await screen.findByRole("navigation", { name: "Main" });
    const links = within(nav).getAllByRole("link");
    expect(links.map((l) => l.textContent)).toEqual(["My Responses"]);
    expect(screen.queryByText("Broken Links")).toBeNull();
    expect(screen.queryByText("Ask the Evidence")).toBeNull();
    expect(screen.queryByTestId("run-stats")).toBeNull();
    // no link anywhere on the page points at an evidence page
    for (const a of document.querySelectorAll("a[href]")) {
      expect(a.getAttribute("href")).not.toMatch(/#links|#ask/);
    }
    await screen.findByText("My survey responses");
    const paths = calls.map((c) => c.path);
    expect(paths).toEqual(expect.arrayContaining(["/api/me", "/api/me/responses"]));
    expect(paths.filter((p) => p.startsWith("/api/") && !p.startsWith("/api/me"))).toEqual([]);
  });

  it("team member who types an evidence URL gets a denied page and no evidence request", async () => {
    window.location.hash = "#links";
    const calls = mockFetch({ "GET /api/me": ME_MEMBER, "GET /api/me/responses": MY_RESPONSES, ...EVIDENCE_ROUTES });
    render(<App />);
    expect(await screen.findByText("This page is for the CEO and coach")).toBeInTheDocument();
    expect(screen.getByRole("link", { name: "Go to my responses" })).toHaveAttribute("href", "#mine");
    expect(calls.map((c) => c.path)).not.toContain("/api/findings");
  });

  it.each([
    ["ceo", ME_CEO],
    ["coach", ME_COACH],
  ])("%s sees Broken Links and Ask, not My Responses", async (_n, me) => {
    mockFetch({ "GET /api/me": me, ...EVIDENCE_ROUTES });
    render(<App />);
    const nav = await screen.findByRole("navigation", { name: "Main" });
    expect(within(nav).getAllByRole("link").map((l) => l.textContent)).toEqual(["Broken Links", "Ask the Evidence"]);
    expect(await screen.findByTestId("run-stats")).toHaveTextContent("$0.1412");
    expect(screen.getByTestId("run-stats")).toHaveTextContent("11.2s");
    expect(screen.getByRole("button", { name: "3 quarantined records" })).toBeInTheDocument();
  });
});

describe("sign in and sign out", () => {
  it("shows a signed-out screen with one Sign in link to /auth/login on 401", async () => {
    mockFetch({ "GET /api/me": { status: 401 } });
    render(<App />);
    const link = await screen.findByRole("link", { name: "Sign in" });
    expect(link).toHaveAttribute("href", "/auth/login");
    expect(screen.queryByRole("navigation")).toBeNull();
  });

  it("signs out with a CSRF-protected POST and returns to the signed-out screen once /api/me says 401", async () => {
    let out = false;
    const calls = mockFetch({
      "GET /api/me": () => (out ? new Response("{}", { status: 401 }) : ME_CEO),
      ...EVIDENCE_ROUTES,
      "POST /auth/logout": () => {
        out = true;
        return { ok: true };
      },
    });
    render(<App />);
    await userEvent.click(await screen.findByRole("button", { name: "Sign out" }));
    expect(await screen.findByRole("link", { name: "Sign in" })).toBeInTheDocument();
    const post = calls.find((c) => c.path === "/auth/logout")!;
    expect(post.init?.method).toBe("POST");
    expect((post.init?.headers as Record<string, string>)["X-FT-CSRF"]).toBe("1");
  });

  it("shows an error, not the signed-out screen, when the session survives sign-out", async () => {
    mockFetch({ "GET /api/me": ME_CEO, ...EVIDENCE_ROUTES, "POST /auth/logout": { status: 500 } });
    render(<App />);
    await userEvent.click(await screen.findByRole("button", { name: "Sign out" }));
    expect(await screen.findByRole("alert")).toHaveTextContent("Sign-out failed, try again");
    expect(screen.queryByRole("link", { name: "Sign in" })).toBeNull();
  });
});

describe("Broken Links page", () => {
  it("lists findings by rank, labels summaries and explains the rank", async () => {
    mockFetch({ "GET /api/me": ME_CEO, ...EVIDENCE_ROUTES });
    render(<App />);
    const list = await screen.findByRole("navigation", { name: "Disagreements" });
    const items = within(list).getAllByRole("button");
    expect(items).toHaveLength(2);
    expect(items[0]).toHaveTextContent(FINDINGS[0]!.title);
    expect(items[0]).toHaveTextContent("+5.4");
    expect(items[1]).toHaveTextContent("n/a"); // suppressed gap stays hidden

    const detail = screen.getByTestId("detail");
    expect(within(detail).getByText("What you promised")).toBeInTheDocument();
    expect(within(detail).getByText("What the team lives")).toBeInTheDocument();
    // summaries are labelled as summaries and are not blockquotes
    const summaries = within(detail).getAllByTestId("summary");
    expect(summaries).toHaveLength(2);
    for (const s of summaries) {
      expect(s.textContent).toContain("Summary");
      expect(s.querySelector("blockquote")).toBeNull();
    }
    expect(within(detail).getAllByRole("blockquote").length).toBeGreaterThanOrEqual(3);
    // sensitive team quote is collapsed
    expect(within(detail).getAllByText("Sensitive — do not read aloud").length).toBeGreaterThan(0);
    // rank explanation
    const why = within(detail).getByTestId("rank-why");
    expect(why).toHaveTextContent("Gap");
    expect(why).toHaveTextContent("Breadth");
    expect(why).toHaveTextContent("9 of 40");
    expect(why).toHaveTextContent("Specificity");
    // scores
    expect(detail).toHaveTextContent("8.6");
    expect(detail).toHaveTextContent("3.2");

    await userEvent.click(items[1]!);
    expect(screen.getByTestId("detail")).toHaveTextContent(FINDINGS[1]!.title);
    expect(screen.getByTestId("detail")).toHaveTextContent("Too few respondents");
  });

  it("shows an error state for a 500 and an empty state for no findings", async () => {
    mockFetch({ "GET /api/me": ME_CEO, "GET /api/findings": { status: 500 }, "GET /api/runs/latest": RUN });
    const { unmount } = render(<App />);
    expect(await screen.findByRole("alert")).toHaveTextContent("server had a problem");
    unmount();
    mockFetch({ "GET /api/me": ME_CEO, "GET /api/findings": [], "GET /api/runs/latest": RUN });
    render(<App />);
    expect(await screen.findByText("No findings have been published yet.")).toBeInTheDocument();
  });
});

describe("source drawer", () => {
  async function openDrawer() {
    mockFetch({ "GET /api/me": ME_CEO, ...EVIDENCE_ROUTES });
    render(<App />);
    const detail = await screen.findByTestId("detail");
    const btn = within(detail).getAllByRole("button", { name: /View in source/ })[0]!;
    btn.focus();
    await userEvent.click(btn);
    return { opener: btn, dialog: await screen.findByRole("dialog", { name: "Orchard planning sync" }) };
  }

  it("opens with context lines, highlights the focus line and shows attendees", async () => {
    const { dialog } = await openDrawer();
    expect(within(dialog).getByText("Let's start with the rota.")).toBeInTheDocument();
    const mark = dialog.querySelector("mark")!;
    expect(mark.textContent).toBe(FINDINGS[0]!.leadership_quotes[0]!.text);
    expect(within(dialog).getByText("Attendees")).toBeInTheDocument();
    expect(within(dialog).getByText("Someone in Packing")).toBeInTheDocument();
    expect(within(dialog).getByText(/exact match/i)).toBeInTheDocument();
  });

  it("moves focus in, traps Tab, closes on Escape and restores focus", async () => {
    const { opener, dialog } = await openDrawer();
    const close = within(dialog).getByRole("button", { name: "Close source" });
    expect(close).toHaveFocus();
    await userEvent.tab();
    expect(dialog.contains(document.activeElement)).toBe(true);
    await userEvent.tab({ shift: true });
    await userEvent.tab({ shift: true });
    expect(dialog.contains(document.activeElement)).toBe(true);
    await userEvent.keyboard("{Escape}");
    await waitFor(() => expect(screen.queryByRole("dialog")).toBeNull());
    expect(opener).toHaveFocus();
  });

  it("badges external and injection-suspect sources", async () => {
    mockFetch({
      "GET /api/me": ME_CEO,
      ...EVIDENCE_ROUTES,
      "GET /api/spans/sp_eeee0005/source": {
        ...DRAWER,
        focus_span_id: "sp_eeee0005",
        source_kind: "doc_line",
        title: "Scheduling vendor proposal",
        attendees: [],
        lines: [{ span_id: "sp_eeee0005", label: null, time: null, text: "Our vendor promises smooth shifts.", is_focus: true, sensitive: false, lang: "en" }],
        trust: "external",
        injection_suspect: true,
      },
    });
    render(<App />);
    await userEvent.click((await screen.findAllByText("Vehicle checks are owned on paper only"))[0]!);
    const detail = screen.getByTestId("detail");
    await userEvent.click(within(detail).getAllByRole("button", { name: /View in source/ })[0]!);
    const dialog = await screen.findByRole("dialog");
    expect(await within(dialog).findByText("External source")).toBeInTheDocument();
    expect(within(dialog).getByText("Possible injection")).toBeInTheDocument();
  });
});

describe("Ask page", () => {
  async function ask(answer: unknown, status = 200) {
    const calls = mockFetch({
      "GET /api/me": ME_CEO,
      ...EVIDENCE_ROUTES,
      "POST /api/ask": status === 200 ? answer : { status, body: { error: "x" } },
    });
    window.location.hash = "#ask";
    render(<App />);
    const input = await screen.findByLabelText("Your question");
    await userEvent.type(input, "Why is the rota unfair?");
    await userEvent.click(screen.getByRole("button", { name: "Ask" }));
    return calls;
  }

  it("shows numbered citations, references, and the trace footer", async () => {
    const calls = await ask(ANSWER);
    const answer = await screen.findByTestId("answer");
    expect(answer).toHaveTextContent("Leaders committed to staggered shifts.");
    expect(within(answer).getAllByRole("button", { name: /Citation 1/ }).length).toBeGreaterThan(0);
    expect(within(answer).getAllByTestId("reference")).toHaveLength(2); // the repeated quote shares its number
    const trace = screen.getByTestId("trace");
    expect(trace).toHaveTextContent("0123456789abcdef0123456789abcdef");
    expect(trace).toHaveTextContent("$0.0060");
    expect(trace).toHaveTextContent("2.4s");
    const post = calls.find((c) => c.path === "/api/ask")!;
    expect(JSON.parse(post.init!.body as string)).toEqual({ question: "Why is the rota unfair?" });
    expect((post.init!.headers as Record<string, string>)["X-FT-CSRF"]).toBe("1");
  });

  it("marks the cost as a lower bound when a model price is unknown", async () => {
    await ask({ ...ANSWER, price_known: false });
    await screen.findByTestId("answer");
    expect(screen.getByTestId("trace")).toHaveTextContent("(at least: a model price is unknown)");
  });

  it("citations open the source drawer", async () => {
    await ask(ANSWER);
    const answer = await screen.findByTestId("answer");
    await userEvent.click(within(answer).getAllByRole("button", { name: /Citation 1/ })[0]!);
    expect(await screen.findByRole("dialog", { name: "Orchard planning sync" })).toBeInTheDocument();
  });

  it("shows the insufficient-evidence state with the server message", async () => {
    await ask(ANSWER_INSUFFICIENT);
    expect(await screen.findByText("The evidence is not there")).toBeInTheDocument();
    expect(screen.getByText("No source mentions this topic.")).toBeInTheDocument();
    expect(screen.getByTestId("trace")).toBeInTheDocument();
  });

  it("shows the refused state", async () => {
    await ask(ANSWER_REFUSED);
    expect(await screen.findByText("This question can't be answered")).toBeInTheDocument();
  });

  it("shows a rate-limited state on HTTP 429", async () => {
    await ask(null, 429);
    expect(await screen.findByText("Too many questions")).toBeInTheDocument();
  });

  it("shows a validation message on 422 without echoing the server", async () => {
    await ask(null, 422);
    expect(await screen.findByText("That question can't be sent")).toBeInTheDocument();
  });

  it("limits the question length and disables Ask for short input", async () => {
    mockFetch({ "GET /api/me": ME_CEO, ...EVIDENCE_ROUTES });
    window.location.hash = "#ask";
    render(<App />);
    const input = await screen.findByLabelText("Your question");
    expect(input).toHaveAttribute("maxlength", "500");
    expect(screen.getByRole("button", { name: "Ask" })).toBeDisabled();
  });

  it("sends the browser to /auth/login when the session has ended mid-use", async () => {
    const nav = vi.fn();
    setNavigate(nav);
    await ask(null, 401);
    await waitFor(() => expect(nav).toHaveBeenCalledWith("/auth/login"));
    setNavigate((u) => window.location.assign(u));
  });
});

describe("Run panel and quarantine", () => {
  it("shows run details and quarantine rows from the API", async () => {
    mockFetch({ "GET /api/me": ME_CEO, ...EVIDENCE_ROUTES });
    render(<App />);
    await userEvent.click(await screen.findByRole("button", { name: "Run details" }));
    const dlg = await screen.findByRole("dialog", { name: "Run details" });
    expect(dlg).toHaveTextContent("Time to first finding");
    expect(dlg).toHaveTextContent("11.2s");
    expect(dlg).toHaveTextContent("$0.1412");
    expect(dlg).toHaveTextContent("Ask latency p50");
    expect(dlg).toHaveTextContent("4.2s");
    expect(dlg).toHaveTextContent("11.8s");
    await userEvent.keyboard("{Escape}");
    await userEvent.click(screen.getByRole("button", { name: "3 quarantined records" }));
    const q = await screen.findByRole("dialog", { name: "3 quarantined records" });
    expect(await within(q).findByText("survey.superseded")).toBeInTheDocument();
    expect(q).toHaveTextContent("survey_answers.csv row:57");
  });
});

describe("My responses", () => {
  it("shows the consent card, the served label, and own answers", async () => {
    mockFetch({ "GET /api/me": ME_MEMBER, "GET /api/me/responses": MY_RESPONSES });
    render(<App />);
    expect(await screen.findByText("You chose not to be named")).toBeInTheDocument();
    expect(screen.getByTestId("display-label")).toHaveTextContent("Someone in Packing");
    const rows = await screen.findAllByTestId("my-response");
    expect(rows).toHaveLength(3);
    expect(rows[0]).toHaveTextContent("Score 3/10");
    expect(rows[0]!.querySelector("p")!.textContent).toBe(MY_RESPONSES[0]!.answer_text);
    expect(rows[1]).toHaveTextContent("sensitive");
    expect(rows[2]).toHaveTextContent("no written answer");
    const hrefs = Array.from(document.querySelectorAll("a[href]")).map((a) => a.getAttribute("href"));
    expect(hrefs.sort()).toEqual(["#main", "#mine"]); // skip link + the My Responses tab; nothing else
  });
});
