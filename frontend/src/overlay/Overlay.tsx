import { ArrowLeftRight, ChevronsUpDown, CircleStop, Eye, EyeOff, GripHorizontal, LayoutDashboard, Minus, Pause, Play } from "lucide-react";
import { useEffect, useRef, useState } from "react";
import { NamesIndicator } from "../components/NamesIndicator";
import { RecordingIndicator } from "../components/status";
import { cx } from "../components/ui";
import { bridge, call, errorMessage, getBridge } from "../lib/bridge";
import { clock } from "../lib/format";
import { CHANGE_HINT, speakerColor } from "../lib/speakers";
import { captionStatus, recentLines, type CaptionStatus } from "../state/live";

const STATUS_LABEL: Record<CaptionStatus, string> = {
  listening: "Listening", speaking: "Speaking…", transcribing: "Transcribing…", reconnecting: "Reconnecting…",
  "restarting-audio": "Restarting audio…", paused: "", starting: "", saving: "", stopped: "Saved", idle: "",
};
const EMPTY_TEXT: Record<CaptionStatus, string> = {
  listening: "Listening… captions appear when each phrase ends.",
  speaking: "Listening…",
  transcribing: "Transcribing…",
  reconnecting: "Connection lost. Reconnecting to the speech service…",
  "restarting-audio": "Restarting audio devices…",
  paused: "Paused. Nothing is being captured.",
  starting: "Starting…",
  saving: "Saving the transcript…",
  stopped: "Recording stopped. The session was saved.",
  idle: "Not recording.",
};
import { useLive } from "../state/LiveProvider";

function OverlayButton({ label, onClick, children, disabled }: { label: string; onClick: () => void; children: React.ReactNode; disabled?: boolean }) {
  return (
    <button type="button" aria-label={label} title={label} onClick={onClick} disabled={disabled}
      className="no-drag inline-flex h-7 w-7 items-center justify-center rounded-md text-[#c9c9cf] hover:bg-white/10 hover:text-white disabled:opacity-35">
      {children}
    </button>
  );
}

/** Independent always-on-top caption window. Never takes focus on updates; hide does not stop recording. */
export function Overlay() {
  const { live, overlayPrefs } = useLive();
  const [error, setError] = useState<string | null>(null);
  const scroller = useRef<HTMLDivElement>(null);
  const lines = recentLines(live.finals, 12);
  const speaking = (["mic", "system"] as const).filter((s) => live.activity[s] === "speaking" || live.activity[s] === "transcribing");
  const paused = live.state === "paused" || live.state === "pausing";
  const status = captionStatus(live);
  const [collapsed, setCollapsed] = useState(false);
  useEffect(() => getBridge()?.onPush((msg) => {
    if (msg.kind === "overlay-collapsed") setCollapsed(msg.collapsed);
  }), []);
  useEffect(() => {
    const el = scroller.current;
    if (el) el.scrollTop = el.scrollHeight;
  }, [lines.length, speaking.length]);

  const act = (fn: () => Promise<unknown>) => () => {
    setError(null);
    fn().catch((e) => setError(errorMessage(e)));
  };

  return (
    <div className="flex h-full flex-col text-white" style={{ background: `rgb(22 22 26 / ${overlayPrefs.opacity})` }}>
      <div className="drag flex h-9 shrink-0 items-center gap-2 border-b border-night-line px-3">
        <GripHorizontal size={14} className="text-[#6e6e75]" aria-hidden />
        <RecordingIndicator state={live.state} dark compact />
        <span className="tnum font-mono text-[12px] text-[#a1a1a8]">{clock(live.elapsedMs)}</span>
        <span className={cx("text-[11.5px]", status === "reconnecting" || status === "restarting-audio" ? "text-[#f2b45a]" : "text-[#8a8a92]")}
          aria-live="polite">{STATUS_LABEL[status]}</span>
        {live.replay && <span className="text-[11px] text-[#f2b45a]">Replay</span>}
        {live.names && ["starting", "active", "suspended"].includes(live.names.state) && (
          <span className="inline-flex items-center gap-1 text-[11px] text-[#9ec5fe]" title="Reading participant names from the window you chose. Controls are below." data-testid="names-badge">
            <Eye size={12} aria-hidden /> Reading names
          </span>
        )}
        {live.session && (<span className="truncate text-[11px] text-[#8a8a92]" title={`${live.session.mode === "offline" ? "Offline" : "Online"} · ${live.session.stt_provider}`}>
          {live.session.mode === "offline" ? "Offline · English" : `Online · ${live.session.stt_provider}`}</span>)}
        <div className="ml-auto flex items-center gap-0.5">
          {paused ? (
            <OverlayButton label="Resume" onClick={act(() => call(bridge().resume()))} disabled={live.state !== "paused"}><Play size={14} /></OverlayButton>
          ) : (
            <OverlayButton label="Pause" onClick={act(() => call(bridge().pause()))} disabled={live.state !== "recording"}><Pause size={14} /></OverlayButton>
          )}
          <OverlayButton label="Stop and save" onClick={act(() => call(bridge().stop()))} disabled={!["recording", "paused"].includes(live.state)}>
            <CircleStop size={14} />
          </OverlayButton>
          <OverlayButton label="Open Vinxa" onClick={act(() => call(bridge().showDashboard()))}><LayoutDashboard size={14} /></OverlayButton>
          <OverlayButton label={collapsed ? "Expand captions" : "Minimize to title bar"}
            onClick={act(() => call(bridge().setOverlayCollapsed(!collapsed)))}>
            {collapsed ? <ChevronsUpDown size={14} /> : <Minus size={14} />}
          </OverlayButton>
          <OverlayButton label="Hide captions (keeps recording)" onClick={act(() => call(bridge().hideCaptions()))}><EyeOff size={14} /></OverlayButton>
        </div>
      </div>
      {live.names && live.names.state !== "off" && !collapsed && (
        <div className="border-b border-night-line px-3 py-1"><NamesIndicator names={live.names} compact dark /></div>
      )}
      {live.speakerNotice && !collapsed && (
        <p className="shrink-0 border-b border-night-line px-4 py-1 text-[11.5px] text-[#f2b45a]" role="status">
          Speaker names are unavailable; showing Remote. {live.speakerNotice.message}
        </p>
      )}
      <div ref={scroller} className={cx("min-h-0 flex-1 overflow-y-auto px-4 py-2.5", collapsed && "hidden")} aria-live="polite"
        style={{ fontSize: overlayPrefs.fontSize, lineHeight: 1.4 }}>
        {error ? (
          <p className="text-[13px] text-[#ff8a80]">{error}</p>
        ) : lines.length === 0 && speaking.length === 0 ? (
          <p className="text-[#8a8a92]" style={{ fontSize: Math.max(14, overlayPrefs.fontSize - 3) }}>{EMPTY_TEXT[status]}</p>
        ) : (
          <div className="space-y-1">
            {lines.map((s, i) => (
              <p key={s.id} className={cx("transition-opacity", i < lines.length - 3 && "opacity-55")}>
                <span className={cx("mr-2 font-semibold", s.source === "mic" ? "text-[#9fb2ff]" : "text-[#d4d4d8]",
                  s.speaker_key === "unknown" && "italic text-[#a1a1a8]")}
                  style={{ fontSize: "0.72em", color: s.source === "system" ? speakerColor(s.speaker_key, "dark") : undefined }}>{s.speaker}</span>
                {s.speaker_change && (
                  <span className="mr-2 inline-flex align-middle text-[#a1a1a8]" title={CHANGE_HINT}>
                    <ArrowLeftRight size={11} aria-hidden />
                    <span className="sr-only">{CHANGE_HINT}</span>
                  </span>
                )}
                <span lang={s.language_detected?.startsWith("hi") ? "hi" : undefined}>{s.text}</span>
              </p>
            ))}
            {speaking.map((src) => (
              <p key={src} className="text-[#8a8a92]" style={{ fontSize: "0.72em" }}>
                <span className="font-semibold">{src === "mic" ? "You" : "Remote"}</span> · speaking…
              </p>
            ))}
          </div>
        )}
      </div>
    </div>
  );
}

/** Compact always-visible indicator used while the caption overlay is hidden. */
export function RecordingBadge() {
  const { live } = useLive();
  return (
    <div className="drag flex h-full items-center gap-2.5 border border-night-line bg-night px-3 text-white">
      <RecordingIndicator state={live.state} dark compact />
      <span className="tnum font-mono text-[12px] text-[#a1a1a8]">{clock(live.elapsedMs)}</span>
      <button type="button" className="no-drag ml-auto text-[11.5px] text-[#9fb2ff] hover:text-white"
        onClick={() => void call(bridge().showCaptions())}>Show</button>
    </div>
  );
}
