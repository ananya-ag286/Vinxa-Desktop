import { render, screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { beforeEach, describe, expect, it, vi } from "vitest";
import type { ModeRecommendation, Readiness, VinxaBridge } from "../../../electron/shared/contract";
import { ModeNotice } from "./ModeNotice";

const ok = <T,>(data: T) => Promise.resolve({ ok: true as const, data });
const readiness = (over: Partial<Readiness> = {}): Readiness => ({ online_ready: true, offline_ready: false, notes_ready: true, stt_provider: "Gnani", stt_model: "x",
  languages: [], capabilities: { interim_results: false, diarization: false, word_timestamps: false }, notes_provider: null, notice_version: "1",
  replay_mode: false, issues: [], offline_unavailable_reason: { code: "OFFLINE_MODEL_MISSING", message: "Download or import the offline model in Settings first." }, ...over } as unknown as Readiness);

describe("mode notice", () => {
  beforeEach(() => {
    window.vinxa = { getModeRecommendation: vi.fn(() => ok<ModeRecommendation>({ enabled: true, recommended: "offline", reason: "Online is not reachable right now." })) } as unknown as VinxaBridge;
  });
  it("keeps a saved Offline choice and explains why it cannot run instead of switching to Online", () => {
    const onUse = vi.fn();
    render(<ModeNotice mode="offline" readiness={readiness()} suggest={false} onUse={onUse} />);
    expect(screen.getByText(/Offline mode is selected but not available/)).toBeInTheDocument();
    expect(screen.getByText(/Download or import the offline model/)).toBeInTheDocument();
    expect(screen.getByText(/will not switch to Online by itself/)).toBeInTheDocument();
    expect(onUse).not.toHaveBeenCalled();
  });
  it("shows a suggestion that only applies when the user presses the button", async () => {
    const onUse = vi.fn();
    render(<ModeNotice mode="online" readiness={readiness({ offline_ready: true, offline_unavailable_reason: null })} suggest onUse={onUse} />);
    expect(await screen.findByText("Suggestion: Offline")).toBeInTheDocument();
    expect(onUse).not.toHaveBeenCalled();
    await userEvent.click(screen.getByRole("button", { name: "Use suggestion" }));
    expect(onUse).toHaveBeenCalledWith("offline");
  });
  it("shows nothing when suggestions are off or the suggestion equals the current mode", async () => {
    const { container, rerender } = render(<ModeNotice mode="online" readiness={readiness({ offline_ready: true })} suggest={false} onUse={vi.fn()} />);
    expect(container).toBeEmptyDOMElement();
    rerender(<ModeNotice mode="offline" readiness={readiness({ offline_ready: true })} suggest onUse={vi.fn()} />);
    await waitFor(() => expect((window.vinxa as VinxaBridge).getModeRecommendation).toHaveBeenCalled());
    expect(container).toBeEmptyDOMElement();
  });
});

