import { render, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { beforeEach, describe, expect, it, vi } from "vitest";
import type { CachedDevices, OfflineInfo, VinxaBridge } from "../../../electron/shared/contract";
import { ConsentPopup } from "../overlay/ConsentPopup";
import { ModeSelect } from "./ModeSelect";
import { OfflineSettingsCard } from "./OfflineSettingsCard";

const ok = <T,>(data: T) => Promise.resolve({ ok: true as const, data });
const SIZE = 148_526_795;
const info = (over: Partial<OfflineInfo["model"] & object> = {}, top: Partial<OfflineInfo> = {}): OfflineInfo => ({
  supported: true, dependency_installed: true, available: false, unavailable_code: "OFFLINE_MODEL_MISSING", unavailable_reason: "Download or import the offline model in Settings first.",
  languages: ["en"], provider: "Local Whisper (offline)", notes: "Basic offline notes (rules, not AI)",
  model: { state: "not_installed", installed: false, downloaded_bytes: 0, size_bytes: SIZE, error: null, name: "Whisper base + Silero VAD",
    source_url: "https://huggingface.co/Systran/faster-whisper-base/resolve/x", licence: "MIT", licence_url: "https://opensource.org/license/mit",
    attribution: "OpenAI Whisper (MIT), Systran, Silero VAD", sha256: "per-file", runs_locally: true, in_use: false, ...over }, ...top,
});
let b: Record<string, ReturnType<typeof vi.fn>>;

describe("offline settings card", () => {
  beforeEach(() => {
    b = { getOfflineInfo: vi.fn(() => ok(info())), downloadOfflineModel: vi.fn(() => ok(info({ state: "downloading", downloaded_bytes: 1_000_000 }))),
      importOfflineModel: vi.fn(() => ok(info({ state: "ready", installed: true, downloaded_bytes: SIZE }, { available: true }))),
      removeOfflineModel: vi.fn(() => ok(info())), cancelOfflineModelDownload: vi.fn(() => ok(info())) };
    window.vinxa = b as unknown as VinxaBridge;
  });
  it("states the limits, asks before downloading and shows size, local processing and licence", async () => {
    render(<OfflineSettingsCard />);
    expect(await screen.findByText(/English only. Hindi and Hinglish need online mode/)).toBeInTheDocument();
    expect(screen.getByText(/not AI-written/)).toBeInTheDocument();
    await userEvent.click(screen.getByRole("button", { name: "Download" }));
    const dlg = await screen.findByRole("dialog");
    expect(dlg).toHaveTextContent("148.5 MB");
    expect(dlg).toHaveTextContent(/no API credits/);
    expect(dlg).toHaveTextContent("MIT");
    expect(b.downloadOfflineModel).not.toHaveBeenCalled();
    await userEvent.click(within(dlg).getByRole("button", { name: /Download 148.5 MB/ }));
    expect(b.downloadOfflineModel).toHaveBeenCalledWith(SIZE);
    expect(await screen.findByRole("progressbar", { name: /download progress/i })).toBeInTheDocument();
  });
  it("imports from a folder and removes only after confirmation", async () => {
    render(<OfflineSettingsCard />);
    await userEvent.click(await screen.findByRole("button", { name: /Import from folder/ }));
    expect(b.importOfflineModel).toHaveBeenCalled();
    expect(await screen.findByText("Ready")).toBeInTheDocument();
    await userEvent.click(screen.getByRole("button", { name: /Remove/ }));
    expect(b.removeOfflineModel).not.toHaveBeenCalled();
    await userEvent.click(within(await screen.findByRole("dialog")).getByRole("button", { name: "Remove model" }));
    expect(b.removeOfflineModel).toHaveBeenCalled();
  });
  it("reports a missing optional component without touching online recording", async () => {
    b.getOfflineInfo = vi.fn(() => ok(info({}, { dependency_installed: false, unavailable_code: "OFFLINE_DEPENDENCY_MISSING", unavailable_reason: "The optional offline component is not installed." })));
    render(<OfflineSettingsCard />);
    expect(await screen.findByText(/not installed in this copy/)).toBeInTheDocument();
  });
});

describe("mode selection", () => {
  it("disables Offline until it is ready", async () => {
    const onChange = vi.fn();
    const { rerender } = render(<ModeSelect mode="online" offlineReady={false} onChange={onChange} />);
    expect(screen.getByRole("radio", { name: /Offline/ })).toBeDisabled();
    rerender(<ModeSelect mode="online" offlineReady onChange={onChange} />);
    await userEvent.click(screen.getByRole("radio", { name: /Offline/ }));
    expect(onChange).toHaveBeenCalledWith("offline");
  });
});

describe("consent popup in offline mode", () => {
  const cached: CachedDevices = { scanning: false, error: null, scan_ms: 10, list: { scanned_at: new Date().toISOString(), output_volume: null, devices: [
    { id: "mic:Headset", name: "Headset", source: "mic", is_default: true, sample_rate: 48000, channels: 1, available: true },
    { id: "system:Speakers", name: "Speakers", source: "system", is_default: true, sample_rate: 48000, channels: 2, available: true }] } };
  beforeEach(() => {
    b = {
      getSettings: vi.fn(() => ok({ mic_device_id: "mic:Headset", system_device_id: "system:Speakers", language: "auto", default_mode: "offline" })),
      getReadiness: vi.fn(() => ok({ online_ready: false, offline_ready: true, notes_ready: false, stt_provider: "Gnani AI", notes_provider: null, languages: ["auto", "en"], issues: [] })),
      getCachedDevices: vi.fn(() => ok(cached)), listDevices: vi.fn(() => new Promise(() => undefined)), updateSettings: vi.fn(() => ok({})),
      confirmConsentAndStart: vi.fn(() => ok({ session_id: "s1", state: "recording" })), closeConsent: vi.fn(() => ok(null)),
      minimizeConsent: vi.fn(() => ok(null)), consentPainted: vi.fn(() => ok(null)), setConsentTall: vi.fn(() => ok(null)),
      onPush: vi.fn(() => () => undefined) };
    window.vinxa = b as unknown as VinxaBridge;
  });
  it("explains local processing, needs consent, and starts offline in English without any online provider", async () => {
    render(<ConsentPopup />);
    await screen.findByText("Headset");
    expect(await screen.findByRole("radiogroup", { name: "Transcription mode" })).toBeInTheDocument();
    expect(screen.getByRole("radio", { name: /Offline/ })).toBeChecked();
    expect(screen.getByText(/No audio or text is sent anywhere and no internet is used/)).toBeInTheDocument();
    expect(screen.queryByText(/Live audio goes to/)).toBeNull();
    const start = screen.getByRole("button", { name: "Start recording" });
    expect(start).toBeDisabled();
    await userEvent.click(screen.getByRole("checkbox"));
    await userEvent.click(start);
    await waitFor(() => expect(b.confirmConsentAndStart).toHaveBeenCalled());
    expect(b.confirmConsentAndStart).toHaveBeenCalledWith({ mic_device_id: "mic:Headset", system_device_id: "system:Speakers", language: "en", mode: "offline" });
    expect(b.updateSettings).toHaveBeenCalledWith({ mic_device_id: "mic:Headset", system_device_id: "system:Speakers", default_mode: "offline" });
  });
  it("switching to Online shows the online wording again", async () => {
    render(<ConsentPopup />);
    await userEvent.click(await screen.findByRole("radio", { name: /Online/ }));
    expect(screen.getByText(/Live audio goes to/)).toBeInTheDocument();
  });
});
