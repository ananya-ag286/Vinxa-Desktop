import { act, render, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { beforeEach, describe, expect, it, vi } from "vitest";
import type { CachedDevices, NamesStatus, VinxaBridge } from "../../../electron/shared/contract";
import { ConsentPopup } from "../overlay/ConsentPopup";
import { NamesIndicator } from "./NamesIndicator";
import { SpeakersPanel } from "./SpeakersPanel";

const ok = <T,>(data: T) => Promise.resolve({ ok: true as const, data });
let b: Record<string, ReturnType<typeof vi.fn>>;
const WINDOWS = [{ id: "window:11:0", title: "Quarterly sync - Google Meet" }, { id: "window:12:0", title: "Notes" }];

const cached: CachedDevices = { scanning: false, error: null, scan_ms: 10, list: { scanned_at: new Date().toISOString(), output_volume: null, devices: [
  { id: "mic:Headset", name: "Headset", source: "mic", is_default: true, sample_rate: 48000, channels: 1, available: true },
  { id: "system:Speakers", name: "Speakers", source: "system", is_default: true, sample_rate: 48000, channels: 2, available: true }] } };

function bridgeWith(nameAvailable: boolean) {
  b = {
    getSettings: vi.fn(() => ok({ mic_device_id: "mic:Headset", system_device_id: "system:Speakers", language: "auto", default_mode: "online", speaker_separation: true })),
    getReadiness: vi.fn(() => ok({ online_ready: true, offline_ready: false, notes_ready: true, stt_provider: "Gnani AI", notes_provider: "Evon", languages: ["auto"], issues: [],
      ...(nameAvailable ? { name_analysis: { available: true, notice_version: "1", readers: [], reason: null } } : {}) })),
    getCachedDevices: vi.fn(() => ok(cached)), listDevices: vi.fn(() => new Promise(() => undefined)), updateSettings: vi.fn(() => ok({})),
    confirmConsentAndStart: vi.fn(() => ok({ session_id: "s1", state: "recording" })), closeConsent: vi.fn(() => ok(null)),
    minimizeConsent: vi.fn(() => ok(null)), consentPainted: vi.fn(() => ok(null)), setConsentTall: vi.fn(() => ok(null)),
    listMeetingWindows: vi.fn(() => ok(WINDOWS)), onPush: vi.fn(() => () => undefined),
  };
  window.vinxa = b as unknown as VinxaBridge;
}
const recordingConsent = () => screen.getByRole("checkbox", { name: /Everyone in this conversation/ });

describe("meeting-name consent in the consent popup", () => {
  beforeEach(() => bridgeWith(true));

  it("is not offered at all when no reader exists", async () => {
    bridgeWith(false);
    render(<ConsentPopup />);
    await screen.findByText("Headset");
    await screen.findByRole("checkbox", { name: /tell remote speakers apart/ });
    expect(screen.queryByTestId("name-consent")).toBeNull();
    expect(b.listMeetingWindows).not.toHaveBeenCalled();
  });

  it("is separate, unticked, needs speaker identification and lists no window before it is ticked", async () => {
    render(<ConsentPopup />);
    await screen.findByText("Headset");
    const name = await screen.findByRole("checkbox", { name: /suggest speaker names from my meeting window/ });
    expect(name).not.toBeChecked();
    expect(name).toBeDisabled();                                   // speaker identification is not ticked yet
    expect(b.listMeetingWindows).not.toHaveBeenCalled();           // window titles are not even read yet
    await userEvent.click(screen.getByRole("checkbox", { name: /tell remote speakers apart/ }));
    expect(name).toBeEnabled();
    expect(b.listMeetingWindows).not.toHaveBeenCalled();
  });

  it("needs one chosen window, sends exactly that window, and never starts name reading by default", async () => {
    render(<ConsentPopup />);
    await screen.findByText("Headset");
    await userEvent.click(await screen.findByRole("checkbox", { name: /tell remote speakers apart/ }));
    await userEvent.click(recordingConsent());
    await userEvent.click(screen.getByRole("checkbox", { name: /suggest speaker names from my meeting window/ }));
    await waitFor(() => expect(b.listMeetingWindows).toHaveBeenCalledTimes(1));
    const start = screen.getByRole("button", { name: "Start recording" });
    expect(start).toBeDisabled();                                   // consent given but no window chosen yet
    await userEvent.selectOptions(await screen.findByRole("combobox", { name: "Meeting window" }), "window:11:0");
    expect(start).toBeEnabled();
    await userEvent.click(start);
    await waitFor(() => expect(b.confirmConsentAndStart).toHaveBeenCalled());
    expect(b.confirmConsentAndStart).toHaveBeenCalledWith(expect.objectContaining({
      speaker_separation: true, name_analysis: true, name_window: { id: "window:11:0", title: "Quarterly sync - Google Meet" } }));
  });

  it("unticking forgets the window, and unticking speaker identification withdraws the name consent too", async () => {
    render(<ConsentPopup />);
    await screen.findByText("Headset");
    const speaker = await screen.findByRole("checkbox", { name: /tell remote speakers apart/ });
    await userEvent.click(speaker);
    const name = screen.getByRole("checkbox", { name: /suggest speaker names from my meeting window/ });
    await userEvent.click(name);
    await userEvent.selectOptions(await screen.findByRole("combobox", { name: "Meeting window" }), "window:12:0");
    await userEvent.click(speaker);                                  // speaker consent removed
    await waitFor(() => expect(name).not.toBeChecked());
    expect(screen.queryByRole("combobox", { name: "Meeting window" })).toBeNull();
    await userEvent.click(recordingConsent());
    await userEvent.click(screen.getByRole("button", { name: "Start recording" }));
    await waitFor(() => expect(b.confirmConsentAndStart).toHaveBeenCalled());
    const sent = b.confirmConsentAndStart!.mock.calls[0]![0] as Record<string, unknown>;
    expect(sent.name_analysis).toBeUndefined();
    expect(sent.name_window).toBeUndefined();
    expect(sent.speaker_separation).toBeUndefined();
  });
});

describe("persistent indicator and its two independent controls", () => {
  const status = (over: Partial<NamesStatus> = {}): NamesStatus => ({ state: "active", reader: "mock", window_title: "Quarterly sync - Google Meet", message: "", suggestions: 0, dropped: 0, reading: true, ...over });
  beforeEach(() => {
    b = { stopNames: vi.fn(() => ok(status({ state: "stopped", reading: false }))), revokeNames: vi.fn(() => ok(status({ state: "revoked", reading: false }))) };
    window.vinxa = b as unknown as VinxaBridge;
  });

  it("says in words what is being read and offers Stop and Withdraw", async () => {
    render(<NamesIndicator names={status()} />);
    const box = screen.getByTestId("names-indicator");
    expect(within(box).getByText(/Reading names from/)).toBeInTheDocument();
    expect(within(box).getByText("Quarterly sync - Google Meet")).toBeInTheDocument();
    await userEvent.click(screen.getByRole("button", { name: "Stop reading names" }));
    expect(b.stopNames).toHaveBeenCalledTimes(1);
    expect(b.revokeNames).not.toHaveBeenCalled();
    await userEvent.click(screen.getByRole("button", { name: /Withdraw consent/ }));
    expect(b.revokeNames).toHaveBeenCalledTimes(1);
  });

  it("tells the user when names are held back or suggestions were withdrawn", () => {
    render(<NamesIndicator names={status({ withheld: 2, withdrawn: 1 })} />);
    expect(screen.getByTestId("names-withheld")).toHaveTextContent(/2 names are held back: the meeting window cannot confirm that nobody else shares them/);
    expect(screen.getByTestId("names-withdrawn")).toHaveTextContent(/1 suggestion was withdrawn because newer evidence disagreed/);
  });

  it("tells the user when names are held back or suggestions were withdrawn", () => {
    render(<NamesIndicator names={status({ withheld: 2, withdrawn: 1 })} />);
    expect(screen.getByTestId("names-withheld")).toHaveTextContent(/2 names are held back: the meeting window cannot confirm that nobody else shares them/);
    expect(screen.getByTestId("names-withdrawn")).toHaveTextContent(/1 suggestion was withdrawn because newer evidence disagreed/);
  });

  it("shows a paused state, an ended message, and nothing when off", () => {
    const { rerender, container } = render(<NamesIndicator names={status({ state: "suspended", message: "The window changed." })} />);
    expect(screen.getByText(/Reading names is paused/)).toBeInTheDocument();
    rerender(<NamesIndicator names={status({ state: "window_closed", reading: false, message: "The meeting window was closed." })} />);
    expect(screen.queryByTestId("names-indicator")).toBeNull();
    expect(screen.getByText("The meeting window was closed.")).toBeInTheDocument();
    rerender(<NamesIndicator names={null} />);
    expect(container).toBeEmptyDOMElement();
  });
});

describe("live speaker panel", () => {
  const list = { items: [
    { speaker_key: "remote-1", label: "Remote 1", display_name: null, name_confirmed: false, color_index: 0, first_ms: 0, segment_count: 3, speech_ms: 9000, editable: true },
    { speaker_key: "remote-2", label: "Remote 2", display_name: null, name_confirmed: false, color_index: 1, first_ms: 5000, segment_count: 2, speech_ms: 6000, editable: true }],
    undo: { available: false, summary: null } };
  const suggestion = { segment_id: "mw:remote-1", speaker_key: "remote-1", speaker: "Remote 1", name: "Rahul Sharma", phrase: "", start_ms: 0,
    status: "suggested", names: ["Rahul Sharma"], source: "meeting_window", name_key: "rahul sharma", evidence: { tier: "A", units: 3, kinds: ["text"], revision: 4 } };
  beforeEach(() => {
    b = { listSessionSpeakers: vi.fn(() => ok(list)), listSpeakerSuggestions: vi.fn(() => ok({ items: [suggestion] })),
      acceptSpeakerSuggestion: vi.fn(() => ok({ ...list, suggestions: [] })), dismissSpeakerSuggestion: vi.fn(() => ok({ items: [] })),
      renameSpeaker: vi.fn(() => ok(list)), undoSpeakerEdit: vi.fn(() => ok(list)) };
    window.vinxa = b as unknown as VinxaBridge;
  });

  it("while recording only renaming is offered (no merge) and a meeting suggestion needs an explicit Accept", async () => {
    render(<SpeakersPanel sessionId="s1" live reassign={null} onCloseReassign={() => undefined} onChanged={() => undefined} />);
    expect(await screen.findByText("Rahul Sharma")).toBeInTheDocument();
    expect(screen.queryByRole("button", { name: /Merge/ })).toBeNull();
    expect(screen.getAllByRole("button", { name: /^Rename/ })).toHaveLength(2);
    expect(screen.getByText(/Seen repeatedly in the meeting window you chose/)).toBeInTheDocument();
    expect(screen.queryByText(/Click a speaker name in the transcript/)).toBeNull();
    expect(b.acceptSpeakerSuggestion).not.toHaveBeenCalled();                      // nothing is applied by itself
    await userEvent.click(screen.getByRole("button", { name: /Accept Rahul Sharma for Remote 1/ }));
    expect(b.acceptSpeakerSuggestion).toHaveBeenCalledWith("s1", "mw:remote-1", undefined, "rahul sharma", 4);     // carries the name that was shown
  });

  it("never reuses a suggestion draft in another session with matching card IDs", async () => {
    const panel = (id: string) => <SpeakersPanel sessionId={id} live reassign={null}
      onCloseReassign={() => undefined} onChanged={() => undefined} />;
    const view = render(panel("s1"));
    await userEvent.click(await screen.findByRole("button", { name: /Edit the name suggested for Remote 1/ }));
    view.rerender(panel("s2"));
    expect(await screen.findByRole("button", { name: /Accept Rahul Sharma/ })).toBeInTheDocument();
    expect(screen.queryByRole("button", { name: "Use name" })).toBeNull();
    expect(b.acceptSpeakerSuggestion).not.toHaveBeenCalled();
  });

  it("ignores an older list response after a withdrawal", async () => {
    let resolveOld!: () => void;
    const pending = new Promise<void>((resolve) => { resolveOld = resolve; });
    b.listSpeakerSuggestions = vi.fn().mockReturnValueOnce(pending.then(() => ok({ items: [suggestion] })))
      .mockReturnValueOnce(ok({ items: [] }));
    const panel = (tick: number) => <SpeakersPanel sessionId="s1" refreshKey={tick} live reassign={null}
      onCloseReassign={() => undefined} onChanged={() => undefined} />;
    const view = render(panel(0));
    view.rerender(panel(1));
    await act(async () => { resolveOld(); await pending; });
    expect(b.listSpeakerSuggestions).toHaveBeenCalledTimes(2);
    expect(screen.queryByText("Rahul Sharma")).toBeNull();
  });

  it("closes a draft when the same candidate is published again with a new revision", async () => {
    const panel = (refreshKey: number) => <SpeakersPanel sessionId="s1" live refreshKey={refreshKey}
      reassign={null} onCloseReassign={() => undefined} onChanged={() => undefined} />;
    const view = render(panel(1));
    await userEvent.click(await screen.findByRole("button", { name: /Edit the name suggested for Remote 1/ }));
    expect(screen.getByRole("button", { name: "Use name" })).toBeInTheDocument();
    b.listSpeakerSuggestions = vi.fn(() => ok({ items: [{ ...suggestion, evidence: { revision: 6 } }] }));
    view.rerender(panel(2));
    await userEvent.click(await screen.findByRole("button", { name: /Accept Rahul Sharma for Remote 1/ }));
    expect(b.acceptSpeakerSuggestion).toHaveBeenCalledExactlyOnceWith("s1", "mw:remote-1", undefined, "rahul sharma", 6);
  });

  it("Edit sends the user's own spelling and Dismiss is available", async () => {
    render(<SpeakersPanel sessionId="s1" live reassign={null} onCloseReassign={() => undefined} onChanged={() => undefined} />);
    await userEvent.click(await screen.findByRole("button", { name: /Edit the name suggested for Remote 1/ }));
    const field = screen.getByRole("textbox", { name: "Name for Remote 1" });
    await userEvent.clear(field);
    await userEvent.type(field, "Rahul S.");
    await userEvent.click(screen.getByRole("button", { name: "Use name" }));
    expect(b.acceptSpeakerSuggestion).toHaveBeenCalledWith("s1", "mw:remote-1", "Rahul S.", "rahul sharma", 4);
  });

  it("a suggestion that went stale is refused by the backend: nothing is applied and the list is refreshed", async () => {
    b.acceptSpeakerSuggestion = vi.fn(() => Promise.resolve({ ok: false as const, error: { code: "SUGGESTION_STALE", message: "That suggestion was withdrawn because newer evidence disagreed. Review the list again.", retryable: false, request_id: null } }));
    window.vinxa = b as unknown as VinxaBridge;
    render(<SpeakersPanel sessionId="s1" live reassign={null} onCloseReassign={() => undefined} onChanged={() => undefined} />);
    await userEvent.click(await screen.findByRole("button", { name: /Accept Rahul Sharma for Remote 1/ }));
    expect(await screen.findByText(/withdrawn because newer evidence disagreed/)).toBeInTheDocument();
    await waitFor(() => expect(b.listSpeakerSuggestions!.mock.calls.length).toBeGreaterThanOrEqual(2));      // refreshed after the refusal
  });

  it("introduction suggestions are unchanged: no expected key is sent", async () => {
    b.listSpeakerSuggestions = vi.fn(() => ok({ items: [{ ...suggestion, segment_id: "11111111-1111-1111-1111-111111111111", source: "introduction", name_key: undefined, phrase: "I am Rahul", evidence: undefined }] }));
    window.vinxa = b as unknown as VinxaBridge;
    render(<SpeakersPanel sessionId="s1" live reassign={null} onCloseReassign={() => undefined} onChanged={() => undefined} />);
    await userEvent.click(await screen.findByRole("button", { name: /Accept Rahul Sharma for Remote 1/ }));
    expect(b.acceptSpeakerSuggestion).toHaveBeenCalledWith("s1", "11111111-1111-1111-1111-111111111111");
  });

  it("Dismiss is remembered by the backend, not applied, and names the card that was shown", async () => {
    render(<SpeakersPanel sessionId="s1" live reassign={null} onCloseReassign={() => undefined} onChanged={() => undefined} />);
    await userEvent.click(await screen.findByRole("button", { name: /Dismiss the suggestion for Remote 1/ }));
    expect(b.dismissSpeakerSuggestion).toHaveBeenCalledWith("s1", "mw:remote-1", "rahul sharma", 4);
    expect(b.acceptSpeakerSuggestion).not.toHaveBeenCalled();
  });

  it("a dismissal that went stale is refused by the backend: nothing is applied and the list is refreshed", async () => {
    b.dismissSpeakerSuggestion = vi.fn(() => Promise.resolve({ ok: false as const, error: { code: "SUGGESTION_STALE", message: "That suggestion was withdrawn because newer evidence disagreed. Review the list again.", retryable: false, request_id: null } }));
    window.vinxa = b as unknown as VinxaBridge;
    render(<SpeakersPanel sessionId="s1" live reassign={null} onCloseReassign={() => undefined} onChanged={() => undefined} />);
    await userEvent.click(await screen.findByRole("button", { name: /Dismiss the suggestion for Remote 1/ }));
    expect(await screen.findByText(/withdrawn because newer evidence disagreed/)).toBeInTheDocument();
    await waitFor(() => expect(b.listSpeakerSuggestions!.mock.calls.length).toBeGreaterThanOrEqual(2));      // refreshed after the refusal
  });

  it("introduction dismissals are unchanged: no expected key is sent", async () => {
    b.listSpeakerSuggestions = vi.fn(() => ok({ items: [{ ...suggestion, segment_id: "11111111-1111-1111-1111-111111111111", source: "introduction", name_key: undefined, phrase: "I am Rahul", evidence: undefined }] }));
    window.vinxa = b as unknown as VinxaBridge;
    render(<SpeakersPanel sessionId="s1" live reassign={null} onCloseReassign={() => undefined} onChanged={() => undefined} />);
    await userEvent.click(await screen.findByRole("button", { name: /Dismiss the suggestion for Remote 1/ }));
    expect(b.dismissSpeakerSuggestion).toHaveBeenCalledWith("s1", "11111111-1111-1111-1111-111111111111");
  });

  it("reloads when the live refresh key changes (a rename or new suggestion elsewhere)", async () => {
    const { rerender } = render(<SpeakersPanel sessionId="s1" live refreshKey={0} reassign={null} onCloseReassign={() => undefined} onChanged={() => undefined} />);
    await screen.findByText("Rahul Sharma");
    const calls = b.listSessionSpeakers!.mock.calls.length;
    rerender(<SpeakersPanel sessionId="s1" live refreshKey={1} reassign={null} onCloseReassign={() => undefined} onChanged={() => undefined} />);
    await waitFor(() => expect(b.listSessionSpeakers!.mock.calls.length).toBeGreaterThan(calls));
  });
});
