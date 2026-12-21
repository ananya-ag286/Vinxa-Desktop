import { render, screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { beforeEach, describe, expect, it, vi } from "vitest";
import type { VinxaBridge } from "../../../electron/shared/contract";
import { ConsentPopup } from "./ConsentPopup";

const ok = <T,>(data: T) => Promise.resolve({ ok: true as const, data });
let b: Record<string, ReturnType<typeof vi.fn>>;

beforeEach(() => {
  b = {
    getSettings: vi.fn(() => ok({ mic_device_id: "mic:Headset", system_device_id: "system:Speakers", language: "hi", default_mode: "online" })),
    getReadiness: vi.fn(() => ok({ online_ready: true, notes_ready: true, stt_provider: "Gnani AI", notes_provider: "Gnani AI (Evon)", languages: ["en", "hi", "hinglish"], issues: [] })),
    listDevices: vi.fn(() => ok({ scanned_at: new Date().toISOString(), output_volume: { volume_percent: 50, muted: false }, devices: [
      { id: "mic:Headset", name: "Headset", source: "mic", is_default: true, sample_rate: 48000, channels: 1, available: true },
      { id: "system:Speakers", name: "Speakers", source: "system", is_default: true, sample_rate: 48000, channels: 2, available: true },
    ] })),
    updateSettings: vi.fn(() => ok({})),
    confirmConsentAndStart: vi.fn(() => ok({ session_id: "s1", state: "recording" })),
    closeConsent: vi.fn(() => ok(null)),
  };
  window.vinxa = b as unknown as VinxaBridge;
});

describe("standalone consent popup (E-01)", () => {
  it("starts only after consent and then closes itself; never asks to show the dashboard", async () => {
    render(<ConsentPopup />);
    expect(await screen.findByText("Headset")).toBeInTheDocument();
    const start = screen.getByRole("button", { name: "Start recording" });
    expect(start).toBeDisabled();
    await userEvent.click(screen.getByRole("checkbox"));
    await userEvent.click(start);
    await waitFor(() => expect(b.closeConsent).toHaveBeenCalled());
    expect(b.confirmConsentAndStart).toHaveBeenCalledWith({ mic_device_id: "mic:Headset", system_device_id: "system:Speakers", language: "hi" });
    expect((window.vinxa as unknown as Record<string, unknown>).showDashboard).toBeUndefined();
  });

  it("Cancel and Escape close without starting", async () => {
    render(<ConsentPopup />);
    await screen.findByText("Headset");
    await userEvent.keyboard("{Escape}");
    expect(b.closeConsent).toHaveBeenCalledTimes(1);
    await userEvent.click(screen.getAllByRole("button", { name: "Cancel" })[0]!);
    expect(b.closeConsent).toHaveBeenCalledTimes(2);
    expect(b.confirmConsentAndStart).not.toHaveBeenCalled();
  });

  it("shows a start error and stays open", async () => {
    b.confirmConsentAndStart = vi.fn(() => Promise.resolve({ ok: false as const, error: { code: "PROVIDER_AUTH_FAILED", message: "Gnani rejected the API key.", retryable: false, request_id: null } }));
    render(<ConsentPopup />);
    await screen.findByText("Headset");
    await userEvent.click(screen.getByRole("checkbox"));
    await userEvent.click(screen.getByRole("button", { name: "Start recording" }));
    expect(await screen.findByRole("alert")).toHaveTextContent("Gnani rejected the API key.");
    expect(b.closeConsent).not.toHaveBeenCalled();
  });
});
