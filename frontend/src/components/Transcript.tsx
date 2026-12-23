import { ArrowLeftRight } from "lucide-react";
import type { Segment } from "../../../electron/shared/contract";
import { clock } from "../lib/format";
import { CHANGE_HINT, isRemoteSpeakerLine, speakerColor } from "../lib/speakers";
import { cx } from "./ui";

export function SpeakerLabel({ speaker, source, speakerKey }: { speaker: string; source: Segment["source"]; speakerKey?: string | null }) {
  const color = source === "system" ? speakerColor(speakerKey, "light") : undefined;
  return (
    <span className={cx("block truncate text-[12px] font-semibold", source === "mic" ? "text-accent-strong" : "text-ink-2",
      speakerKey === "unknown" && "font-medium italic text-muted")} style={color ? { color } : undefined} title={speaker}>{speaker}</span>
  );
}

/** One transcript line. Text is rendered as plain text only. Remote lines with speaker labels can be reassigned. */
export function TranscriptLine({ segment, highlighted = false, onChangeSpeaker }: {
  segment: Segment; highlighted?: boolean; onChangeSpeaker?: (segment: Segment) => void;
}) {
  const editable = !!onChangeSpeaker && isRemoteSpeakerLine(segment);
  return (
    <div id={`seg-${segment.id}`} className={cx("grid grid-cols-[104px_minmax(0,1fr)] gap-3 rounded-md px-1 py-0.5 transition-colors",
      highlighted && "bg-accent-soft")}>
      <div className="min-w-0 pt-px text-right">
        {editable ? (
          <button type="button" onClick={() => onChangeSpeaker(segment)} title={`Change speaker for this line (now ${segment.speaker})`}
            aria-label={`${segment.speaker}: change speaker for this line`}
            className="block w-full rounded-sm text-right hover:underline focus-visible:outline-2 focus-visible:outline-accent">
            <SpeakerLabel speaker={segment.speaker} source={segment.source} speakerKey={segment.speaker_key} />
          </button>
        ) : (
          <SpeakerLabel speaker={segment.speaker} source={segment.source} speakerKey={segment.speaker_key} />
        )}
        <div className="tnum font-mono text-[11px] text-faint">{clock(segment.start_ms)}</div>
      </div>
      <p className="text-[14px] leading-[1.55] text-ink" lang={segment.language_detected?.startsWith("hi") ? "hi" : undefined}>
        {segment.text}
        {segment.speaker_change && (
          <span className="ml-1.5 inline-flex align-middle text-muted" title={CHANGE_HINT}>
            <ArrowLeftRight size={12} aria-hidden />
            <span className="sr-only">{CHANGE_HINT}</span>
          </span>
        )}
      </p>
    </div>
  );
}
