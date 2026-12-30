import { Mic, Volume2 } from "lucide-react";
import { useEffect, useState } from "react";
import { LANGUAGE_LABELS, type Language, type MeetingWindow, type Mode } from "../../../electron/shared/contract";
import { NameConsentOption } from "./NameConsentOption";
import { SpeakerConsentOption } from "./SpeakerConsentOption";
import { Button, Dialog } from "./ui";

export interface ConsentDetails {
  micName: string;
  systemName: string;
  language: Language;
  sttProvider: string;
  notesProvider: string | null;
  /** The experimental speaker option is enabled in Settings and may be offered. */
  speakerOffered?: boolean;
  /** A meeting-window reader exists, so the separate name-detection consent may be offered (needs the speaker option). */
  nameOffered?: boolean;
  /** Offline: local transcription, no audio or text leaves this PC. */
  mode?: Mode;
}

/** Recording consent. Cancel has initial focus; Start stays disabled until the checkbox is ticked. */
export function ConsentDialog({ open, details, busy, error, onCancel, onConfirm }: {
  open: boolean; details: ConsentDetails; busy: boolean; error: string | null; onCancel: () => void; onConfirm: (speakerSeparation: boolean, nameWindow?: MeetingWindow | null) => void;
}) {
  const [agreed, setAgreed] = useState(false);
  const [speakerAgreed, setSpeakerAgreed] = useState(false);
  const [nameAgreed, setNameAgreed] = useState(false);
  const [nameWindow, setNameWindow] = useState<MeetingWindow | null>(null);
  useEffect(() => {
    if (open) { setAgreed(false); setSpeakerAgreed(false); setNameAgreed(false); setNameWindow(null); } // fresh confirmation every time; never remembered
  }, [open]);
  const offered = details.speakerOffered === true;
  const namesOn = offered && speakerAgreed && details.nameOffered === true && nameAgreed;

  return (
    <Dialog
      open={open}
      onClose={() => !busy && onCancel()}
      title="Start recording?"
      width={520}
      description="Everyone in this conversation should know it is being recorded and agree to it."
      footer={
        <>
          <Button onClick={onCancel} disabled={busy} data-autofocus>Cancel</Button>
          <Button variant="record" onClick={() => (namesOn && nameWindow ? onConfirm(offered && speakerAgreed, nameWindow) : onConfirm(offered && speakerAgreed))} disabled={!agreed || (namesOn && !nameWindow)} busy={busy}>Start recording</Button>
        </>
      }
    >
      <div className="space-y-3 text-[13px] text-ink-2">
        <div className="divide-y divide-line rounded-md border border-line">
          <div className="flex items-center gap-2.5 px-3 py-2">
            <Mic size={15} className="text-muted" aria-hidden />
            <span className="text-muted">Microphone</span>
            <span className="ml-auto truncate font-medium text-ink" title={details.micName}>{details.micName}</span>
          </div>
          <div className="flex items-center gap-2.5 px-3 py-2">
            <Volume2 size={15} className="text-muted" aria-hidden />
            <span className="text-muted">Computer audio</span>
            <span className="ml-auto truncate font-medium text-ink" title={details.systemName}>{details.systemName}</span>
          </div>
        </div>
        <ul className="list-disc space-y-1 pl-5">
          <li>Vinxa captures your microphone and <strong className="font-semibold text-ink">all sound played on this output</strong>, including notifications and other apps.</li>
          {details.mode === "offline" ? (
            <li><strong className="font-semibold text-ink">Offline mode:</strong> speech is transcribed on this PC by a downloaded model. No audio or text is sent to any service and no internet is used while recording. English only. Notes are basic and made on this PC. Saved on this PC.</li>
          ) : (
            <li>Live audio is sent to <strong className="font-semibold text-ink">{details.sttProvider}</strong> for {LANGUAGE_LABELS[details.language]} transcription.</li>
          )}
          {details.mode === "offline" ? null : details.notesProvider ? (
            <li>When you stop, the transcript text is sent to <strong className="font-semibold text-ink">{details.notesProvider}</strong> to write notes.</li>
          ) : (
            <li>Meeting notes are not configured, so the transcript stays on this PC.</li>
          )}
          <li>{details.mode === "offline" ? "Sessions are saved on this PC only." : "Sessions are saved on this PC. Providers may keep data under their own policies."}</li>
        </ul>
        {offered && <SpeakerConsentOption checked={speakerAgreed} onChange={setSpeakerAgreed} />}
        {offered && details.nameOffered === true && (
          <NameConsentOption checked={nameAgreed} onChange={setNameAgreed} window={nameWindow} onWindow={setNameWindow} speakerTicked={speakerAgreed} />
        )}
        <label className="flex cursor-pointer items-start gap-2.5 rounded-md border border-line bg-canvas px-3 py-2.5">
          <input type="checkbox" className="mt-0.5 h-4 w-4 accent-[var(--color-accent)]" checked={agreed}
            onChange={(e) => setAgreed(e.target.checked)} />
          <span className="text-ink">I have told everyone in this conversation and have their permission to record and process it as described.</span>
        </label>
        {error && <p role="alert" className="text-[13px] font-medium text-rec">{error}</p>}
      </div>
    </Dialog>
  );
}
