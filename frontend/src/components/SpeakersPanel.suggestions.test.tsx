import { render, screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { beforeEach, describe, expect, it, vi } from "vitest";
import type { NameSuggestion, SessionSpeaker, SpeakerList, VinxaBridge } from "../../../electron/shared/contract";
import { SpeakersPanel } from "./SpeakersPanel";

const ok = <T,>(data: T) => Promise.resolve({ ok: true as const, data });
const sp = (n: number, name: string | null = null): SessionSpeaker => ({
  speaker_key: `remote-${n}`, label: `Remote ${n}`, display_name: name, name_confirmed: !!name, color_index: n - 1, first_ms: 0,
  segment_count: 2, speech_ms: 5000, editable: true,
});
const list = (...items: SessionSpeaker[]): SpeakerList => ({ items, undo: { available: false, summary: null } });
const sug = (n: number, name: string, over: Partial<NameSuggestion> = {}): NameSuggestion => ({
  segment_id: `g${n}`, speaker_key: `remote-${n}`, speaker: `Remote ${n}`, name, phrase: `Hi, I'm ${name}.`, start_ms: 4000, status: "suggested", names: [name], ...over,
});
let b: Record<string, ReturnType<typeof vi.fn>>;
const onChanged = vi.fn();
const mount = (items: NameSuggestion[]) => {
  b = {
    listSessionSpeakers: vi.fn(() => ok(list(sp(1), sp(2)))),
    listSpeakerSuggestions: vi.fn(() => ok({ items })),
    acceptSpeakerSuggestion: vi.fn(() => ok({ ...list(sp(1, "Rahul"), sp(2)), suggestions: items.slice(1) })),
    dismissSpeakerSuggestion: vi.fn(() => ok({ items: items.slice(1) })),
  };
  window.vinxa = b as unknown as VinxaBridge;
  return render(<SpeakersPanel sessionId="s1" onChanged={onChanged} reassign={null} onCloseReassign={() => undefined} />);
};
beforeEach(() => onChanged.mockClear());

describe("introduction-based name suggestions", () => {
  it("shows the supporting phrase and changes nothing until the user accepts", async () => {
    mount([sug(1, "Rahul"), sug(2, "Priya")]);
    expect(await screen.findByText(/Possible names, from introductions/)).toBeInTheDocument();
    expect(screen.getByText(/Hi, I'm Rahul\./)).toBeInTheDocument();
    expect(b.acceptSpeakerSuggestion).not.toHaveBeenCalled();
    expect(screen.getByText(/Nothing is renamed until you accept/)).toBeInTheDocument();
  });

  it("accepts a suggestion and refreshes the session so the name shows everywhere", async () => {
    mount([sug(1, "Rahul"), sug(2, "Priya")]);
    await userEvent.click(await screen.findByRole("button", { name: "Accept Rahul for Remote 1" }));
    expect(b.acceptSpeakerSuggestion).toHaveBeenCalledWith("s1", "g1");
    expect(await screen.findByText("Rahul")).toBeInTheDocument();
    await waitFor(() => expect(onChanged).toHaveBeenCalled());
    expect(screen.queryByText(/Hi, I'm Rahul\./)).toBeNull();
  });

  it("lets the user edit the name before accepting", async () => {
    mount([sug(1, "Rahul")]);
    await userEvent.click(await screen.findByRole("button", { name: "Edit the name suggested for Remote 1" }));
    const input = screen.getByLabelText("Name for Remote 1");
    expect(input).toHaveValue("Rahul");
    await userEvent.clear(input);
    await userEvent.type(input, "Rahul Rao");
    await userEvent.click(screen.getByRole("button", { name: "Use name" }));
    expect(b.acceptSpeakerSuggestion).toHaveBeenCalledWith("s1", "g1", "Rahul Rao");
  });

  it("dismisses a suggestion without renaming", async () => {
    mount([sug(1, "Rahul"), sug(2, "Priya")]);
    await userEvent.click(await screen.findByRole("button", { name: "Dismiss the suggestion for Remote 1" }));
    expect(b.dismissSpeakerSuggestion).toHaveBeenCalledWith("s1", "g1");
    expect(b.acceptSpeakerSuggestion).not.toHaveBeenCalled();
    await waitFor(() => expect(screen.queryByText(/Hi, I'm Rahul\./)).toBeNull());
  });

  it("explains conflicts instead of suggesting a name", async () => {
    mount([sug(1, "", { status: "conflict", names: ["Rahul", "Rohit"], phrase: "my name is Rohit" })]);
    expect(await screen.findByText(/Different names were heard for/)).toHaveTextContent("Rahul, Rohit");
    expect(screen.queryByRole("button", { name: /Accept/ })).toBeNull();
    expect(screen.getByRole("button", { name: "Dismiss the suggestion for Remote 1" })).toBeInTheDocument();
  });

  it("still works when suggestions cannot be loaded", async () => {
    mount([]);
    b.listSpeakerSuggestions = vi.fn(() => Promise.resolve({ ok: false as const, error: { code: "X", message: "no", retryable: false, request_id: null } }));
    expect(await screen.findByText("Remote 1")).toBeInTheDocument();
    expect(screen.queryByText(/Possible names/)).toBeNull();
  });
});
