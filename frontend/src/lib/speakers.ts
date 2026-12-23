// Speaker label presentation shared by the caption overlay, the transcript and the speaker panel.
// Colours come from the speaker key ("remote-N"), so every view agrees. Colour is never the only cue:
// the name is always shown next to it. Every colour meets WCAG AA (4.5:1) on its own background.
import type { Segment } from "../../../electron/shared/contract";

/** Colours for text on the white/light app surface. */
export const LIGHT_PALETTE = ["#b45309", "#047857", "#be185d", "#6d28d9", "#0e7490", "#b91c1c", "#4d7c0f", "#a21caf"] as const;
/** Colours for text on the dark caption overlay (#16161a). */
export const DARK_PALETTE = ["#fbbf24", "#34d399", "#f472b6", "#a78bfa", "#22d3ee", "#f87171", "#a3e635", "#e879f9"] as const;

const REMOTE_RE = /^remote-(\d{1,3})$/;

export function remoteNumber(key: string | null | undefined): number | null {
  const m = key ? REMOTE_RE.exec(key) : null;
  return m ? Number(m[1]) : null;
}

/** Palette index for a numbered remote speaker, or null for You/Unknown/plain Remote. */
export function paletteIndex(key: string | null | undefined): number | null {
  const n = remoteNumber(key);
  return n === null ? null : (Math.max(1, n) - 1) % LIGHT_PALETTE.length;
}

export function speakerColor(key: string | null | undefined, theme: "light" | "dark"): string | undefined {
  const i = paletteIndex(key);
  if (i === null) return undefined;
  return (theme === "dark" ? DARK_PALETTE : LIGHT_PALETTE)[i];
}

export function isUnknownSpeaker(seg: Pick<Segment, "speaker_key">): boolean {
  return seg.speaker_key === "unknown";
}

/** A line whose speaker the user can change: it has a speaker label from the experimental feature. */
export function isRemoteSpeakerLine(seg: Pick<Segment, "source" | "speaker_key">): boolean {
  return seg.source === "system" && (remoteNumber(seg.speaker_key) !== null || seg.speaker_key === "unknown");
}

export const CHANGE_HINT = "Possible speaker change: this phrase may contain more than one voice.";

/** Lines of a session that carry speaker data from the experimental feature. */
export function hasSpeakerData(segments: Pick<Segment, "speaker_key">[]): boolean {
  return segments.some((s) => remoteNumber(s.speaker_key) !== null || s.speaker_key === "unknown");
}
