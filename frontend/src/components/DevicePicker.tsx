import { Mic, RefreshCw, Volume2 } from "lucide-react";
import type { Device, OutputVolume } from "../../../electron/shared/contract";
import { Button, Field, Select, cx } from "./ui";

/** Microphone + computer-audio selects with a Refresh Devices control (E-02). */
export function DevicePicker({ devices, mic, system, setMic, setSystem, onRefresh, refreshing, scannedAt, volume, compact = false, disabled = false }: {
  devices: Device[]; mic: string; system: string; setMic: (v: string) => void; setSystem: (v: string) => void;
  onRefresh: () => void; refreshing: boolean; scannedAt?: string | null; volume?: OutputVolume | null; compact?: boolean; disabled?: boolean;
}) {
  const mics = devices.filter((d) => d.source === "mic");
  const outputs = devices.filter((d) => d.source === "system");
  const micMissing = !!mic && !mics.some((d) => d.id === mic);
  const sysMissing = !!system && !outputs.some((d) => d.id === system);
  const label = (id: string) => id.replace(/^(mic|system):/, "");
  const lowVolume = !!volume && (volume.muted || volume.volume_percent < 10);
  return (
    <div className="space-y-2">
      <div className={cx("grid gap-x-4 gap-y-3", compact ? "grid-cols-1" : "grid-cols-2")}>
        <Field label="Microphone (You)" htmlFor="dev-mic">
          <div className="relative">
            <Mic size={14} className="pointer-events-none absolute top-1/2 left-2.5 -translate-y-1/2 text-muted" aria-hidden />
            <Select id="dev-mic" className="pl-8" value={mic} onChange={(e) => setMic(e.target.value)} disabled={disabled || (!mics.length && !micMissing)}>
              {mics.length === 0 && !micMissing && <option value="">No microphone found</option>}
              {micMissing && <option value={mic}>{label(mic)} (not connected)</option>}
              {mics.map((d) => <option key={d.id} value={d.id}>{d.name}{d.is_default ? " (default)" : ""}</option>)}
            </Select>
          </div>
        </Field>
        <Field label="Computer audio (Remote)" htmlFor="dev-sys">
          <div className="relative">
            <Volume2 size={14} className="pointer-events-none absolute top-1/2 left-2.5 -translate-y-1/2 text-muted" aria-hidden />
            <Select id="dev-sys" className="pl-8" value={system} onChange={(e) => setSystem(e.target.value)} disabled={disabled || (!outputs.length && !sysMissing)}>
              {outputs.length === 0 && !sysMissing && <option value="">No output device found</option>}
              {sysMissing && <option value={system}>{label(system)} (not connected)</option>}
              {outputs.map((d) => <option key={d.id} value={d.id}>{d.name}{d.is_default ? " (default)" : ""}</option>)}
            </Select>
          </div>
        </Field>
      </div>
      <div className="flex flex-wrap items-center gap-x-3 gap-y-1">
        <Button size="sm" icon={<RefreshCw size={13} className={refreshing ? "spin" : undefined} />} onClick={onRefresh}
          disabled={refreshing} aria-label="Refresh devices">
          {refreshing ? "Scanning…" : "Refresh devices"}
        </Button>
        {scannedAt && !refreshing && (
          <span className="text-[12px] text-muted">
            Updated {new Date(scannedAt).toLocaleTimeString(undefined, { hour: "2-digit", minute: "2-digit", second: "2-digit" })}
          </span>
        )}
      </div>
      {(micMissing || sysMissing) && (
        <p role="alert" className="text-[12.5px] font-medium text-rec">
          {micMissing && sysMissing ? "Both selected devices are disconnected." : micMissing ? "The selected microphone is disconnected." : "The selected output device is disconnected."}{" "}
          Choose another device or reconnect it and select Refresh devices.
        </p>
      )}
      {lowVolume && (
        <p className="text-[12.5px] text-warn">
          Windows output {volume?.muted ? "is muted" : `volume is ${volume?.volume_percent}%`}. Vinxa hears computer audio after the volume
          slider on this PC, so Remote speech may be too quiet to transcribe. Raise it to 30% or more; use headphones to keep it comfortable.
        </p>
      )}
    </div>
  );
}
