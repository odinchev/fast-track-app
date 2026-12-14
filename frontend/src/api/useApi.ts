import { useEffect, useState } from "react";
import { ApiError } from "./client";

export type Remote<T> =
  | { status: "loading" }
  | { status: "ok"; data: T }
  | { status: "error"; error: ApiError };

/** Loads once on mount (or when `deps` change). Data lives in memory only. */
export function useRemote<T>(
  load: (signal: AbortSignal) => Promise<T>,
  deps: readonly unknown[],
  enabled = true,
): Remote<T> {
  const [state, setState] = useState<Remote<T>>({ status: "loading" });
  useEffect(() => {
    if (!enabled) return;
    const ctl = new AbortController();
    setState({ status: "loading" });
    load(ctl.signal).then(
      (data) => {
        if (!ctl.signal.aborted) setState({ status: "ok", data });
      },
      (err: unknown) => {
        if (ctl.signal.aborted) return;
        setState({
          status: "error",
          error: err instanceof ApiError ? err : new ApiError("unexpected", null, null),
        });
      },
    );
    return () => ctl.abort();
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [...deps, enabled]);
  return state;
}

export function errorText(e: ApiError): string {
  switch (e.kind) {
    case "forbidden":
      return "Your account is not allowed to see this.";
    case "unauthenticated":
      return "Your session has ended. Sign in again.";
    case "validation":
      return "The request was not accepted.";
    case "rate_limited":
      return "Too many requests. Wait a minute and try again.";
    case "server":
      return "The server had a problem. Try again shortly.";
    case "network":
      return "Could not reach the server. Check your connection.";
    default:
      return "Something went wrong.";
  }
}
