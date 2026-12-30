import { Eye, EyeOff, ShieldOff, Square } from "lucide-react";
import { useState } from "react";
import type { NamesStatus } from "../../../electron/shared/contract";
import { bridge, call, errorMessage } from "../lib/bridge";
import { cx } from "./ui";

const READING = ["starting", "active", "suspended"];

/**
 * The persistent indicator for the optional meeting-name reader. It is shown for as long as the reader is running (or paused by
 * a window change) and it has two independent controls: Stop (stop reading, keep suggestions found so far) and Withdraw
 * (stop reading and discard everything that was not accepted). It states what is read in words, not just a colour.
 */
export function NamesIndicator({ names, compact = false, dark = false }: { names: NamesStatus | null; compact?: boolean; dark?: boolean }) {
  const [busy, setBusy] = useState<string | null>(null);
  const [error, setError] = useState<string | null>(null);
  if (!names || names.state === "off") return null;
  const reading = READING.includes(names.state);
  const run = async (what: "stop" | "revoke") => {
    setBusy(what);
    setError(null);
    try {
      await call(what === "stop" ? bridge().stopNames() : bridge().revokeNames());
    } catch (e) {
      setError(errorMessage(e));
    } finally {
      setBusy(null);
    }
  };
  const title = names.window_title || "the chosen window";
  const base = dark ? "border-night-line bg-[#26262c] text-[#e4e4e8]" : "border-accent-line bg-accent-soft text-ink";
  const btn = cx("inline-flex h-6 items-center gap-1 rounded-sm border px-1.5 text-[11.5px] font-medium hover:underline disabled:opacity-50",
    dark ? "border-night-line text-[#e4e4e8]" : "border-line bg-surface text-ink-2");
  if (!reading) {
    if (names.state === "revoked" && compact) return null;
    return (
      <p role="status" className={cx("flex items-center gap-1.5 text-[12px]", dark ? "text-[#a1a1a8]" : "text-muted")}>
        <EyeOff size={13} aria-hidden /> {names.message || "Name detection ended."}
      </p>
    );
  }
  return (
    <div role="status" aria-live="polite" data-testid="names-indicator"
      className={cx("flex flex-wrap items-center gap-x-2 gap-y-1 rounded-md border px-2 py-1", base, compact && "text-[11.5px]")}>
      <Eye size={13} aria-hidden className="shrink-0" />
      <span className="min-w-0 truncate font-medium" title={title}>
        {names.state === "suspended" ? "Reading names is paused" : "Reading names from"}: {names.state === "suspended" ? (names.message || title) : <q>{title}</q>}
      </span>
      <span className="ml-auto flex items-center gap-1">
        <button type="button" className={btn} disabled={!!busy} onClick={() => void run("stop")} aria-label="Stop reading names">
          <Square size={11} aria-hidden /> Stop
        </button>
        <button type="button" className={btn} disabled={!!busy} onClick={() => void run("revoke")}
          aria-label="Withdraw consent and discard what was read" title="Stops reading and discards all evidence and suggestions you have not accepted">
          <ShieldOff size={11} aria-hidden /> Withdraw
        </button>
      </span>
      {!!names.withheld && (
        <span className="w-full text-[11.5px] opacity-80" data-testid="names-withheld">
          {names.withheld} {names.withheld === 1 ? "name is" : "names are"} held back: the meeting window cannot confirm that nobody else shares {names.withheld === 1 ? "it" : "them"}.
        </span>
      )}
      {!!names.withdrawn && (
        <span className="w-full text-[11.5px] opacity-80" data-testid="names-withdrawn">
          {names.withdrawn} {names.withdrawn === 1 ? "suggestion was" : "suggestions were"} withdrawn because newer evidence disagreed.
        </span>
      )}
      {error && <span role="alert" className="w-full text-[11.5px] font-medium text-rec">{error}</span>}
    </div>
  );
}
