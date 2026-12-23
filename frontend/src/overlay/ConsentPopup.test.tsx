import { act, render, screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { beforeEach, describe, expect, it, vi } from "vitest";
import type { CachedDevices, MainPush, VinxaBridge } from "../../../electron/shared/contract";
import { ConsentPopup } from "./ConsentPopup";

const ok = <T,>(data: T) => Promise.resolve({ ok: true as const, data });
let b: Record<string, ReturnType<typeof vi.fn>>;
let push: (m: MainPush) => void = () => undefined;
const cached: CachedDevices = {
  scanning: false, error: null, scan_ms: 38,
  list: { scanned_at: new Date().toISOString(), output_volume: { volume_percent: 50, muted: false }, devices: [
    { id: "mic:Headset", name: "Headset", source: "mic", is_default: true, sample_rate: 48000, channels: 1, available: true },
    { id: "system:@default", name: "Windows default output (Speakers)", source: "system", is_default: false, sample_rate: 48000, channels: 2, available: true },
    { id: "system:Speakers", name: "Speakers", source: "system", is_default: true, sample_rate: 48000, channels: 2, available: true },
  ] },
};

beforeEach(() => {
  b = {
    getSettings: vi.fn(() => ok({ mic_device_id: "mic:Headset", system_device_id: "system:Speakers", language: "auto", default_mode: "online" })),
    getReadiness: vi.fn(() => ok({ online_ready: true, notes_ready: true, stt_provider: "Gnani AI", notes_provider: "Gnani AI (Evon)", languages: ["auto", "en", "hi", "hinglish"], issues: [] })),
    getCachedDevices: vi.fn(() => ok(cached)),
    listDevices: vi.fn(() => new Promise(() => undefined)), // a slow scan must never block the popup
    updateSettings: vi.fn(() => ok({})),
    confirmConsentAndStart: vi.fn(() => ok({ session_id: "s1", state: "recording" })),
    closeConsent: vi.fn(() => ok(null)),
    minimizeConsent: vi.fn(() => ok(null)),
    consentPainted: vi.fn(() => ok(null)),
    setConsentTall: vi.fn(() => ok(null)),
    onPush: vi.fn((fn: (m: MainPush) => void) => { push = fn; return () => undefined; }),
  };
  window.vinxa = b as unknown as VinxaBridge;
});

describe("standalone consent popup", () => {
  it("renders cached devices immediately, without waiting for a device scan", async () => {
    render(<ConsentPopup />);
    expect(await screen.findByText("Headset")).toBeInTheDocument();
    expect(screen.getByText("Speakers")).toBeInTheDocument();
    expect(b.listDevices).not.toHaveBeenCalled();
    expect(screen.queryByText(/Checking audio devices/)).toBeNull();
  });

  it("starts only after consent, with Auto-detect language, then closes itself; never asks for the dashboard", async () => {
    render(<ConsentPopup />);
    await screen.findByText("Headset");
    expect(screen.queryByRole("combobox", { name: /language/i })).toBeNull(); // no mandatory language choice
    expect(screen.getByText(/Auto-detect/)).toBeInTheDocument();
    const start = screen.getByRole("button", { name: "Start recording" });
    expect(start).toBeDisabled();
    await userEvent.click(screen.getByRole("checkbox"));
    await userEvent.click(start);
    await waitFor(() => expect(b.closeConsent).toHaveBeenCalled());
    expect(b.confirmConsentAndStart).toHaveBeenCalledWith({ mic_device_id: "mic:Headset", system_device_id: "system:Speakers", language: "auto" });
    expect((window.vinxa as unknown as Record<string, unknown>).showDashboard).toBeUndefined();
  });

  it("Cancel, the close button and Escape dismiss without starting; Minimize minimizes", async () => {
    render(<ConsentPopup />);
    await screen.findByText("Headset");
    await userEvent.keyboard("{Escape}");
    await userEvent.click(screen.getAllByRole("button", { name: "Cancel" })[0]!);
    await userEvent.click(screen.getAllByRole("button", { name: "Cancel" })[1]!);
    expect(b.closeConsent).toHaveBeenCalledTimes(3);
    await userEvent.click(screen.getByRole("button", { name: "Minimize" }));
    expect(b.minimizeConsent).toHaveBeenCalledTimes(1);
    expect(b.confirmConsentAndStart).not.toHaveBeenCalled();
  });

  it("each open resets consent and reports the painted frame for latency", async () => {
    render(<ConsentPopup />);
    await screen.findByText("Headset");
    await userEvent.click(screen.getByRole("checkbox"));
    expect(screen.getByRole("checkbox")).toBeChecked();
    act(() => push({ kind: "consent-open", openId: 7 }));
    expect(screen.getByRole("checkbox")).not.toBeChecked();
    await waitFor(() => expect(b.consentPainted).toHaveBeenCalledWith(7));
  });

  it("shows a start error and stays open", async () => {
    b.confirmConsentAndStart = vi.fn(() => Promise.resolve({ ok: false as const, error: { code: "DEVICE_UNAVAILABLE", message: "The selected microphone is not available. Refresh devices.", retryable: true, request_id: null } }));
    render(<ConsentPopup />);
    await screen.findByText("Headset");
    await userEvent.click(screen.getByRole("checkbox"));
    await userEvent.click(screen.getByRole("button", { name: "Start recording" }));
    expect(await screen.findByRole("alert")).toHaveTextContent("not available");
    expect(b.closeConsent).not.toHaveBeenCalled();
  });
});

describe("speaker identification consent in the popup", () => {
  const speakerBox = () => screen.getByRole("checkbox", { name: /tell remote speakers apart/i }) as HTMLInputElement;
  const recordBox = () => screen.getByRole("checkbox", { name: /Everyone in this conversation/ }) as HTMLInputElement;
  const withSpeakers = (on: boolean) => {
    b.getSettings = vi.fn(() => ok({ mic_device_id: "mic:Headset", system_device_id: "system:Speakers", language: "auto", default_mode: "online", speaker_separation: on }));
  };
  it("is not offered when the setting is off, and the window stays compact", async () => {
    render(<ConsentPopup />);
    await screen.findByText("Headset");
    expect(screen.queryByTestId("speaker-consent")).toBeNull();
    expect(screen.getAllByRole("checkbox")).toHaveLength(1);
    await waitFor(() => expect(b.setConsentTall).toHaveBeenLastCalledWith(false));
  });

  it("explains the feature, starts unticked, grows the window, and sends no speaker consent when left unticked", async () => {
    withSpeakers(true);
    render(<ConsentPopup />);
    await screen.findByTestId("speaker-consent");
    await waitFor(() => expect(b.setConsentTall).toHaveBeenLastCalledWith(true));
    const box = screen.getByTestId("speaker-consent");
    expect(box).toHaveTextContent(/temporarily on this PC/);
    expect(box).toHaveTextContent(/never saved/);
    expect(box).toHaveTextContent(/other meetings/);
    expect(box).toHaveTextContent(/online speech service/);
    expect(box).toHaveTextContent(/experimental/i);
    expect(box).toHaveTextContent(/inaccurate/);
    expect(box).toHaveTextContent(/Participants must be told/);
    expect(speakerBox().checked).toBe(false);
    await userEvent.click(recordBox());
    await userEvent.click(screen.getByRole("button", { name: "Start recording" }));
    await waitFor(() => expect(b.confirmConsentAndStart).toHaveBeenCalled());
    expect(b.confirmConsentAndStart).toHaveBeenCalledWith({ mic_device_id: "mic:Headset", system_device_id: "system:Speakers", language: "auto" });
  });

  it("sends the extra consent only when ticked, and forgets it on every open", async () => {
    withSpeakers(true);
    render(<ConsentPopup />);
    await screen.findByTestId("speaker-consent");
    await userEvent.click(speakerBox());
    expect(speakerBox().checked).toBe(true);
    act(() => push({ kind: "consent-open", openId: 2 }));
    await waitFor(() => expect(speakerBox().checked).toBe(false));
    await userEvent.click(recordBox());
    await userEvent.click(speakerBox());
    await userEvent.click(screen.getByRole("button", { name: "Start recording" }));
    await waitFor(() => expect(b.confirmConsentAndStart).toHaveBeenCalled());
    expect(b.confirmConsentAndStart).toHaveBeenCalledWith(expect.objectContaining({ speaker_separation: true }));
  });

  it("cancel never starts anything, and ticking only the speaker box does not enable Start", async () => {
    withSpeakers(true);
    render(<ConsentPopup />);
    await screen.findByTestId("speaker-consent");
    await userEvent.click(speakerBox());
    expect(screen.getByRole("button", { name: "Start recording" })).toBeDisabled();
    await userEvent.click(screen.getAllByRole("button", { name: "Cancel" })[0]!);
    expect(b.closeConsent).toHaveBeenCalled();
    expect(b.confirmConsentAndStart).not.toHaveBeenCalled();
  });
});