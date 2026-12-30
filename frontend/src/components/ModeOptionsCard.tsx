import { useEffect, useState } from "react";
import type { Settings } from "../../../electron/shared/contract";
import { bridge, call, errorMessage } from "../lib/bridge";
import { Badge, Card, SectionTitle } from "./ui";

type Key = "mode_recommendation" | "offline_interim" | "offline_word_split";

const OPTIONS: { key: Key; title: string; text: string; experimental: boolean }[] = [
  { key: "mode_recommendation", experimental: false, title: "Suggest a recording mode before I start",
    text: "Checks whether the online service can be reached (a connection test only, no audio or text is sent) and whether the offline model is ready. It only suggests: you choose, and the usual consent applies." },
  { key: "offline_interim", experimental: true, title: "Show provisional offline captions",
    text: "Offline only. Shows a draft of the phrase being spoken before it is final. Uses more CPU and pauses by itself when the PC is busy. Final captions are unaffected." },
  { key: "offline_word_split", experimental: true, title: "Split a phrase when the speaker changes (offline)",
    text: "Offline recordings with speaker identification only. Cuts one phrase into two lines when the voice clearly changes once. Every word is kept. It can be wrong, and overlapping speech is not separated." },
];

/** Hybrid-mode options. Everything here is off by default and never changes the recording mode by itself. */
export function ModeOptionsCard() {
  const [settings, setSettings] = useState<Settings | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [busy, setBusy] = useState<Key | null>(null);
  useEffect(() => {
    call(bridge().getSettings()).then(setSettings).catch((e) => setError(errorMessage(e)));
  }, []);
  const toggle = async (key: Key, on: boolean) => {
    setBusy(key);
    setError(null);
    try {
      setSettings(await call(bridge().updateSettings({ [key]: on })));
    } catch (e) {
      setError(errorMessage(e));
    } finally {
      setBusy(null);
    }
  };
  return (
    <Card className="p-5">
      <SectionTitle>Mode options</SectionTitle>
      <div className="space-y-3">
        {OPTIONS.map((o) => (
          <div key={o.key} className="flex items-start gap-3 text-[13px]">
            <input id={`opt-${o.key}`} type="checkbox" role="switch" className="mt-0.5 h-4 w-4 accent-[var(--color-accent)]"
              checked={settings?.[o.key] === true} disabled={!settings || busy === o.key} onChange={(e) => void toggle(o.key, e.target.checked)} />
            <label htmlFor={`opt-${o.key}`} className="min-w-0 flex-1">
              <span className="flex items-center gap-2 font-medium text-ink">{o.title}{o.experimental && <Badge tone="warn">Experimental</Badge>}</span>
              <span className="block text-[12px] text-muted">{o.text}</span>
            </label>
          </div>
        ))}
      </div>
      {error && <p role="alert" className="mt-2 text-[12px] text-rec">{error}</p>}
    </Card>
  );
}
