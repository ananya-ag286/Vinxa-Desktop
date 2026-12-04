import type { Segment } from "../../../electron/shared/contract";
import { clock } from "../lib/format";
import { cx } from "./ui";

export function SpeakerLabel({ speaker, source }: { speaker: string; source: Segment["source"] }) {
  return (
    <span className={cx("text-[12px] font-semibold", source === "mic" ? "text-accent-strong" : "text-ink-2")}>{speaker}</span>
  );
}

/** One transcript line. Text is rendered as plain text only. */
export function TranscriptLine({ segment, highlighted = false }: { segment: Segment; highlighted?: boolean }) {
  return (
    <div id={`seg-${segment.id}`} className={cx("grid grid-cols-[64px_minmax(0,1fr)] gap-3 rounded-md px-1 py-0.5 transition-colors",
      highlighted && "bg-accent-soft")}>
      <div className="pt-px text-right">
        <SpeakerLabel speaker={segment.speaker} source={segment.source} />
        <div className="tnum font-mono text-[11px] text-faint">{clock(segment.start_ms)}</div>
      </div>
      <p className="text-[14px] leading-[1.55] text-ink" lang={segment.language_detected?.startsWith("hi") ? "hi" : undefined}>{segment.text}</p>
    </div>
  );
}
