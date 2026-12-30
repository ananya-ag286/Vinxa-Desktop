// Electron main: single instance, secure windows, backend child, IPC, tray, global shortcuts, quit flow.
import {
  app, BrowserWindow, desktopCapturer, dialog, globalShortcut, ipcMain, Menu, nativeImage, net, protocol, session, shell, Tray,
  type IpcMainInvokeEvent,
} from "electron";
import { writeFile } from "node:fs/promises";
import { join, normalize, resolve, sep } from "node:path";
import { pathToFileURL } from "node:url";
import {
  IPC, NAME_NOTICE_VERSION, SPEAKER_NOTICE_VERSION, type AppStatus, type EventEnvelope, type IpcResult, type MainPush, type RecordingState, type Session,
  type ShortcutStatus, type Snapshot, type CachedDevices, type DeviceList, type Latency,
} from "../shared/contract";
import { Backend, BackendError } from "./backend";
import { prepareFocusRelease, releaseStuckFocus } from "./focus";
import { Prefs } from "./prefs";
import * as v from "./validate";
import {
  APP_ORIGIN, createBadgeWindow, createConsentWindow, createMainWindow, createOverlayWindow, placeConsentWindow, resetOverlay,
  type WindowContext,
} from "./windows";

const DEV = !app.isPackaged && process.env.VINXA_DEV === "1";
const RENDERER_URL = DEV ? (process.env.VINXA_RENDERER_URL ?? "http://127.0.0.1:5173/") : `${APP_ORIGIN}/`;
const APP_ROOT = app.getAppPath(); // repository root in source runs
const RENDERER_DIR = join(APP_ROOT, "dist", "renderer");

protocol.registerSchemesAsPrivileged([{ scheme: "app", privileges: { standard: true, secure: true, supportFetchAPI: true } }]);

// Developer smoke runs get their own profile (single-instance lock, preferences and data are per profile),
// so they can run next to a normal Vinxa window without touching the user's library.
const SMOKE_DIR = !app.isPackaged ? process.env.VINXA_SMOKE_DIR : undefined;
if (SMOKE_DIR) {
  app.setPath("userData", join(SMOKE_DIR, "profile"));
  // Developer smoke only: an uncaught error must be reported in the log, never as a blocking error dialog.
  process.on("uncaughtException", (e) => process.stdout.write(`[smoke] UNCAUGHT ${e instanceof Error ? (e.stack ?? e.message) : String(e)}\n`));
  process.on("unhandledRejection", (e) => process.stdout.write(`[smoke] UNHANDLED ${e instanceof Error ? (e.stack ?? e.message) : String(e)}\n`));
}

// A second instance must exit before it can start a second backend on the same database.
if (!app.requestSingleInstanceLock()) {
  app.exit(0);
  process.exit(0);
}
app.setAppUserModelId("dev.vinxa.desktop");

let mainWin: BrowserWindow | null = null;
let overlayWin: BrowserWindow | null = null;
let badgeWin: BrowserWindow | null = null;
let consentWin: BrowserWindow | null = null;
let lastSessionId: string | null = null;
let overlayHideTimer: NodeJS.Timeout | null = null;
let activeDevices: { mic: string; system: string } | null = null; // device ids of the running session
let topmostTimer: NodeJS.Timeout | null = null;
let tray: Tray | null = null;
let backend: Backend;
let prefs: Prefs;
let quitting = false;
let captionsWanted = false; // user preference while recording: overlay visible or hidden
let snapshot: Snapshot | null = null;
const shortcutStatus: ShortcutStatus[] = [];

const ACTIVE: RecordingState[] = ["starting", "recording", "pausing", "paused", "stopping"];
const isActive = () => !!snapshot && ACTIVE.includes(snapshot.state);
const activeSessionId = () => snapshot?.active_session?.id ?? null;

// ------------------------------------------------------------------ push to renderers

function allWindows() {
  return [mainWin, overlayWin, badgeWin, consentWin].filter((w): w is BrowserWindow => !!w && !w.isDestroyed());
}

function push(msg: MainPush, targets = allWindows()) {
  for (const w of targets) w.webContents.send(IPC.push, msg);
}

function appStatus(): AppStatus {
  return {
    backend: backend.status,
    backend_error: backend.error,
    events_connected: backend.eventsConnected,
    shortcuts: shortcutStatus,
    data_dir: join(app.getPath("userData"), "data"),
    latency,
    version: app.getVersion(),
  };
}

// ------------------------------------------------------------------ recording state tracking

function applyEvent(ev: EventEnvelope) {
  const p = ev.payload as Record<string, unknown>;
  if (ev.type === "snapshot") {
    snapshot = ev.payload as unknown as Snapshot;
  } else if (ev.type === "recording.state" && snapshot) {
    snapshot = {
      ...snapshot,
      state: p.state as RecordingState,
      capture_active: Boolean(p.capture_active),
      elapsed_ms: Number(p.elapsed_ms),
      active_duration_ms: Number(p.active_duration_ms),
      active_session: (p.active_session as Session | null) ?? null,
      error: (p.error as Snapshot["error"]) ?? null,
      interims: p.state === "recording" ? snapshot.interims : [],
    };
  } else if (ev.type === "recording.clock" && snapshot) {
    snapshot = { ...snapshot, elapsed_ms: Number(p.elapsed_ms), active_duration_ms: Number(p.active_duration_ms) };
  }
  if (ev.type === "snapshot" || ev.type === "recording.state") onStateChanged();
}

function onStateChanged() {
  if (quitting) return; // the windows and tray may already be destroyed while the app shuts down
  const state = snapshot?.state ?? "idle";
  const sessionId = snapshot?.active_session?.id ?? null;
  // Every new recording starts with captions visible, whichever path started it (dashboard, hotkey, tray).
  if (sessionId && sessionId !== lastSessionId) captionsWanted = true;
  if (sessionId) lastSessionId = sessionId;
  if (!isActive() && state !== "error") captionsWanted = false;
  syncIndicators();
  updateTray();
}

const OVERLAY_LINGER_MS = 5000; // after stop, captions stay briefly so the last lines and "Saved" are readable

function showOverlayInactive() {
  if (!overlayWin || overlayWin.isDestroyed()) return;
  if (overlayHideTimer) {
    clearTimeout(overlayHideTimer);
    overlayHideTimer = null;
  }
  if (!overlayWin.isVisible()) overlayWin.showInactive(); // never steals focus from the meeting app
  overlayWin.setAlwaysOnTop(true, "screen-saver");
  overlayWin.moveTop();
}

/** Recording indicator rule: while capture is (or may be) active, either the overlay or the badge is visible. */
function syncIndicators() {
  if (quitting) return; // windows may already be destroyed while the app shuts down
  const active = isActive() || snapshot?.state === "error";
  if (active && captionsWanted) {
    showOverlayInactive();
    badgeWin?.hide();
  } else if (active) {
    overlayWin?.hide();
    if (badgeWin && !badgeWin.isVisible()) badgeWin.showInactive();
  } else {
    badgeWin?.hide();
    if (overlayWin?.isVisible() && !overlayHideTimer) {
      overlayHideTimer = setTimeout(() => {
        overlayHideTimer = null;
        if (!isActive()) overlayWin?.hide();
      }, OVERLAY_LINGER_MS);
    }
  }
  // Other apps (meeting toolbars, IDE popups) also use topmost windows. While recording, re-assert our
  // z-order every 1.5 s without activating the window, so captions stay above them.
  const wantTop = active && (captionsWanted || !!badgeWin?.isVisible());
  if (wantTop && !topmostTimer) {
    topmostTimer = setInterval(() => {
      for (const w of [overlayWin, badgeWin]) {
        if (w && !w.isDestroyed() && w.isVisible()) {
          if (!w.isAlwaysOnTop()) w.setAlwaysOnTop(true, "screen-saver");
          w.moveTop();
        }
      }
    }, 1500);
  } else if (!wantTop && topmostTimer) {
    clearInterval(topmostTimer);
    topmostTimer = null;
  }
}

// ------------------------------------------------------------------ controller (shared by IPC, tray, hotkeys)

// ------------------------------------------------------------------ consent popup (preloaded, reused)

let consentOpenId = 0;
let consentOpenedAt = 0;
let consentOpen = false; // logically open (visible or minimized)
const latency: Latency = { shortcut_to_popup_ms: [], device_scan_ms: [], start_ms: [] };
const record = (list: number[], ms: number) => {
  list.push(Math.round(ms));
  if (list.length > 20) list.shift();
};

function ensureConsentWindow(): BrowserWindow {
  if (consentWin && !consentWin.isDestroyed()) return consentWin;
  consentWin = createConsentWindow(ctx());
  consentWin.on("close", (e) => {
    if (!quitting) {
      e.preventDefault(); // Alt+F4 / taskbar close = Cancel; keep the window for the next shortcut
      closeConsent();
    }
  });
  consentWin.on("closed", () => {
    consentWin = null;
  });
  return consentWin;
}

/**
 * Global shortcut / tray start. Shows the compact standalone consent popup only; the dashboard is not
 * shown, restored or focused (E-01). Capture never starts without the user confirming consent there.
 * The window is preloaded, so this only shows it; the renderer resets its consent state on `consent-open`.
 */
function requestStartFromAnywhere() {
  if (isActive() || backend.status !== "ready") {
    if (backend.status !== "ready") notifyError(new BackendError({ code: "BACKEND_UNAVAILABLE", message: "Vinxa is still starting.", retryable: true, request_id: null }, 503));
    return;
  }
  const win = ensureConsentWindow();
  if (consentOpen) {
    // Already open (possibly minimized): restore it, keep what the user already ticked.
    if (win.isMinimized()) win.restore();
    win.show();
    win.setAlwaysOnTop(true, "floating");
    win.focus();
    return;
  }
  consentOpen = true;
  consentOpenId += 1;
  consentOpenedAt = performance.now();
  prepareFocusRelease(); // compiled while the popup is on screen, used when it closes
  placeConsentWindow(win, consentTall);
  push({ kind: "consent-open", openId: consentOpenId }, [win]);
  win.setAlwaysOnTop(true, "floating"); // in front when it appears; dropped on blur so it never obstructs
  win.show();
  win.focus();
  void refreshDevices(); // background: the popup renders cached devices immediately
}

let consentTall = false;
function closeConsent() {
  consentOpen = false;
  // Touch the window only while it is shown or minimized: changing the z-order of an already hidden window can make
  // Windows activate it, leaving keyboard focus on a window nobody can see.
  if (consentWin && !consentWin.isDestroyed() && (consentWin.isVisible() || consentWin.isMinimized())) {
    consentWin.hide();
    consentWin.setAlwaysOnTop(false); // after hiding: changing the z-order of the active window first can leave focus on it
    setTimeout(() => releaseStuckFocus(process.pid, SMOKE_DIR ? (r) => process.stdout.write(`[smoke] focus release: ${r}\n`) : undefined), 120); // if Windows left focus on the hidden popup, hand it to the app the user was in
  }
}

// ------------------------------------------------------------------ device cache (single flight + timeout)

const DEVICE_SCAN_TIMEOUT_MS = 10_000;
let deviceCache: CachedDevices = { list: null, scanning: false, error: null, scan_ms: null };
let scanInFlight: Promise<CachedDevices> | null = null;

function publishDevices() {
  push({ kind: "devices", cache: deviceCache });
}

/**
 * One scan at a time; background callers during a scan share it. A manual refresh (`fresh`) that arrives
 * mid-scan waits for it and then scans again, so the result always reflects devices at or after the click.
 * A failed scan keeps the last good list (marked stale with `error`).
 */
function refreshDevices(fresh = false): Promise<CachedDevices> {
  if (scanInFlight) return fresh ? scanInFlight.then(() => refreshDevices(false)) : scanInFlight;
  deviceCache = { ...deviceCache, scanning: true };
  publishDevices();
  const t0 = performance.now();
  scanInFlight = (async () => {
    try {
      const list = await Promise.race([
        backend.request<DeviceList>("GET", "/devices"),
        new Promise<never>((_, reject) => setTimeout(() => reject(new Error("timeout")), DEVICE_SCAN_TIMEOUT_MS)),
      ]);
      const ms = performance.now() - t0;
      record(latency.device_scan_ms, ms);
      deviceCache = { list, scanning: false, error: null, scan_ms: Math.round(ms) };
    } catch (e) {
      const message = e instanceof Error && e.message === "timeout" ? "Device scan timed out after 10 s."
        : e instanceof BackendError ? e.detail.message : "Device scan failed.";
      deviceCache = { ...deviceCache, scanning: false, error: message };
    } finally {
      scanInFlight = null;
    }
    publishDevices();
    return deviceCache;
  })();
  return scanInFlight;
}

// ------------------------------------------------------------------ caption window collapse ("minimize")

let overlayCollapsed = false;
let overlayExpandedHeight = 184;
const OVERLAY_BAR_HEIGHT = 36;

function setOverlayCollapsed(collapsed: boolean) {
  const w = overlayWin;
  if (!w || w.isDestroyed() || collapsed === overlayCollapsed) return;
  const b = w.getBounds();
  if (collapsed) {
    overlayExpandedHeight = b.height;
    w.setMinimumSize(360, OVERLAY_BAR_HEIGHT);
    w.setBounds({ ...b, height: OVERLAY_BAR_HEIGHT });
    w.setResizable(false);
  } else {
    w.setResizable(true);
    w.setMinimumSize(360, 120);
    w.setBounds({ ...b, height: Math.max(120, overlayExpandedHeight) });
  }
  overlayCollapsed = collapsed;
  push({ kind: "overlay-collapsed", collapsed }, [w]);
}

async function pauseOrResume() {
  const id = activeSessionId();
  if (!id) return;
  try {
    if (snapshot?.state === "recording") await backend.request("POST", "/recording/pause", { session_id: id });
    else if (snapshot?.state === "paused") await backend.request("POST", "/recording/resume", { session_id: id });
  } catch (e) {
    notifyError(e);
  }
}

async function stopRecording() {
  const id = activeSessionId();
  if (!id || !snapshot || !["recording", "paused"].includes(snapshot.state)) return null;
  const res = await backend.request<{ session_id: string; state: RecordingState }>("POST", "/recording/stop", { session_id: id });
  return res;
}

/** Captions shortcut / tray item: shows or hides only the caption window. Never touches the dashboard. */
function toggleCaptions() {
  if (!overlayWin) return;
  if (overlayWin.isVisible()) {
    overlayWin.hide();
    captionsWanted = false;
  } else {
    captionsWanted = true;
    showOverlayInactive();
  }
  syncIndicators();
  updateTray();
}

function notifyError(e: unknown) {
  const detail = e instanceof BackendError ? e.detail : { code: "INTERNAL_ERROR", message: "Something went wrong.", retryable: true, request_id: null };
  push({ kind: "event", event: { v: 1, backend_instance_id: "", seq: 0, type: "app.error", session_id: null, at: new Date().toISOString(), payload: { error: detail } } });
}

function showMain(to?: "record" | "library" | "settings") {
  if (!mainWin || mainWin.isDestroyed()) mainWin = createMainWindow(ctx());
  if (mainWin.isMinimized()) mainWin.restore();
  mainWin.show();
  mainWin.focus();
  if (to) push({ kind: "navigate", to }, [mainWin]);
}

// ------------------------------------------------------------------ tray

function trayImage(state: string) {
  const file = state === "recording" || state === "starting" ? "tray-recording.png" : state === "paused" ? "tray-paused.png" : "tray-idle.png";
  return nativeImage.createFromPath(join(APP_ROOT, "resources", file));
}

function updateTray() {
  if (!tray) return;
  const state = snapshot?.state ?? "idle";
  const label: Record<string, string> = {
    idle: "Ready", starting: "Starting recording…", recording: "Recording", pausing: "Pausing…",
    paused: "Paused — not recording", stopping: "Saving…", error: "Recording stopped (error)",
  };
  tray.setImage(trayImage(state));
  tray.setToolTip(`Vinxa Desktop — ${label[state] ?? "Ready"}`);
  const shortcut = (action: ShortcutStatus["action"]) => shortcutStatus.find((s) => s.action === action && s.registered)?.accelerator;
  tray.setContextMenu(Menu.buildFromTemplate([
    { label: `Vinxa — ${label[state] ?? "Ready"}`, enabled: false },
    { type: "separator" },
    { label: "Start recording…", enabled: state === "idle", accelerator: shortcut("start"), click: () => void requestStartFromAnywhere() },
    {
      label: state === "paused" ? "Resume" : "Pause", enabled: state === "recording" || state === "paused",
      accelerator: shortcut("pauseResume"), click: () => void pauseOrResume(),
    },
    { label: "Stop and save", enabled: state === "recording" || state === "paused", accelerator: shortcut("stop"), click: () => void stopRecording().catch(notifyError) },
    { type: "separator" },
    { label: overlayWin?.isVisible() ? "Hide captions" : "Show captions", accelerator: shortcut("toggleCaptions"), click: toggleCaptions },
    { label: "Reset caption position", click: () => resetOverlay(overlayWin, prefs) },
    { label: "Open Vinxa dashboard", click: () => showMain() },
    { label: "Library", click: () => showMain("library") },
    { label: "Settings", click: () => showMain("settings") },
    { type: "separator" },
    { label: "Quit Vinxa", click: () => void requestQuit() },
  ]));
}

// ------------------------------------------------------------------ global shortcuts

// Each action tries its accelerators in order; the first one Windows grants is used (others may be held by other apps).
const SHORTCUTS: { action: ShortcutStatus["action"]; accelerators: string[]; label: string; run: () => void }[] = [
  { action: "start", accelerators: ["Control+Alt+R", "Control+Shift+Alt+R"], label: "Start recording", run: () => void requestStartFromAnywhere() },
  { action: "pauseResume", accelerators: ["Control+Alt+P", "Control+Shift+Alt+P"], label: "Pause / resume", run: () => void pauseOrResume() },
  { action: "stop", accelerators: ["Control+Alt+S", "Control+Alt+X", "Control+Shift+Alt+S"], label: "Stop and save", run: () => void stopRecording().catch(notifyError) },
  { action: "toggleCaptions", accelerators: ["Control+Alt+C", "Control+Shift+Alt+C"], label: "Show / hide captions", run: toggleCaptions },
];

function registerShortcuts() {
  shortcutStatus.length = 0;
  for (const s of SHORTCUTS) {
    let granted: string | null = null;
    for (const acc of s.accelerators) {
      try {
        if (globalShortcut.register(acc, s.run)) {
          granted = acc;
          break;
        }
      } catch {
        /* invalid or reserved accelerator: try the next one */
      }
    }
    shortcutStatus.push({ action: s.action, accelerator: granted ?? s.accelerators[0]!, label: s.label, registered: !!granted });
  }
}

// ------------------------------------------------------------------ quit flow

async function requestQuit() {
  if (isActive()) {
    showMain();
    const { response } = await dialog.showMessageBox(mainWin!, {
      type: "warning",
      buttons: ["Stop, save and quit", "Cancel"],
      defaultId: 1,
      cancelId: 1,
      title: "Recording in progress",
      message: "A recording is in progress.",
      detail: "Vinxa will stop capturing, save the transcript, and then quit.",
      noLink: true,
    });
    if (response !== 0) return;
    try {
      await stopRecording();
    } catch {
      /* backend shutdown below still stops capture and saves */
    }
  }
  quitting = true;
  app.quit();
}

// ------------------------------------------------------------------ IPC

// URL.origin is "null" for custom schemes such as app://, so compare scheme + host explicitly.
function originOf(raw: string): string | null {
  try {
    const u = new URL(raw);
    return `${u.protocol}//${u.host}`;
  } catch {
    return null;
  }
}
const allowedOrigins = () => [DEV ? originOf(RENDERER_URL)! : APP_ORIGIN];

function trustedSender(e: IpcMainInvokeEvent): boolean {
  const frameUrl = e.senderFrame?.url;
  const origin = frameUrl ? originOf(frameUrl) : null;
  return !!origin && allowedOrigins().includes(origin) && allWindows().some((w) => w.webContents.id === e.sender.id);
}

function handle<T>(channel: string, fn: (...args: unknown[]) => Promise<T> | T) {
  ipcMain.handle(channel, async (e, ...args): Promise<IpcResult<T>> => {
    if (!trustedSender(e)) return { ok: false, error: { code: "FORBIDDEN", message: "Not allowed.", retryable: false, request_id: null } };
    try {
      return { ok: true, data: await fn(...args) };
    } catch (err) {
      if (err instanceof BackendError) return { ok: false, error: err.detail };
      if (err instanceof v.InvalidInput) return { ok: false, error: { code: "INVALID_REQUEST", message: err.message, retryable: false, request_id: null } };
      console.error("ipc handler failed", channel, err instanceof Error ? err.name : "unknown");
      return { ok: false, error: { code: "INTERNAL_ERROR", message: "Something went wrong.", retryable: true, request_id: null } };
    }
  });
}

function registerIpc() {
  handle(IPC.getAppStatus, () => appStatus());
  handle(IPC.getReadiness, () => backend.request("GET", "/readiness"));
  handle(IPC.listDevices, async () => {
    const c = await refreshDevices(true);
    if (c.error || !c.list) throw new BackendError({ code: "DEVICE_SCAN_FAILED", message: c.error ?? "Device scan failed.", retryable: true, request_id: null }, 503);
    return c.list;
  });
  handle(IPC.getCachedDevices, () => deviceCache);
  handle(IPC.minimizeConsent, () => {
    consentWin?.setAlwaysOnTop(false);
    consentWin?.minimize();
    return null;
  });
  handle(IPC.consentPainted, (id) => {
    if (typeof id === "number" && id === consentOpenId && consentOpenedAt) {
      const ms = performance.now() - consentOpenedAt;
      record(latency.shortcut_to_popup_ms, ms);
      consentOpenedAt = 0;
      console.log(`[latency] shortcut->consent popup painted: ${Math.round(ms)} ms`);
    }
    return null;
  });
  handle(IPC.setOverlayCollapsed, (collapsed) => {
    setOverlayCollapsed(collapsed === true);
    return null;
  });
  handle(IPC.setConsentTall, (tall) => {
    consentTall = tall === true;
    if (consentOpen && consentWin && !consentWin.isDestroyed()) placeConsentWindow(consentWin, consentTall);
    return null;
  });
  handle(IPC.getOfflineInfo, () => backend.request("GET", "/offline"));
  // Meeting-name analysis (optional, separate consent). Window titles are listed only on request, never logged or stored here;
  // thumbnails are not requested, so no window pixels are captured while listing.
  handle(IPC.listMeetingWindows, async () => {
    const own = new Set(allWindows().map((w) => w.getMediaSourceId()));
    const sources = await desktopCapturer.getSources({ types: ["window"], thumbnailSize: { width: 0, height: 0 }, fetchWindowIcons: false });
    return sources.filter((s) => !own.has(s.id) && s.name.trim() && /^[A-Za-z0-9:_\-.]{1,120}$/.test(s.id))
      .slice(0, 50).map((s) => ({ id: s.id, title: s.name.replace(/\s+/g, " ").trim().slice(0, 200) }));
  });
  handle(IPC.getNamesStatus, () => backend.request("GET", "/recording/names"));
  handle(IPC.stopNames, () => backend.request("POST", "/recording/names/stop", {}));
  handle(IPC.revokeNames, () => backend.request("POST", "/recording/names/revoke", {}));
  handle(IPC.getModeRecommendation, () => backend.request("GET", "/mode/recommendation"));
  handle(IPC.downloadOfflineModel, (bytes) =>
    backend.request("POST", "/offline/model/download", { confirmed: true, expected_bytes: v.modelBytes(bytes) }));
  handle(IPC.cancelOfflineModelDownload, () => backend.request("POST", "/offline/model/cancel", {}));
  handle(IPC.removeOfflineModel, () => backend.request("DELETE", "/offline/model"));
  handle(IPC.importOfflineModel, async () => {
    // The folder is chosen here, in the main process, never by the renderer; the backend re-verifies every file.
    const parent = BrowserWindow.getFocusedWindow() ?? mainWin ?? undefined;
    const opts = { title: "Choose the folder that contains the offline model files", properties: ["openDirectory" as const] };
    const r = parent ? await dialog.showOpenDialog(parent, opts) : await dialog.showOpenDialog(opts);
    if (r.canceled || !r.filePaths[0]) return null;
    return backend.request("POST", "/offline/model/import", { path: r.filePaths[0] });
  });
  handle(IPC.getSpeakerInfo, () => backend.request("GET", "/speakers"));
  handle(IPC.downloadSpeakerModel, (bytes) =>
    backend.request("POST", "/speakers/model/download", { confirmed: true, expected_bytes: v.modelBytes(bytes) }));
  handle(IPC.cancelSpeakerModelDownload, () => backend.request("POST", "/speakers/model/cancel", {}));
  handle(IPC.removeSpeakerModel, () => backend.request("DELETE", "/speakers/model"));
  handle(IPC.listSessionSpeakers, (id) => backend.request("GET", `/sessions/${v.sessionId(id)}/speakers`));
  handle(IPC.renameSpeaker, (id, key, name) =>
    backend.request("PATCH", `/sessions/${v.sessionId(id)}/speakers/${v.speakerKey(key)}`, { display_name: v.speakerName(name) }));
  handle(IPC.mergeSpeakers, (id, source, target) =>
    backend.request("POST", `/sessions/${v.sessionId(id)}/speakers/merge`, { source_key: v.speakerKey(source), target_key: v.speakerKey(target) }));
  handle(IPC.reassignSegment, (id, seg, key) =>
    backend.request("POST", `/sessions/${v.sessionId(id)}/segments/${v.segmentId(seg)}/speaker`,
      { speaker_key: v.speakerKey(key, { unknown: true, fresh: true }) }));
  handle(IPC.listSpeakerSuggestions, (id) => backend.request("GET", `/sessions/${v.sessionId(id)}/speakers/suggestions`));
  handle(IPC.acceptSpeakerSuggestion, (id, seg, name) =>
    backend.request("POST", `/sessions/${v.sessionId(id)}/speakers/suggestions/${v.segmentId(seg)}/accept`, { name: v.speakerName(name) }));
  handle(IPC.dismissSpeakerSuggestion, (id, seg) =>
    backend.request("POST", `/sessions/${v.sessionId(id)}/speakers/suggestions/${v.segmentId(seg)}/dismiss`, {}));
  // Sends the transcript to the notes provider again; the renderer asks the user to confirm before calling this.
  handle(IPC.regenerateNotes, (id) => backend.request("POST", `/sessions/${v.sessionId(id)}/notes/regenerate`, { confirmed: true }));
  handle(IPC.undoSpeakerEdit, (id) => backend.request("POST", `/sessions/${v.sessionId(id)}/speakers/undo`, {}));
  handle(IPC.getSettings, () => backend.request("GET", "/settings"));
  handle(IPC.updateSettings, (patch) => backend.request("PATCH", "/settings", v.settingsPatch(patch)));
  handle(IPC.getSnapshot, async () => {
    snapshot = await backend.request<Snapshot>("GET", "/recording");
    return snapshot;
  });
  handle(IPC.confirmConsentAndStart, async (raw) => {
    const req = v.startRequest(raw);
    // The renderer calls this only from a consent dialog after explicit confirmation. A fresh,
    // single-use receipt bound to the selected devices is created immediately before start.
    const receipt = await backend.request<{ receipt_id: string }>("POST", "/consent", {
      accepted: true, notice_version: "1", mode: req.mode ?? "online", mic_device_id: req.mic_device_id, system_device_id: req.system_device_id,
      ...(req.speaker_separation ? { speaker_separation: true, speaker_notice_version: SPEAKER_NOTICE_VERSION } : {}),
      // The separate meeting-name consent: only when the user ticked it AND chose one window (validated above).
      ...(req.name_analysis && req.speaker_separation ? { name_analysis: true, name_notice_version: NAME_NOTICE_VERSION } : {}),
    });
    captionsWanted = true;
    const tStart = performance.now();
    const res = await backend.request<{ session_id: string; state: RecordingState }>("POST", "/recording/start", {
      receipt_id: receipt.receipt_id, mode: req.mode ?? "online", mic_device_id: req.mic_device_id, system_device_id: req.system_device_id,
      language: req.language, ...(req.title ? { title: req.title } : {}),
      ...(req.name_analysis && req.speaker_separation && req.name_window ? { name_window: req.name_window } : {}),
    });
    record(latency.start_ms, performance.now() - tStart);
    console.log(`[latency] consent confirmed->recording: ${Math.round(performance.now() - tStart)} ms`);
    lastSessionId = res.session_id;
    activeDevices = { mic: req.mic_device_id, system: req.system_device_id };
    // Hide the popup BEFORE showing captions: Windows then hands focus back to the app the user was in,
    // instead of to the (topmost) caption window.
    if (consentOpen) closeConsent();
    showOverlayInactive(); // captions appear as soon as capture is confirmed, whichever window started it
    syncIndicators();
    return res;
  });
  handle(IPC.closeConsent, () => {
    closeConsent();
    return null;
  });
  handle(IPC.restartAudio, async (raw) => {
    const req = v.restartAudio(raw);
    const id = activeSessionId();
    if (!id || !snapshot) throw new v.InvalidInput("No active recording.");
    const mic = req.mic_device_id ?? activeDevices?.mic;
    const sys = req.system_device_id ?? activeDevices?.system;
    const switching = !!activeDevices && (mic !== activeDevices.mic || sys !== activeDevices.system);
    let receipt_id: string | undefined;
    if (switching) {
      // Switching changes what is captured, so the renderer must have shown the consent dialog again.
      if (!req.consented || !mic || !sys) throw new v.InvalidInput("Confirm consent for the new devices first.");
      const r = await backend.request<{ receipt_id: string }>("POST", "/consent", {
        accepted: true, notice_version: "1", mode: snapshot?.active_session?.mode ?? "online", mic_device_id: mic, system_device_id: sys,
      });
      receipt_id = r.receipt_id;
    }
    const res = await backend.request<{ state: RecordingState }>("POST", "/recording/restart-audio", {
      session_id: id, ...(switching ? { mic_device_id: mic, system_device_id: sys, receipt_id } : {}),
    });
    if (switching && mic && sys) {
      activeDevices = { mic, system: sys };
      void backend.request("PATCH", "/settings", { mic_device_id: mic, system_device_id: sys }).catch(() => undefined);
    }
    return res;
  });
  handle(IPC.pause, async () => {
    const id = activeSessionId();
    if (!id) throw new v.InvalidInput("No active recording.");
    return backend.request("POST", "/recording/pause", { session_id: id });
  });
  handle(IPC.resume, async () => {
    const id = activeSessionId();
    if (!id) throw new v.InvalidInput("No active recording.");
    return backend.request("POST", "/recording/resume", { session_id: id });
  });
  handle(IPC.stop, async () => {
    const res = await stopRecording();
    if (!res) throw new v.InvalidInput("No active recording.");
    return res;
  });
  handle(IPC.acknowledgeError, () => backend.request("POST", "/recording/acknowledge-error", {}));
  handle(IPC.listSessions, (q, off) => {
    const query = v.text(q ?? "", 200, { allowEmpty: true });
    const params = new URLSearchParams({ limit: "50", offset: String(v.offset(off ?? 0)) });
    if (query) params.set("q", query);
    return backend.request("GET", `/sessions?${params}`);
  });
  handle(IPC.getSession, (id) => backend.request("GET", `/sessions/${v.sessionId(id)}`));
  handle(IPC.listSegments, (id) => backend.request("GET", `/sessions/${v.sessionId(id)}/segments?limit=2000`));
  handle(IPC.renameSession, (id, title) => backend.request("PATCH", `/sessions/${v.sessionId(id)}`, { title: v.text(title, 120) }));
  handle(IPC.retryNotes, (id) => backend.request("POST", `/sessions/${v.sessionId(id)}/notes/retry`, {}));
  handle(IPC.exportMarkdown, async (id) => {
    const sid = v.sessionId(id);
    const { text, filename } = await backend.requestText(`/sessions/${sid}/export?format=markdown`);
    const parent = mainWin && !mainWin.isDestroyed() ? mainWin : undefined;
    const options = {
      title: "Export meeting notes",
      defaultPath: join(app.getPath("documents"), (filename ?? "Meeting notes.md").replace(/[\\/:*?"<>|]/g, "")),
      filters: [{ name: "Markdown", extensions: ["md"] }],
    };
    const res = parent ? await dialog.showSaveDialog(parent, options) : await dialog.showSaveDialog(options);
    if (res.canceled || !res.filePath) return { saved: false, path: null };
    const target = res.filePath.toLowerCase().endsWith(".md") ? res.filePath : `${res.filePath}.md`;
    await writeFile(target, text, "utf8");
    return { saved: true, path: target };
  });
  handle(IPC.deleteSession, async (id) => {
    await backend.request("DELETE", `/sessions/${v.sessionId(id)}`);
    return { deleted: true };
  });
  handle(IPC.showCaptions, () => {
    overlayWin?.showInactive();
    captionsWanted = true;
    syncIndicators();
    return null;
  });
  handle(IPC.hideCaptions, () => {
    overlayWin?.hide();
    captionsWanted = false;
    syncIndicators();
    return null;
  });
  handle(IPC.showDashboard, () => {
    showMain();
    return null;
  });
  handle(IPC.getOverlayPrefs, () => prefs.overlay);
  handle(IPC.setOverlayPrefs, (patch) => {
    const next = prefs.setOverlay(v.overlayPrefs(patch));
    push({ kind: "overlay-prefs", prefs: next });
    return next;
  });
  handle(IPC.resetOverlayPosition, () => {
    resetOverlay(overlayWin, prefs);
    return null;
  });
  handle(IPC.openDataFolder, async () => {
    await shell.openPath(join(app.getPath("userData"), "data"));
    return null;
  });
}

// ------------------------------------------------------------------ security hardening

function hardenSessions() {
  const devConnect = DEV ? ` ${RENDERER_URL.replace(/^http/, "ws").replace(/\/$/, "")}` : "";
  const csp = [
    "default-src 'self'",
    `script-src 'self'${DEV ? " 'unsafe-inline'" : ""}`,
    "style-src 'self' 'unsafe-inline'",
    "img-src 'self' data:",
    "font-src 'self'",
    `connect-src 'self'${devConnect}`,
    "object-src 'none'",
    "base-uri 'none'",
    "form-action 'none'",
    "frame-ancestors 'none'",
  ].join("; ");
  session.defaultSession.webRequest.onHeadersReceived((details, cb) => {
    cb({ responseHeaders: { ...details.responseHeaders, "Content-Security-Policy": [csp] } });
  });
  session.defaultSession.setPermissionRequestHandler((_wc, _perm, cb) => cb(false));
  session.defaultSession.setPermissionCheckHandler(() => false);
}

app.on("web-contents-created", (_e, contents) => {
  contents.setWindowOpenHandler(() => ({ action: "deny" }));
  contents.on("will-navigate", (e, target) => {
    const origin = originOf(target);
    if (!origin || !allowedOrigins().includes(origin)) e.preventDefault();
  });
  contents.on("will-attach-webview", (e) => e.preventDefault());
});

function serveRenderer() {
  protocol.handle("app", (req) => {
    const { host, pathname } = new URL(req.url);
    if (host !== "vinxa") return new Response("Not found", { status: 404 });
    const rel = normalize(decodeURIComponent(pathname)).replace(/^[\\/]+/, "") || "index.html";
    const file = resolve(RENDERER_DIR, rel);
    if (!file.startsWith(RENDERER_DIR + sep)) return new Response("Forbidden", { status: 403 });
    return net.fetch(pathToFileURL(file).toString());
  });
}

// ------------------------------------------------------------------ lifecycle

function ctx(): WindowContext {
  return { rendererUrl: RENDERER_URL, preload: join(APP_ROOT, "dist-electron", "preload.cjs"), icon: join(APP_ROOT, "resources", "icon.png") };
}

app.on("second-instance", () => showMain());

app.whenReady().then(async () => {
  hardenSessions();
  if (!DEV) serveRenderer();
  Menu.setApplicationMenu(null);
  prefs = Prefs.in(app.getPath("userData"));
  backend = new Backend({ repoRoot: APP_ROOT, dataDir: join(app.getPath("userData"), "data"), dev: !app.isPackaged });
  backend.on("event", (ev: EventEnvelope) => {
    applyEvent(ev);
    push({ kind: "event", event: ev });
  });
  backend.on("status", () => {
    if (backend.status !== "ready" && snapshot) {
      snapshot = { ...snapshot, state: "error", capture_active: false };
      onStateChanged();
    }
    push({ kind: "app-status", status: appStatus() });
  });
  registerIpc();
  registerShortcuts();

  mainWin = createMainWindow(ctx());
  overlayWin = createOverlayWindow(ctx(), prefs);
  badgeWin = createBadgeWindow(ctx());
  ensureConsentWindow(); // preloaded hidden, so the start shortcut only has to show it
  overlayWin.on("close", (e) => {
    if (!quitting) {
      e.preventDefault();
      overlayWin?.hide();
      captionsWanted = false;
      syncIndicators();
    }
  });
  badgeWin.on("close", (e) => {
    if (!quitting) e.preventDefault();
  });
  mainWin.on("close", (e) => {
    if (!quitting) {
      e.preventDefault(); // closing the dashboard keeps Vinxa running in the tray
      mainWin?.hide();
    }
  });

  tray = new Tray(trayImage("idle"));
  tray.on("click", () => showMain());
  updateTray();

  try {
    await backend.start();
    snapshot = await backend.request<Snapshot>("GET", "/recording");
    onStateChanged();
    void refreshDevices(); // warm the device cache so the first consent popup shows devices instantly
    setInterval(() => {
      if (!isActive()) void refreshDevices(); // keep the cache current while idle (in-process scan, ~40 ms)
    }, 15_000);
  } catch {
    /* status already pushed; UI shows the error */
  }
  push({ kind: "app-status", status: appStatus() });

  if (SMOKE_DIR && backend.status === "ready") {
    const scenario = process.env.VINXA_SMOKE_SCENARIO;
    const run = scenario === "speakers" ? (await import("./smoke-speakers")).runSpeakersSmoke
      : scenario === "offline" ? (await import("./smoke-offline")).runOfflineSmoke : (await import("./smoke")).runSmoke;
    const ok = await run({
      navigate: (to, sessionId) => {
        showMain();
        push({ kind: "navigate", to, ...(sessionId ? { sessionId } : {}) }, [mainWin!]);
      },
      dir: SMOKE_DIR,
      appRoot: APP_ROOT,
      userData: app.getPath("userData"),
      backend,
      windows: () => ({ main: mainWin, overlay: overlayWin, badge: badgeWin, consent: consentWin }),
      shortcuts: () => shortcutStatus,
      latency: () => latency,
      log: (line) => process.stdout.write(`[smoke] ${line}\n`),
    });
    // Developer smoke: always end the whole process tree (Electron and the Python service), even if a window or the
    // backend is slow to close, so no processes are left behind.
    quitting = true;
    process.exitCode = ok ? 0 : 1;
    const code = ok ? 0 : 1;
    const failsafe = setTimeout(() => {
      process.stdout.write("[smoke] exit failsafe\n");
      process.kill(process.pid); // hard stop of this process
    }, 10_000);
    globalShortcut.unregisterAll();
    process.stdout.write("[smoke] stopping backend and exiting\n");
    void backend.stop().finally(() => {
      backend.status = "stopped";
      clearTimeout(failsafe);
      process.stdout.write("[smoke] exiting\n");
      app.exit(code);
    });
  }
});

app.on("before-quit", (e) => {
  if (!quitting) {
    e.preventDefault();
    void requestQuit();
  }
});

app.on("will-quit", (e) => {
  globalShortcut.unregisterAll();
  if (backend && backend.status !== "stopped") {
    e.preventDefault();
    void backend.stop().finally(() => {
      backend.status = "stopped";
      app.exit(0);
    });
  }
});

app.on("window-all-closed", () => {
  /* keep running in the tray */
});
