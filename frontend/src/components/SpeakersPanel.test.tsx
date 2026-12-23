import { render, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { beforeEach, describe, expect, it, vi } from "vitest";
import type { Segment, SessionSpeaker, SpeakerList, VinxaBridge } from "../../../electron/shared/contract";
import { SpeakersPanel } from "./SpeakersPanel";
import { TranscriptLine } from "./Transcript";

const ok = <T,>(data: T) => Promise.resolve({ ok: true as const, data });
const sp = (n: number, patch: Partial<SessionSpeaker> = {}): SessionSpeaker => ({
  speaker_key: `remote-${n}`, label: `Remote ${n}`, display_name: null, name_confirmed: false, color_index: n - 1, first_ms: n * 1000,
  segment_count: 3, speech_ms: 65_000, editable: true, ...patch,
});
const list = (items: SessionSpeaker[], undo = false): SpeakerList => ({ items, undo: { available: undo, summary: undo ? "Renamed Remote 1" : null } });
let b: Record<string, ReturnType<typeof vi.fn>>;
const onChanged = vi.fn();
const line = (patch: Partial<Segment> = {}): Segment => ({
  id: "g1", session_id: "s1", source: "system", speaker: "Remote 2", speaker_key: "remote-2", stream_epoch: 1, start_ms: 4000, end_ms: 5000,
  text: "We should ship on Friday", confidence: null, language_detected: null, ...patch,
});

beforeEach(() => {
  onChanged.mockClear();
  b = {
    listSessionSpeakers: vi.fn(() => ok(list([sp(1), sp(2), sp(3, { editable: false, speaker_key: "unknown", label: "Unknown Speaker" })]))),
    renameSpeaker: vi.fn(() => ok(list([sp(1, { display_name: "Priya", name_confirmed: true }), sp(2)], true))),
    mergeSpeakers: vi.fn(() => ok(list([sp(1, { segment_count: 6 })], true))),
    reassignSegment: vi.fn(() => ok(list([sp(1), sp(2)], true))),
    undoSpeakerEdit: vi.fn(() => ok(list([sp(1), sp(2)]))),
  };
  window.vinxa = b as unknown as VinxaBridge;
});

describe("speaker management panel", () => {
  it("lists speakers with line counts and speech time, and non-editable buckets have no edit buttons", async () => {
    render(<SpeakersPanel sessionId="s1" onChanged={onChanged} reassign={null} onCloseReassign={() => undefined} />);
    expect(await screen.findByText("Remote 1")).toBeInTheDocument();
    expect(screen.getAllByText(/3 lines · 1:05 of speech/)).toHaveLength(3);
    expect(screen.getAllByRole("button", { name: /^Rename / })).toHaveLength(2);
    expect(screen.getByText("Unknown Speaker")).toBeInTheDocument();
  });

  it("renames a speaker and refreshes the session", async () => {
    render(<SpeakersPanel sessionId="s1" onChanged={onChanged} reassign={null} onCloseReassign={() => undefined} />);
    await userEvent.click(await screen.findByRole("button", { name: "Rename Remote 1" }));
    await userEvent.type(screen.getByLabelText("Name for Remote 1"), "  Priya ");
    await userEvent.click(screen.getByRole("button", { name: "Save name" }));
    expect(b.renameSpeaker).toHaveBeenCalledWith("s1", "remote-1", "Priya");
    expect(await screen.findByText("Priya")).toBeInTheDocument();
    expect(onChanged).toHaveBeenCalled();
    expect(screen.getByRole("button", { name: "Undo last change" })).toBeEnabled();
  });

  it("shows a rename conflict and keeps the editor open", async () => {
    b.renameSpeaker = vi.fn(() => Promise.resolve({ ok: false as const, error: { code: "SPEAKER_NAME_IN_USE", message: "Another speaker already uses that name.", retryable: false, request_id: null } }));
    render(<SpeakersPanel sessionId="s1" onChanged={onChanged} reassign={null} onCloseReassign={() => undefined} />);
    await userEvent.click(await screen.findByRole("button", { name: "Rename Remote 1" }));
    await userEvent.type(screen.getByLabelText("Name for Remote 1"), "Sam");
    await userEvent.click(screen.getByRole("button", { name: "Save name" }));
    expect(await screen.findByRole("alert")).toHaveTextContent(/already uses/);
    expect(screen.getByLabelText("Name for Remote 1")).toBeInTheDocument();
    expect(onChanged).not.toHaveBeenCalled();
  });

  it("merges only after confirmation", async () => {
    render(<SpeakersPanel sessionId="s1" onChanged={onChanged} reassign={null} onCloseReassign={() => undefined} />);
    await userEvent.click(await screen.findByRole("button", { name: "Merge Remote 2 into another speaker" }));
    const dlg = await screen.findByRole("dialog");
    expect(dlg).toHaveTextContent("All 3 lines from Remote 2 will move to Remote 1");
    expect(b.mergeSpeakers).not.toHaveBeenCalled();
    await userEvent.click(within(dlg).getByRole("button", { name: "Merge" }));
    expect(b.mergeSpeakers).toHaveBeenCalledWith("s1", "remote-2", "remote-1");
    await waitFor(() => expect(screen.queryByRole("dialog")).toBeNull());
    expect(onChanged).toHaveBeenCalled();
  });

  it("reassigns a line (including to Unknown or a new speaker) and undoes the last change", async () => {
    const close = vi.fn();
    render(<SpeakersPanel sessionId="s1" onChanged={onChanged} reassign={line({ speaker: "Unknown Speaker", speaker_key: "unknown" })} onCloseReassign={close} />);
    const dlg = await screen.findByRole("dialog");
    expect(dlg).toHaveTextContent("We should ship on Friday");
    expect(within(dlg).getByRole("button", { name: "Move this line" })).toBeDisabled(); // nothing chosen yet
    await userEvent.click(within(dlg).getByLabelText("Remote 2"));
    await userEvent.click(within(dlg).getByRole("button", { name: "Move this line" }));
    expect(b.reassignSegment).toHaveBeenCalledWith("s1", "g1", "remote-2");
    await waitFor(() => expect(close).toHaveBeenCalled());
  });

  it("offers 'a new speaker' and 'Unknown Speaker' as targets", async () => {
    render(<SpeakersPanel sessionId="s1" onChanged={onChanged} reassign={line()} onCloseReassign={() => undefined} />);
    const dlg = await screen.findByRole("dialog");
    await userEvent.click(within(dlg).getByLabelText("A new speaker"));
    await userEvent.click(within(dlg).getByRole("button", { name: "Move this line" }));
    expect(b.reassignSegment).toHaveBeenCalledWith("s1", "g1", "new");
  });

  it("undo calls the backend and refreshes", async () => {
    b.listSessionSpeakers = vi.fn(() => ok(list([sp(1), sp(2)], true)));
    render(<SpeakersPanel sessionId="s1" onChanged={onChanged} reassign={null} onCloseReassign={() => undefined} />);
    await userEvent.click(await screen.findByRole("button", { name: "Undo last change" }));
    expect(b.undoSpeakerEdit).toHaveBeenCalledWith("s1");
    await waitFor(() => expect(onChanged).toHaveBeenCalled());
  });
});

describe("transcript line speaker label", () => {
  it("shows the confirmed name, colour, the change indicator, and opens reassignment from remote labelled lines only", async () => {
    const open = vi.fn();
    const { rerender } = render(<TranscriptLine segment={line({ speaker: "Priya", speaker_change: true })} onChangeSpeaker={open} />);
    expect(screen.getByText("Priya").style.color).not.toBe("");
    expect(screen.getByText(/Possible speaker change/)).toBeInTheDocument();
    await userEvent.click(screen.getByRole("button", { name: /Priya: change speaker/ }));
    expect(open).toHaveBeenCalledTimes(1);
    rerender(<TranscriptLine segment={line({ source: "mic", speaker: "You", speaker_key: "you" })} onChangeSpeaker={open} />);
    expect(screen.queryByRole("button", { name: /change speaker/ })).toBeNull();
    rerender(<TranscriptLine segment={line({ speaker: "Remote", speaker_key: null })} onChangeSpeaker={open} />);
    expect(screen.queryByRole("button", { name: /change speaker/ })).toBeNull(); // old sessions: plain Remote, unchanged
    rerender(<TranscriptLine segment={line({ speaker: "Unknown Speaker", speaker_key: "unknown" })} onChangeSpeaker={open} />);
    expect(screen.getByRole("button", { name: /Unknown Speaker: change speaker/ })).toBeInTheDocument();
  });
});