import { createContext, useCallback, useContext, useEffect, useReducer, useRef, useState, type ReactNode } from "react";
import type { AppStatus, MainPush, OverlayPrefs } from "../../../electron/shared/contract";
import { call, getBridge } from "../lib/bridge";
import { initialLive, liveReducer, type LiveState } from "./live";

interface LiveContextValue {
  live: LiveState;
  app: AppStatus | null;
  overlayPrefs: OverlayPrefs;
  dismissAppError: () => void;
  subscribe: (fn: (msg: MainPush) => void) => () => void;
}

const LiveContext = createContext<LiveContextValue | null>(null);

export function LiveProvider({ children }: { children: ReactNode }) {
  const [live, dispatch] = useReducer(liveReducer, initialLive);
  const [app, setApp] = useState<AppStatus | null>(null);
  const [overlayPrefs, setOverlayPrefs] = useState<OverlayPrefs>({ fontSize: 18, opacity: 0.94 });
  const listeners = useRef(new Set<(msg: MainPush) => void>());

  const loadFinals = useCallback(async (sessionId: string) => {
    const b = getBridge();
    if (!b) return;
    try {
      const page = await call(b.listSegments(sessionId));
      dispatch({ type: "finals", sessionId, segments: page.items });
    } catch {
      /* captions continue from live events */
    }
  }, []);

  const resync = useCallback(async () => {
    const b = getBridge();
    if (!b) return;
    try {
      const snap = await call(b.getSnapshot());
      dispatch({ type: "snapshot", snapshot: snap });
      if (snap.active_session) void loadFinals(snap.active_session.id);
    } catch {
      /* backend not ready yet; app-status push will trigger another resync */
    }
  }, [loadFinals]);

  useEffect(() => {
    const b = getBridge();
    if (!b) return;
    void call(b.getAppStatus()).then(setApp).catch(() => undefined);
    void call(b.getOverlayPrefs()).then(setOverlayPrefs).catch(() => undefined);
    void resync();
    return b.onPush((msg) => {
      if (msg.kind === "event") {
        dispatch({ type: "event", event: msg.event });
        if (msg.event.type === "snapshot") {
          const id = (msg.event.payload as { active_session?: { id: string } | null }).active_session?.id;
          if (id) void loadFinals(id);
        }
      } else if (msg.kind === "app-status") {
        setApp(msg.status);
        if (msg.status.backend === "ready" && msg.status.events_connected) void resync();
      } else if (msg.kind === "overlay-prefs") {
        setOverlayPrefs(msg.prefs);
      }
      for (const fn of listeners.current) fn(msg);
    });
  }, [resync, loadFinals]);

  const subscribe = useCallback((fn: (msg: MainPush) => void) => {
    listeners.current.add(fn);
    return () => listeners.current.delete(fn);
  }, []);

  const value: LiveContextValue = {
    live,
    app,
    overlayPrefs,
    dismissAppError: () => dispatch({ type: "dismissAppError" }),
    subscribe,
  };
  return <LiveContext.Provider value={value}>{children}</LiveContext.Provider>;
}

export function useLive(): LiveContextValue {
  const ctx = useContext(LiveContext);
  if (!ctx) throw new Error("useLive outside LiveProvider");
  return ctx;
}
