/**
 * Extra, per-recording consent for the experimental speaker identification feature. It is offered only when
 * the feature is installed and enabled in Settings, starts unticked every time, and is never remembered.
 * Leaving it unticked simply gives an ordinary recording (You / Remote).
 */
export function SpeakerConsentOption({ checked, onChange, compact = false }: {
  checked: boolean; onChange: (v: boolean) => void; compact?: boolean;
}) {
  return (
    <div className="rounded-md border border-line bg-canvas px-2.5 py-2" data-testid="speaker-consent">
      <label className="flex cursor-pointer items-start gap-2 text-ink">
        <input type="checkbox" className="mt-0.5 h-4 w-4 shrink-0 accent-[var(--color-accent)]" checked={checked}
          onChange={(e) => onChange(e.target.checked)} />
        <span className={compact ? "text-[12.5px] font-medium" : "text-[13px] font-medium"}>
          Also tell remote speakers apart <span className="font-normal text-muted">(experimental)</span>
        </span>
      </label>
      <ul className={`mt-1 list-disc space-y-0.5 pl-9 text-muted ${compact ? "text-[11.5px] leading-[1.4]" : "text-[12px]"}`}>
        <li>Voice characteristics are analysed <strong className="font-semibold text-ink-2">temporarily on this PC</strong>. They are kept only for this recording, never saved, and never used to recognise anyone in other meetings.</li>
        <li>Transcription still uses the online speech service. It may be inaccurate and mix up voices. Participants must be told.</li>
      </ul>
    </div>
  );
}
