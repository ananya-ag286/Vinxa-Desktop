import { describe, expect, it } from "vitest";
import type { EventEnvelope, Segment, Session } from "../../../electron/shared/contract";
import { initialLive, insertFinal, liveReducer, type LiveState } from "./live";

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

  it("caps the in-memory caption buffer", () => {
    let list: Segment[] = [];
    for (let i = 0; i < 450; i++) list = insertFinal(list, seg(`id${i}`, i));
    expect(list).toHaveLength(400);
    expect(list[0]!.id).toBe("id50");
  });
});
