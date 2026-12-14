import { describe, expect, it } from "vitest";

/** AC-U1 / AC-U5: static rules over the app source (tests and this file are excluded). */
const files = import.meta.glob("/src/**/*.{ts,tsx}", { query: "?raw", import: "default", eager: true }) as Record<
  string,
  string
>;
const appFiles = Object.entries(files).filter(
  ([name]) => !/\.test\.tsx?$/.test(name) && !name.includes("/test/"),
);

describe("source hygiene", () => {
  it("scans a meaningful number of files", () => {
    expect(appFiles.length).toBeGreaterThan(10);
  });

  it.each([
    ["dangerouslySetInnerHTML", /dangerouslySetInnerHTML/],
    ["innerHTML / outerHTML / insertAdjacentHTML", /\b(innerHTML|outerHTML|insertAdjacentHTML)\b/],
    ["document.write", /document\.write/],
    ["browser storage", /\b(localStorage|sessionStorage|indexedDB)\b/],
    ["external URLs", /https?:\/\/(?!localhost)/],
  ])("no %s in app code", (_label, re) => {
    const offenders = appFiles.filter(([, src]) => re.test(src)).map(([n]) => n);
    expect(offenders).toEqual([]);
  });

  it("no source folder is called data", () => {
    expect(Object.keys(files).some((f) => /\/data\//.test(f))).toBe(false);
  });
});
