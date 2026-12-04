import { describe, expect, it } from "vitest";
import { clock, duration, relativeDay, snippetParts } from "./format";

describe("format", () => {
  it("formats clocks and durations", () => {
    expect(clock(0)).toBe("00:00");
    expect(clock(65_000)).toBe("01:05");
    expect(clock(3_725_000)).toBe("1:02:05");
    expect(duration(39_000)).toBe("39 sec");
    expect(duration(30 * 60_000)).toBe("30 min");
    expect(duration(95 * 60_000)).toBe("1 h 35 min");
  });

  it("labels today and yesterday", () => {
    const now = new Date(2026, 11, 4, 18, 0);
    expect(relativeDay(new Date(2026, 11, 4, 9, 5).toISOString(), now)).toMatch(/^Today/);
    expect(relativeDay(new Date(2026, 11, 3, 9, 5).toISOString(), now)).toMatch(/^Yesterday/);
  });

  it("splits search snippets into plain-text parts without interpreting HTML", () => {
    const parts = snippetParts("…the \u0002dashboard\u0003 <img src=x onerror=alert(1)> design…");
    expect(parts).toEqual([
      { text: "…the ", match: false },
      { text: "dashboard", match: true },
      { text: " <img src=x onerror=alert(1)> design…", match: false },
    ]);
  });
});
