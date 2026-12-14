import { describe, expect, it } from "vitest";
import { fmtGap, gapTone, gapWords } from "./format";

describe("gap formatting (gap = leadership mean − team mean)", () => {
  it("prints the served sign", () => {
    expect(fmtGap(5.4)).toBe("+5.4");
    expect(fmtGap(-1.2)).toBe("−1.2");
    expect(fmtGap(0)).toBe("0.0");
    expect(fmtGap(null)).toBe("n/a");
  });
  it("gives zero and negative gaps a neutral tone and their own words", () => {
    expect(gapTone(0)).toBe("none");
    expect(gapTone(-1.2)).toBe("none");
    expect(gapTone(2)).toBe("amber");
    expect(gapTone(4.5)).toBe("red");
    expect(gapWords(-1.2)).toBe("Team scores 1.2 higher than leaders");
    expect(gapWords(5.4)).toBe("Leaders score 5.4 higher than the team");
    expect(gapWords(0)).toContain("No gap");
  });
});
