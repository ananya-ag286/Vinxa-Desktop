import { useCallback, useEffect, useRef, useState } from "react";
import type { CachedDevices, Device, DeviceList } from "../../../electron/shared/contract";
import { bridge, call, errorMessage, getBridge } from "../lib/bridge";

/**
 * Device list backed by Electron main's cache (E-02 / Issue 1, 3).
 * - Renders the last good scan immediately (never blocks on enumeration).
 * - Refresh asks main for a genuine fresh scan; main runs one scan at a time and times out after 10 s.
 * - A failed refresh keeps the previous list and reports that it may be out of date.
 * - Every window receives cache updates, so the dashboard, popup and dialogs stay in sync.
 */
export function useDevices() {
  const [cache, setCache] = useState<CachedDevices>({ list: null, scanning: false, error: null, scan_ms: null });
  const [manual, setManual] = useState<"idle" | "scanning" | "ok" | "failed">("idle");
  const [changes, setChanges] = useState<{ added: Device[]; removed: Device[] } | null>(null);
  const prev = useRef<Device[] | null>(null);

  const apply = useCallback((next: CachedDevices) => {
    if (next.list && prev.current) {
      const ids = new Set(next.list.devices.map((d) => d.id));
      const old = new Set(prev.current.map((d) => d.id));
      const added = next.list.devices.filter((d) => !old.has(d.id) && !d.id.endsWith("@default"));
      const removed = prev.current.filter((d) => !ids.has(d.id) && !d.id.endsWith("@default"));
      if (added.length || removed.length) setChanges({ added, removed });
    }
    if (next.list) prev.current = next.list.devices;
    setCache(next);
  }, []);

  useEffect(() => {
    const b = getBridge();
    if (!b) return;
    void call(b.getCachedDevices()).then(apply).catch(() => undefined);
    return b.onPush((msg) => {
      if (msg.kind === "devices") apply(msg.cache);
    });
  }, [apply]);

  const refresh = useCallback(async () => {
    setManual("scanning");
    try {
      await call(bridge().listDevices());
      setManual("ok");
    } catch (e) {
      setManual("failed");
      setCache((c) => ({ ...c, error: errorMessage(e) }));
    }
  }, []);

  const list: DeviceList | null = cache.list;
  return {
    list,
    error: cache.error,
    refreshing: manual === "scanning" || (cache.scanning && !cache.list),
    background: cache.scanning,
    manual,
    scanMs: cache.scan_ms,
    changes,
    clearChanges: () => setChanges(null),
    refresh,
  };
}

/** Keep the current selection if it still exists; otherwise fall back to saved, then default, then first. */
export function pickDevice(devices: Device[], source: "mic" | "system", current: string, saved: string | null): string {
  const list = devices.filter((d) => d.source === source);
  if (current) return current; // never switch silently; a disconnected selection is shown as "not connected"
  return (list.find((d) => d.id === saved) ?? list.find((d) => d.is_default) ?? list[0])?.id ?? "";
}
