import { Library, Search, SearchX, X } from "lucide-react";
import { useEffect, useRef, useState } from "react";
import type { SessionListItem } from "../../../electron/shared/contract";
import { ModeBadge, NotesStatusBadge, SessionStatusBadge } from "../components/status";
import { Banner, Button, Card, EmptyState, IconButton, Spinner } from "../components/ui";
import { bridge, call, errorMessage } from "../lib/bridge";
import { duration, relativeDay, snippetParts } from "../lib/format";
import { useLive } from "../state/LiveProvider";

export function LibraryPage({ openSession, goRecord }: { openSession: (id: string) => void; goRecord: () => void }) {
  const { subscribe } = useLive();
  const [query, setQuery] = useState("");
  const [items, setItems] = useState<SessionListItem[] | null>(null);
  const [total, setTotal] = useState(0);
  const [error, setError] = useState<string | null>(null);
  const [reload, setReload] = useState(0);
  const reqId = useRef(0);
  const inputRef = useRef<HTMLInputElement>(null);

  useEffect(() => {
    const id = ++reqId.current;
    const t = setTimeout(async () => {
      try {
        const page = await call(bridge().listSessions(query.trim(), 0));
        if (id !== reqId.current) return; // stale response
        setItems(page.items);
        setTotal(page.total);
        setError(null);
      } catch (e) {
        if (id === reqId.current) setError(errorMessage(e));
      }
    }, query ? 250 : 0);
    return () => clearTimeout(t);
  }, [query, reload]);

  useEffect(() => subscribe((msg) => {
    if (msg.kind === "event" && ["session.updated", "session.deleted"].includes(msg.event.type)) setReload((n) => n + 1);
  }), [subscribe]);

  useEffect(() => {
    const onKey = (e: KeyboardEvent) => {
      if ((e.ctrlKey && e.key.toLowerCase() === "f") || (e.key === "/" && document.activeElement?.tagName !== "INPUT")) {
        e.preventDefault();
        inputRef.current?.focus();
      }
    };
    window.addEventListener("keydown", onKey);
    return () => window.removeEventListener("keydown", onKey);
  }, []);

  const searching = query.trim().length > 0;
  return (
    <div className="mx-auto max-w-[960px] px-8 py-7">
      <header className="mb-5 flex items-end justify-between gap-4">
        <div>
          <h1 className="font-display text-[22px] font-semibold tracking-[-0.01em]">Library</h1>
          <p className="mt-0.5 text-[13px] text-muted">Search titles, transcripts, summaries, decisions and action items.</p>
        </div>
      </header>
      <div className="relative mb-4">
        <Search size={15} className="pointer-events-none absolute top-1/2 left-3 -translate-y-1/2 text-muted" aria-hidden />
        <input ref={inputRef} type="search" value={query} onChange={(e) => setQuery(e.target.value)} maxLength={200}
          placeholder="Search sessions" aria-label="Search sessions"
          className="h-10 w-full rounded-lg border border-line-strong bg-surface pr-10 pl-9 text-[14px] shadow-card outline-none focus:border-accent focus:ring-2 focus:ring-accent/15" />
        {query && (
          <IconButton label="Clear search" className="absolute top-1/2 right-1.5 h-7 w-7 -translate-y-1/2" onClick={() => setQuery("")}>
            <X size={14} />
          </IconButton>
        )}
      </div>

      {error && <div className="mb-4"><Banner tone="error" title="Sessions could not be loaded." action={<Button size="sm" onClick={() => setReload((n) => n + 1)}>Retry</Button>}>{error}</Banner></div>}

      {items === null && !error ? (
        <Card className="p-6"><Spinner label="Loading sessions" /></Card>
      ) : items && items.length === 0 ? (
        <Card>
          {searching ? (
            <EmptyState icon={<SearchX size={18} />} title={`No sessions match “${query.trim()}”`}>Try fewer or different words.</EmptyState>
          ) : (
            <EmptyState icon={<Library size={18} />} title="No sessions yet" action={<Button variant="primary" onClick={goRecord}>New recording</Button>}>
              Recordings you save appear here with their transcript and notes.
            </EmptyState>
          )}
        </Card>
      ) : items ? (
        <>
          <p className="mb-2 text-[12px] text-muted">{searching ? `${total} ${total === 1 ? "match" : "matches"}` : `${total} ${total === 1 ? "session" : "sessions"}`}</p>
          <Card>
            <ul className="divide-y divide-line">
              {items.map(({ session: s, snippet }) => (
                <li key={s.id}>
                  <button type="button" onClick={() => openSession(s.id)}
                    className="grid w-full grid-cols-[minmax(0,1fr)_auto] gap-x-6 px-5 py-3.5 text-left hover:bg-canvas focus-visible:bg-canvas">
                    <div className="min-w-0">
                      <p className="truncate text-[14px] font-semibold text-ink">{s.title}</p>
                      {snippet ? (
                        <p className="mt-1 line-clamp-2 text-[13px] text-ink-2">
                          {snippetParts(snippet).map((part, i) => part.match
                            ? <mark key={i} className="rounded-[2px] bg-accent-soft px-0.5 text-accent-strong">{part.text}</mark>
                            : <span key={i}>{part.text}</span>)}
                        </p>
                      ) : (
                        <p className="mt-1 text-[12.5px] text-muted">{s.segment_count} transcript lines</p>
                      )}
                    </div>
                    <div className="flex flex-col items-end gap-1.5 text-right">
                      <span className="text-[12.5px] text-ink-2">{relativeDay(s.created_at)}</span>
                      <span className="flex items-center gap-1.5">
                        <ModeBadge mode={s.mode} /><SessionStatusBadge status={s.status} />
                        <NotesStatusBadge status={s.notes_status} />
                        <span className="tnum text-[12px] text-muted">{duration(s.active_duration_ms)}</span>
                      </span>
                    </div>
                  </button>
                </li>
              ))}
            </ul>
          </Card>
        </>
      ) : null}
    </div>
  );
}
