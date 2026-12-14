import { afterEach, describe, expect, it, vi } from "vitest";
import { ApiError, api, apiGet, apiPost, kindForStatus, setNavigate } from "./client";
import { mockFetch } from "../test/mockFetch";

afterEach(() => {
  vi.unstubAllGlobals();
  setNavigate((u) => window.location.assign(u));
});

describe("api client", () => {
  it("sends same-origin credentials, and CSRF only on POST", async () => {
    const calls = mockFetch({ "GET /api/findings": [], "POST /api/ask": { ok: 1 } });
    await apiGet("/api/findings");
    await apiPost("/api/ask", { question: "abc" });
    expect(calls[0]!.init?.credentials).toBe("same-origin");
    expect((calls[0]!.init?.headers as Record<string, string>)["X-FT-CSRF"]).toBeUndefined();
    expect(calls[1]!.init?.credentials).toBe("same-origin");
    expect((calls[1]!.init?.headers as Record<string, string>)["X-FT-CSRF"]).toBe("1");
  });

  it.each([
    [401, "unauthenticated"],
    [403, "forbidden"],
    [422, "validation"],
    [429, "rate_limited"],
    [500, "server"],
    [503, "server"],
    [404, "unexpected"],
  ])("maps HTTP %i to %s", async (status, kind) => {
    expect(kindForStatus(status)).toBe(kind);
    setNavigate(() => undefined);
    mockFetch({ "GET /api/findings": { status, body: { error: "some_code" } } });
    const err = await apiGet("/api/findings").catch((e: unknown) => e);
    expect(err).toBeInstanceOf(ApiError);
    expect((err as ApiError).kind).toBe(kind);
    expect((err as ApiError).code).toBe("some_code");
  });

  it("redirects to /auth/login on 401, except for /api/me", async () => {
    const nav = vi.fn();
    setNavigate(nav);
    mockFetch({ "GET /api/findings": { status: 401 }, "GET /api/me": { status: 401 } });
    await apiGet("/api/findings").catch(() => undefined);
    expect(nav).toHaveBeenCalledWith("/auth/login");
    nav.mockClear();
    await api.me().catch(() => undefined);
    expect(nav).not.toHaveBeenCalled();
  });

  it("reports a network failure and never keeps server text in the error", async () => {
    vi.stubGlobal("fetch", vi.fn().mockRejectedValue(new TypeError("secret detail")));
    const err = (await apiGet("/api/findings").catch((e: unknown) => e)) as ApiError;
    expect(err.kind).toBe("network");
    expect(err.message).not.toContain("secret");
  });

  it("ignores error codes that are not code-shaped", async () => {
    mockFetch({ "GET /api/findings": { status: 500, body: { error: "a long sentence echoing user input!" } } });
    const err = (await apiGet("/api/findings").catch((e: unknown) => e)) as ApiError;
    expect(err.code).toBeNull();
  });
});
