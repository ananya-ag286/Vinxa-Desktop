import { Activity, Captions, CircleStop, FileText, Mic, Pause, Play, RotateCcw, Volume2 } from "lucide-react";
import { useCallback, useEffect, useMemo, useRef, useState } from "react";
import {
  LANGUAGE_LABELS, type Language, type MeetingWindow, type Mode, type Readiness, type SessionListItem, type Settings,
} from "../../../electron/shared/contract";
import { NamesIndicator } from "../components/NamesIndicator";
import { SpeakersPanel } from "../components/SpeakersPanel";
import { ConsentDialog } from "../components/ConsentDialog";
import { ModeNotice } from "../components/ModeNotice";
import { ModeSelect } from "../components/ModeSelect";
import { DevicePicker } from "../components/DevicePicker";
import { LevelMeter, NotesStatusBadge, RecordingIndicator } from "../components/status";
import { TranscriptLine } from "../components/Transcript";
import { Banner, Button, Card, Dialog, EmptyState, Field, Kbd, SectionTitle, Spinner, TextInput } from "../components/ui";
import { bridge, call, errorMessage } from "../lib/bridge";
import { clock, duration, relativeDay } from "../lib/format";
import { useLive } from "../state/LiveProvider";
import { pickDevice, useDevices } from "../state/useDevices";

export function RecordPage({ openSession }: { openSession: (id: string) => void }) {
  const { live, app, subscribe } = useLive();
  const backendReady = app?.backend === "ready";
  const devices = useDevices();
  const [settings, setSettings] = useState<Settings | null>(null);
  const [readiness, setReadiness] = useState<Readiness | null>(null);
  const [loadError, setLoadError] = useState<string | null>(null);
  const [mic, setMic] = useState("");
  const [system, setSystem] = useState("");
  const [language, setLanguage] = useState<Language>("auto");
  const [mode, setMode] = useState<Mode>("online");
  const [title, setTitle] = useState("");
  const [consentOpen, setConsentOpen] = useState(false);
  const [starting, setStarting] = useState(false);
  const [startError, setStartError] = useState<string | null>(null);
  const [actionError, setActionError] = useState<string | null>(null);
  const [busy, setBusy] = useState<string | null>(null);
  const [recent, setRecent] = useState<SessionListItem[] | null>(null);

  const active = ["starting", "recording", "pausing", "paused", "stopping"].includes(live.state);

  const loadConfig = useCallback(async () => {
    setLoadError(null);
    try {
      const [s, r] = await Promise.all([call(bridge().getSettings()), call(bridge().getReadiness())]);
      setSettings(s);
      setReadiness(r);
      setLanguage(s.language ?? "auto");
      setMode(s.default_mode === "offline" ? "offline" : "online");
    } catch (e) {
      setLoadError(errorMessage(e));
    }
  }, []);

  const loadRecent = useCallback(async () => {
    try {
      const page = await call(bridge().listSessions("", 0));
      setRecent(page.items.slice(0, 6));
    } catch {
      setRecent([]);
    }
  }, []);

  useEffect(() => {
    if (backendReady) {
      void loadConfig();
      void loadRecent();
    }
  }, [backendReady, loadConfig, loadRecent]);

  // Initial selection from saved settings; later scans never change a selection silently.
  useEffect(() => {
    if (!devices.list || !settings) return;
    setMic((m) => pickDevice(devices.list!.devices, "mic", m, settings.mic_device_id));
    setSystem((s) => pickDevice(devices.list!.devices, "system", s, settings.system_device_id));
  }, [devices.list, settings]);

  useEffect(() => subscribe((msg) => {
    if (msg.kind === "open-consent") setConsentOpen(true);
    if (msg.kind === "event" && (msg.event.type === "session.updated" || msg.event.type === "session.deleted")) void loadRecent();
  }), [subscribe, loadRecent]);

  useEffect(() => {
    if (active) setConsentOpen(false);
  }, [active]);

  const list = devices.list?.devices ?? [];
  const micDevice = list.find((d) => d.id === mic);
  const sysDevice = list.find((d) => d.id === system);
  const canStart = !!(mode === "offline" ? readiness?.offline_ready : readiness?.online_ready) && !!micDevice && !!sysDevice && live.state === "idle";

  const confirmStart = async (speakerSeparation: boolean, nameWindow?: MeetingWindow | null) => {
    setStarting(true);
    setStartError(null);
    try {
      await call(bridge().updateSettings({ mic_device_id: mic, system_device_id: system }));
      await call(bridge().confirmConsentAndStart({ mic_device_id: mic, system_device_id: system, language: mode === "offline" ? "en" : language, title: title.trim() || undefined, ...(mode === "offline" ? { mode: "offline" as const } : {}),
        ...(speakerSeparation ? { speaker_separation: true } : {}),
        ...(speakerSeparation && nameWindow ? { name_analysis: true, name_window: nameWindow } : {}) }));
      setConsentOpen(false);
      setTitle("");
    } catch (e) {
      setStartError(errorMessage(e));
    } finally {
      setStarting(false);
    }
  };

  const run = async (name: string, fn: () => Promise<unknown>) => {
    setBusy(name);
    setActionError(null);
    try {
      await fn();
    } catch (e) {
      setActionError(errorMessage(e));
    } finally {
      setBusy(null);
    }
  };

  const stop = () => run("stop", async () => {
    const res = await call(bridge().stop());
    openSession(res.session_id);
  });

  return (
    <div className="mx-auto grid max-w-[1180px] grid-cols-[minmax(0,1fr)_320px] gap-6 px-8 py-7">
      <div className="min-w-0 space-y-5">
        <header className="flex items-end justify-between gap-4">
          <div>
            <h1 className="font-display text-[22px] font-semibold tracking-[-0.01em]">{active ? "Recording" : "New recording"}</h1>
            <p className="mt-0.5 text-[13px] text-muted">
              {active ? "Captions appear as each phrase finishes." : "Captures your microphone and computer audio from any meeting app."}
            </p>
          </div>
          {live.replay && <span className="shrink-0 whitespace-nowrap rounded-sm border border-warn/30 bg-warn-soft px-2 py-1 text-[12px] font-medium text-warn">Developer replay · audio from files</span>}
        </header>

        {app?.backend === "failed" && <Banner tone="error" title="Vinxa’s background service is not running.">{app.backend_error}</Banner>}
        {live.state === "error" && live.error && (
          <Banner tone="error" title="Recording stopped." action={
            <Button size="sm" onClick={() => run("ack", () => call(bridge().acknowledgeError()))} busy={busy === "ack"}>Dismiss</Button>
          }>{live.error.message}</Banner>
        )}
        {actionError && <Banner tone="error" title={actionError} onDismiss={() => setActionError(null)} />}
        {devices.changes && (
          <Banner tone="info" onDismiss={() => devices.clearChanges()} title={[
            devices.changes.added.length ? `Connected: ${devices.changes.added.map((d) => d.name).join(", ")}` : "",
            devices.changes.removed.length ? `Disconnected: ${devices.changes.removed.map((d) => d.name).join(", ")}` : "",
          ].filter(Boolean).join(" · ")} />
        )}

        {active ? (
          <LiveSessionCard
            busy={busy}
            devices={devices}
            onPause={() => run("pause", () => call(bridge().pause()))}
            onResume={() => run("resume", () => call(bridge().resume()))}
            onStop={stop}
            onCaptions={() => run("captions", () => call(bridge().showCaptions()))}
            onRestartAudio={() => run("restart", () => call(bridge().restartAudio({})))}
            onError={setActionError}
          />
        ) : !readiness || !devices.list ? (
          loadError || devices.error ? (
            <Card className="p-6">
              <Banner tone="error" title="Audio devices could not be loaded."
                action={<Button size="sm" onClick={() => { void loadConfig(); void devices.refresh(); }}>Retry</Button>}>
                {loadError ?? devices.error}
              </Banner>
            </Card>
          ) : <Card className="p-8"><Spinner label="Checking audio devices…" /></Card>
        ) : (
          <Card>
            <div className="space-y-4 p-5">
              <Field label="Title" htmlFor="rec-title" hint="Optional. You can rename it later.">
                <TextInput id="rec-title" placeholder="e.g. Weekly design review" maxLength={120} value={title} onChange={(e) => setTitle(e.target.value)} />
              </Field>
              <DevicePicker devices={list} mic={mic} system={system} setMic={setMic} setSystem={setSystem}
                onRefresh={() => void devices.refresh()} refreshing={devices.refreshing} refreshState={devices.manual}
                error={devices.error} scannedAt={devices.list.scanned_at} scanMs={devices.scanMs} volume={devices.list.output_volume} />
              <div className="grid grid-cols-2 gap-x-4">
                <Field label="Language">
                  <div className="flex h-8 items-center rounded-md border border-line bg-sunken px-2.5 text-[13px] text-ink-2"
                    title="Change in Settings → Advanced">
                    {mode === "offline" ? "English only (offline)" : language === "auto" ? "Auto-detect · English, Hindi, Hinglish" : `${LANGUAGE_LABELS[language]} (set in Settings)`}
                  </div>
                </Field>
                <Field label="Mode">
                  <ModeSelect compact mode={mode} offlineReady={readiness.offline_ready} onlineName={readiness.stt_provider} disabled={live.state !== "idle"}
                    onChange={(m) => { setMode(m); void call(bridge().updateSettings({ default_mode: m })).catch(() => undefined); }} />
                </Field>
              </div>
            </div>
            <div className="px-5 pb-1 empty:hidden"><ModeNotice mode={mode} readiness={readiness} suggest={!!settings?.mode_recommendation} disabled={live.state !== "idle"}
              onUse={(m) => { setMode(m); void call(bridge().updateSettings({ default_mode: m })).catch(() => undefined); }} /></div>
            {readiness.issues.length > 0 && (
              <div className="space-y-2 px-5 pb-1">
                {readiness.issues.map((i) => <Banner key={i.code} tone={i.code.startsWith("NOTES") ? "warn" : "error"} title={i.message} />)}
              </div>
            )}
            <div className="flex items-center justify-between gap-4 border-t border-line px-5 py-3.5">
              <p className="text-[12.5px] text-muted">Use headphones so your microphone doesn’t pick up the other side.</p>
              <Button variant="record" size="lg" disabled={!canStart} onClick={() => { setStartError(null); setConsentOpen(true); }}
                icon={<span className="h-2.5 w-2.5 rounded-full bg-white" aria-hidden />}>
                Start recording
              </Button>
            </div>
          </Card>
        )}
      </div>

      <aside className="space-y-5 pt-[58px]">
        <Card className="p-4">
          <SectionTitle>Shortcuts</SectionTitle>
          <ul className="space-y-2 text-[13px]">
            {(app?.shortcuts ?? []).map((s) => (
              <li key={s.action} className="flex items-center justify-between gap-2">
                <span className="text-ink-2">{s.label}</span>
                {s.registered ? <Kbd>{s.accelerator.replace("Control", "Ctrl").replaceAll("+", " + ")}</Kbd>
                  : <span className="text-[12px] text-warn" title="Another app already uses this shortcut">Unavailable</span>}
              </li>
            ))}
          </ul>
          <p className="mt-3 text-[12px] text-muted">Works in any app without opening this window. Starting always asks for consent first.</p>
        </Card>
        <Card>
          <div className="px-4 pt-4"><SectionTitle>Recent</SectionTitle></div>
          {recent === null ? (
            <div className="px-4 pb-4"><Spinner label="Loading" /></div>
          ) : recent.length === 0 ? (
            <p className="px-4 pb-4 text-[13px] text-muted">Your saved sessions will appear here.</p>
          ) : (
            <ul className="pb-1.5">
              {recent.map(({ session: s }) => (
                <li key={s.id}>
                  <button type="button" onClick={() => openSession(s.id)}
                    className="flex w-full flex-col gap-0.5 px-4 py-2 text-left hover:bg-canvas focus-visible:bg-canvas">
                    <span className="truncate text-[13px] font-medium text-ink">{s.title}</span>
                    <span className="flex items-center gap-2 text-[12px] text-muted">
                      {relativeDay(s.created_at)} · {duration(s.active_duration_ms)}
                      {s.notes_status !== "ready" && <NotesStatusBadge status={s.notes_status} />}
                    </span>
                  </button>
                </li>
              ))}
            </ul>
          )}
        </Card>
      </aside>

      <ConsentDialog
        open={consentOpen}
        busy={starting}
        error={startError}
        onCancel={() => setConsentOpen(false)}
        onConfirm={confirmStart}
        details={{
          micName: micDevice?.name ?? "No microphone selected",
          systemName: sysDevice?.name ?? "No output selected",
          language,
          sttProvider: readiness?.stt_provider ?? "the speech provider",
          mode,
          notesProvider: readiness?.notes_provider ?? null,
          speakerOffered: settings?.speaker_separation === true,
          nameOffered: readiness?.name_analysis?.available === true,
        }}
      />
    </div>
  );
}

function fmtDb(v: number | null | undefined) {
  return v === null || v === undefined ? "no signal" : `${Math.round(v)} dBFS`;
}

function LiveSessionCard({ busy, devices, onPause, onResume, onStop, onCaptions, onRestartAudio, onError }: {
  busy: string | null; devices: ReturnType<typeof useDevices>;
  onPause: () => void; onResume: () => void; onStop: () => void; onCaptions: () => void; onRestartAudio: () => void;
  onError: (msg: string) => void;
}) {
  const { live } = useLive();
  const listRef = useRef<HTMLDivElement>(null);
  const stick = useRef(true);
  const [switchOpen, setSwitchOpen] = useState(false);
  const [showDiag, setShowDiag] = useState(false);
  const lines = live.finals;
  useEffect(() => {
    const el = listRef.current;
    if (el && stick.current) el.scrollTop = el.scrollHeight;
  }, [lines.length, live.activity]);
  const speaking = useMemo(() => (["mic", "system"] as const).filter((s) => live.activity[s] === "speaking" || live.activity[s] === "transcribing"), [live.activity]);
  const paused = live.state === "paused" || live.state === "pausing";
  const restarting = live.recovery?.status === "restarting";
  const reconnecting = Object.values(live.activity).includes("reconnecting");
  const diag = live.diagnostics;
  const sessionDeviceMissing = devices.list && live.session && !devices.list.devices.some((d) => d.name === live.session!.mic_name || d.name === live.session!.system_name);

  return (
    <Card className="flex min-h-[520px] flex-col">
      <div className="flex items-center gap-3 border-b border-line px-5 py-4">
        <div className="min-w-0 flex-1">
          <div className="flex items-center gap-3">
            <RecordingIndicator state={live.state} />
            <span className="tnum font-mono text-[13px] text-ink-2" aria-label="Elapsed time">{clock(live.elapsedMs)}</span>
          </div>
          <p className="mt-1 truncate text-[15px] font-semibold text-ink">{live.session?.title ?? "Starting…"}</p>
        </div>
        <Button icon={<Captions size={14} />} onClick={onCaptions} busy={busy === "captions"}>Captions</Button>
        {paused ? (
          <Button icon={<Play size={14} />} onClick={onResume} busy={busy === "resume"} disabled={live.state !== "paused"}>Resume</Button>
        ) : (
          <Button icon={<Pause size={14} />} onClick={onPause} busy={busy === "pause"} disabled={live.state !== "recording"}>Pause</Button>
        )}
        <Button variant="danger" icon={<CircleStop size={14} />} onClick={onStop} busy={busy === "stop" || live.state === "stopping"}
          disabled={!["recording", "paused"].includes(live.state)}>Stop and save</Button>
      </div>

      {restarting && <div className="px-5 pt-3"><Banner tone="warn" title="Restarting audio…">The audio device changed or stopped responding. The session continues; a few seconds may be missing.</Banner></div>}
      {live.recovery?.status === "recovered" && !restarting && (
        <div className="px-5 pt-3"><Banner tone="ok" title="Audio restarted. Recording continues in the same session." /></div>
      )}
      {reconnecting && <div className="px-5 pt-3"><Banner tone="warn" title="Reconnecting to Gnani…">Audio keeps being captured and is sent once the connection is back.</Banner></div>}
      {diag?.hints.map((h) => <div key={h.code} className="px-5 pt-3"><Banner tone="warn" title={h.message} /></div>)}

      <div className="mt-3 grid grid-cols-2 gap-px border-y border-line bg-line">
        {(["mic", "system"] as const).map((src) => (
          <div key={src} className="flex items-center gap-3 bg-surface px-5 py-2.5">
            {src === "mic" ? <Mic size={14} className="text-muted" aria-hidden /> : <Volume2 size={14} className="text-muted" aria-hidden />}
            <div className="min-w-0 flex-1">
              <p className="text-[12px] font-medium text-ink-2">{src === "mic" ? "You" : "Remote"}</p>
              <p className="truncate text-[11.5px] text-muted">{src === "mic" ? live.session?.mic_name : live.session?.system_name}</p>
            </div>
            <LevelMeter value={live.levels[src]} active={live.state === "recording"} label={`${src === "mic" ? "Microphone" : "Computer audio"} level`} />
          </div>
        ))}
      </div>
      <div className="flex flex-wrap items-center gap-2 border-b border-line px-5 py-2">
        <Button size="sm" variant="ghost" icon={<RotateCcw size={13} />} onClick={onRestartAudio} busy={busy === "restart" || restarting}
          disabled={live.state !== "recording"} title="Reopen both audio streams; keeps this session">Restart audio</Button>
        <Button size="sm" variant="ghost" onClick={() => { void devices.refresh(); setSwitchOpen(true); }}
          disabled={!["recording", "paused"].includes(live.state)}>Change devices…</Button>
        <Button size="sm" variant="ghost" icon={<Activity size={13} />} onClick={() => setShowDiag((v) => !v)} aria-expanded={showDiag}>
          Audio diagnostics
        </Button>
        {sessionDeviceMissing && <span className="text-[12px] font-medium text-rec">A device in use is no longer listed.</span>}
      </div>
      {showDiag && (
        <div className="grid grid-cols-3 gap-x-6 gap-y-1 border-b border-line bg-canvas px-5 py-3 text-[12px] text-ink-2" aria-label="Audio diagnostics">
          {diag ? (
            <>
              {(["mic", "system"] as const).map((src) => {
                const d = diag.sources[src];
                return (
                  <div key={src}>
                    <p className="font-semibold text-ink">{src === "mic" ? "Microphone" : "Computer audio"}</p>
                    <p>Peak {fmtDb(d?.peak_dbfs)}{src === "system" && d?.gain_db ? ` · level boost +${Math.round(d.gain_db)} dB` : ""}</p>
                    {src === "system" && d?.device && <p className="truncate" title={d.device}>Listening to {d.device}</p>}
                    <p>{d ? `${d.frames_per_s} buffers/s · last ${d.last_frame_ms_ago} ms ago` : "not capturing"}</p>
                    {src === "system" && d && d.quiet_for_s > 0 && <p>Quiet for {d.quiet_for_s} s</p>}
                  </div>
                );
              })}
              <div>
                <p className="font-semibold text-ink">Windows output</p>
                <p>{diag.output_volume ? `${diag.output_volume.volume_percent}%${diag.output_volume.muted ? ", muted" : ""}` : "unknown"}</p>
                <p className="text-muted">Updated every 3 s</p>
              </div>
            </>
          ) : <p className="col-span-3 text-muted">Measuring… (first reading after 3 s of recording)</p>}
        </div>
      )}

      {live.names && live.names.state !== "off" && <div className="border-b border-line px-5 py-2"><NamesIndicator names={live.names} /></div>}
      <div ref={listRef} className="selectable relative flex-1 overflow-y-auto px-5 py-4"
        onScroll={(e) => { const el = e.currentTarget; stick.current = el.scrollHeight - el.scrollTop - el.clientHeight < 40; }}
        aria-live="polite" aria-label="Live transcript">
        {lines.length === 0 && speaking.length === 0 ? (
          <EmptyState icon={<FileText size={18} />} title={paused ? "Paused — nothing is being captured" : "Listening"}>
            {paused ? "Resume to continue this session." : "Captions appear here a moment after each phrase ends."}
          </EmptyState>
        ) : (
          <div className="space-y-3">
            {lines.map((s) => <TranscriptLine key={s.id} segment={s} />)}
            {speaking.map((src) => (
              <p key={src} className="flex items-center gap-2 pl-[76px] text-[13px] text-muted">
                <span className="flex gap-0.5" aria-hidden>
                  {[0, 1, 2].map((i) => <span key={i} className="rec-dot h-1 w-1 rounded-full bg-faint" style={{ animationDelay: `${i * 0.2}s` }} />)}
                </span>
                {src === "mic" ? "You" : "Remote"} {live.activity[src] === "transcribing" ? "· transcribing" : "· speaking"}
              </p>
            ))}
          </div>
        )}
      </div>
      {live.session?.speaker_separation && (live.state === "recording" || live.state === "paused") && (
        <div className="border-t border-line p-3">
          <SpeakersPanel sessionId={live.session.id} live refreshKey={live.suggestionTick} reassign={null} onCloseReassign={() => undefined} onChanged={() => undefined} />
        </div>
      )}
      <div className="border-t border-line px-5 py-2.5 text-[12px] text-muted">
        Active {clock(live.activeMs)} · {lines.length} {lines.length === 1 ? "line" : "lines"} saved as you go
      </div>
      <SwitchDevicesDialog open={switchOpen} onClose={() => setSwitchOpen(false)} devices={devices} onError={onError} />
    </Card>
  );
}

/** Change devices mid-session. Changing what is captured requires confirming consent again. */
function SwitchDevicesDialog({ open, onClose, devices, onError }: {
  open: boolean; onClose: () => void; devices: ReturnType<typeof useDevices>; onError: (msg: string) => void;
}) {
  const { live } = useLive();
  const list = devices.list?.devices ?? [];
  const byName = (source: "mic" | "system", name?: string) => list.find((d) => d.source === source && d.name === name)?.id ?? "";
  const [mic, setMic] = useState("");
  const [system, setSystem] = useState("");
  const [agreed, setAgreed] = useState(false);
  const [busy, setBusy] = useState(false);
  useEffect(() => {
    if (!open) return;
    setAgreed(false);
    setMic(byName("mic", live.session?.mic_name));
    setSystem(byName("system", live.session?.system_name));
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [open]);
  const apply = async () => {
    setBusy(true);
    try {
      await call(bridge().restartAudio({ mic_device_id: mic, system_device_id: system, consented: true }));
      onClose();
    } catch (e) {
      onError(errorMessage(e));
    } finally {
      setBusy(false);
    }
  };
  return (
    <Dialog open={open} onClose={() => !busy && onClose()} title="Change audio devices" width={560}
      description="The session continues. Audio restarts on the new devices, so a second or two may be missing."
      footer={<>
        <Button onClick={onClose} disabled={busy} data-autofocus>Cancel</Button>
        <Button variant="primary" onClick={apply} busy={busy} disabled={!agreed || !mic || !system}>Switch devices</Button>
      </>}>
      <div className="space-y-3">
        <DevicePicker devices={list} mic={mic} system={system} setMic={setMic} setSystem={setSystem}
          onRefresh={() => void devices.refresh()} refreshing={devices.refreshing} refreshState={devices.manual}
          error={devices.error} scannedAt={devices.list?.scanned_at} scanMs={devices.scanMs} volume={devices.list?.output_volume} />
        <label className="flex cursor-pointer items-start gap-2.5 rounded-md border border-line bg-canvas px-3 py-2.5 text-[13px]">
          <input type="checkbox" className="mt-0.5 h-4 w-4 accent-[var(--color-accent)]" checked={agreed} onChange={(e) => setAgreed(e.target.checked)} />
          <span className="text-ink">Everyone in this conversation has agreed to be recorded on these devices. Vinxa captures all sound on the selected output.</span>
        </label>
      </div>
    </Dialog>
  );
}
