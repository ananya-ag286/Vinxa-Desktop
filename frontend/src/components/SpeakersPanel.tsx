import { Check, GitMerge, Pencil, Undo2, X } from "lucide-react";
import { useCallback, useEffect, useRef, useState } from "react";
import type { NameSuggestion, Segment, SessionSpeaker, SpeakerList } from "../../../electron/shared/contract";
import { bridge, call, errorMessage } from "../lib/bridge";
import { speakerColor } from "../lib/speakers";
import { Badge, Banner, Button, Card, Dialog, IconButton, SectionTitle, Spinner, TextInput } from "./ui";

const cardId = (s: NameSuggestion) => JSON.stringify([s.segment_id, s.name_key, s.evidence?.revision]);
const shown = (s: SessionSpeaker) => s.display_name ?? s.label;
const mmss = (ms: number) => `${Math.floor(ms / 60000)}:${String(Math.floor(ms / 1000) % 60).padStart(2, "0")}`;

function Swatch({ speakerKey }: { speakerKey: string }) {
  const c = speakerColor(speakerKey, "light");
  return <span aria-hidden className="h-2.5 w-2.5 shrink-0 rounded-full border border-line" style={{ background: c ?? "var(--color-faint)" }} />;
}

/** Saved-session speaker management (experimental feature). Edits are saved immediately and can be undone. */
type PanelProps = {
  sessionId: string;
  onChanged: () => void;
  /** A transcript line the user wants to give to a different speaker. */
  reassign: Segment | null;
  onCloseReassign: () => void;
  /** Recording is still running: only names can change (no merging, no moving lines). */
  live?: boolean;
  /** Changes when names or suggestions changed elsewhere (live events), to reload. */
  refreshKey?: number;
};

export function SpeakersPanel(props: PanelProps) {
  // A different session can have the same speaker keys and evidence revisions.
  return <SessionSpeakers key={props.sessionId} {...props} />;
}

function SessionSpeakers({ sessionId, onChanged, reassign, onCloseReassign, live = false, refreshKey = 0 }: PanelProps) {
  const [list, setList] = useState<SpeakerList | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [busy, setBusy] = useState<string | null>(null);
  const [renaming, setRenaming] = useState<string | null>(null);
  const [name, setName] = useState("");
  const [mergeSource, setMergeSource] = useState<SessionSpeaker | null>(null);
  const [mergeTarget, setMergeTarget] = useState("");
  const [target, setTarget] = useState("");
  const [suggestions, setSuggestions] = useState<NameSuggestion[]>([]);
  const [editing, setEditing] = useState<string | null>(null);
  const [suggestedName, setSuggestedName] = useState("");

  const load = useCallback(async () => {
    try {
      setList(await call(bridge().listSessionSpeakers(sessionId)));
      setError(null);
    } catch (e) {
      setError(errorMessage(e));
    }
  }, [sessionId]);
  const suggestionRequest = useRef(0);
  const loadSuggestions = useCallback(async () => {
    const request = ++suggestionRequest.current;
    try {
      const { items } = await call(bridge().listSpeakerSuggestions(sessionId));
      if (request === suggestionRequest.current) setSuggestions(items);
    } catch {
      if (request === suggestionRequest.current) setSuggestions([]); // suggestions are optional; the speaker list still works
    }
  }, [sessionId]);
  useEffect(() => { void load(); void loadSuggestions(); }, [load, loadSuggestions, refreshKey]);
  useEffect(() => { if (reassign) setTarget(reassign.speaker_key ?? ""); }, [reassign]);

  const edit = async (what: string, fn: () => Promise<SpeakerList>): Promise<boolean> => {
    setBusy(what);
    setError(null);
    try {
      setList(await fn());
      onChanged();
      void loadSuggestions(); // assignments may have changed
      return true;
    } catch (e) {
      setError(errorMessage(e));
      return false;
    } finally {
      setBusy(null);
    }
  };

  // Meeting-window suggestions carry the key of the name that was shown; the backend refuses them if they changed or were withdrawn.
  const accept = (s: NameSuggestion, name?: string) => call(s.name_key ? bridge().acceptSpeakerSuggestion(sessionId, s.segment_id, name, s.name_key, s.evidence?.revision)
    : name ? bridge().acceptSpeakerSuggestion(sessionId, s.segment_id, name) : bridge().acceptSpeakerSuggestion(sessionId, s.segment_id));
  const dismiss = (s: NameSuggestion) => call(s.name_key ? bridge().dismissSpeakerSuggestion(sessionId, s.segment_id, s.name_key, s.evidence?.revision)
    : bridge().dismissSpeakerSuggestion(sessionId, s.segment_id));
  const respond = async (what: string, fn: () => Promise<{ items: NameSuggestion[] } | (SpeakerList & { suggestions: NameSuggestion[] })>) => {
    setBusy(what);
    setError(null);
    try {
      const request = ++suggestionRequest.current;
      const r = await fn();
      const newerRequest = request !== suggestionRequest.current;
      if (newerRequest) void loadSuggestions();
      if ("suggestions" in r) {
        setList({ items: r.items, undo: r.undo, summary: r.summary });
        if (!newerRequest) setSuggestions(r.suggestions);
        onChanged(); // names appear in the transcript and notes at once
      } else {
        if (!newerRequest) setSuggestions(r.items);
      }
      setEditing(null);
    } catch (e) {
      setError(errorMessage(e));
      setEditing(null);
      void loadSuggestions();   // a suggestion that was refused as stale is already gone or replaced: show what is current
    } finally {
      setBusy(null);
    }
  };
  const items = list?.items ?? [];
  const editable = items.filter((s) => s.editable);
  const submitRename = async (s: SessionSpeaker) => {
    if (await edit("rename", () => call(bridge().renameSpeaker(sessionId, s.speaker_key, name.trim() || null)))) setRenaming(null);
  };
  const mergeOptions = mergeSource ? editable.filter((s) => s.speaker_key !== mergeSource.speaker_key) : [];
  const mergeTo = mergeOptions.find((s) => s.speaker_key === mergeTarget) ?? mergeOptions[0] ?? null;

  return (
    <Card className="p-5">
      <SectionTitle aside={<Badge tone="warn">Experimental</Badge>}>Speakers</SectionTitle>
      {!list && !error && <Spinner label="Loading speakers" />}
      {error && <div className="mb-3"><Banner tone="error" title={error} onDismiss={() => setError(null)} /></div>}
      {list && items.length === 0 && <p className="text-[13px] text-muted">No speakers were identified in this session.</p>}
      <ul className="divide-y divide-line">
        {items.map((s) => (
          <li key={s.speaker_key} className="flex flex-wrap items-center gap-2 py-2 first:pt-0 last:pb-0">
            <Swatch speakerKey={s.speaker_key} />
            {renaming === s.speaker_key ? (
              <form className="flex min-w-0 flex-1 items-center gap-1.5" onSubmit={(e) => { e.preventDefault(); void submitRename(s); }}>
                <TextInput autoFocus aria-label={`Name for ${s.label}`} value={name} maxLength={60} placeholder={s.label}
                  onChange={(e) => setName(e.target.value)} onKeyDown={(e) => e.key === "Escape" && setRenaming(null)} className="h-8" />
                <IconButton label="Save name" type="submit" disabled={busy === "rename"}><Check size={14} /></IconButton>
                <IconButton label="Cancel rename" onClick={() => setRenaming(null)}><X size={14} /></IconButton>
              </form>
            ) : (
              <>
                <div className="min-w-0 flex-1">
                  <p className="truncate text-[13.5px] font-medium text-ink" title={shown(s)}>
                    {shown(s)}
                    {s.name_confirmed && s.display_name !== s.label && <span className="ml-1.5 text-[12px] font-normal text-muted">({s.label})</span>}
                  </p>
                  <p className="tnum text-[12px] text-muted">{s.segment_count} {s.segment_count === 1 ? "line" : "lines"} · {mmss(s.speech_ms)} of speech</p>
                </div>
                {s.editable && (
                  <>
                    <Button size="sm" icon={<Pencil size={12} />} aria-label={`Rename ${shown(s)}`} disabled={!!busy}
                      onClick={() => { setRenaming(s.speaker_key); setName(s.display_name ?? ""); }}>Rename</Button>
                    {!live && editable.length > 1 && (
                      <Button size="sm" icon={<GitMerge size={12} />} aria-label={`Merge ${shown(s)} into another speaker`} disabled={!!busy}
                        onClick={() => { setMergeSource(s); setMergeTarget(""); }}>Merge</Button>
                    )}
                  </>
                )}
              </>
            )}
          </li>
        ))}
      </ul>
      {suggestions.length > 0 && (
        <div className="mt-3 space-y-2 rounded-md border border-line bg-canvas p-3" aria-label="Name suggestions">
          <p className="text-[12.5px] font-medium text-ink">{suggestions.some((x) => x.source === "meeting_window") ? "Possible names" : "Possible names, from introductions in the transcript"}</p>
          {suggestions.map((s) => (
            <div key={cardId(s)} className="space-y-1.5 border-t border-line pt-2 first:border-t-0 first:pt-0">
              {s.status === "conflict" ? (
                <p className="text-[12.5px] text-ink-2">
                  Different names were heard for <strong className="font-semibold">{s.speaker}</strong> ({s.names.join(", ")}). No name is suggested; rename the speaker yourself if you know who it is.
                </p>
              ) : editing === cardId(s) ? (
                <form className="flex items-center gap-1.5" onSubmit={(e) => { e.preventDefault(); void respond("accept", () => accept(s, suggestedName.trim() || undefined)); }}>
                  <TextInput autoFocus aria-label={`Name for ${s.speaker}`} value={suggestedName} maxLength={60} className="h-8"
                    onChange={(e) => setSuggestedName(e.target.value)} onKeyDown={(e) => e.key === "Escape" && setEditing(null)} />
                  <Button size="sm" type="submit" variant="primary" busy={busy === "accept"}>Use name</Button>
                  <Button size="sm" type="button" onClick={() => setEditing(null)}>Cancel</Button>
                </form>
              ) : (
                <p className="text-[13px] text-ink"><strong className="font-semibold">{s.speaker}</strong> may be <strong className="font-semibold">{s.name}</strong></p>
              )}
              {s.source === "meeting_window" && <p className="text-[12px] text-muted">Seen repeatedly in the meeting window you chose{s.evidence?.units ? ` (${s.evidence.units} matching moments)` : ""}. Check it is the right person before you accept.</p>}<blockquote hidden={s.source === "meeting_window"} className="border-l-2 border-line pl-2 text-[12px] text-muted">“{s.phrase.length > 140 ? `${s.phrase.slice(0, 140)}…` : s.phrase}” <span className="tnum">({mmss(s.start_ms)})</span></blockquote>
              {editing !== cardId(s) && (
                <div className="flex flex-wrap gap-1.5">
                  {s.status === "suggested" && (
                    <>
                      <Button size="sm" variant="primary" icon={<Check size={12} />} disabled={!!busy} aria-label={`Accept ${s.name} for ${s.speaker}`}
                        onClick={() => void respond("accept", () => accept(s))}>Accept</Button>
                      <Button size="sm" icon={<Pencil size={12} />} disabled={!!busy} aria-label={`Edit the name suggested for ${s.speaker}`}
                        onClick={() => { setEditing(cardId(s)); setSuggestedName(s.name); }}>Edit</Button>
                    </>
                  )}
                  <Button size="sm" icon={<X size={12} />} disabled={!!busy} aria-label={`Dismiss the suggestion for ${s.speaker}`}
                    onClick={() => void respond("dismiss", () => dismiss(s))}>Dismiss</Button>
                </div>
              )}
            </div>
          ))}
          <p className="text-[11.5px] text-muted">{suggestions.some((x) => x.source === "meeting_window") ? "Suggestions come from what a speaker says about themselves or from repeated matching evidence in the meeting window you chose. Nothing is renamed until you accept." : "Suggestions come only from what a speaker says about themselves. Nothing is renamed until you accept."}</p>
        </div>
      )}
      <div className="mt-3 flex items-center gap-2">
        <Button size="sm" icon={<Undo2 size={12} />} disabled={!list?.undo.available || !!busy} busy={busy === "undo"}
          onClick={() => void edit("undo", () => call(bridge().undoSpeakerEdit(sessionId)))}>Undo last change</Button>
        {list?.undo.available && list.undo.summary && <span className="truncate text-[12px] text-muted">{list.undo.summary}</span>}
      </div>
      <p className="mt-3 text-[12px] text-muted">
        Speakers are labelled automatically and can be wrong. Use a name only for people you are sure about.{live ? "" : " Click a speaker name in the transcript to move that line to someone else."}
      </p>

      <Dialog open={!!mergeSource} onClose={() => setMergeSource(null)} title="Merge speakers?"
        description={mergeSource && mergeTo ? `All ${mergeSource.segment_count} lines from ${shown(mergeSource)} will move to ${shown(mergeTo)}. You can undo this.` : undefined}
        footer={<>
          <Button onClick={() => setMergeSource(null)} data-autofocus>Cancel</Button>
          <Button variant="primary" disabled={!mergeTo || !!busy} busy={busy === "merge"} onClick={async () => {
            if (mergeSource && mergeTo && await edit("merge", () => call(bridge().mergeSpeakers(sessionId, mergeSource.speaker_key, mergeTo.speaker_key)))) {
              setMergeSource(null);
            }
          }}>Merge</Button>
        </>}>
        <label className="block text-[13px] text-ink-2">
          <span className="mb-1 block font-medium text-ink">Merge into</span>
          <select aria-label="Merge into" className="h-9 w-full rounded-md border border-line bg-surface px-2 text-[13px]"
            value={mergeTo?.speaker_key ?? ""} onChange={(e) => setMergeTarget(e.target.value)}>
            {mergeOptions.map((s) => <option key={s.speaker_key} value={s.speaker_key}>{shown(s)}</option>)}
          </select>
        </label>
      </Dialog>

      <Dialog open={!!reassign} onClose={onCloseReassign} title="Who said this?"
        description={reassign ? `“${reassign.text.length > 120 ? `${reassign.text.slice(0, 120)}…` : reassign.text}”` : undefined}
        footer={<>
          <Button onClick={onCloseReassign} data-autofocus>Cancel</Button>
          <Button variant="primary" disabled={!target || target === reassign?.speaker_key || !!busy} busy={busy === "reassign"} onClick={async () => {
            if (reassign && await edit("reassign", () => call(bridge().reassignSegment(sessionId, reassign.id, target)))) onCloseReassign();
          }}>Move this line</Button>
        </>}>
        <fieldset className="space-y-1.5 text-[13px]">
          <legend className="sr-only">Speaker for this line</legend>
          {editable.map((s) => (
            <label key={s.speaker_key} className="flex cursor-pointer items-center gap-2">
              <input type="radio" name="reassign" checked={target === s.speaker_key} onChange={() => setTarget(s.speaker_key)} />
              <Swatch speakerKey={s.speaker_key} /> <span>{shown(s)}</span>
            </label>
          ))}
          <label className="flex cursor-pointer items-center gap-2">
            <input type="radio" name="reassign" checked={target === "new"} onChange={() => setTarget("new")} /> <span>A new speaker</span>
          </label>
          <label className="flex cursor-pointer items-center gap-2">
            <input type="radio" name="reassign" checked={target === "unknown"} onChange={() => setTarget("unknown")} /> <span>Unknown Speaker</span>
          </label>
        </fieldset>
      </Dialog>
    </Card>
  );
}
