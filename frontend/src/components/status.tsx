import type { Mode, NotesStatus, RecordingState, SessionStatus } from "../../../electron/shared/contract";
import { Badge, cx } from "./ui";

export const STATE_LABEL: Record<RecordingState, string> = {
  idle: "Ready",
  starting: "Starting",
  recording: "Recording",
  pausing: "Pausing",
  paused: "Paused",
  stopping: "Saving",
  error: "Stopped",
};

/** Recording indicator: always text + shape, never color alone. */
export function RecordingIndicator({ state, dark = false, compact = false }: { state: RecordingState; dark?: boolean; compact?: boolean }) {
  const recording = state === "recording" || state === "starting";
  const paused = state === "paused" || state === "pausing";
  const color = recording ? "bg-rec" : paused ? "bg-warn" : state === "error" ? "bg-rec" : dark ? "bg-[#6e6e75]" : "bg-faint";
  return (
    <span className={cx("inline-flex items-center gap-2 font-medium", compact ? "text-[12px]" : "text-[13px]", dark ? "text-white" : "text-ink")}>
      {paused ? (
        <span className="flex h-2.5 w-2.5 items-center justify-between" aria-hidden>
          <span className={cx("h-2.5 w-[3px] rounded-[1px]", color)} />
          <span className={cx("h-2.5 w-[3px] rounded-[1px]", color)} />
        </span>
      ) : (
        <span className={cx("h-2.5 w-2.5 rounded-full", color, recording && "rec-dot")} aria-hidden />
      )}
      {STATE_LABEL[state]}
    </span>
  );
}

export function SessionStatusBadge({ status }: { status: SessionStatus }) {
  if (status === "partial") return <Badge tone="warn">Partial</Badge>;
  if (status === "failed") return <Badge tone="rec">Failed</Badge>;
  if (status === "processing") return <Badge tone="accent">Processing</Badge>;
  return null;
}

export function NotesStatusBadge({ status }: { status: NotesStatus }) {
  switch (status) {
    case "ready":
      return <Badge tone="ok">Notes ready</Badge>;
    case "pending":
    case "generating":
      return <Badge tone="accent">Generating notes</Badge>;
    case "failed":
      return <Badge tone="rec">Notes failed</Badge>;
    case "unavailable":
      return <Badge>No notes</Badge>;
  }
}

/** Measured input level from backend RMS/peak; shows a flat bar when no audio is captured. */
export function LevelMeter({ value, label, active }: { value: number; label: string; active: boolean }) {
  const segments = 16;
  const lit = active ? Math.round(Math.min(1, Math.sqrt(value) * 1.15) * segments) : 0;
  return (
    <div className="flex items-center gap-[3px]" role="meter" aria-label={label} aria-valuemin={0} aria-valuemax={100}
      aria-valuenow={Math.round(value * 100)}>
      {Array.from({ length: segments }, (_, i) => (
        <span key={i} className={cx("h-3 w-[5px] rounded-[1px] transition-colors duration-75",
          i < lit ? (i >= segments - 2 ? "bg-warn" : "bg-accent") : "bg-line")} />
      ))}
    </div>
  );
}

/** Online / Offline label (text plus icon-free wording, so it never relies on colour). */
export function ModeBadge({ mode }: { mode: Mode }) {
  return <Badge tone={mode === "offline" ? "accent" : "neutral"}>{mode === "offline" ? "Offline" : "Online"}</Badge>;
}
