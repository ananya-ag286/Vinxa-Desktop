import { Captions, CircleStop, FileText, Mic, Pause, Play, RefreshCw, Volume2 } from "lucide-react";
import { useCallback, useEffect, useMemo, useRef, useState } from "react";
import {
  LANGUAGE_LABELS, type Device, type Language, type Readiness, type SessionListItem, type Settings,
} from "../../../electron/shared/contract";
import { ConsentDialog } from "../components/ConsentDialog";
import { LevelMeter, NotesStatusBadge, RecordingIndicator } from "../components/status";
import { TranscriptLine } from "../components/Transcript";
import { Banner, Button, Card, EmptyState, Field, Kbd, SectionTitle, Select, Spinner, TextInput } from "../components/ui";
import { bridge, call, errorMessage } from "../lib/bridge";
import { clock, duration, relativeDay } from "../lib/format";
import { useLive } from "../state/LiveProvider";

interface Setup {
  devices: Device[];
  settings: Settings;
  readiness: Readiness;
}

export function RecordPage({ openSession }: { openSession: (id: string) => void }) {
  const { live, app, subscribe } = useLive();
  const [setup, setSetup] = useState<Setup | null>(null);
  const [setupError, setSetupError] = useState<string | null>(null);
  const [mic, setMic] = useState("");
  const [system, setSystem] = useState("");
  const [language, setLanguage] = useState<Language>("en");
  const [title, setTitle] = useState("");
  const [consentOpen, setConsentOpen] = useState(false);
  const [starting, setStarting] = useState(false);
  const [startError, setStartError] = useState<string | null>(null);
  const [actionError, setActionError] = useState<string | null>(null);
  const [busy, setBusy] = useState<string | null>(null);
  const [recent, setRecent] = useState<SessionListItem[] | null>(null);

  const active = ["starting", "recording", "pausing", "paused", "stopping"].includes(live.state);
  const backendReady = app?.backend === "ready";

  const loadSetup = useCallback(async () => {
    setSetupError(null);
    try {
      const b = bridge();
      const [d, s, r] = await Promise.all([call(b.listDevices()), call(b.getSettings()), call(b.getReadiness())]);
      setSetup({ devices: d.devices, settings: s, readiness: r });
      const pick = (source: "mic" | "system", saved: string | null) => {
        const list = d.devices.filter((x) => x.source === source);
        return (list.find((x) => x.id === saved) ?? list.find((x) => x.is_default) ?? list[0])?.id ?? "";
      };
      setMic(pick("mic", s.mic_device_id));
      setSystem(pick("system", s.system_device_id));
      setLanguage(s.language ?? "en");
    } catch (e) {
      setSetupError(errorMessage(e));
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
      void loadSetup();
      void loadRecent();
    }
  }, [backendReady, loadSetup, loadRecent]);

  // Library refresh when a session is saved or notes change; open consent when a hotkey/tray asks.
  useEffect(() => subscribe((msg) => {
    if (msg.kind === "open-consent") setConsentOpen(true);
    if (msg.kind === "event" && (msg.event.type === "session.updated" || msg.event.type === "session.deleted")) void loadRecent();
  }), [subscribe, loadRecent]);

  // A recording that started elsewhere (or this dialog's own start) closes any open consent prompt.
  useEffect(() => {
    if (active) setConsentOpen(false);
  }, [active]);

  const micDevice = setup?.devices.find((d) => d.id === mic);
  const sysDevice = setup?.devices.find((d) => d.id === system);
  const canStart = !!setup?.readiness.online_ready && !!micDevice && !!sysDevice && live.state === "idle";

  const confirmStart = async () => {
    setStarting(true);
    setStartError(null);
    try {
      await call(bridge().updateSettings({ mic_device_id: mic, system_device_id: system, language }));
      await call(bridge().confirmConsentAndStart({ mic_device_id: mic, system_device_id: system, language, title: title.trim() || undefined }));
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

        {app?.backend === "failed" && (
          <Banner tone="error" title="Vinxa’s background service is not running.">{app.backend_error}</Banner>
        )}
        {live.state === "error" && live.error && (
          <Banner tone="error" title="Recording stopped." action={
            <Button size="sm" onClick={() => run("ack", () => call(bridge().acknowledgeError()))} busy={busy === "ack"}>Dismiss</Button>
          }>
            {live.error.message}
          </Banner>
        )}
        {actionError && <Banner tone="error" title={actionError} onDismiss={() => setActionError(null)} />}

        {active ? (
          <LiveSessionCard
            busy={busy}
            onPause={() => run("pause", () => call(bridge().pause()))}
            onResume={() => run("resume", () => call(bridge().resume()))}
            onStop={stop}
            onCaptions={() => run("captions", () => call(bridge().showCaptions()))}
          />
        ) : (
          <SetupCard
            setup={setup}
            error={setupError}
            loading={!setup && !setupError}
            mic={mic} system={system} language={language} title={title}
            setMic={setMic} setSystem={setSystem} setLanguage={setLanguage} setTitle={setTitle}
            reload={loadSetup}
            canStart={canStart}
            onStart={() => { setStartError(null); setConsentOpen(true); }}
          />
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
          <p className="mt-3 text-[12px] text-muted">Work in any app. Starting always asks for consent first.</p>
        </Card>
        <Card>
          <div className="flex items-center justify-between px-4 pt-4">
            <SectionTitle>Recent</SectionTitle>
          </div>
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
          sttProvider: setup?.readiness.stt_provider ?? "the speech provider",
          notesProvider: setup?.readiness.notes_provider ?? null,
        }}
      />
    </div>
  );
}

function SetupCard(p: {
  setup: Setup | null; error: string | null; loading: boolean;
  mic: string; system: string; language: Language; title: string;
  setMic: (v: string) => void; setSystem: (v: string) => void; setLanguage: (v: Language) => void; setTitle: (v: string) => void;
  reload: () => void; canStart: boolean; onStart: () => void;
}) {
  if (p.loading) return <Card className="p-8"><Spinner label="Checking audio devices…" /></Card>;
  if (p.error || !p.setup) {
    return (
      <Card className="p-6">
        <Banner tone="error" title="Audio devices could not be loaded." action={<Button size="sm" icon={<RefreshCw size={13} />} onClick={p.reload}>Retry</Button>}>
          {p.error}
        </Banner>
      </Card>
    );
  }
  const { devices, readiness } = p.setup;
  const mics = devices.filter((d) => d.source === "mic");
  const outputs = devices.filter((d) => d.source === "system");
  return (
    <Card>
      <div className="grid grid-cols-2 gap-x-5 gap-y-4 p-5">
        <div className="col-span-2">
          <Field label="Title" htmlFor="rec-title" hint="Optional. You can rename it later.">
            <TextInput id="rec-title" placeholder="e.g. Weekly design review" maxLength={120} value={p.title} onChange={(e) => p.setTitle(e.target.value)} />
          </Field>
        </div>
        <Field label="Microphone (You)" htmlFor="rec-mic">
          <div className="relative">
            <Mic size={14} className="pointer-events-none absolute top-1/2 left-2.5 -translate-y-1/2 text-muted" aria-hidden />
            <Select id="rec-mic" className="pl-8" value={p.mic} onChange={(e) => p.setMic(e.target.value)} disabled={!mics.length}>
              {mics.length === 0 && <option value="">No microphone found</option>}
              {mics.map((d) => <option key={d.id} value={d.id}>{d.name}{d.is_default ? " (default)" : ""}</option>)}
            </Select>
          </div>
        </Field>
        <Field label="Computer audio (Remote)" htmlFor="rec-sys">
          <div className="relative">
            <Volume2 size={14} className="pointer-events-none absolute top-1/2 left-2.5 -translate-y-1/2 text-muted" aria-hidden />
            <Select id="rec-sys" className="pl-8" value={p.system} onChange={(e) => p.setSystem(e.target.value)} disabled={!outputs.length}>
              {outputs.length === 0 && <option value="">No output device found</option>}
              {outputs.map((d) => <option key={d.id} value={d.id}>{d.name}{d.is_default ? " (default)" : ""}</option>)}
            </Select>
          </div>
        </Field>
        <Field label="Language" htmlFor="rec-lang" hint={p.language === "hinglish" ? "Hindi in Devanagari, English words kept in Latin script." : undefined}>
          <Select id="rec-lang" value={p.language} onChange={(e) => p.setLanguage(e.target.value as Language)}>
            {(readiness.languages.length ? readiness.languages : (["en", "hi", "hinglish"] as Language[])).map((l) => (
              <option key={l} value={l}>{LANGUAGE_LABELS[l]}</option>
            ))}
          </Select>
        </Field>
        <Field label="Mode">
          <div className="flex h-8 items-center gap-2 rounded-md border border-line bg-sunken px-2.5 text-[13px] text-ink-2">
            Online · {readiness.stt_provider ?? "not configured"}
          </div>
        </Field>
      </div>
      {readiness.issues.length > 0 && (
        <div className="space-y-2 px-5 pb-1">
          {readiness.issues.map((i) => (
            <Banner key={i.code} tone={i.code.startsWith("NOTES") ? "warn" : "error"} title={i.message} />
          ))}
        </div>
      )}
      <div className="flex items-center justify-between gap-4 border-t border-line px-5 py-3.5">
        <p className="text-[12.5px] text-muted">Use headphones so your microphone doesn’t pick up the other side.</p>
        <Button variant="record" size="lg" disabled={!p.canStart} onClick={p.onStart}
          icon={<span className="h-2.5 w-2.5 rounded-full bg-white" aria-hidden />}>
          Start recording
        </Button>
      </div>
    </Card>
  );
}

function LiveSessionCard({ busy, onPause, onResume, onStop, onCaptions }: {
  busy: string | null; onPause: () => void; onResume: () => void; onStop: () => void; onCaptions: () => void;
}) {
  const { live } = useLive();
  const listRef = useRef<HTMLDivElement>(null);
  const stick = useRef(true);
  const lines = live.finals;
  useEffect(() => {
    const el = listRef.current;
    if (el && stick.current) el.scrollTop = el.scrollHeight;
  }, [lines.length, live.activity]);
  const speaking = useMemo(() => (["mic", "system"] as const).filter((s) => live.activity[s] !== "idle"), [live.activity]);
  const paused = live.state === "paused" || live.state === "pausing";

  return (
    <Card className="flex min-h-[520px] flex-col">
      <div className="flex items-center gap-4 border-b border-line px-5 py-4">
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
          disabled={!["recording", "paused"].includes(live.state)}>
          Stop and save
        </Button>
      </div>
      <div className="grid grid-cols-2 gap-px border-b border-line bg-line">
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
      <div className="border-t border-line px-5 py-2.5 text-[12px] text-muted">
        Active {clock(live.activeMs)} · {lines.length} {lines.length === 1 ? "line" : "lines"} saved as you go
      </div>
    </Card>
  );
}
