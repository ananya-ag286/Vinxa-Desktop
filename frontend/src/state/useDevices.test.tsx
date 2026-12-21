import { act, render, screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { beforeEach, describe, expect, it, vi } from "vitest";
import type { CachedDevices, Device, MainPush, VinxaBridge } from "../../../electron/shared/contract";
import { useDevices } from "./useDevices";

const dev = (id: string, source: "mic" | "system"): Device => ({ id, name: id.split(":")[1]!, source, is_default: false, sample_rate: 48000, channels: 2, available: true });
const cache = (devices: Device[], extra: Partial<CachedDevices> = {}): CachedDevices => ({
  list: { devices, scanned_at: new Date().toISOString(), output_volume: null }, scanning: false, error: null, scan_ms: 40, ...extra,
});
let push: (m: MainPush) => void = () => undefined;
let listDevices: ReturnType<typeof vi.fn>;

function Probe() {
  const d = useDevices();
  return (
    <div>
      <span data-testid="ids">{d.list?.devices.map((x) => x.id).join(",")}</span>
      <span data-testid="state">{d.manual}</span>
      <span data-testid="error">{d.error ?? ""}</span>
      <span data-testid="changes">{d.changes ? `+${d.changes.added.map((x) => x.name)} -${d.changes.removed.map((x) => x.name)}` : ""}</span>
      <button type="button" onClick={() => void d.refresh()}>refresh</button>
    </div>
  );
}

beforeEach(() => {
  listDevices = vi.fn(() => Promise.resolve({ ok: true as const, data: cache([dev("mic:A", "mic")]).list }));
  window.vinxa = {
    getCachedDevices: () => Promise.resolve({ ok: true as const, data: cache([dev("mic:A", "mic"), dev("system:B", "system")]) }),
    listDevices,
    onPush: (fn: (m: MainPush) => void) => { push = fn; return () => undefined; },
  } as unknown as VinxaBridge;
});

describe("useDevices", () => {
  it("shows the cached list first and applies pushed scans, reporting connected/disconnected devices", async () => {
    render(<Probe />);
    await waitFor(() => expect(screen.getByTestId("ids")).toHaveTextContent("mic:A,system:B"));
    act(() => push({ kind: "devices", cache: cache([dev("mic:A", "mic"), dev("mic:USB Headset", "mic")]) }));
    expect(screen.getByTestId("ids")).toHaveTextContent("mic:A,mic:USB Headset");
    expect(screen.getByTestId("changes")).toHaveTextContent("+USB Headset -B");
  });

  it("a failed refresh keeps the previous list and reports the error", async () => {
    listDevices.mockImplementation(() => Promise.resolve({ ok: false as const, error: { code: "DEVICE_SCAN_FAILED", message: "Device scan timed out after 10 s.", retryable: true, request_id: null } }));
    render(<Probe />);
    await waitFor(() => expect(screen.getByTestId("ids")).toHaveTextContent("mic:A,system:B"));
    await userEvent.click(screen.getByRole("button", { name: "refresh" }));
    await waitFor(() => expect(screen.getByTestId("state")).toHaveTextContent("failed"));
    expect(screen.getByTestId("ids")).toHaveTextContent("mic:A,system:B");
    expect(screen.getByTestId("error")).toHaveTextContent("timed out");
  });

  it("every click issues a refresh (no silently dropped clicks)", async () => {
    render(<Probe />);
    await userEvent.click(screen.getByRole("button", { name: "refresh" }));
    await userEvent.click(screen.getByRole("button", { name: "refresh" }));
    expect(listDevices).toHaveBeenCalledTimes(2);
  });
});
