// Pure reducer for the live recording view (dashboard + overlay). Applies backend events in order,
// dedupes finals by segment id, keeps them sorted by start time, and tracks per-source speech activity.
import type { Activity, EventEnvelope, Interim, RecordingState, Segment, Session, Snapshot, Source } from "../../../electron/shared/contract";

export interface LiveState {
  instanceId: string | null;
  lastSeq: number;
  state: RecordingState;
  session: Session | null;
  captureActive: boolean;
  elapsedMs: number;
  activeMs: number;
  replay: boolean;
  error: Snapshot["error"];
  finals: Segment[];
  interims: Record<string, Interim>;
  activity: Record<Source, Activity>;
  levels: Record<Source, number>;
  appError: string | null;
}

export const initialLive: LiveState = {
  instanceId: null,
  lastSeq: 0,
  state: "idle",
  session: null,
  captureActive: false,
  elapsedMs: 0,
  activeMs: 0,
  replay: false,
  error: null,
  finals: [],
  interims: {},
  activity: { mic: "idle", system: "idle" },
  levels: { mic: 0, system: 0 },
  appError: null,
};

export type LiveAction =
  | { type: "snapshot"; snapshot: Snapshot }
  | { type: "event"; event: EventEnvelope }
  | { type: "finals"; sessionId: string; segments: Segment[] }
  | { type: "dismissAppError" };

const MAX_FINALS = 400;

export function insertFinal(list: Segment[], seg: Segment): Segment[] {
  if (list.some((s) => s.id === seg.id)) return list;
  const next = [...list, seg].sort((a, b) => a.start_ms - b.start_ms || (a.id < b.id ? -1 : 1));
  return next.length > MAX_FINALS ? next.slice(next.length - MAX_FINALS) : next;
}

const IDLE_ACTIVITY: Record<Source, Activity> = { mic: "idle", system: "idle" };

export function liveReducer(s: LiveState, a: LiveAction): LiveState {
  switch (a.type) {
    case "snapshot": {
      const snap = a.snapshot;
      const sameSession = snap.active_session?.id && snap.active_session.id === s.session?.id;
      return {
        ...s,
        instanceId: snap.backend_instance_id,
        lastSeq: snap.last_seq,
        state: snap.state,
        session: snap.active_session ?? (snap.state === "idle" ? null : s.session),
        captureActive: snap.capture_active,
        elapsedMs: snap.elapsed_ms,
        activeMs: snap.active_duration_ms,
        replay: snap.replay_mode,
        error: snap.error,
        finals: sameSession ? s.finals : snap.active_session ? [] : s.finals,
        interims: Object.fromEntries(snap.interims.map((i) => [`${i.source}:${i.stream_epoch}`, i])),
      };
    }
    case "finals":
      if (s.session?.id !== a.sessionId) return s;
      return { ...s, finals: a.segments.reduce(insertFinal, s.finals) };
    case "dismissAppError":
      return { ...s, appError: null };
    case "event":
      return applyEvent(s, a.event);
  }
}

function applyEvent(s: LiveState, ev: EventEnvelope): LiveState {
  if (ev.type === "app.error") {
    const err = (ev.payload as { error?: { message?: string } }).error;
    return { ...s, appError: err?.message ?? "Something went wrong." };
  }
  if (s.instanceId && ev.backend_instance_id && ev.backend_instance_id !== s.instanceId && ev.type !== "snapshot") return s;
  const p = ev.payload as Record<string, unknown>;
  const base = { ...s, lastSeq: Math.max(s.lastSeq, ev.seq) };
  switch (ev.type) {
    case "snapshot":
      return liveReducer(base, { type: "snapshot", snapshot: ev.payload as unknown as Snapshot });
    case "recording.state": {
      const session = (p.active_session as Session | null) ?? null;
      const newSession = !!session && session.id !== s.session?.id;
      const state = p.state as RecordingState;
      return {
        ...base,
        state,
        captureActive: Boolean(p.capture_active),
        elapsedMs: Number(p.elapsed_ms) || 0,
        activeMs: Number(p.active_duration_ms) || 0,
        session: session ?? (state === "idle" ? null : s.session),
        error: (p.error as Snapshot["error"]) ?? null,
        finals: newSession ? [] : s.finals,
        activity: state === "recording" ? s.activity : IDLE_ACTIVITY,
        levels: state === "recording" ? s.levels : { mic: 0, system: 0 },
        interims: state === "recording" ? s.interims : {},
      };
    }
    case "recording.clock":
      return { ...base, elapsedMs: Number(p.elapsed_ms) || 0, activeMs: Number(p.active_duration_ms) || 0 };
    case "audio.level": {
      const src = p.source as Source;
      if (src !== "mic" && src !== "system") return base;
      return { ...base, levels: { ...s.levels, [src]: Math.min(1, Math.max(0, Number(p.peak) || 0)) } };
    }
    case "transcript.activity": {
      const src = p.source as Source;
      if ((src !== "mic" && src !== "system") || ev.session_id !== s.session?.id) return base;
      return { ...base, activity: { ...s.activity, [src]: p.activity as Activity } };
    }
    case "transcript.interim": {
      const i = ev.payload as unknown as Interim;
      if (i.session_id !== s.session?.id) return base;
      return { ...base, interims: { ...s.interims, [`${i.source}:${i.stream_epoch}`]: i } };
    }
    case "transcript.final": {
      const seg = (p.segment as Segment) ?? null;
      if (!seg || seg.session_id !== s.session?.id) return base;
      const interims = { ...s.interims };
      delete interims[`${seg.source}:${seg.stream_epoch}`];
      return { ...base, finals: insertFinal(s.finals, seg), interims, activity: { ...s.activity, [seg.source]: "idle" } };
    }
    case "transcript.clear_interims":
      return { ...base, interims: {}, activity: IDLE_ACTIVITY };
    default:
      return base;
  }
}

/** Latest caption lines for the overlay: last N finals plus per-source live cue. */
export function recentLines(finals: Segment[], n: number): Segment[] {
  return finals.slice(Math.max(0, finals.length - n));
}
