import { describe, expect, it } from "vitest";
import { DARK_PALETTE, LIGHT_PALETTE, hasSpeakerData, paletteIndex, remoteNumber, speakerColor } from "./speakers";

function luminance(hex: string): number {
  const c = [1, 3, 5].map((i) => parseInt(hex.slice(i, i + 2), 16) / 255)
    .map((v) => (v <= 0.03928 ? v / 12.92 : ((v + 0.055) / 1.055) ** 2.4));
  return 0.2126 * c[0]! + 0.7152 * c[1]! + 0.0722 * c[2]!;
}
const contrast = (a: string, b: string) => {
  const [hi, lo] = [luminance(a), luminance(b)].sort((x, y) => y - x);
  return (hi! + 0.05) / (lo! + 0.05);
};

describe("speaker colours", () => {
  it("every light colour reads on white and every dark colour on the caption background (>= 4.5:1)", () => {
    for (const c of LIGHT_PALETTE) expect(contrast(c, "#ffffff")).toBeGreaterThanOrEqual(4.5);
    for (const c of DARK_PALETTE) expect(contrast(c, "#16161a")).toBeGreaterThanOrEqual(4.5);
  });
  it("derives the colour from the speaker key, wrapping after the palette", () => {
    expect(paletteIndex("remote-1")).toBe(0);
    expect(paletteIndex("remote-9")).toBe(0);
    expect(speakerColor("remote-2", "dark")).toBe(DARK_PALETTE[1]);
    expect(speakerColor("remote-2", "light")).toBe(LIGHT_PALETTE[1]);
    expect(speakerColor("unknown", "light")).toBeUndefined();
    expect(speakerColor("you", "dark")).toBeUndefined();
    expect(remoteNumber("remote")).toBeNull();
  });
  it("detects sessions that have speaker data", () => {
    expect(hasSpeakerData([{ speaker_key: null }, { speaker_key: "remote" }])).toBe(false);
    expect(hasSpeakerData([{ speaker_key: "unknown" }])).toBe(true);
    expect(hasSpeakerData([{ speaker_key: "remote-1" }])).toBe(true);
  });
});
