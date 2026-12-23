import { render, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { beforeEach, describe, expect, it, vi } from "vitest";
import type { MainPush, Notes, Segment, Session, VinxaBridge } from "../../../electron/shared/contract";
import { LiveProvider } from "../state/LiveProvider";
import { SessionPage } from "./SessionPage";

const ok = <T,>(data: T) => Promise.resolve({ ok: true as const, data });
const session = {
  id: "s1", title: "Planning", mode: "online", language: "auto", created_at: "2026-12-23T10:00:00Z", ended_at: "2026-12-23T10:05:00Z",
  elapsed_ms: 300000, active_duration_ms: 300000, status: "completed", notes_status: "ready", notes_error: null, partial_reason: null,
  mic_name: "Mic", system_name: "Spk", stt_provider: "Gnani AI", notes_provider: "Gnani AI (Evon)", segment_count: 3, speaker_separation: true,
} as unknown as Session;
const seg = (id: string, key: string, speaker: string, text: string, start: number): Segment => ({
  id, session_id: "s1", source: key === "you" ? "mic" : "system", speaker, speaker_key: key, stream_epoch: 1, start_ms: start, end_ms: start + 900,
  text, confidence: null, language_detected: null,
});
const segments = [seg("a", "remote-1", "Priya", "I will send the report by Friday", 1000), seg("b", "remote-2", "Remote 2", "We decided on blue", 5000),
  seg("c", "unknown", "Unknown Speaker", "Someone should check audio", 9000)];
const notes = (over: Partial<Notes> = {}): Notes => ({
  schema_version: 1, provider: "Gnani AI (Evon)", model: "evon", generated_at: "x", speaker_aware: true, review_reason: null,
  summary: [{ text: "Priya and Remote 2 opened the meeting.", evidence_segment_ids: ["a"] }],
  speaker_contributions: [{ speaker_key: "remote-1", speaker: "Priya", text: "Offered to send the report", evidence_segment_ids: ["a"] }],
  decisions: [{ text: "Use blue", evidence_segment_ids: ["b"], speaker_keys: ["remote-2"], speakers: ["Remote 2"] }],
  action_items: [
    { task: "Send the report", owner: "Priya", owner_status: "speaker", owner_key: "remote-1", due_date_text: "Friday", evidence_segment_ids: ["a"] },
    { task: "Review the budget", owner: "Remote 2", owner_status: "needs_confirmation", owner_key: "remote-2", due_date_text: null, evidence_segment_ids: ["b"] },
    { task: "Write release notes", owner: "Rahul", owner_status: "named", owner_key: null, due_date_text: null, evidence_segment_ids: ["a"] },
    { task: "Check audio", owner: null, owner_status: "unassigned", owner_key: null, due_date_text: null, evidence_segment_ids: ["c"] },
    { task: "Legacy task", owner: null, due_date_text: null, evidence_segment_ids: ["a"] },
  ],
  ...over,
});
let b: Record<string, ReturnType<typeof vi.fn>>;
const mount = (n: Notes | null = notes()) => {
  b = {
    getAppStatus: vi.fn(() => ok({ backend: "ready", backend_error: null, events_connected: true, shortcuts: [], data_dir: "", version: "0.1.0" })),
    getOverlayPrefs: vi.fn(() => ok({ fontSize: 20, opacity: 0.9 })),
    getSnapshot: vi.fn(() => ok({ backend_instance_id: "b", last_seq: 0, state: "idle", capture_active: false, elapsed_ms: 0, active_duration_ms: 0, active_session: null, interims: [], error: null, replay_mode: false })),
    listSegments: vi.fn(() => ok({ items: segments, total: 3, limit: 2000, offset: 0 })),
    getSession: vi.fn(() => ok({ session, notes: n })),
    listSessionSpeakers: vi.fn(() => ok({ items: [], undo: { available: false, summary: null } })),
    listSpeakerSuggestions: vi.fn(() => ok({ items: [] })),
    regenerateNotes: vi.fn(() => ok({ session_id: "s1" })),
    onPush: vi.fn((_fn: (m: MainPush) => void) => () => undefined),
  };
  window.vinxa = b as unknown as VinxaBridge;
  return render(<LiveProvider><SessionPage id="s1" back={() => undefined} /></LiveProvider>);
};
beforeEach(() => vi.clearAllMocks());

describe("speaker-aware notes display", () => {
  it("shows speaker-wise contributions, decision speakers and ownership with honest wording", async () => {
    mount();
    expect(await screen.findByText("By speaker")).toBeInTheDocument();
    expect(screen.getByText("Offered to send the report")).toBeInTheDocument();
    expect(screen.getByText("(Remote 2)")).toBeInTheDocument();
    const item = (task: string) => screen.getByText(task).closest("li")!;
    expect(within(item("Send the report")).getByText("Priya")).toBeInTheDocument();
    expect(within(item("Review the budget")).getByText("Needs confirmation")).toBeInTheDocument();
    expect(within(item("Review the budget")).getByText(/possibly Remote 2/)).toBeInTheDocument();
    expect(within(item("Write release notes")).getByText("Rahul")).toBeInTheDocument();
    expect(within(item("Write release notes")).getByText(/named in the conversation/)).toBeInTheDocument();
    expect(within(item("Check audio")).getByText("Unassigned")).toBeInTheDocument();
    expect(within(item("Legacy task")).getByText("Unassigned")).toBeInTheDocument();      // notes from earlier versions
    expect(screen.queryByText("These notes may be out of date.")).toBeNull();
  });

  it("an ordinary session's notes look as before (no speaker section)", async () => {
    mount(notes({ speaker_aware: false, speaker_contributions: [], action_items: [
      { task: "Old task", owner: "You", due_date_text: null, evidence_segment_ids: ["a"] }] }));
    expect(await screen.findByText("Old task")).toBeInTheDocument();
    expect(screen.queryByText("By speaker")).toBeNull();
    expect(screen.getByText("You")).toBeInTheDocument();
  });

  it("flags stale notes and regenerates only after the user confirms the extra provider request", async () => {
    mount(notes({ review_reason: "Speakers were merged after these notes were written." }));
    expect(await screen.findByText("These notes may be out of date.")).toBeInTheDocument();
    expect(screen.getByText(/Speakers were merged/)).toBeInTheDocument();
    await userEvent.click(screen.getByRole("button", { name: "Regenerate notes" }));
    const dlg = await screen.findByRole("dialog");
    expect(dlg).toHaveTextContent(/sent to Gnani AI \(Evon\) again/);
    expect(dlg).toHaveTextContent(/uses API credits/);
    expect(b.regenerateNotes).not.toHaveBeenCalled();
    await userEvent.click(within(dlg).getByRole("button", { name: "Cancel" }));
    expect(b.regenerateNotes).not.toHaveBeenCalled();
    await userEvent.click(screen.getByRole("button", { name: "Regenerate notes" }));
    await userEvent.click(within(await screen.findByRole("dialog")).getByRole("button", { name: "Send and regenerate" }));
    await waitFor(() => expect(b.regenerateNotes).toHaveBeenCalledWith("s1"));
  });
});
