import { Download, Trash2, X } from "lucide-react";
import { useCallback, useEffect, useRef, useState } from "react";
import type { SpeakerInfo } from "../../../electron/shared/contract";
import { bridge, call, errorMessage } from "../lib/bridge";
import { Badge, Banner, Button, Card, Dialog, SectionTitle, Spinner } from "./ui";

export function megabytes(bytes: number): string {
  return `${(bytes / 1_000_000).toFixed(1)} MB`;
}

const POLL_MS = 600;

/**
 * Settings card for the experimental speaker identification. Everything is app-controlled: the download
 * (with explicit confirmation), progress, cancel/retry, removal and the on/off preference. The saved preference is
 * not recording consent: every recording asks again in the consent window.
 */
export function SpeakerSettingsCard({ initial }: { initial?: SpeakerInfo | null }) {
  const [info, setInfo] = useState<SpeakerInfo | null>(initial ?? null);
  const [error, setError] = useState<string | null>(null);
  const [confirmDownload, setConfirmDownload] = useState(false);
  const [confirmRemove, setConfirmRemove] = useState(false);
  const [busy, setBusy] = useState<string | null>(null);
  const alive = useRef(true);
  useEffect(() => () => { alive.current = false; }, []);

  const refresh = useCallback(async () => {
    try {
      const next = await call(bridge().getSpeakerInfo());
      if (alive.current) setInfo(next);
    } catch (e) {
      if (alive.current) setError(errorMessage(e));
    }
  }, []);
  useEffect(() => { void refresh(); }, [refresh]);

  const state = info?.model?.state;
  const working = state === "downloading" || state === "verifying";
  useEffect(() => {
    if (!working) return;
    const t = setInterval(() => void refresh(), POLL_MS);
    return () => clearInterval(t);
  }, [working, refresh]);

  const run = async (name: string, fn: () => Promise<SpeakerInfo>) => {
    setBusy(name);
    setError(null);
    try {
      const next = await fn();
      if (alive.current) setInfo(next);
    } catch (e) {
      if (alive.current) setError(errorMessage(e));
      void refresh();
    } finally {
      if (alive.current) setBusy(null);
    }
  };

  const model = info?.model ?? null;
  const size = model?.size_bytes ?? 0;
  const installed = !!model?.installed;
  const pct = model && model.size_bytes > 0 ? Math.min(100, Math.round((model.downloaded_bytes / model.size_bytes) * 100)) : 0;
  const canEnable = !!info?.available;
  const enabled = !!info?.enabled;

  const toggle = (on: boolean) => run("toggle", async () => {
    await call(bridge().updateSettings({ speaker_separation: on }));
    return call(bridge().getSpeakerInfo());
  });

  return (
    <Card>
      <div className="border-b border-line px-5 pt-4">
        <SectionTitle aside={<Badge tone="warn">Experimental</Badge>}>Experimental · Speaker identification</SectionTitle>
      </div>
      {!info ? (
        <div className="p-5">{error ? <Banner tone="error" title={error} /> : <Spinner label="Checking" />}</div>
      ) : (
        <div className="space-y-4 px-5 py-4 text-[13px] text-ink-2">
          <p>
            Tells different people on the computer audio apart (Remote 1, Remote 2, …) instead of one Remote label. It runs on this PC
            using a small voice model. It uses no API credits.
          </p>
          <div className="rounded-md border border-line bg-canvas px-3.5 py-3 text-[12.5px]">
            <p className="font-medium text-ink">Accuracy is limited. Please read before using it.</p>
            <ul className="mt-1 list-disc space-y-0.5 pl-5">
              <li>In our tests it labelled about 88% of speech correctly on clean English, 81% on mixed English and Hindi, 77% on Hindi and 65% with noise.</li>
              <li>Real meetings were 65–71%. It is not production-verified and can mix up or split voices. Unsure phrases are shown as Unknown Speaker.</li>
              <li>Names are labels only (Remote 1, Remote 2), never real identities. You can rename and correct speakers after the meeting.</li>
              <li>Transcription itself still uses the online speech service.</li>
            </ul>
          </div>

          {!info.dependency_installed && (
            <Banner tone="warn" title="The speaker component is not installed in this copy of Vinxa.">
              Recording works normally without it. {info.unavailable_reason}
            </Banner>
          )}
          {error && <Banner tone="error" title={error} onDismiss={() => setError(null)} />}

          <div className="divide-y divide-line rounded-md border border-line">
            <div className="flex items-center gap-3 px-3.5 py-3">
              <div className="min-w-0 flex-1">
                <p className="font-medium text-ink">Voice model</p>
                <p className="text-[12px] text-muted">
                  {state === "ready" || installed ? `Installed and verified (${megabytes(size)})`
                    : state === "downloading" ? `Downloading… ${megabytes(model?.downloaded_bytes ?? 0)} of ${megabytes(size)}`
                    : state === "verifying" ? "Checking the download…"
                    : state === "error" ? "Download did not complete"
                    : `Not downloaded (${megabytes(size)})`}
                </p>
              </div>
              {installed && <Badge tone="ok" dot>Ready</Badge>}
              {!installed && !working && (
                <Button size="sm" variant="primary" icon={<Download size={13} />} disabled={!info.dependency_installed || !model}
                  onClick={() => setConfirmDownload(true)}>{state === "error" ? "Retry download" : "Download"}</Button>
              )}
              {working && (
                <Button size="sm" icon={<X size={13} />} onClick={() => void run("cancel", () => call(bridge().cancelSpeakerModelDownload()))}
                  busy={busy === "cancel"}>Cancel</Button>
              )}
              {installed && (
                <Button size="sm" icon={<Trash2 size={13} />} disabled={model?.in_use} title={model?.in_use ? "In use by the current recording" : undefined}
                  onClick={() => setConfirmRemove(true)}>Remove</Button>
              )}
            </div>
            {working && (
              <div className="px-3.5 pb-3">
                <progress aria-label="Model download progress" className="h-1.5 w-full accent-[var(--color-accent)]" max={100} value={pct} />
                <p className="tnum mt-1 text-[12px] text-muted">{pct}%</p>
              </div>
            )}
            {state === "error" && model?.error && (
              <p role="alert" className="px-3.5 py-2 text-[12px] text-rec">{model.error}</p>
            )}
            <div className="flex items-start gap-3 px-3.5 py-3">
              <input id="speaker-toggle" type="checkbox" role="switch" className="mt-0.5 h-4 w-4 accent-[var(--color-accent)]"
                checked={enabled} disabled={(!canEnable && !enabled) || busy === "toggle"} onChange={(e) => void toggle(e.target.checked)} />
              <label htmlFor="speaker-toggle" className="min-w-0 flex-1">
                <span className="block font-medium text-ink">Offer speaker identification when I start a recording</span>
                <span className="block text-[12px] text-muted">
                  {canEnable ? "Off by default. Saving this is not consent: each recording still asks you separately."
                    : (info.unavailable_reason ?? "Download the voice model first.")}
                </span>
              </label>
            </div>
          </div>
          {model && (
            <p className="text-[12px] text-muted">
              Model: {model.name} · {model.licence} · {model.attribution}
            </p>
          )}
        </div>
      )}

      <Dialog open={confirmDownload} onClose={() => setConfirmDownload(false)} title="Download the voice model?"
        description="This is a one-time download. It is optional: recording works without it."
        footer={<>
          <Button onClick={() => setConfirmDownload(false)} data-autofocus>Cancel</Button>
          <Button variant="primary" icon={<Download size={14} />} onClick={() => {
            setConfirmDownload(false);
            void run("download", () => call(bridge().downloadSpeakerModel(size)));
          }}>Download {megabytes(size)}</Button>
        </>}>
        {model && (
          <div className="space-y-2 text-[13px] text-ink-2">
            <p><strong className="font-semibold text-ink">{megabytes(size)}</strong> ({size.toLocaleString("en-US")} bytes) from {new URL(model.source_url).host}.</p>
            <p>It runs on this PC and uses no API credits. The file is checked against a fixed checksum before it is used.</p>
            <p className="text-[12px] text-muted">{model.name}. {model.licence} licence. {model.attribution}</p>
          </div>
        )}
      </Dialog>
      <Dialog open={confirmRemove} onClose={() => setConfirmRemove(false)} title="Remove the voice model?"
        description="Speaker identification will be turned off. You can download the model again later."
        footer={<>
          <Button onClick={() => setConfirmRemove(false)} data-autofocus>Cancel</Button>
          <Button variant="danger" onClick={() => {
            setConfirmRemove(false);
            void run("remove", () => call(bridge().removeSpeakerModel()));
          }}>Remove model</Button>
        </>} />
    </Card>
  );
}
