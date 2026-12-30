import { RefreshCw } from "lucide-react";
import { useCallback, useEffect, useState } from "react";
import type { MeetingWindow } from "../../../electron/shared/contract";
import { bridge, call, errorMessage } from "../lib/bridge";
import { Button } from "./ui";

/**
 * Separate, optional consent for reading participant names from ONE meeting window you choose (Phase 3.1).
 * Offered only when a meeting-window reader exists and speaker identification is ticked for this recording. Starts unticked
 * every time and is never remembered. Window titles are listed only after the box is ticked, are never stored, and are
 * discarded when the dialog closes.
 */
export function NameConsentOption({ checked, onChange, window: chosen, onWindow, speakerTicked, compact = false }: {
  checked: boolean; onChange: (v: boolean) => void; window: MeetingWindow | null; onWindow: (w: MeetingWindow | null) => void;
  speakerTicked: boolean; compact?: boolean;
}) {
  const [windows, setWindows] = useState<MeetingWindow[] | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);

  const load = useCallback(async () => {
    setBusy(true);
    setError(null);
    try {
      setWindows(await call(bridge().listMeetingWindows()));
    } catch (e) {
      setError(errorMessage(e));
    } finally {
      setBusy(false);
    }
  }, []);
  useEffect(() => {
    if (checked) void load();
    else { setWindows(null); onWindow(null); }   // nothing listed, nothing kept while unticked
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [checked, load]);
  useEffect(() => { if (!speakerTicked && checked) onChange(false); }, [speakerTicked, checked, onChange]);

  const small = compact ? "text-[11.5px] leading-[1.4]" : "text-[12px]";
  return (
    <div className="rounded-md border border-line bg-canvas px-2.5 py-2" data-testid="name-consent">
      <label className={`flex items-start gap-2 text-ink ${speakerTicked ? "cursor-pointer" : "cursor-not-allowed opacity-70"}`}>
        <input type="checkbox" className="mt-0.5 h-4 w-4 shrink-0 accent-[var(--color-accent)]" checked={checked} disabled={!speakerTicked}
          onChange={(e) => onChange(e.target.checked)} />
        <span className={compact ? "text-[12.5px] font-medium" : "text-[13px] font-medium"}>
          Also suggest speaker names from my meeting window <span className="font-normal text-muted">(experimental)</span>
        </span>
      </label>
      {!speakerTicked && <p className={`mt-1 pl-6 text-muted ${small}`}>Needs “tell remote speakers apart” above.</p>}
      <ul className={`mt-1 list-disc space-y-0.5 pl-9 text-muted ${small}`}>
        <li>Reads participant names and captions from <strong className="font-semibold text-ink-2">the one window you choose</strong>, on this PC. Your whole screen is never watched.</li>
        <li>Nothing is sent anywhere and no screenshots are kept. A name is only <strong className="font-semibold text-ink-2">suggested</strong> after repeated, matching evidence; you accept, edit or dismiss it.</li>
        <li>Turn on captions in the meeting app yourself. A badge stays visible while reading, and you can stop or withdraw at any time.</li>
      </ul>
      {checked && (
        <div className="mt-2 space-y-1.5 pl-6">
          <div className="flex items-center gap-1.5">
            <select aria-label="Meeting window" className="h-8 min-w-0 flex-1 rounded-md border border-line bg-surface px-2 text-[12.5px]"
              value={chosen?.id ?? ""} onChange={(e) => onWindow(windows?.find((w) => w.id === e.target.value) ?? null)}>
              <option value="">{busy ? "Looking for windows…" : "Choose the meeting window…"}</option>
              {(windows ?? []).map((w) => <option key={w.id} value={w.id}>{w.title}</option>)}
            </select>
            <Button size="sm" icon={<RefreshCw size={12} />} aria-label="Refresh window list" onClick={() => void load()} disabled={busy}>Refresh</Button>
          </div>
          {error && <p role="alert" className="text-[12px] font-medium text-rec">{error}</p>}
          {windows && windows.length === 0 && !busy && <p className={`text-muted ${small}`}>No other windows were found. Open your meeting, then press Refresh.</p>}
          {!chosen && <p className={`text-muted ${small}`}>Choose a window to start. Without one, name detection stays off.</p>}
        </div>
      )}
    </div>
  );
}
