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
