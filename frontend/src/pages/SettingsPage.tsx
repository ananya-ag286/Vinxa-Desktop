import { FolderOpen, RotateCcw } from "lucide-react";
import { useEffect, useState } from "react";
import { LANGUAGE_LABELS, type Language, type OverlayPrefs, type Readiness, type Settings } from "../../../electron/shared/contract";
import { ModeOptionsCard } from "../components/ModeOptionsCard";
import { OfflineSettingsCard } from "../components/OfflineSettingsCard";
import { SpeakerSettingsCard } from "../components/SpeakerSettingsCard";
import { Badge, Banner, Button, Card, Kbd, SectionTitle, Select, Spinner } from "../components/ui";
import { bridge, call, errorMessage } from "../lib/bridge";
import { useLive } from "../state/LiveProvider";

function Row({ label, children, hint }: { label: string; children: React.ReactNode; hint?: string }) {
  return (
    <div className="grid grid-cols-[220px_minmax(0,1fr)] items-start gap-6 px-5 py-3.5">
      <div>
        <p className="text-[13px] font-medium text-ink">{label}</p>
        {hint && <p className="mt-0.5 text-[12px] text-muted">{hint}</p>}
      </div>
      <div className="min-w-0 text-[13px] text-ink-2">{children}</div>
    </div>
  );
}

/** Advanced: transcription language. Auto-detect is the default and handles English, Hindi and Hinglish
 * in the same meeting (Gnani Prisma v3.0 `indic-auto`, per-utterance detection, verified live). */
function LanguageCard() {
  const [settings, setSettings] = useState<Settings | null>(null);
  const [error, setError] = useState<string | null>(null);
  useEffect(() => {
    call(bridge().getSettings()).then(setSettings).catch((e) => setError(errorMessage(e)));
  }, []);
  const change = async (language: Language) => {
    try {
      setSettings(await call(bridge().updateSettings({ language, language_manual: language !== "auto" })));
    } catch (e) {
      setError(errorMessage(e));
    }
  };
  return (
    <Card>
      <div className="border-b border-line px-5 pt-4"><SectionTitle>Advanced · Transcription language</SectionTitle></div>
      <Row label="Language" hint="Auto-detect works for meetings that mix languages">
        <Select aria-label="Transcription language" className="max-w-xs" value={settings?.language ?? "auto"} disabled={!settings}
          onChange={(e) => void change(e.target.value as Language)}>
          {(["auto", "en", "hi", "hinglish"] as Language[]).map((l) => <option key={l} value={l}>{LANGUAGE_LABELS[l]}</option>)}
        </Select>
        <p className="mt-1.5 text-[12px] text-muted">
          Auto-detect recognises English, Hindi and Hinglish per phrase on both your microphone and computer audio, and keeps each
          phrase in the language it was spoken (Hindi in Devanagari, English words in Latin script). It does not translate.
          Choose a single language only if detection picks the wrong one.
        </p>
        {error && <p className="mt-1 text-[12px] text-rec">{error}</p>}
      </Row>
    </Card>
  );
}

export function SettingsPage() {
  const { app, overlayPrefs } = useLive();
  const [readiness, setReadiness] = useState<Readiness | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [prefs, setPrefs] = useState<OverlayPrefs>(overlayPrefs);
  useEffect(() => setPrefs(overlayPrefs), [overlayPrefs]);
  useEffect(() => {
    if (app?.backend !== "ready") return;
    call(bridge().getReadiness()).then(setReadiness).catch((e) => setError(errorMessage(e)));
  }, [app?.backend]);

  const update = (patch: Partial<OverlayPrefs>) => {
    setPrefs((p) => ({ ...p, ...patch }));
    void call(bridge().setOverlayPrefs(patch)).catch((e) => setError(errorMessage(e)));
  };

  return (
    <div className="mx-auto max-w-[860px] space-y-5 px-8 py-7">
      <header>
        <h1 className="font-display text-[22px] font-semibold tracking-[-0.01em]">Settings</h1>
        <p className="mt-0.5 text-[13px] text-muted">Audio devices and language are chosen on the recording screen and remembered.</p>
      </header>
      {error && <Banner tone="error" title={error} onDismiss={() => setError(null)} />}

      <Card>
        <div className="border-b border-line px-5 pt-4"><SectionTitle>Services</SectionTitle></div>
        {!readiness ? <div className="p-5"><Spinner label="Checking" /></div> : (
          <div className="divide-y divide-line">
            <Row label="Speech-to-text" hint="Live transcription, online">
              <div className="flex items-center gap-2">
                {readiness.online_ready ? <Badge tone="ok" dot>Configured</Badge> : <Badge tone="rec" dot>Not configured</Badge>}
                <span>{readiness.stt_provider ?? "—"} {readiness.stt_model ? `· ${readiness.stt_model}` : ""}</span>
              </div>
              <p className="mt-1.5 text-[12px] text-muted">
                Captions appear when each phrase ends. Speakers are labelled by source: You (microphone) and Remote (computer audio).
              </p>
            </Row>
            <Row label="Meeting notes" hint="Summary, decisions, action items">
              <div className="flex items-center gap-2">
                {readiness.notes_ready ? <Badge tone="ok" dot>Configured</Badge> : <Badge tone="warn" dot>Not configured</Badge>}
                <span>{readiness.notes_provider ?? "—"}</span>
              </div>
            </Row>
            <Row label="API keys" hint="Stored in .env on this PC">
              Keys are read only by the local background service and never shown here. Edit <Kbd>.env</Kbd> in the Vinxa folder and restart.
            </Row>
          </div>
        )}
      </Card>

      <OfflineSettingsCard />
      <ModeOptionsCard />
      <LanguageCard />
      <SpeakerSettingsCard />

      <Card>
        <div className="border-b border-line px-5 pt-4"><SectionTitle>Caption window</SectionTitle></div>
        <div className="divide-y divide-line">
          <Row label="Text size">
            <div className="flex items-center gap-3">
              <input type="range" min={14} max={28} step={1} value={prefs.fontSize} aria-label="Caption text size"
                onChange={(e) => update({ fontSize: Number(e.target.value) })} className="w-56 accent-[var(--color-accent)]" />
              <span className="tnum w-12 text-ink">{prefs.fontSize} px</span>
            </div>
          </Row>
          <Row label="Background opacity" hint="Text and recording indicator stay fully opaque">
            <div className="flex items-center gap-3">
              <input type="range" min={60} max={100} step={2} value={Math.round(prefs.opacity * 100)} aria-label="Caption background opacity"
                onChange={(e) => update({ opacity: Number(e.target.value) / 100 })} className="w-56 accent-[var(--color-accent)]" />
              <span className="tnum w-12 text-ink">{Math.round(prefs.opacity * 100)}%</span>
            </div>
          </Row>
          <Row label="Position" hint="Drag the caption window anywhere; Vinxa remembers it">
            <Button size="sm" icon={<RotateCcw size={13} />} onClick={() => void call(bridge().resetOverlayPosition())}>Reset to bottom center</Button>
          </Row>
        </div>
      </Card>

      <Card>
        <div className="border-b border-line px-5 pt-4"><SectionTitle>Keyboard shortcuts</SectionTitle></div>
        <div className="divide-y divide-line">
          {(app?.shortcuts ?? []).map((s) => (
            <Row key={s.action} label={s.label}>
              <div className="flex items-center gap-2">
                <Kbd>{s.accelerator.replace("Control", "Ctrl").replaceAll("+", " + ")}</Kbd>
                {s.registered ? <span className="text-[12px] text-muted">Works in any app</span>
                  : <span className="text-[12px] text-warn">In use by another app. Use the tray menu instead.</span>}
              </div>
            </Row>
          ))}
        </div>
      </Card>

      <Card>
        <div className="border-b border-line px-5 pt-4"><SectionTitle>Privacy and storage</SectionTitle></div>
        <div className="divide-y divide-line">
          <Row label="Saved sessions" hint="Transcripts and notes stay on this PC">
            <p className="selectable font-mono text-[12px] break-all">{app?.data_dir}</p>
            <Button className="mt-2" size="sm" icon={<FolderOpen size={13} />} onClick={() => void call(bridge().openDataFolder())}>Open folder</Button>
          </Row>
          <Row label="Audio">Raw audio is never saved. Audio is streamed to the speech provider only while recording, never while paused.</Row>
          <Row label="Consent">Every recording asks you to confirm that everyone has agreed. This is never remembered.</Row>
          <Row label="Version">Vinxa Desktop {app?.version}</Row>
        </div>
      </Card>
    </div>
  );
}
