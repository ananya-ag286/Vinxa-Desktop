import { Library, Mic, Settings as SettingsIcon } from "lucide-react";
import { useEffect, useState } from "react";
import { RecordingIndicator } from "../components/status";
import { Banner, cx } from "../components/ui";
import { clock } from "../lib/format";
import { LibraryPage } from "../pages/LibraryPage";
import { RecordPage } from "../pages/RecordPage";
import { SessionPage } from "../pages/SessionPage";
import { SettingsPage } from "../pages/SettingsPage";
import { useLive } from "../state/LiveProvider";

type Route = { page: "record" } | { page: "library" } | { page: "settings" } | { page: "session"; id: string };

const NAV = [
  { page: "record", label: "Record", icon: Mic },
  { page: "library", label: "Library", icon: Library },
  { page: "settings", label: "Settings", icon: SettingsIcon },
] as const;

export function Shell() {
  const { live, app, subscribe, dismissAppError } = useLive();
  const [route, setRoute] = useState<Route>({ page: "record" });
  const active = ["starting", "recording", "pausing", "paused", "stopping"].includes(live.state);

  useEffect(() => subscribe((msg) => {
    if (msg.kind === "navigate") setRoute(msg.sessionId ? { page: "session", id: msg.sessionId } : { page: msg.to });
    if (msg.kind === "open-consent") setRoute({ page: "record" });
  }), [subscribe]);

  const current = route.page === "session" ? "library" : route.page;
  return (
    <div className="flex h-full flex-col">
      {/* Title bar: draggable; Windows caption buttons are drawn by titleBarOverlay on the right. */}
      <div className="drag flex h-10 shrink-0 items-center gap-2.5 border-b border-line bg-canvas pr-[150px] pl-4">
        <span className="flex h-5 w-5 items-center justify-center rounded-[5px] bg-accent" aria-hidden>
          <span className="flex items-center gap-[2px]">
            <span className="h-[7px] w-[2px] rounded-full bg-white" />
            <span className="h-[11px] w-[2px] rounded-full bg-white" />
            <span className="h-[8px] w-[2px] rounded-full bg-white" />
          </span>
        </span>
        <span className="text-[13px] font-semibold text-ink">Vinxa</span>
        <span className="text-[13px] text-faint">Desktop</span>
        {active && (
          <span className="no-drag ml-3 flex items-center gap-2 rounded-md border border-line bg-surface px-2 py-0.5 shadow-card">
            <RecordingIndicator state={live.state} compact />
            <span className="tnum font-mono text-[12px] text-ink-2">{clock(live.elapsedMs)}</span>
          </span>
        )}
      </div>
      <div className="flex min-h-0 flex-1">
        <nav aria-label="Main" className="flex w-[200px] shrink-0 flex-col border-r border-line bg-canvas px-2.5 py-3">
          <ul className="space-y-0.5">
            {NAV.map(({ page, label, icon: Icon }) => (
              <li key={page}>
                <button type="button" onClick={() => setRoute({ page })} aria-current={current === page ? "page" : undefined}
                  className={cx("flex h-8 w-full items-center gap-2.5 rounded-md px-2.5 text-[13px] font-medium transition-colors",
                    current === page ? "bg-surface text-ink shadow-card ring-1 ring-line" : "text-ink-2 hover:bg-sunken hover:text-ink")}>
                  <Icon size={15} className={current === page ? "text-accent" : "text-muted"} aria-hidden />
                  {label}
                  {page === "record" && active && <span className="ml-auto h-1.5 w-1.5 rounded-full bg-rec" aria-label="Recording" />}
                </button>
              </li>
            ))}
          </ul>
          <div className="mt-auto space-y-1 px-2.5 text-[11.5px] text-muted">
            <p className="flex items-center gap-1.5">
              <span className={cx("h-1.5 w-1.5 rounded-full", app?.backend === "ready" ? "bg-ok" : app?.backend === "failed" ? "bg-rec" : "bg-warn")} aria-hidden />
              {app?.backend === "ready" ? "Service running" : app?.backend === "failed" ? "Service stopped" : "Starting service…"}
            </p>
          </div>
        </nav>
        <main className="min-w-0 flex-1 overflow-y-auto">
          {live.appError && (
            <div className="mx-auto max-w-[1180px] px-8 pt-5">
              <Banner tone="error" title={live.appError} onDismiss={dismissAppError} />
            </div>
          )}
          {route.page === "record" && <RecordPage openSession={(id) => setRoute({ page: "session", id })} />}
          {route.page === "library" && <LibraryPage openSession={(id) => setRoute({ page: "session", id })} goRecord={() => setRoute({ page: "record" })} />}
          {route.page === "session" && <SessionPage key={route.id} id={route.id} back={() => setRoute({ page: "library" })} />}
          {route.page === "settings" && <SettingsPage />}
        </main>
      </div>
    </div>
  );
}
