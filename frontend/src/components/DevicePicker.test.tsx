import { render, screen } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { describe, expect, it, vi } from "vitest";
import type { Device } from "../../../electron/shared/contract";
import { DevicePicker } from "./DevicePicker";

const dev = (id: string, source: "mic" | "system"): Device => ({ id, name: id.split(":")[1]!, source, is_default: false, sample_rate: 48000, channels: 2, available: true });

describe("DevicePicker (E-02)", () => {
  it("has a visible Refresh devices button that triggers a rescan", async () => {
    const onRefresh = vi.fn();
    render(<DevicePicker devices={[dev("mic:A", "mic"), dev("system:B", "system")]} mic="mic:A" system="system:B"
      setMic={() => undefined} setSystem={() => undefined} onRefresh={onRefresh} refreshing={false} />);
    await userEvent.click(screen.getByRole("button", { name: "Refresh devices" }));
    expect(onRefresh).toHaveBeenCalled();
  });

  it("keeps a disconnected selection visible and explains it instead of switching silently", () => {
    render(<DevicePicker devices={[dev("mic:Other", "mic"), dev("system:B", "system")]} mic="mic:USB Headset" system="system:B"
      setMic={() => undefined} setSystem={() => undefined} onRefresh={() => undefined} refreshing={false} />);
    expect(screen.getByRole("option", { name: "USB Headset (not connected)" })).toBeInTheDocument();
    expect(screen.getByRole("alert")).toHaveTextContent("The selected microphone is disconnected");
  });

  it("shows scanning, success and a stale-list failure message", () => {
    const base = { devices: [dev("mic:A", "mic"), dev("system:B", "system")], mic: "mic:A", system: "system:B",
      setMic: () => undefined, setSystem: () => undefined, onRefresh: () => undefined, scannedAt: "2026-12-12T10:00:00Z" };
    const { rerender } = render(<DevicePicker {...base} refreshing refreshState="scanning" />);
    expect(screen.getByRole("button", { name: "Refresh devices" })).toBeDisabled();
    expect(screen.getByText("Scanning…")).toBeInTheDocument();
    rerender(<DevicePicker {...base} refreshing={false} refreshState="ok" scanMs={41} />);
    expect(screen.getByText(/Found 1 microphone and 1 output/)).toBeInTheDocument();
    rerender(<DevicePicker {...base} refreshing={false} refreshState="failed" error="Device scan timed out after 10 s." />);
    expect(screen.getByText(/timed out/)).toHaveTextContent("may be out of date");
    expect(screen.getByRole("button", { name: "Refresh devices" })).toBeEnabled(); // never stuck
  });

  it("warns when the Windows output volume is too low to capture Remote speech", () => {
    render(<DevicePicker devices={[]} mic="" system="" setMic={() => undefined} setSystem={() => undefined}
      onRefresh={() => undefined} refreshing={false} volume={{ volume_percent: 2, muted: false }} />);
    expect(screen.getByText(/volume is 2%/)).toBeInTheDocument();
  });
});
