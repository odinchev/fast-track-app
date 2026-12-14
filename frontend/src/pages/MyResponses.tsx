import { api } from "../api/client";
import type { MeOut } from "../api/types";
import { errorText, useRemote } from "../api/useApi";
import { Badge } from "../components/Quote";
import { RedactedText } from "../components/RedactedText";
import { Icon, Spinner } from "../ui/Icon";

/** Team member view. Shows own answers only; it never links to evidence pages. */
export function MyResponses({ me }: { me: MeOut }) {
  const remote = useRemote((signal) => api.myResponses({ signal }), []);
  const named = me.consent_named_quotes === true;
  const label = me.display_label;

  return (
    <main className="mx-auto max-w-[1240px] px-6 pb-12 pt-7" id="main" tabIndex={-1}>
      <div className="mx-auto max-w-[760px]">
        <h1 className="text-[26px] font-extrabold">My survey responses</h1>
        <p className="mt-1 max-w-[70ch] text-sm text-muted">
          Exactly what you submitted to the survey, and how leadership sees it.
        </p>

        <section
          aria-labelledby="consent-h"
          className="mt-5 flex items-start gap-3.5 rounded-xl border border-line bg-white px-5 py-[18px]"
          data-testid="consent-card"
        >
          <span className="mt-0.5 text-green">
            <Icon name="shield" size={22} />
          </span>
          <div>
            <h2 id="consent-h" className="text-base font-bold">
              {me.consent_named_quotes === null
                ? "Your consent status is not recorded"
                : named
                  ? "You agreed to be named"
                  : "You chose not to be named"}
            </h2>
            <p className="mt-0.5 text-sm text-ink-2">
              {named
                ? "Leaders can see your name next to your words. This is the label they see:"
                : "Leaders never see your name. Your words appear under this label instead:"}
            </p>
            {label !== null && (
              <span
                className="mt-2 inline-flex items-center gap-1.5 rounded-md border border-line bg-soft px-2.5 py-[3px] text-[13px] font-semibold"
                data-testid="display-label"
              >
                {label}
              </span>
            )}
          </div>
        </section>

        {remote.status === "loading" && (
          <p className="mt-6 flex items-center gap-2 text-sm text-muted" role="status">
            <Spinner /> Loading your responses…
          </p>
        )}
        {remote.status === "error" && (
          <p role="alert" className="mt-6 rounded-lg border border-red bg-red-bg px-4 py-3 text-sm font-semibold text-red">
            {errorText(remote.error)}
          </p>
        )}
        {remote.status === "ok" && remote.data.length === 0 && (
          <p className="mt-6 rounded-lg border border-line bg-white px-4 py-3 text-sm text-muted">
            No responses were found for your account.
          </p>
        )}
        {remote.status === "ok" && (
          <ul className="m-0 list-none p-0">
            {remote.data.map((r) => (
              <li
                key={r.question_id}
                className="mt-3.5 rounded-xl border border-line bg-white px-5 py-[18px]"
                data-testid="my-response"
              >
                <div className="text-xs font-semibold text-muted">{r.question_text}</div>
                {r.answer_text !== null ? (
                  <p
                    style={{ whiteSpace: "pre-wrap" }}
                    className="quote-text mt-2 text-[17px] font-medium leading-normal"
                  >
                    <RedactedText text={r.answer_text} />
                  </p>
                ) : (
                  <p className="mt-2 text-sm text-muted">You gave a score and no written answer.</p>
                )}
                <div className="mt-3 flex flex-wrap items-center gap-x-4 gap-y-2 text-xs text-muted">
                  <span>{r.topic}</span>
                  <span className="tabular-nums">Score {r.score}/10</span>
                  {label !== null && <span>Shown as {label}</span>}
                  {r.sensitive && <Badge>sensitive</Badge>}
                  {r.answer_text !== null && r.answer_text.includes("[phone number removed]") && (
                    <span>Phone number removed before anyone else sees it</span>
                  )}
                </div>
              </li>
            ))}
          </ul>
        )}
      </div>
    </main>
  );
}
