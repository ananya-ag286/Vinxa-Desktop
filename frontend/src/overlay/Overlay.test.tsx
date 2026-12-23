import { act, render, screen } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { beforeEach, describe, expect, it, vi } from "vitest";
import type { MainPush, Snapshot, VinxaBridge } from "../../../electron/shared/contract";
import { LiveProvider } from "../state/LiveProvider";
import { Overlay } from "./Overlay";

let push: (m: MainPush) => void = () => undefined;
const ok = <T,>(data: T) => Promise.resolve({ ok: true as const, data });
const snapshot: Snapshot = {
  backend_instance_id: "b1", last_seq: 0, state: "recording", capture_active: true, elapsed_ms: 61_000, active_duration_ms: 61_000,
  active_session: { id: "s1", title: "Sync" } as Snapshot["active_session"], interims: [], error: null, replay_mode: false,
};
let hideCaptions: ReturnType<typeof vi.fn>;

beforeEach(() => {
  hideCaptions = vi.fn(() => ok(null));
  window.vinxa = {
    getAppStatus: () => ok({ backend: "ready", backend_error: null, events_connected: true, shortcuts: [], data_dir: "", version: "0.1.0" }),
    getOverlayPrefs: () => ok({ fontSize: 20, opacity: 0.9 }),
    getSnapshot: () => ok(snapshot),
    listSegments: () => ok({ items: [], total: 0, limit: 0, offset: 0 }),
    hideCaptions,
    onPush: (fn: (m: MainPush) => void) => { push = fn; return () => undefined; },
  } as unknown as VinxaBridge;
});

const final = (id: string, text: string, source: "mic" | "system", start: number): MainPush => ({
  kind: "event",
  event: { v: 1, backend_instance_id: "b1", seq: start, type: "transcript.final", session_id: "s1", at: "",
    payload: { segment: { id, session_id: "s1", source, speaker: source === "mic" ? "You" : "Remote", stream_epoch: 1,
      start_ms: start, end_ms: start + 900, text, confidence: null, language_detected: null } } },
});

describe("caption overlay", () => {
  it("shows the recording indicator, elapsed time and labelled captions in time order", async () => {
    render(<LiveProvider><Overlay /></LiveProvider>);
    expect(await screen.findByText("Recording")).toBeInTheDocument();
    expect(await screen.findByText("01:01")).toBeInTheDocument();
    act(() => {
      push(final("b", "Second line", "system", 3000));
      push(final("a", "First line", "mic", 1000));
      push(final("a", "First line", "mic", 1000));
    });
    const lines = screen.getAllByText(/line$/).map((n) => n.textContent);
    expect(lines).toEqual(["First line", "Second line"]);
    expect(screen.getByText("You")).toBeInTheDocument();
    expect(screen.getByText("Remote")).toBeInTheDocument();
  });

  it("hide only hides captions (does not stop recording)", async () => {
    render(<LiveProvider><Overlay /></LiveProvider>);
    await userEvent.click(await screen.findByRole("button", { name: /Hide captions/ }));
    expect(hideCaptions).toHaveBeenCalled();
  });
});

describe("caption overlay speaker labels", () => {
  const labelled = (id: string, key: string, speaker: string, start: number, change = false): MainPush => ({
    kind: "event",
    event: { v: 1, backend_instance_id: "b1", seq: start, type: "transcript.final", session_id: "s1", at: "",
      payload: { segment: { id, session_id: "s1", source: "system", speaker, speaker_key: key, speaker_change: change, stream_epoch: 1,
        start_ms: start, end_ms: start + 900, text: `text ${id}`, confidence: null, language_detected: null } } },
  });
  const update = (id: string, key: string, speaker: string, seq: number, change = false): MainPush => ({
    kind: "event",
    event: { v: 1, backend_instance_id: "b1", seq, type: "segment.speaker_updated", session_id: "s1", at: "",
      payload: { segment_id: id, speaker_key: key, speaker, speaker_change: change } },
  });

  it("shows numbered remote speakers in distinct colours, Unknown Speaker, and the change indicator", async () => {
    render(<LiveProvider><Overlay /></LiveProvider>);
    await screen.findByText("Recording");
    act(() => {
      push(labelled("a", "remote-1", "Remote 1", 1000));
      push(labelled("b", "remote-2", "Remote 2", 3000, true));
      push(labelled("c", "unknown", "Unknown Speaker", 5000));
    });
    const one = screen.getByText("Remote 1");
    const two = screen.getByText("Remote 2");
    expect(one.style.color).not.toBe("");
    expect(one.style.color).not.toBe(two.style.color);
    expect(screen.getByText("Unknown Speaker")).toHaveClass("italic");
    expect(screen.getAllByText(/Possible speaker change/)).toHaveLength(1); // only line b
  });

  it("applies a late label to the same caption without duplicating it", async () => {
    render(<LiveProvider><Overlay /></LiveProvider>);
    await screen.findByText("Recording");
    act(() => push(labelled("a", "pending", "Remote", 1000)));
    expect(screen.getByText("Remote")).toBeInTheDocument();
    act(() => {
      push(update("a", "remote-1", "Remote 1", 2));
      push(update("a", "remote-1", "Remote 1", 3));
    });
    expect(screen.getAllByText("text a")).toHaveLength(1);
    expect(screen.getByText("Remote 1")).toBeInTheDocument();
    expect(screen.queryByText("Remote")).toBeNull();
  });

  it("falls back to plain Remote and says so when speaker identification fails", async () => {
    render(<LiveProvider><Overlay /></LiveProvider>);
    await screen.findByText("Recording");
    act(() => {
      push({ kind: "event", event: { v: 1, backend_instance_id: "b1", seq: 1, type: "speakers.status", session_id: "s1", at: "",
        payload: { state: "unavailable", message: "The model could not be loaded." } } });
      push(labelled("a", "remote", "Remote", 1000));
    });
    expect(screen.getByRole("status")).toHaveTextContent(/Speaker names are unavailable/);
    expect(screen.getByText("Remote")).toBeInTheDocument();
  });
});