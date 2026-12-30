import { ArrowLeft, Check, CheckSquare, Download, FileText, Lightbulb, ListChecks, Pencil, RotateCcw, Trash2, X } from "lucide-react";
import { useCallback, useEffect, useState } from "react";
import { LANGUAGE_LABELS, type ActionItem, type Language, type Notes, type Segment, type Session } from "../../../electron/shared/contract";
import { ModeBadge, NotesStatusBadge, SessionStatusBadge } from "../components/status";
import { SpeakersPanel } from "../components/SpeakersPanel";
import { speakerColor } from "../lib/speakers";
import { TranscriptLine } from "../components/Transcript";
import { Badge, Banner, Button, Card, Dialog, EmptyState, IconButton, SectionTitle, Spinner, TextInput } from "../components/ui";
import { bridge, call, errorMessage } from "../lib/bridge";
import { dateTime, duration } from "../lib/format";
import { hasSpeakerData } from "../lib/speakers";
import { useLive } from "../state/LiveProvider";

export function SessionPage({ id, back }: { id: string; back: () => void }) {
  const { subscribe } = useLive();
  const [session, setSession] = useState<Session | null>(null);
  const [notes, setNotes] = useState<Notes | null>(null);
  const [segments, setSegments] = useState<Segment[] | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [gone, setGone] = useState(false);
  const [toast, setToast] = useState<{ tone: "ok" | "error"; text: string } | null>(null);
  const [busy, setBusy] = useState<string | null>(null);
  const [confirmDelete, setConfirmDelete] = useState(false);
  const [highlight, setHighlight] = useState<string | null>(null);
  const [reassign, setReassign] = useState<Segment | null>(null);

  const load = useCallback(async () => {
    try {
      const [detail, segs] = await Promise.all([call(bridge().getSession(id)), call(bridge().listSegments(id))]);
      setSession(detail.session);
      setNotes(detail.notes);
      setSegments(segs.items);
      setError(null);
    } catch (e) {
      const msg = errorMessage(e);
      if (msg.toLowerCase().includes("not found")) setGone(true);
      else setError(msg);
    }
  }, [id]);

  useEffect(() => { void load(); }, [load]);
  useEffect(() => subscribe((msg) => {
    if (msg.kind !== "event" || msg.event.session_id !== id) return;
    if (msg.event.type === "session.updated") void load();
    if (msg.event.type === "session.deleted") setGone(true);
  }), [subscribe, id, load]);

  const jumpTo = (segId: string) => {
    document.getElementById(`seg-${segId}`)?.scrollIntoView({ behavior: "smooth", block: "center" });
    setHighlight(segId);
    setTimeout(() => setHighlight((h) => (h === segId ? null : h)), 1800);
  };

  const act = async (name: string, fn: () => Promise<void>) => {
    setBusy(name);
    try {
      await fn();
    } catch (e) {
      setToast({ tone: "error", text: errorMessage(e) });
    } finally {
      setBusy(null);
    }
  };

  if (gone) {
    return (
      <div className="mx-auto max-w-[960px] px-8 py-7">
        <Card><EmptyState icon={<Trash2 size={18} />} title="This session no longer exists" action={<Button onClick={back}>Back to library</Button>}>
          It was deleted from this PC.
        </EmptyState></Card>
      </div>
    );
  }
  if (!session || !segments) {
    return (
      <div className="mx-auto max-w-[960px] px-8 py-7">
        {error ? <Banner tone="error" title="This session could not be loaded." action={<Button size="sm" onClick={load}>Retry</Button>}>{error}</Banner>
          : <Spinner label="Loading session" />}
      </div>
    );
  }

  const notesBusy = session.notes_status === "pending" || session.notes_status === "generating";
  return (
    <div className="mx-auto max-w-[1080px] px-8 py-6">
      <button type="button" onClick={back} className="mb-3 inline-flex items-center gap-1.5 rounded-md text-[13px] text-muted hover:text-ink">
        <ArrowLeft size={14} aria-hidden /> Library
      </button>
      <header className="mb-5 flex items-start justify-between gap-6">
        <div className="min-w-0 flex-1">
          <TitleEditor session={session} onSaved={setSession} onError={(t) => setToast({ tone: "error", text: t })} />
          <p className="mt-1 flex flex-wrap items-center gap-x-2 gap-y-1 text-[13px] text-muted">
            <span>{dateTime(session.created_at)}</span><span aria-hidden>·</span>
            <span className="tnum">{duration(session.active_duration_ms)}</span><span aria-hidden>·</span>
            <span>{LANGUAGE_LABELS[session.language as Language] ?? session.language}</span><span aria-hidden>·</span>
            <span>{session.stt_provider}</span>
            <ModeBadge mode={session.mode} /><SessionStatusBadge status={session.status} />
          </p>
        </div>
        <div className="flex shrink-0 gap-2">
          <Button icon={<Download size={14} />} busy={busy === "export"} onClick={() => act("export", async () => {
            const r = await call(bridge().exportMarkdown(id));
            if (r.saved) setToast({ tone: "ok", text: "Markdown file saved." });
          })}>Export Markdown</Button>
          <Button variant="danger" icon={<Trash2 size={14} />} disabled={notesBusy}
            title={notesBusy ? "Wait for notes to finish" : undefined} onClick={() => setConfirmDelete(true)}>Delete</Button>
        </div>
      </header>

      {toast && <div className="mb-4"><Banner tone={toast.tone} title={toast.text} onDismiss={() => setToast(null)} /></div>}
      {session.status === "partial" && (
        <div className="mb-4"><Banner tone="warn" title="This recording ended early.">{session.partial_reason} Everything captured before that point was saved.</Banner></div>
      )}

      <div className="grid grid-cols-[minmax(0,1fr)_minmax(0,1.15fr)] gap-5">
        <div className="space-y-5">
          {hasSpeakerData(segments) && (
            <SpeakersPanel sessionId={id} onChanged={() => void load()} reassign={reassign} onCloseReassign={() => setReassign(null)} />
          )}
          <NotesPanel session={session} notes={notes} jumpTo={jumpTo} busy={busy === "retry"}
            retry={() => act("retry", async () => { await call(bridge().retryNotes(id)); await load(); })}
            regenerate={() => act("regenerate", async () => { await call(bridge().regenerateNotes(id)); await load(); })}
            regenerating={busy === "regenerate"} />
        </div>
        <Card className="flex max-h-[calc(100vh-200px)] flex-col">
          <div className="flex items-center justify-between border-b border-line px-5 py-3">
            <SectionTitle>Transcript</SectionTitle>
            <span className="text-[12px] text-muted">{segments.length} lines</span>
          </div>
          <div className="selectable flex-1 space-y-3 overflow-y-auto px-5 py-4">
            {segments.length === 0 ? (
              <EmptyState icon={<FileText size={18} />} title="No speech was transcribed">Nothing was said while this session was recording.</EmptyState>
            ) : segments.map((s) => <TranscriptLine key={s.id} segment={s} highlighted={highlight === s.id}
              onChangeSpeaker={session.status === "recording" || session.status === "paused" ? undefined : setReassign} />)}
          </div>
        </Card>
      </div>

      <Dialog open={confirmDelete} onClose={() => setConfirmDelete(false)} title="Delete this session permanently?"
        description={<>
          <p>The transcript, notes and search index for “{session.title}” will be removed from this PC. This cannot be undone.</p>
          <p className="mt-2 text-muted">Files you exported and data already held by online providers are not affected.</p>
        </>}
        footer={<>
          <Button onClick={() => setConfirmDelete(false)} data-autofocus>Cancel</Button>
          <Button variant="record" busy={busy === "delete"} onClick={() => act("delete", async () => {
            await call(bridge().deleteSession(id));
            setConfirmDelete(false);
            back();
          })}>Delete permanently</Button>
        </>} />
    </div>
  );
}

function TitleEditor({ session, onSaved, onError }: { session: Session; onSaved: (s: Session) => void; onError: (t: string) => void }) {
  const [editing, setEditing] = useState(false);
  const [value, setValue] = useState(session.title);
  const [saving, setSaving] = useState(false);
  const save = async () => {
    const t = value.trim();
    if (!t || t === session.title) return setEditing(false);
    setSaving(true);
    try {
      onSaved(await call(bridge().renameSession(session.id, t)));
      setEditing(false);
    } catch (e) {
      onError(errorMessage(e));
    } finally {
      setSaving(false);
    }
  };
  if (!editing) {
    return (
      <div className="group flex items-center gap-1.5">
        <h1 className="truncate font-display text-[22px] font-semibold tracking-[-0.01em]">{session.title}</h1>
        <IconButton label="Rename" className="opacity-0 group-hover:opacity-100 focus-visible:opacity-100" onClick={() => { setValue(session.title); setEditing(true); }}>
          <Pencil size={14} />
        </IconButton>
      </div>
    );
  }
  return (
    <form className="flex max-w-xl items-center gap-1.5" onSubmit={(e) => { e.preventDefault(); void save(); }}>
      <TextInput autoFocus aria-label="Session title" value={value} maxLength={120} onChange={(e) => setValue(e.target.value)}
        onKeyDown={(e) => e.key === "Escape" && setEditing(false)} className="h-9 text-[15px] font-semibold" />
      <IconButton label="Save title" type="submit" disabled={saving}><Check size={15} /></IconButton>
      <IconButton label="Cancel" onClick={() => setEditing(false)}><X size={15} /></IconButton>
    </form>
  );
}

function Evidence({ ids, jumpTo }: { ids: string[]; jumpTo: (id: string) => void }) {
  if (!ids.length) return null;
  return (
    <button type="button" onClick={() => jumpTo(ids[0]!)}
      className="ml-1.5 rounded-sm px-1 text-[11.5px] font-medium text-accent hover:bg-accent-soft"
      title="Show in transcript">source</button>
  );
}

function OwnerBadge({ a }: { a: ActionItem }) {
  // Uncertain ownership is never shown as fact (the words carry the meaning; colour is only a hint).
  if (a.owner_status === "needs_confirmation") {
    return <><Badge tone="warn">Needs confirmation</Badge>{a.owner && <span className="text-[12px] text-muted">possibly {a.owner}</span>}</>;
  }
  if (a.owner_status === "named") return <><Badge tone="accent">{a.owner}</Badge><span className="text-[12px] text-muted">named in the conversation</span></>;
  if (a.owner && a.owner_status !== "unassigned") return <Badge tone="accent">{a.owner}</Badge>;
  return <Badge>Unassigned</Badge>;
}
function NotesPanel({ session, notes, jumpTo, retry, busy, regenerate, regenerating }: {
  session: Session; notes: Notes | null; jumpTo: (id: string) => void; retry: () => void; busy: boolean;
  regenerate: () => void; regenerating: boolean;
}) {
  const [confirmRegen, setConfirmRegen] = useState(false);
  const offlineSession = session.mode === "offline";
  const status = session.notes_status;
  if (status === "pending" || status === "generating") {
    return (
      <Card className="p-5">
        <SectionTitle aside={<NotesStatusBadge status={status} />}>Notes</SectionTitle>
        <Spinner label={`Writing summary, decisions and action items with ${session.notes_provider ?? "the notes provider"}…`} />
        <p className="mt-2 text-[12.5px] text-muted">The transcript is already saved.</p>
      </Card>
    );
  }
  if (!notes) {
    return (
      <Card className="p-5">
        <SectionTitle aside={<NotesStatusBadge status={status} />}>Notes</SectionTitle>
        {status === "failed" ? (
          <Banner tone="error" title="Notes could not be generated." action={<Button size="sm" icon={<RotateCcw size={13} />} onClick={retry} busy={busy}>Try again</Button>}>
            {session.notes_error ?? "The notes provider did not respond."} The transcript is safe.
          </Banner>
        ) : (
          <p className="text-[13px] text-muted">{session.notes_error ?? "Notes are not available for this session."}</p>
        )}
        {status === "unavailable" && session.segment_count > 0 && (
          <Button className="mt-3" size="sm" icon={<RotateCcw size={13} />} onClick={retry} busy={busy}>Generate notes</Button>
        )}
      </Card>
    );
  }
  return (
    <>
      {notes.review_reason && (
        <Banner tone="warn" title="These notes may be out of date." action={
          <Button size="sm" icon={<RotateCcw size={13} />} busy={regenerating} onClick={() => setConfirmRegen(true)}>Regenerate notes</Button>}>
          {notes.review_reason} Owners and speaker names shown below follow the current speakers, but who said what may have changed.
        </Banner>
      )}
      <Dialog open={confirmRegen} onClose={() => setConfirmRegen(false)} title="Regenerate the notes?"
        description={offlineSession
          ? "The basic notes will be rebuilt on this PC from the saved transcript. Nothing is sent anywhere and no credits are used. They are made by simple rules, not AI."
          : `The transcript text will be sent to ${session.notes_provider ?? "the notes provider"} again, which uses API credits. The current notes stay until the new ones are ready.`}
        footer={<>
          <Button onClick={() => setConfirmRegen(false)} data-autofocus>Cancel</Button>
          <Button variant="primary" onClick={() => { setConfirmRegen(false); regenerate(); }}>{offlineSession ? "Regenerate on this PC" : "Send and regenerate"}</Button>
        </>} />
      <Card className="p-5">
        <SectionTitle aside={<span className="text-[11.5px] text-faint">{notes.provider}</span>}>Summary</SectionTitle>
        {notes.summary.length ? (
          <ul className="space-y-2">
            {notes.summary.map((s, i) => (
              <li key={i} className="flex gap-2.5 text-[14px] leading-[1.55] text-ink">
                <span className="mt-[9px] h-1 w-1 shrink-0 rounded-full bg-faint" aria-hidden />
                <span className="selectable">{s.text}<Evidence ids={s.evidence_segment_ids} jumpTo={jumpTo} /></span>
              </li>
            ))}
          </ul>
        ) : <p className="text-[13px] text-muted">No summary.</p>}
      </Card>
      {!!notes.speaker_contributions?.length && (
        <Card className="p-5">
          <SectionTitle aside={<Badge tone="warn">Experimental</Badge>}>By speaker</SectionTitle>
          <ul className="space-y-2.5">
            {notes.speaker_contributions.map((c, i) => (
              <li key={i} className="text-[14px] leading-[1.55] text-ink">
                <span className="mr-2 inline-flex items-center gap-1.5 text-[12.5px] font-semibold" style={{ color: speakerColor(c.speaker_key, "light") }}>
                  <span aria-hidden className="h-2 w-2 rounded-full border border-line" style={{ background: speakerColor(c.speaker_key, "light") ?? "var(--color-faint)" }} />{c.speaker}
                </span>
                <span className="selectable">{c.text}<Evidence ids={c.evidence_segment_ids} jumpTo={jumpTo} /></span>
              </li>
            ))}
          </ul>
        </Card>
      )}
      <Card className="p-5">
        <SectionTitle>Decisions</SectionTitle>
        {notes.decisions.length ? (
          <ul className="space-y-2">
            {notes.decisions.map((d, i) => (
              <li key={i} className="flex gap-2.5 text-[14px] leading-[1.55]">
                <Lightbulb size={15} className="mt-[3px] shrink-0 text-accent" aria-hidden />
                <span className="selectable">{d.text}{!!d.speakers?.length && <span className="ml-1.5 text-[12px] text-muted">({d.speakers.join(", ")})</span>}<Evidence ids={d.evidence_segment_ids} jumpTo={jumpTo} /></span>
              </li>
            ))}
          </ul>
        ) : <p className="text-[13px] text-muted">No explicit decisions were made.</p>}
      </Card>
      <Card className="p-5">
        <SectionTitle aside={<ListChecks size={14} className="text-faint" aria-hidden />}>Action items</SectionTitle>
        {notes.action_items.length ? (
          <ul className="divide-y divide-line">
            {notes.action_items.map((a, i) => (
              <li key={i} className="flex items-start gap-2.5 py-2.5 first:pt-0 last:pb-0">
                <CheckSquare size={15} className="mt-[3px] shrink-0 text-faint" aria-hidden />
                <div className="min-w-0 flex-1">
                  <p className="selectable text-[14px] leading-[1.5] text-ink">{a.task}<Evidence ids={a.evidence_segment_ids} jumpTo={jumpTo} /></p>
                  <div className="mt-1 flex flex-wrap items-center gap-1.5">
                    <OwnerBadge a={a} />
                    {a.due_date_text && <Badge tone="neutral">Due {a.due_date_text}</Badge>}
                  </div>
                </div>
              </li>
            ))}
          </ul>
        ) : <p className="text-[13px] text-muted">No action items.</p>}
      </Card>
      <p className="px-1 text-[12px] text-muted">AI-generated from the transcript. Owners appear only when someone was named or committed in the conversation. Review before sharing.</p>
    </>
  );
}
