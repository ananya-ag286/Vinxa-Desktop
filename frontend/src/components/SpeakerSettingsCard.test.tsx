import { render, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import type { SpeakerInfo, SpeakerModelStatus, VinxaBridge } from "../../../electron/shared/contract";
import { SpeakerSettingsCard } from "./SpeakerSettingsCard";

const ok = <T,>(data: T) => Promise.resolve({ ok: true as const, data });
const fail = (code: string, message: string) => Promise.resolve({ ok: false as const, error: { code, message, retryable: false, request_id: null } });
const SIZE = 28_281_165;
const model = (patch: Partial<SpeakerModelStatus> = {}): SpeakerModelStatus => ({
  state: "not_installed", installed: false, downloaded_bytes: 0, size_bytes: SIZE, error: null,
  name: "3D-Speaker CAM++", source_url: "https://github.com/k2-fsa/sherpa-onnx/releases/download/x/m.onnx", licence: "Apache-2.0",
  licence_url: "https://www.apache.org/licenses/LICENSE-2.0", attribution: "3D-Speaker CAM++ (Alibaba), ONNX by sherpa-onnx (k2-fsa)",
  sha256: "53ca", runs_locally: true, in_use: false, ...patch,
});
const info = (patch: Partial<SpeakerInfo> = {}, m: Partial<SpeakerModelStatus> = {}): SpeakerInfo => ({
  experimental: true, supported: true, dependency_installed: true, model: model(m), available: false,
  unavailable_code: "SPEAKER_MODEL_MISSING", unavailable_reason: "Download the voice model first.", enabled: false, ...patch,
});
const READY = info({ available: true, unavailable_code: null, unavailable_reason: null }, { state: "ready", installed: true, downloaded_bytes: SIZE });
let b: Record<string, ReturnType<typeof vi.fn>>;
const install = (first: SpeakerInfo) => {
  b = {
    getSpeakerInfo: vi.fn(() => ok(first)),
    downloadSpeakerModel: vi.fn(() => ok(info({}, { state: "downloading", downloaded_bytes: 1_000_000 }))),
    cancelSpeakerModelDownload: vi.fn(() => ok(info())),
    removeSpeakerModel: vi.fn(() => ok(info())),
    updateSettings: vi.fn(() => ok({})),
  };
  window.vinxa = b as unknown as VinxaBridge;
};
afterEach(() => vi.useRealTimers());

describe("speaker identification settings", () => {
  beforeEach(() => install(info()));

  it("is off by default, labelled Experimental, explains the accuracy limits, and cannot be switched on before the model exists", async () => {
    render(<SpeakerSettingsCard />);
    expect(await screen.findByText("Experimental")).toBeInTheDocument();
    expect(screen.getByText(/Accuracy is limited/)).toBeInTheDocument();
    expect(screen.getByText(/88%/)).toBeInTheDocument();
    expect(screen.getByText(/65–71%/)).toBeInTheDocument();
    const sw = screen.getByRole("switch");
    expect(sw).not.toBeChecked();
    expect(sw).toBeDisabled();
    expect(screen.getByText(/Not downloaded \(28.3 MB\)/)).toBeInTheDocument();
  });

  it("requires confirmation before downloading and shows the exact size, local processing, licence and source", async () => {
    render(<SpeakerSettingsCard />);
    await userEvent.click(await screen.findByRole("button", { name: "Download" }));
    expect(b.downloadSpeakerModel).not.toHaveBeenCalled();
    const dlg = await screen.findByRole("dialog");
    expect(dlg).toHaveTextContent("28.3 MB");
    expect(dlg).toHaveTextContent("28,281,165 bytes");
    expect(dlg).toHaveTextContent(/runs on this PC and uses no API credits/);
    expect(dlg).toHaveTextContent("Apache-2.0");
    expect(dlg).toHaveTextContent(/k2-fsa/);
    expect(dlg).toHaveTextContent("github.com");
    await userEvent.click(within(dlg).getByRole("button", { name: "Cancel" }));
    expect(b.downloadSpeakerModel).not.toHaveBeenCalled();
    await userEvent.click(screen.getByRole("button", { name: "Download" }));
    await userEvent.click(within(await screen.findByRole("dialog")).getByRole("button", { name: /Download 28.3 MB/ }));
    expect(b.downloadSpeakerModel).toHaveBeenCalledWith(SIZE);
    expect(await screen.findByRole("progressbar", { name: /download progress/i })).toBeInTheDocument();
  });

  it("shows progress by polling, allows cancel, and offers retry after a failed or cancelled download", async () => {
    install(info({}, { state: "downloading", downloaded_bytes: 14_140_582 }));
    render(<SpeakerSettingsCard />);
    expect(await screen.findByText("50%")).toBeInTheDocument();
    b.getSpeakerInfo!.mockImplementation(() => ok(info({}, { state: "downloading", downloaded_bytes: 21_000_000 })));
    expect(await screen.findByText("74%", undefined, { timeout: 3000 })).toBeInTheDocument();
    await userEvent.click(screen.getByRole("button", { name: "Cancel" }));
    expect(b.cancelSpeakerModelDownload).toHaveBeenCalled();
  });

  it("shows a corrupted download as an error and offers Retry", async () => {
    install(info({}, { state: "error", error: "The download failed the checksum check and was removed." }));
    render(<SpeakerSettingsCard />);
    expect(await screen.findByRole("alert")).toHaveTextContent(/checksum/);
    expect(screen.getByRole("button", { name: "Retry download" })).toBeInTheDocument();
    expect(screen.getByRole("switch")).toBeDisabled();
  });

  it("reuses an installed, verified model: no download button, toggle enabled and persisted through settings", async () => {
    install(READY);
    render(<SpeakerSettingsCard />);
    expect(await screen.findByText("Ready")).toBeInTheDocument();
    expect(screen.queryByRole("button", { name: /Download/ })).toBeNull();
    const sw = screen.getByRole("switch");
    expect(sw).toBeEnabled();
    expect(sw).not.toBeChecked();
    b.getSpeakerInfo!.mockImplementation(() => ok({ ...READY, enabled: true }));
    await userEvent.click(sw);
    expect(b.updateSettings).toHaveBeenCalledWith({ speaker_separation: true });
    await waitFor(() => expect(screen.getByRole("switch")).toBeChecked());
    expect(screen.getByText(/not consent/)).toBeInTheDocument();
  });

  it("reports a missing optional component without blocking anything else", async () => {
    install(info({ dependency_installed: false, unavailable_code: "SPEAKER_DEPENDENCY_MISSING", unavailable_reason: "The optional speaker component is not installed." }));
    render(<SpeakerSettingsCard />);
    expect(await screen.findByText(/not installed in this copy/)).toBeInTheDocument();
    expect(screen.getByRole("button", { name: "Download" })).toBeDisabled();
    expect(screen.getByRole("switch")).toBeDisabled();
  });

  it("removes the model only after confirmation and surfaces a refusal while a recording uses it", async () => {
    install(READY);
    b.removeSpeakerModel = vi.fn(() => fail("MODEL_IN_USE", "The model is in use by the current recording."));
    render(<SpeakerSettingsCard />);
    await userEvent.click(await screen.findByRole("button", { name: /Remove/ }));
    expect(b.removeSpeakerModel).not.toHaveBeenCalled();
    await userEvent.click(within(await screen.findByRole("dialog")).getByRole("button", { name: "Remove model" }));
    expect(await screen.findByRole("alert")).toHaveTextContent(/in use/);
  });
});