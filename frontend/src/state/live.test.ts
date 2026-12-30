import { describe, expect, it } from "vitest";
import type { EventEnvelope, Segment, Session } from "../../../electron/shared/contract";
import { captionStatus, initialLive, insertFinal, liveReducer, type LiveState } from "./live";

const session = { id: "s1", title: "T" } as Session;
const seg = (id: string, start: number, source: Segment["source"] = "mic"): Segment => ({
  id, session_id: "s1", source, speaker: source === "mic" ? "You" : "Remote", stream_epoch: 1,
  start_ms: start, end_ms: start + 500, text: id, confidence: null, language_detected: null,
});
const ev = (type: string, payload: object, seq = 1, session_id: string | null = "s1"): EventEnvelope => ({
  v: 1, backend_instance_id: "b1", seq, type, session_id, at: "", payload: payload as Record<string, unknown>,
});
const recording: LiveState = { ...initialLive, instanceId: "b1", state: "recording", session };

describe("live reducer", () => {
  it("dedupes finals by id and keeps chronological order across sources", () => {
    let s = liveReducer(recording, { type: "event", event: ev("transcript.final", { segment: seg("b", 2000, "system") }) });
    s = liveReducer(s, { type: "event", event: ev("transcript.final", { segment: seg("a", 500) }, 2) });
    s = liveReducer(s, { type: "event", event: ev("transcript.final", { segment: seg("a", 500) }, 3) });
    expect(s.finals.map((f) => f.id)).toEqual(["a", "b"]);
  });

  it("ignores finals for another session and events from another backend instance", () => {
    let s = liveReducer(recording, { type: "event", event: ev("transcript.final", { segment: { ...seg("x", 1), session_id: "other" } }) });
    s = liveReducer(s, { type: "event", event: { ...ev("transcript.final", { segment: seg("y", 1) }), backend_instance_id: "old" } });
    expect(s.finals).toHaveLength(0);
  });

  it("shows a speaking cue until the final caption arrives", () => {
    let s = liveReducer(recording, { type: "event", event: ev("transcript.activity", { source: "system", activity: "speaking", stream_epoch: 1 }) });
    expect(s.activity.system).toBe("speaking");
    s = liveReducer(s, { type: "event", event: ev("transcript.final", { segment: seg("z", 10, "system") }, 2) });
    expect(s.activity.system).toBe("idle");
  });

  it("clears activity and levels when paused, and resets transcript for a new session", () => {
    let s = liveReducer({ ...recording, levels: { mic: 0.5, system: 0.2 }, activity: { mic: "speaking", system: "idle" } },
      { type: "event", event: ev("recording.state", { state: "paused", capture_active: false, elapsed_ms: 5, active_duration_ms: 5, active_session: session }) });
    expect(s.levels).toEqual({ mic: 0, system: 0 });
    expect(s.activity.mic).toBe("idle");
    s = { ...s, finals: [seg("old", 1)] };
    s = liveReducer(s, { type: "event", event: ev("recording.state", { state: "starting", capture_active: false, elapsed_ms: 0, active_duration_ms: 0, active_session: { ...session, id: "s2" } }, 9) });
    expect(s.finals).toHaveLength(0);
  });

  it("gives the caption window a meaningful status in every phase (E-03)", () => {
    expect(captionStatus(recording)).toBe("listening");
    expect(captionStatus({ ...recording, activity: { mic: "speaking", system: "idle" } })).toBe("speaking");
    expect(captionStatus({ ...recording, activity: { mic: "speaking", system: "reconnecting" } })).toBe("reconnecting");
    expect(captionStatus({ ...recording, recovery: { status: "restarting", message: null } })).toBe("restarting-audio");
    expect(captionStatus({ ...recording, state: "paused" })).toBe("paused");
    expect(captionStatus({ ...recording, state: "stopping" })).toBe("saving");
  });

  it("tracks audio diagnostics and recovery for the active session only", () => {
    let s = liveReducer(recording, { type: "event", event: ev("audio.recovery", { status: "restarting", reason: "DEVICE_LOST", message: null }) });
    expect(s.recovery?.status).toBe("restarting");
    s = liveReducer(s, { type: "event", event: ev("audio.diagnostics", { sources: {}, output_volume: { volume_percent: 2, muted: false }, hints: [] }, 2) });
    expect(s.diagnostics?.output_volume?.volume_percent).toBe(2);
    s = liveReducer(s, { type: "event", event: ev("audio.recovery", { status: "failed", message: "x" }, 3, "other") });
    expect(s.recovery?.status).toBe("restarting");
  });

  it("caps the in-memory caption buffer", () => {
    let list: Segment[] = [];
    for (let i = 0; i < 450; i++) list = insertFinal(list, seg(`id${i}`, i));
    expect(list).toHaveLength(400);
    expect(list[0]!.id).toBe("id50");
  });
});

describe("speaker label events", () => {
  const withLine = () => liveReducer(recording, { type: "event", event: ev("transcript.final", { segment: seg("a", 500, "system") }) });
  it("updates a caption's label in place without adding a line or reordering", () => {
    let s = liveReducer(withLine(), { type: "event", event: ev("transcript.final", { segment: seg("b", 3000, "system") }, 2) });
    s = liveReducer(s, { type: "event", event: ev("segment.speaker_updated",
      { segment_id: "a", speaker_key: "remote-1", speaker: "Remote 1", speaker_change: true }, 3) });
    expect(s.finals.map((f) => f.id)).toEqual(["a", "b"]);
    expect(s.finals[0]).toMatchObject({ speaker: "Remote 1", speaker_key: "remote-1", speaker_change: true });
    expect(s.finals[1]!.speaker).toBe("Remote");
    // repeating the same update is idempotent
    const again = liveReducer(s, { type: "event", event: ev("segment.speaker_updated",
      { segment_id: "a", speaker_key: "remote-1", speaker: "Remote 1", speaker_change: true }, 4) });
    expect(again.finals).toHaveLength(2);
  });
  it("renders Unknown Speaker labels and ignores updates for other sessions or missing lines", () => {
    let s = liveReducer(withLine(), { type: "event", event: ev("segment.speaker_updated",
      { segment_id: "a", speaker_key: "unknown", speaker: "Unknown Speaker", speaker_change: false }, 2) });
    expect(s.finals[0]).toMatchObject({ speaker: "Unknown Speaker", speaker_key: "unknown" });
    s = liveReducer(s, { type: "event", event: ev("segment.speaker_updated", { segment_id: "a", speaker_key: "remote-2", speaker: "Remote 2" }, 3, "other") });
    s = liveReducer(s, { type: "event", event: ev("segment.speaker_updated", { segment_id: "zzz", speaker_key: "remote-2", speaker: "Remote 2" }, 4) });
    expect(s.finals).toHaveLength(1);
    expect(s.finals[0]!.speaker).toBe("Unknown Speaker");
  });
  it("applies a word-level split in place, adds the second part once and keeps every word", () => {
    const first = { ...seg("a", 500, "system"), text: "so the budget is fine and then I think we should wait" };
    let s = liveReducer(recording, { type: "event", event: ev("transcript.final", { segment: first }) });
    const split = { segment_id: "a", text: "so the budget is fine", end_ms: 2500, speaker_key: "remote-1", speaker: "Remote 1",
      new_segment: { ...seg("a2", 2500, "system"), text: "and then I think we should wait", speaker_key: "remote-2", speaker: "Remote 2" } };
    s = liveReducer(s, { type: "event", event: ev("segment.split", split, 2) });
    expect(s.finals.map((f) => f.id)).toEqual(["a", "a2"]);
    expect(s.finals.map((f) => f.text).join(" ")).toBe(first.text);
    expect(s.finals.map((f) => f.speaker)).toEqual(["Remote 1", "Remote 2"]);
    const again = liveReducer(s, { type: "event", event: ev("segment.split", split, 3) });
    expect(again.finals).toHaveLength(2);
  });
  it("keeps the fallback notice for its session, even when it arrives before the state event", () => {
    let s = liveReducer(initialLive, { type: "event", event: ev("speakers.status", { state: "unavailable", message: "The model is missing." }) });
    expect(s.speakerNotice).toEqual({ sessionId: "s1", message: "The model is missing." });
    s = liveReducer(s, { type: "event", event: ev("recording.state", { state: "recording", capture_active: true, elapsed_ms: 0, active_duration_ms: 0, active_session: session }, 2) });
    expect(s.speakerNotice?.sessionId).toBe("s1");
    s = liveReducer(s, { type: "event", event: ev("recording.state", { state: "starting", capture_active: false, elapsed_ms: 0, active_duration_ms: 0, active_session: { ...session, id: "s2" } }, 3) });
    expect(s.speakerNotice).toBeNull();
  });
});

describe("meeting-name events", () => {
  const withLines = () => {
    let s = liveReducer(recording, { type: "event", event: ev("transcript.final", { segment: { ...seg("a", 500, "system"), speaker_key: "remote-1", speaker: "Remote 1" } }) });
    s = liveReducer(s, { type: "event", event: ev("transcript.final", { segment: { ...seg("b", 3000, "system"), speaker_key: "remote-2", speaker: "Remote 2" } }, 2) });
    return liveReducer(s, { type: "event", event: ev("transcript.final", { segment: { ...seg("c", 6000, "system"), speaker_key: "remote-1", speaker: "Remote 1" } }, 3) });
  };
  it("speaker.renamed relabels every caption of that speaker at once, keeps ids and order, and is idempotent", () => {
    let s = withLines();
    s = liveReducer(s, { type: "event", event: ev("speaker.renamed", { speaker_key: "remote-1", speaker: "Rahul Sharma", display_name: "Rahul Sharma" }, 4) });
    expect(s.finals.map((f) => [f.id, f.speaker])).toEqual([["a", "Rahul Sharma"], ["b", "Remote 2"], ["c", "Rahul Sharma"]]);
    const again = liveReducer(s, { type: "event", event: ev("speaker.renamed", { speaker_key: "remote-1", speaker: "Rahul Sharma", display_name: "Rahul Sharma" }, 5) });
    expect(again.finals).toEqual(s.finals);
    const undone = liveReducer(s, { type: "event", event: ev("speaker.renamed", { speaker_key: "remote-1", speaker: "Remote 1", display_name: null }, 6) });
    expect(undone.finals.map((f) => f.speaker)).toEqual(["Remote 1", "Remote 2", "Remote 1"]);
  });
  it("ignores renames for another session or without a speaker", () => {
    const s = withLines();
    const other = liveReducer(s, { type: "event", event: ev("speaker.renamed", { speaker_key: "remote-1", speaker: "X" }, 4, "other") });
    const empty = liveReducer(s, { type: "event", event: ev("speaker.renamed", { speaker_key: "", speaker: "X" }, 5) });
    expect(other.finals).toEqual(s.finals);
    expect(empty.finals).toEqual(s.finals);
  });
  it("tracks the reader status for the active session only and forgets it when the recording ends", () => {
    const status = { state: "active", reader: "mock", window_title: "Meeting", message: "", suggestions: 0, dropped: 0, reading: true };
    let s = liveReducer(recording, { type: "event", event: ev("names.status", status) });
    expect(s.names?.state).toBe("active");
    s = liveReducer(s, { type: "event", event: ev("names.status", { ...status, state: "revoked" }, 2, "other") });
    expect(s.names?.state).toBe("active");
    s = liveReducer(s, { type: "event", event: ev("recording.state", { state: "idle", active_session: null, capture_active: false, elapsed_ms: 0, active_duration_ms: 0, error: null }, 3) });
    expect(s.names).toBeNull();
  });
  it("bumps a reload counter when suggestions change", () => {
    let s = liveReducer(recording, { type: "event", event: ev("speaker.suggestions", { count: 2 }) });
    expect(s.suggestionTick).toBe(1);
    s = liveReducer(s, { type: "event", event: ev("speaker.suggestions", { count: 1 }, 2, "other") });
    expect(s.suggestionTick).toBe(1);
  });
});
