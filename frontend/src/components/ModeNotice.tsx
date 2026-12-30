import { useEffect, useState } from "react";
import type { Mode, ModeRecommendation, Readiness } from "../../../electron/shared/contract";
import { bridge, call } from "../lib/bridge";
import { Banner, Button } from "./ui";

/**
 * Explains the selected recording mode before recording starts.
 * - A saved Offline preference that cannot run stays selected and is explained. It never switches to Online by itself.
 * - An optional suggestion (setting "mode_recommendation") is advice only: it changes nothing until "Use suggestion" is pressed.
 */
export function ModeNotice({ mode, readiness, suggest, onUse, disabled = false }: {
  mode: Mode; readiness: Readiness | null; suggest: boolean; onUse: (m: Mode) => void; disabled?: boolean;
}) {
  const [rec, setRec] = useState<ModeRecommendation | null>(null);
  useEffect(() => {
    let live = true;
    if (!suggest) { setRec(null); return; }
    call(bridge().getModeRecommendation()).then((r) => { if (live) setRec(r); }).catch(() => { if (live) setRec(null); });
    return () => { live = false; };
  }, [suggest, readiness?.online_ready, readiness?.offline_ready]);

  const offlineBlocked = mode === "offline" && readiness && !readiness.offline_ready;
  const showRec = !!rec?.enabled && rec.recommended && rec.recommended !== mode;
  if (!offlineBlocked && !showRec) return null;
  return (
    <div className="space-y-2">
      {offlineBlocked && (
        <Banner tone="warn" title="Offline mode is selected but not available">
          {readiness?.offline_unavailable_reason?.message ?? "Set up the offline model in Settings."} Recording will not switch to Online by itself. Choose Online yourself, or set up Offline in Settings.
        </Banner>
      )}
      {showRec && rec?.recommended && (
        <Banner tone="info" title={`Suggestion: ${rec.recommended === "offline" ? "Offline" : "Online"}`}
          action={<Button size="sm" disabled={disabled || (rec.recommended === "offline" && !readiness?.offline_ready) || (rec.recommended === "online" && !readiness?.online_ready)}
            onClick={() => onUse(rec.recommended as Mode)}>Use suggestion</Button>}>
          {rec.reason} Nothing changes until you press the button, and you will still be asked for consent for the mode you pick.
        </Banner>
      )}
    </div>
  );
}
