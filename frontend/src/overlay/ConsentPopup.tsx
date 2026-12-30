import { ChevronDown, Minus, Mic, Volume2, X } from "lucide-react";
import { useCallback, useEffect, useLayoutEffect, useState } from "react";
import { LANGUAGE_LABELS, type Language, type MeetingWindow, type Mode, type Readiness, type Settings } from "../../../electron/shared/contract";
import { NameConsentOption } from "../components/NameConsentOption";
import { DevicePicker } from "../components/DevicePicker";
import { ModeNotice } from "../components/ModeNotice";
import { ModeSelect } from "../components/ModeSelect";
import { SpeakerConsentOption } from "../components/SpeakerConsentOption";
import { Banner, Button, IconButton } from "../components/ui";
import { bridge, call, errorMessage, getBridge } from "../lib/bridge";
import { pickDevice, useDevices } from "../state/useDevices";

/**
 * Compact standalone consent window for the global shortcut and the tray (E-01, Issue 1/2).
 * - Preloaded hidden by Electron main and reused; it renders from cached devices/settings immediately and
 *   refreshes in the background, so nothing blocks the first paint.
 * - Every open (`consent-open`) resets the checkbox: consent is never remembered.
 * - Cancel / ✕ / Escape dismiss without capture; minimize sends it to the taskbar.
 * - Start stays disabled until consent is ticked; the backend re-validates devices against a fresh scan.
 */
export function ConsentPopup() {
  const devices = useDevices();
  const [settings, setSettings] = useState<Settings | null>(null);
  const [readiness, setReadiness] = useState<Readiness | null>(null);
  const [mic, setMic] = useState("");
  const [system, setSystem] = useState("");
  const [agreed, setAgreed] = useState(false);
  const [speakerAgreed, setSpeakerAgreed] = useState(false);
  const [nameAgreed, setNameAgreed] = useState(false);
  const [nameWindow, setNameWindow] = useState<MeetingWindow | null>(null);
  const [mode, setMode] = useState<Mode>("online");
  const [editDevices, setEditDevices] = useState(false);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [openId, setOpenId] = useState(0);

  const loadContext = useCallback(() => {
    Promise.all([call(bridge().getSettings()), call(bridge().getReadiness())])
      .then(([s, r]) => { setSettings(s); setReadiness(r); setMode(s.default_mode === "offline" ? "offline" : "online"); })
      .catch((e) => setError(errorMessage(e)));
  }, []);

  useEffect(() => {
    loadContext();
    const b = getBridge();
    if (!b) return;
    return b.onPush((msg) => {
      if (msg.kind !== "consent-open") return;
      setAgreed(false);
      setSpeakerAgreed(false); // the extra consent is never remembered either
      setNameAgreed(false);    // neither is the meeting-name consent or the window chosen for it
      setNameWindow(null);
      setBusy(false);
      setError(null);
      setEditDevices(false);
      setMic("");
      setSystem("");
      setOpenId(msg.openId);
      loadContext(); // settings may have changed in the dashboard
    });
  }, [loadContext]);

  // Report the first painted frame after an open request (shortcut -> popup latency).
  useLayoutEffect(() => {
    if (!openId) return;
    requestAnimationFrame(() => requestAnimationFrame(() => void getBridge()?.consentPainted(openId)));
  }, [openId]);

  useEffect(() => {
    if (!devices.list || !settings) return;
    setMic((m) => pickDevice(devices.list!.devices, "mic", m, settings.mic_device_id));
    setSystem((s) => pickDevice(devices.list!.devices, "system", s, settings.system_device_id));
  }, [devices.list, settings]);

  // The experimental option is offered only when it is enabled in Settings (and therefore installed).
  const speakerOffered = settings?.speaker_separation === true;
  const nameOffered = speakerOffered && readiness?.name_analysis?.available === true;
  const namesOn = nameOffered && speakerAgreed && nameAgreed;
  const offlineAvailable = !!readiness?.offline_ready;
  const showMode = offlineAvailable || mode === "offline";
  const tall = speakerOffered || nameOffered || showMode || !!settings?.mode_recommendation;   // more rows: the window grows instead of scrolling
  useEffect(() => {
    void getBridge()?.setConsentTall(tall);
  }, [tall]);

  const cancel = useCallback(() => void call(bridge().closeConsent()), []);
  useEffect(() => {
    const onKey = (e: KeyboardEvent) => {
      if (e.key === "Escape" && !busy) cancel();
    };
    window.addEventListener("keydown", onKey);
    return () => window.removeEventListener("keydown", onKey);
  }, [busy, cancel]);

  const list = devices.list?.devices ?? [];
  const micDev = list.find((d) => d.id === mic);
  const sysDev = list.find((d) => d.id === system);
  const language: Language = settings?.language ?? "auto";
  const blocking = readiness?.issues.filter((i) => !i.code.startsWith("NOTES")) ?? [];
  const ready = !!(mode === "offline" ? readiness?.offline_ready : readiness?.online_ready) && !!micDev && !!sysDev && (!namesOn || !!nameWindow);

  const start = async () => {
    setBusy(true);
    setError(null);
    try {
      await call(bridge().updateSettings({ mic_device_id: mic, system_device_id: system, ...(showMode ? { default_mode: mode } : {}) }));
      await call(bridge().confirmConsentAndStart({ mic_device_id: mic, system_device_id: system, language: mode === "offline" ? "en" : language,
        ...(mode === "offline" ? { mode: "offline" as const } : {}),
        ...(speakerOffered && speakerAgreed ? { speaker_separation: true } : {}),
        ...(namesOn && nameWindow ? { name_analysis: true, name_window: nameWindow } : {}) }));
      await call(bridge().closeConsent());
    } catch (e) {
      setError(errorMessage(e));
    } finally {
      setBusy(false);
    }
  };

  return (
    <div className="flex h-full flex-col bg-surface" role="dialog" aria-modal="true" aria-labelledby="consent-title">
      <div className="drag flex h-10 shrink-0 items-center gap-2 border-b border-line pr-1 pl-3.5">
        <span className="h-2 w-2 rounded-full bg-rec" aria-hidden />
        <h1 id="consent-title" className="text-[13.5px] font-semibold text-ink">Start recording?</h1>
        <div className="no-drag ml-auto flex">
          <IconButton label="Minimize" className="h-8 w-9 rounded-none" onClick={() => void call(bridge().minimizeConsent())}><Minus size={15} /></IconButton>
          <IconButton label="Cancel" className="h-8 w-9 rounded-none hover:bg-rec hover:text-white" onClick={cancel} disabled={busy}><X size={15} /></IconButton>
        </div>
      </div>

      <div className="min-h-0 flex-1 space-y-2.5 overflow-y-auto px-3.5 pt-3 pb-2 text-[12.5px] text-ink-2">
        {editDevices ? (
          <DevicePicker compact devices={list} mic={mic} system={system} setMic={setMic} setSystem={setSystem}
            onRefresh={() => void devices.refresh()} refreshing={devices.refreshing} refreshState={devices.manual}
            error={devices.error} scannedAt={devices.list?.scanned_at} scanMs={devices.scanMs} volume={devices.list?.output_volume} />
        ) : (
          <div className="rounded-md border border-line">
            <div className="flex items-center gap-2 px-2.5 py-1.5">
              <Mic size={14} className="shrink-0 text-muted" aria-hidden />
              <span className="truncate font-medium text-ink">{micDev?.name ?? (devices.list ? "No microphone selected" : "Loading devices…")}</span>
            </div>
            <div className="flex items-center gap-2 border-t border-line px-2.5 py-1.5">
              <Volume2 size={14} className="shrink-0 text-muted" aria-hidden />
              <span className="truncate font-medium text-ink">{sysDev?.name ?? (devices.list ? "No output selected" : "Loading devices…")}</span>
              <button type="button" onClick={() => setEditDevices(true)}
                className="ml-auto inline-flex shrink-0 items-center gap-0.5 rounded-sm text-[12px] font-medium text-accent hover:underline">
                Change <ChevronDown size={12} aria-hidden />
              </button>
            </div>
          </div>
        )}
        {showMode && <ModeSelect compact mode={mode} offlineReady={offlineAvailable} onlineName={readiness?.stt_provider} onChange={setMode} />}
        <ModeNotice mode={mode} readiness={readiness} suggest={!!settings?.mode_recommendation} onUse={setMode} disabled={busy} />
        <ul className="list-disc space-y-0.5 pl-4">
          <li>Captures your microphone and <strong className="font-semibold text-ink">all sound on the selected output</strong>, including notifications.</li>
          {mode === "offline" ? (
            <li><strong className="font-semibold text-ink">Offline:</strong> speech is transcribed on this PC. No audio or text is sent anywhere and no internet is used. English only; notes are basic and made on this PC.</li>
          ) : (
            <li>Live audio goes to <strong className="font-semibold text-ink">{readiness?.stt_provider ?? "the speech service"}</strong> ({LANGUAGE_LABELS[language]}); after you stop, transcript text goes to {readiness?.notes_provider ? <strong className="font-semibold text-ink">{readiness.notes_provider}</strong> : "no one (notes off)"} for notes.</li>
          )}
          <li>{mode === "offline" ? "Saved on this PC only." : "Saved on this PC. Providers may keep data under their own policies."}</li>
        </ul>
        {speakerOffered && <SpeakerConsentOption compact checked={speakerAgreed} onChange={setSpeakerAgreed} />}
        {nameOffered && <NameConsentOption compact checked={nameAgreed} onChange={setNameAgreed} window={nameWindow} onWindow={setNameWindow} speakerTicked={speakerAgreed} />}
        {blocking.map((i) => <Banner key={i.code} tone="error" title={i.message} />)}
        {error && <p role="alert" className="font-medium text-rec">{error}</p>}
      </div>

      <div className="shrink-0 space-y-2.5 border-t border-line bg-canvas/70 px-3.5 py-2.5">
        <label className="flex cursor-pointer items-start gap-2 text-[12.5px] text-ink">
          <input type="checkbox" className="mt-0.5 h-4 w-4 shrink-0 accent-[var(--color-accent)]" checked={agreed} onChange={(e) => setAgreed(e.target.checked)} />
          <span>Everyone in this conversation knows it is being recorded and has agreed.</span>
        </label>
        <div className="flex justify-end gap-2">
          <Button onClick={cancel} disabled={busy} autoFocus>Cancel</Button>
          <Button variant="record" onClick={start} disabled={!agreed || !ready} busy={busy}>Start recording</Button>
        </div>
      </div>
    </div>
  );
}
