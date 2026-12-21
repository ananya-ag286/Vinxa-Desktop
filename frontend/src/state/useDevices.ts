import { useCallback, useEffect, useRef, useState } from "react";
import type { Device, DeviceList } from "../../../electron/shared/contract";
import { bridge, call, errorMessage } from "../lib/bridge";

const POLL_MS = 8000;

/** Device list from the backend (fresh WASAPI scan each call). Polls while the window is visible so
 * plugged/unplugged devices show up without the user doing anything; Refresh forces a scan now. */
export function useDevices({ poll = true }: { poll?: boolean } = {}) {
  const [list, setList] = useState<DeviceList | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [refreshing, setRefreshing] = useState(false);
  const [changes, setChanges] = useState<{ added: Device[]; removed: Device[] } | null>(null);
  const prev = useRef<Device[] | null>(null);
  const inFlight = useRef(false);

  const scan = useCallback(async (manual: boolean) => {
    if (inFlight.current) return;
    inFlight.current = true;
    if (manual) setRefreshing(true);
    try {
      const next = await call(bridge().listDevices());
      if (prev.current) {
        const ids = new Set(next.devices.map((d) => d.id));
        const old = new Set(prev.current.map((d) => d.id));
        const added = next.devices.filter((d) => !old.has(d.id));
        const removed = prev.current.filter((d) => !ids.has(d.id));
        if (added.length || removed.length) setChanges({ added, removed });
      }
      prev.current = next.devices;
      setList(next);
      setError(null);
    } catch (e) {
      setError(errorMessage(e));
    } finally {
      inFlight.current = false;
      if (manual) setRefreshing(false);
    }
  }, []);

  useEffect(() => {
    void scan(false);
    if (!poll) return;
    const t = setInterval(() => {
      if (document.visibilityState === "visible") void scan(false);
    }, POLL_MS);
    return () => clearInterval(t);
  }, [scan, poll]);

  return { list, error, refreshing, changes, clearChanges: () => setChanges(null), refresh: () => scan(true) };
}

/** Keep the current selection if it still exists; otherwise fall back to saved, then default, then first. */
export function pickDevice(devices: Device[], source: "mic" | "system", current: string, saved: string | null): string {
  const list = devices.filter((d) => d.source === source);
  if (current) return current; // never switch silently; a disconnected selection is shown as "not connected"
  return (list.find((d) => d.id === saved) ?? list.find((d) => d.is_default) ?? list[0])?.id ?? "";
}
