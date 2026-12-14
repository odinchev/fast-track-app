import { useCallback, useEffect, useState } from "react";
import { api, ApiError, LOGIN_PATH, logout } from "./api/client";
import type { MeOut, QuoteOut } from "./api/types";
import { errorText, useRemote } from "./api/useApi";
import { QuarantineDialog, RunDialog, RunStats } from "./components/RunPanel";
import { SourceContext } from "./components/SourceContext";
import { SourceDrawerPanel } from "./components/SourceDrawerPanel";
import { Ask } from "./pages/Ask";
import { BrokenLinks } from "./pages/BrokenLinks";
import { MyResponses } from "./pages/MyResponses";
import { Icon, Spinner } from "./ui/Icon";

type Page = "links" | "ask" | "mine";
const PAGE_NAMES: Record<Page, string> = {
  links: "Broken Links",
  ask: "Ask the Evidence",
  mine: "My Responses",
};

/** What each role may open. The server enforces the same rules (C1). */
export function pagesFor(me: MeOut): Page[] {
  return me.can_use_evidence ? ["links", "ask"] : ["mine"];
}

function usePage(): [string, (p: string) => void] {
  const read = () => window.location.hash.replace(/^#/, "");
  const [page, setPage] = useState(read);
  useEffect(() => {
    const on = () => setPage(read());
    window.addEventListener("hashchange", on);
    return () => window.removeEventListener("hashchange", on);
  }, []);
  return [page, setPage];
}

function Logo({ large = false }: { large?: boolean }) {
  return (
    <div className={`flex items-center gap-2.5 font-extrabold tracking-tight ${large ? "text-lg" : "text-[15px]"}`}>
      <i
        aria-hidden="true"
        className={`grid place-items-center rounded-md bg-ink not-italic text-white ${large ? "size-[30px] rounded-[7px] text-sm" : "size-6 text-xs"}`}
      >
        FT
      </i>
      Fast Track
    </div>
  );
}

export function SignedOut() {
  return (
    <section className="grid min-h-screen place-items-center p-6">
      <div className="w-[400px] max-w-full rounded-[14px] border border-line bg-white px-8 pb-7 pt-9 shadow-[0_8px_28px_rgba(15,23,42,0.08)]">
        <Logo large />
        <h1 className="mb-1.5 mt-[26px] text-[22px]">Evidence workspace</h1>
        <p className="text-sm text-muted">Sign in with your company account. Your role decides what you can see.</p>
        <a
          href={LOGIN_PATH}
          className="mt-[22px] flex w-full items-center justify-center gap-2 rounded-lg bg-ink px-4 py-3 text-[15px] font-semibold text-white no-underline hover:bg-[#1e293b]"
        >
          <Icon name="lock" />
          Sign in
        </a>
        <p className="mt-3 text-center text-xs text-muted">OpenID Connect · you'll return here after signing in</p>
      </div>
    </section>
  );
}

function Denied({ me }: { me: MeOut }) {
  const evidence = me.can_use_evidence;
  return (
    <main className="mx-auto max-w-[1240px] px-6 pb-12 pt-7" id="main" tabIndex={-1}>
      <div className="mx-auto mt-[60px] max-w-[520px] rounded-xl border border-line bg-white p-9 text-center">
        <span className="text-muted">
          <Icon name="lock" size={28} />
        </span>
        <h1 className="mb-1.5 mt-3 text-xl">
          {evidence ? "This page is for team members" : "This page is for the CEO and coach"}
        </h1>
        <p className="text-sm text-muted">
          {evidence ? "Your account uses Broken Links and Ask." : "Your account can see your own survey responses only."}
        </p>
        <a
          href={evidence ? "#links" : "#mine"}
          className="mt-[18px] inline-flex rounded-lg border border-line-2 bg-white px-4 py-2.5 text-sm font-semibold no-underline hover:bg-soft"
        >
          {evidence ? "Go to Broken Links" : "Go to my responses"}
        </a>
      </div>
    </main>
  );
}

function initials(label: string | null, role: string): string {
  const src = label ?? role;
  return src
    .split(/[\s_]+/)
    .filter(Boolean)
    .slice(0, 2)
    .map((w) => w[0]!.toUpperCase())
    .join("");
}

const ROLE_NAMES = { ceo: "CEO", coach: "Coach", team_member: "Team member" } as const;

function Shell({ me, onSignedOut }: { me: MeOut; onSignedOut: () => void }) {
  const [hash, setHash] = usePage();
  const pages = pagesFor(me);
  const requested = (["links", "ask", "mine"] as const).find((p) => p === hash);
  const page: Page | null = requested ?? pages[0] ?? null;
  const allowed = page !== null && pages.includes(page);

  const [source, setSource] = useState<QuoteOut | null>(null);
  const [dialog, setDialog] = useState<"run" | "quarantine" | null>(null);

  // Evidence roles only. A team member never triggers these requests.
  const evidence = me.can_use_evidence;
  const run = useRemote((signal) => api.runLatest({ signal }), [], evidence);
  const quarantine = useRemote((signal) => api.quarantine({ signal }), [], evidence && dialog === "quarantine");

  useEffect(() => {
    if (!requested && pages[0]) {
      window.location.hash = pages[0];
      setHash(pages[0]);
    }
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, []);

  useEffect(() => {
    window.scrollTo?.(0, 0);
  }, [page]);

  const openSource = useCallback((q: QuoteOut) => setSource(q), []);

  const [signOutFailed, setSignOutFailed] = useState(false);
  async function signOut(): Promise<void> {
    setSignOutFailed(false);
    await logout();
    // Trust the server, not the POST: only a 401 from /api/me means the session is gone.
    try {
      await api.me();
      setSignOutFailed(true);
    } catch (err) {
      if (err instanceof ApiError && err.kind === "unauthenticated") onSignedOut();
      else setSignOutFailed(true);
    }
  }

  return (
    <SourceContext.Provider value={openSource}>
      <a
        href="#main"
        onClick={(e) => {
          e.preventDefault();
          document.getElementById("main")?.focus();
        }}
        className="sr-only focus:not-sr-only focus:absolute focus:left-2 focus:top-2 focus:z-50 focus:rounded focus:bg-white focus:px-3 focus:py-2"
      >
        Skip to content
      </a>
      <header className="sticky top-0 z-10 border-b border-line bg-white">
        <div className="mx-auto flex h-[52px] max-w-[1240px] items-center gap-7 px-6">
          <Logo />
          <nav aria-label="Main" className="flex h-full gap-1">
            {pages.map((p) => (
              <a
                key={p}
                href={`#${p}`}
                aria-current={page === p ? "page" : undefined}
                className={`-mb-px flex items-center border-b-2 px-3 text-sm font-semibold no-underline hover:text-ink ${
                  page === p ? "border-ink text-ink" : "border-transparent text-muted"
                }`}
              >
                {PAGE_NAMES[p]}
              </a>
            ))}
          </nav>
          {evidence ? (
            <RunStats run={run} onOpenRun={() => setDialog("run")} onOpenQuarantine={() => setDialog("quarantine")} />
          ) : (
            <span className="ml-auto" />
          )}
          <div className="flex items-center gap-2.5 border-l border-line pl-4 text-[13px]">
            <span
              aria-hidden="true"
              className="grid size-7 place-items-center rounded-full bg-[#e2e8f0] text-[11px] font-bold text-ink-2"
            >
              {initials(me.display_label, ROLE_NAMES[me.role])}
            </span>
            <span>
              <span className="block font-semibold leading-tight" data-testid="me-name">
                {me.display_label ?? ROLE_NAMES[me.role]}
              </span>
              {me.display_label !== null && (
                <span className="block text-[11px] leading-tight text-muted" data-testid="me-role">
                  {ROLE_NAMES[me.role]}
                </span>
              )}
            </span>
            <button
              type="button"
              onClick={() => void signOut()}
              className="rounded-lg border border-line-2 bg-white px-2.5 py-1.5 text-xs font-semibold hover:bg-soft"
            >
              Sign out
            </button>
          </div>
        </div>
      </header>

      {signOutFailed && (
        <p role="alert" className="mx-auto mt-4 max-w-[1240px] rounded-lg border border-red bg-red-bg px-4 py-3 text-sm font-semibold text-red">
          Sign-out failed, try again.
        </p>
      )}
      {!allowed ? (
        <Denied me={me} />
      ) : page === "links" ? (
        <BrokenLinks />
      ) : page === "ask" ? (
        <Ask />
      ) : (
        <MyResponses me={me} />
      )}

      {source && evidence && <SourceDrawerPanel quote={source} onClose={() => setSource(null)} />}
      {dialog === "run" && <RunDialog run={run} onClose={() => setDialog(null)} />}
      {dialog === "quarantine" && <QuarantineDialog rows={quarantine} onClose={() => setDialog(null)} />}
    </SourceContext.Provider>
  );
}

export default function App() {
  const me = useRemote((signal) => api.me({ signal }), []);
  const [signedOut, setSignedOut] = useState(false);

  if (signedOut || (me.status === "error" && me.error.kind === "unauthenticated")) return <SignedOut />;
  if (me.status === "loading")
    return (
      <p className="flex items-center gap-2 p-8 text-sm text-muted" role="status">
        <Spinner /> Loading…
      </p>
    );
  if (me.status === "error")
    return (
      <p role="alert" className="m-8 rounded-lg border border-red bg-red-bg px-4 py-3 text-sm font-semibold text-red">
        {errorText(me.error)}
      </p>
    );
  return <Shell me={me.data} onSignedOut={() => setSignedOut(true)} />;
}
