import { vi } from "vitest";

type Handler = unknown | ((init: RequestInit | undefined) => Response | unknown);
export interface Call {
  path: string;
  init: RequestInit | undefined;
}

/** Stubs global fetch with a route table keyed by "METHOD /path". Returns the call log. */
export function mockFetch(routes: Record<string, Handler | { status: number; body?: unknown }>): Call[] {
  const calls: Call[] = [];
  vi.stubGlobal(
    "fetch",
    vi.fn(async (path: string, init?: RequestInit) => {
      calls.push({ path, init });
      const key = `${init?.method ?? "GET"} ${path}`;
      const h = routes[key];
      if (h === undefined) return new Response(JSON.stringify({ error: "not_found" }), { status: 404 });
      if (typeof h === "function") {
        const r = (h as (i: RequestInit | undefined) => unknown)(init);
        return r instanceof Response ? r : json(r);
      }
      if (h && typeof h === "object" && "status" in h && typeof (h as { status: unknown }).status === "number") {
        const { status, body } = h as { status: number; body?: unknown };
        return new Response(JSON.stringify(body ?? { error: "x" }), { status });
      }
      return json(h);
    }),
  );
  return calls;
}

function json(body: unknown): Response {
  return new Response(JSON.stringify(body), { status: 200, headers: { "Content-Type": "application/json" } });
}
