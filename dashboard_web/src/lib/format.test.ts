import { describe, expect, it } from "vitest";
import { fmtClock, fmtTs, fmtTsUtc } from "./format";
import { qs } from "./api";

describe("format & api helpers", () => {
  it("formats UTC and CST timestamps consistently", () => {
    const ms = Date.UTC(2026, 0, 1, 0, 0, 0);
    expect(fmtTsUtc(ms)).toBe("2026-01-01 00:00 UTC");
    expect(fmtTs(ms)).toBe("2026-01-01 08:00 CST");
    expect(fmtTs(null)).toBe("-");
    expect(fmtClock(null)).toBe("--:--:--");
  });

  it("builds query string skipping empty values", () => {
    expect(qs({ a: "1", b: "", c: null, d: undefined, e: 0 })).toBe("?a=1&e=0");
    expect(qs({ a: null })).toBe("");
  });
});
