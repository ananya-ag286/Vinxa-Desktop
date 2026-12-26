import type { Mode } from "../../../electron/shared/contract";
import { cx } from "./ui";

/** Explicit Online / Offline choice for the next recording. Offline is disabled until the local model is installed. */
export function ModeSelect({ mode, onChange, offlineReady, onlineName, compact = false, disabled = false }: {
  mode: Mode; onChange: (m: Mode) => void; offlineReady: boolean; onlineName?: string | null; compact?: boolean; disabled?: boolean;
}) {
  const opt = (value: Mode, label: string, sub: string, off: boolean) => (
    <label className={cx("flex flex-1 cursor-pointer items-start gap-2 rounded-md border px-2.5 py-1.5", mode === value ? "border-accent bg-accent-soft" : "border-line",
      off && "cursor-not-allowed opacity-55")}>
      <input type="radio" name="transcription-mode" className="mt-0.5 accent-[var(--color-accent)]" checked={mode === value} disabled={off || disabled}
        onChange={() => onChange(value)} />
      <span className="min-w-0">
        <span className={cx("block font-medium text-ink", compact ? "text-[12.5px]" : "text-[13px]")}>{label}</span>
        <span className="block text-[11.5px] leading-snug text-muted">{sub}</span>
      </span>
    </label>
  );
  return (
    <div role="radiogroup" aria-label="Transcription mode" className="flex gap-2">
      {opt("online", "Online", onlineName ? `${onlineName}; sends audio to the provider` : "Speech provider; sends audio online", false)}
      {opt("offline", "Offline", offlineReady ? "On this PC; English only; no internet" : "Set up in Settings first", !offlineReady && mode !== "offline")}
    </div>
  );
}
