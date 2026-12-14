import type {
  AskAnswer,
  AskRequest,
  FindingOut,
  MeOut,
  MyResponseOut,
  QuarantineSummaryOut,
  RunMetricsOut,
  SourceDrawer,
} from "./types";

export type ApiErrorKind =
  | "unauthenticated" // 401
  | "forbidden" // 403
  | "validation" // 422
  | "rate_limited" // 429
  | "server" // 5xx
  | "network" // fetch itself failed
  | "unexpected"; // any other status

/**
 * Typed API failure. `code` is the server's `{"error": "<code>"}` value when present
 * (a code, never user input). The server body is otherwise never shown.
 */
export class ApiError extends Error {
  readonly kind: ApiErrorKind;
  readonly status: number | null;
  readonly code: string | null;

  constructor(kind: ApiErrorKind, status: number | null, code: string | null) {
    super(kind); // never put server text in the message
    this.name = "ApiError";
    this.kind = kind;
    this.status = status;
    this.code = code;
  }
}

export function kindForStatus(status: number): ApiErrorKind {
  if (status === 401) return "unauthenticated";
  if (status === 403) return "forbidden";
  if (status === 422) return "validation";
  if (status === 429) return "rate_limited";
  if (status >= 500) return "server";
  return "unexpected";
}

export const LOGIN_PATH = "/auth/login";

export interface RequestOptions {
  signal?: AbortSignal;
  /** Default true: a 401 sends the browser to /auth/login. `/api/me` sets false. */
  redirectOn401?: boolean;
}

/** Overridable in tests; the default performs a real navigation. */
let navigate: (url: string) => void = (url) => {
  window.location.assign(url);
};
export function setNavigate(fn: (url: string) => void): void {
  navigate = fn;
}

async function readErrorCode(res: Response): Promise<string | null> {
  try {
    const body: unknown = await res.json();
    if (body && typeof body === "object" && "error" in body) {
      const code = (body as { error: unknown }).error;
      if (typeof code === "string" && /^[a-z0-9_.:-]{1,64}$/i.test(code)) return code;
    }
  } catch {
    /* body is not JSON; ignore */
  }
  return null;
}

async function request<T>(
  method: "GET" | "POST",
  path: string,
  body: unknown,
  opts: RequestOptions,
): Promise<T> {
  const headers: Record<string, string> = { Accept: "application/json" };
  const init: RequestInit = { method, credentials: "same-origin", headers, signal: opts.signal };
  if (method === "POST") {
    headers["X-FT-CSRF"] = "1";
    if (body !== undefined) {
      headers["Content-Type"] = "application/json";
      init.body = JSON.stringify(body);
    }
  }
  let res: Response;
  try {
    res = await fetch(path, init);
  } catch (err) {
    if (err instanceof DOMException && err.name === "AbortError") throw err;
    throw new ApiError("network", null, null);
  }
  if (!res.ok) {
    const code = await readErrorCode(res);
    const kind = kindForStatus(res.status);
    if (kind === "unauthenticated" && opts.redirectOn401 !== false) navigate(LOGIN_PATH);
    throw new ApiError(kind, res.status, code);
  }
  return (await res.json()) as T;
}

export const apiGet = <T>(path: string, opts: RequestOptions = {}): Promise<T> =>
  request<T>("GET", path, undefined, opts);

export const apiPost = <T>(path: string, body: unknown, opts: RequestOptions = {}): Promise<T> =>
  request<T>("POST", path, body, opts);

/** POST /auth/logout. Redirects are not followed (the IdP page is cross-origin). */
export async function logout(): Promise<void> {
  try {
    await fetch("/auth/logout", {
      method: "POST",
      credentials: "same-origin",
      redirect: "manual",
      headers: { "X-FT-CSRF": "1" },
    });
  } catch {
    /* the caller clears local state regardless */
  }
}

export const api = {
  me: (opts: RequestOptions = {}) => apiGet<MeOut>("/api/me", { redirectOn401: false, ...opts }),
  myResponses: (opts?: RequestOptions) => apiGet<MyResponseOut[]>("/api/me/responses", opts),
  findings: (opts?: RequestOptions) => apiGet<FindingOut[]>("/api/findings", opts),
  source: (spanId: string, opts?: RequestOptions) =>
    apiGet<SourceDrawer>(`/api/spans/${encodeURIComponent(spanId)}/source`, opts),
  ask: (req: AskRequest, opts?: RequestOptions) => apiPost<AskAnswer>("/api/ask", req, opts),
  runLatest: (opts?: RequestOptions) => apiGet<RunMetricsOut>("/api/runs/latest", opts),
  quarantine: (opts?: RequestOptions) => apiGet<QuarantineSummaryOut[]>("/api/quarantine", opts),
};

export type Api = typeof api;
