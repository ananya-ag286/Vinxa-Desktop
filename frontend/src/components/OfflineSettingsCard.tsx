import { Download, FolderInput, Trash2, X } from "lucide-react";
import { useCallback, useEffect, useRef, useState } from "react";
import type { OfflineInfo } from "../../../electron/shared/contract";
import { bridge, call, errorMessage } from "../lib/bridge";
import { megabytes } from "./SpeakerSettingsCard";
import { Badge, Banner, Button, Card, Dialog, SectionTitle, Spinner } from "./ui";

const POLL_MS = 600;

/** Settings card for offline transcription: model pack status, confirmed download, verified import from a folder, removal. */
export function OfflineSettingsCard() {
  const [info, setInfo] = useState<OfflineInfo | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [confirmDownload, setConfirmDownload] = useState(false);
  const [confirmRemove, setConfirmRemove] = useState(false);
  const [busy, setBusy] = useState<string | null>(null);
  const alive = useRef(true);
  useEffect(() => () => { alive.current = false; }, []);

  const refresh = useCallback(async () => {
    try {
      const next = await call(bridge().getOfflineInfo());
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

  const run = async (name: string, fn: () => Promise<OfflineInfo | null>) => {
    setBusy(name);
    setError(null);
    try {
      const next = await fn();
      if (alive.current && next) setInfo(next);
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
  const pct = size > 0 ? Math.min(100, Math.round(((model?.downloaded_bytes ?? 0) / size) * 100)) : 0;

  return (
    <Card>
      <div className="border-b border-line px-5 pt-4"><SectionTitle aside={<Badge tone="warn">New</Badge>}>Offline transcription</SectionTitle></div>
      {!info ? (
        <div className="p-5">{error ? <Banner tone="error" title={error} /> : <Spinner label="Checking" />}</div>
      ) : (
        <div className="space-y-4 px-5 py-4 text-[13px] text-ink-2">
          <p>
            Transcribe on this PC with a downloaded speech model: no audio or text is sent anywhere and no internet is needed while recording.
            You choose Online or Offline for each recording; Vinxa never switches between them on its own.
          </p>
          <div className="rounded-md border border-line bg-canvas px-3.5 py-3 text-[12.5px]">
            <p className="font-medium text-ink">What to expect offline</p>
            <ul className="mt-1 list-disc space-y-0.5 pl-5">
              <li>English only. Hindi and Hinglish need online mode.</li>
              <li>Captions appear about 1-2 seconds after each phrase ends. Accuracy is lower than online (about 5-11% of words wrong on clear English, more in noisy meetings).</li>
              <li>Notes are basic and made on this PC (key lines, decisions and tasks that are stated explicitly). They are not AI-written.</li>
              <li>It uses about 0.35 GB of memory and some CPU while recording.</li>
            </ul>
          </div>
          {!info.dependency_installed && (
            <Banner tone="warn" title="The optional offline component is not installed in this copy of Vinxa.">
              Online recording is not affected. {info.unavailable_reason}
            </Banner>
          )}
          {error && <Banner tone="error" title={error} onDismiss={() => setError(null)} />}
          <div className="divide-y divide-line rounded-md border border-line">
            <div className="flex flex-wrap items-center gap-3 px-3.5 py-3">
              <div className="min-w-0 flex-1">
                <p className="font-medium text-ink">Speech model</p>
                <p className="text-[12px] text-muted">
                  {installed ? `Installed and verified (${megabytes(size)})`
                    : state === "downloading" ? `Downloading… ${megabytes(model?.downloaded_bytes ?? 0)} of ${megabytes(size)}`
                    : state === "verifying" ? "Checking the download…"
                    : state === "error" ? "Download did not complete"
                    : `Not installed (${megabytes(size)})`}
                </p>
              </div>
              {installed && <Badge tone="ok" dot>Ready</Badge>}
              {!installed && !working && (
                <>
                  <Button size="sm" variant="primary" icon={<Download size={13} />} disabled={!model} onClick={() => setConfirmDownload(true)}>
                    {state === "error" ? "Retry download" : "Download"}
                  </Button>
                  <Button size="sm" icon={<FolderInput size={13} />} busy={busy === "import"}
                    onClick={() => void run("import", () => call(bridge().importOfflineModel()))}>Import from folder…</Button>
                </>
              )}
              {working && <Button size="sm" icon={<X size={13} />} busy={busy === "cancel"} onClick={() => void run("cancel", () => call(bridge().cancelOfflineModelDownload()))}>Cancel</Button>}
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
            {state === "error" && model?.error && <p role="alert" className="px-3.5 py-2 text-[12px] text-rec">{model.error}</p>}
          </div>
          {model && <p className="text-[12px] text-muted">{model.name} · {model.licence} · {model.attribution}</p>}
        </div>
      )}
      <Dialog open={confirmDownload} onClose={() => setConfirmDownload(false)} title="Download the offline speech model?"
        description="One-time download. Recording online works without it."
        footer={<>
          <Button onClick={() => setConfirmDownload(false)} data-autofocus>Cancel</Button>
          <Button variant="primary" icon={<Download size={14} />} onClick={() => { setConfirmDownload(false); void run("download", () => call(bridge().downloadOfflineModel(size))); }}>
            Download {megabytes(size)}
          </Button>
        </>}>
        {model && (
          <div className="space-y-2 text-[13px] text-ink-2">
            <p><strong className="font-semibold text-ink">{megabytes(size)}</strong> ({size.toLocaleString("en-US")} bytes) from {new URL(model.source_url).host} and github.com.</p>
            <p>It runs on this PC and uses no API credits. Every file is checked against a fixed size and checksum before it is used.</p>
            <p className="text-[12px] text-muted">{model.name}. {model.licence} licence. {model.attribution}</p>
          </div>
        )}
      </Dialog>
      <Dialog open={confirmRemove} onClose={() => setConfirmRemove(false)} title="Remove the offline model?"
        description="Offline recording will be unavailable until you download or import it again."
        footer={<>
          <Button onClick={() => setConfirmRemove(false)} data-autofocus>Cancel</Button>
          <Button variant="danger" onClick={() => { setConfirmRemove(false); void run("remove", () => call(bridge().removeOfflineModel())); }}>Remove model</Button>
        </>} />
    </Card>
  );
}
