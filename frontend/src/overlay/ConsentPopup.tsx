import { Mic, Volume2, X } from "lucide-react";
import { useEffect, useState } from "react";
import { LANGUAGE_LABELS, type Language, type Readiness, type Settings } from "../../../electron/shared/contract";
import { DevicePicker } from "../components/DevicePicker";
import { Banner, Button, Field, IconButton, Select, Spinner } from "../components/ui";
import { bridge, call, errorMessage } from "../lib/bridge";
import { pickDevice, useDevices } from "../state/useDevices";

/**
 * Compact standalone consent window opened by the global shortcut and the tray (E-01). It never opens
 * the dashboard. Start is disabled until consent is ticked; Cancel or Escape closes without capture.
 */
export function ConsentPopup() {
  const devices = useDevices({ poll: false });
  const [settings, setSettings] = useState<Settings | null>(null);
  const [readiness, setReadiness] = useState<Readiness | null>(null);
  const [mic, setMic] = useState("");
  const [system, setSystem] = useState("");
  const [language, setLanguage] = useState<Language>("en");
  const [agreed, setAgreed] = useState(false);
  const [editDevices, setEditDevices] = useState(false);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);

  useEffect(() => {
    Promise.all([call(bridge().getSettings()), call(bridge().getReadiness())])
      .then(([s, r]) => { setSettings(s); setReadiness(r); setLanguage(s.language ?? "en"); })
      .catch((e) => setError(errorMessage(e)));
  }, []);
  useEffect(() => {
    if (!devices.list || !settings) return;
    setMic((m) => pickDevice(devices.list!.devices, "mic", m, settings.mic_device_id));
    setSystem((s) => pickDevice(devices.list!.devices, "system", s, settings.system_device_id));
  }, [devices.list, settings]);

  const cancel = () => void call(bridge().closeConsent());
  useEffect(() => {
    const onKey = (e: KeyboardEvent) => e.key === "Escape" && !busy && cancel();
    window.addEventListener("keydown", onKey);
    return () => window.removeEventListener("keydown", onKey);
  }, [busy]);

  const list = devices.list?.devices ?? [];
  const micDev = list.find((d) => d.id === mic);
  const sysDev = list.find((d) => d.id === system);
  const ready = !!readiness?.online_ready && !!micDev && !!sysDev;

  const start = async () => {
    setBusy(true);
    setError(null);
    try {
      await call(bridge().updateSettings({ mic_device_id: mic, system_device_id: system, language }));
      await call(bridge().confirmConsentAndStart({ mic_device_id: mic, system_device_id: system, language }));
      await call(bridge().closeConsent());
    } catch (e) {
      setError(errorMessage(e));
      setBusy(false);
    }
  };

  const loading = !readiness || !devices.list;
  return (
    <div className="flex h-full flex-col bg-surface" role="dialog" aria-modal="true" aria-labelledby="consent-title">
      <div className="drag flex h-11 shrink-0 items-center gap-2.5 border-b border-line px-4">
        <span className="h-2.5 w-2.5 rounded-full bg-rec" aria-hidden />
        <h1 id="consent-title" className="text-[14px] font-semibold text-ink">Start recording?</h1>
        <IconButton label="Cancel" className="no-drag ml-auto h-7 w-7" onClick={cancel} disabled={busy}><X size={15} /></IconButton>
      </div>
      <div className="min-h-0 flex-1 space-y-3 overflow-y-auto px-4 py-3.5 text-[13px] text-ink-2">
        <p>Everyone in this conversation should know it is being recorded and agree to it.</p>
        {loading ? (
          error ? <Banner tone="error" title={error} /> : <Spinner label="Checking audio devices…" />
        ) : (
          <>
            {editDevices ? (
              <DevicePicker compact devices={list} mic={mic} system={system} setMic={setMic} setSystem={setSystem}
                onRefresh={() => void devices.refresh()} refreshing={devices.refreshing} scannedAt={devices.list?.scanned_at}
                volume={devices.list?.output_volume} />
            ) : (
              <div className="divide-y divide-line rounded-md border border-line">
                <div className="flex items-center gap-2.5 px-3 py-2">
                  <Mic size={15} className="text-muted" aria-hidden />
                  <span className="truncate font-medium text-ink">{micDev?.name ?? "No microphone selected"}</span>
                </div>
                <div className="flex items-center gap-2.5 px-3 py-2">
                  <Volume2 size={15} className="text-muted" aria-hidden />
                  <span className="truncate font-medium text-ink">{sysDev?.name ?? "No output selected"}</span>
                </div>
                <button type="button" onClick={() => setEditDevices(true)} className="w-full px-3 py-1.5 text-left text-[12.5px] font-medium text-accent hover:bg-canvas">
                  Change devices…
                </button>
              </div>
            )}
            <Field label="Language" htmlFor="consent-lang">
              <Select id="consent-lang" value={language} onChange={(e) => setLanguage(e.target.value as Language)}>
                {(readiness.languages.length ? readiness.languages : (["en", "hi", "hinglish"] as Language[])).map((l) => (
                  <option key={l} value={l}>{LANGUAGE_LABELS[l]}</option>
                ))}
              </Select>
            </Field>
            <ul className="list-disc space-y-1 pl-5 text-[12.5px]">
              <li>Captures your microphone and <strong className="font-semibold text-ink">all sound on the selected output</strong>, including notifications.</li>
              <li>Live audio is sent to <strong className="font-semibold text-ink">{readiness.stt_provider ?? "the speech provider"}</strong>; after you stop, the transcript text is sent to {readiness.notes_provider ? <strong className="font-semibold text-ink">{readiness.notes_provider}</strong> : "no one (notes off)"} for notes.</li>
              <li>Sessions are saved on this PC. Providers may keep data under their own policies.</li>
            </ul>
            {readiness.issues.filter((i) => !i.code.startsWith("NOTES")).map((i) => <Banner key={i.code} tone="error" title={i.message} />)}
            <label className="flex cursor-pointer items-start gap-2.5 rounded-md border border-line bg-canvas px-3 py-2.5">
              <input type="checkbox" className="mt-0.5 h-4 w-4 accent-[var(--color-accent)]" checked={agreed} onChange={(e) => setAgreed(e.target.checked)} />
              <span className="text-ink">I have told everyone in this conversation and have their permission to record and process it as described.</span>
            </label>
            {error && <p role="alert" className="font-medium text-rec">{error}</p>}
          </>
        )}
      </div>
      <div className="flex shrink-0 justify-end gap-2 border-t border-line bg-canvas/60 px-4 py-3">
        <Button onClick={cancel} disabled={busy} autoFocus>Cancel</Button>
        <Button variant="record" onClick={start} disabled={!agreed || !ready} busy={busy}>Start recording</Button>
      </div>
    </div>
  );
}
