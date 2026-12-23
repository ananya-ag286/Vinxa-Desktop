// Window factory: dashboard, independent always-on-top caption overlay, and a small recording badge.
import { BrowserWindow, screen, type Rectangle } from "electron";
import { join } from "node:path";
import type { Bounds, Prefs } from "./prefs";

export const APP_ORIGIN = "app://vinxa";

export interface WindowContext {
  rendererUrl: string; // dev server URL or app://vinxa/
  preload: string;
  icon: string;
}

const secureWebPreferences = (preload: string): Electron.WebPreferences => ({
  preload,
  contextIsolation: true,
  sandbox: true,
  nodeIntegration: false,
  webSecurity: true,
  allowRunningInsecureContent: false,
  spellcheck: false,
  devTools: !!process.env.VINXA_DEV,
});

function url(ctx: WindowContext, view: string): string {
  const base = ctx.rendererUrl.endsWith("/") ? ctx.rendererUrl : `${ctx.rendererUrl}/`;
  return `${base}index.html?view=${view}`;
}

export function createMainWindow(ctx: WindowContext): BrowserWindow {
  const win = new BrowserWindow({
    width: 1220,
    height: 780,
    minWidth: 960,
    minHeight: 620,
    show: false,
    title: "Vinxa Desktop",
    icon: ctx.icon,
    backgroundColor: "#f6f6f4",
    titleBarStyle: "hidden",
    titleBarOverlay: { color: "#f6f6f4", symbolColor: "#3f3f46", height: 40 },
    webPreferences: secureWebPreferences(ctx.preload),
  });
  win.once("ready-to-show", () => win.show());
  void win.loadURL(url(ctx, "main"));
  return win;
}

const OVERLAY_DEFAULT = { width: 640, height: 184 };
const OVERLAY_MIN = { width: 360, height: 120 };

function visibleOnSomeDisplay(b: Bounds): boolean {
  return screen.getAllDisplays().some((d) => {
    const a = d.workArea;
    const ix = Math.min(a.x + a.width, b.x + b.width) - Math.max(a.x, b.x);
    const iy = Math.min(a.y + a.height, b.y + b.height) - Math.max(a.y, b.y);
    return ix >= 120 && iy >= 60;
  });
}

export function defaultOverlayBounds(): Rectangle {
  const area = screen.getPrimaryDisplay().workArea;
  const width = Math.min(OVERLAY_DEFAULT.width, area.width - 40);
  const height = OVERLAY_DEFAULT.height;
  return { x: Math.round(area.x + (area.width - width) / 2), y: area.y + area.height - height - 32, width, height };
}

export function createOverlayWindow(ctx: WindowContext, prefs: Prefs): BrowserWindow {
  const saved = prefs.overlayBounds;
  const bounds = saved && visibleOnSomeDisplay(saved) ? saved : defaultOverlayBounds();
  const win = new BrowserWindow({
    ...bounds,
    minWidth: OVERLAY_MIN.width,
    minHeight: OVERLAY_MIN.height,
    show: false,
    frame: false,
    transparent: false,
    backgroundColor: "#16161a",
    resizable: true,
    movable: true,
    minimizable: false,
    maximizable: false,
    fullscreenable: false,
    skipTaskbar: true,
    alwaysOnTop: true,
    title: "Vinxa captions",
    icon: ctx.icon,
    webPreferences: secureWebPreferences(ctx.preload),
  });
  win.setAlwaysOnTop(true, "screen-saver");
  win.setVisibleOnAllWorkspaces(true);
  let t: NodeJS.Timeout | null = null;
  const persist = () => {
    if (t) clearTimeout(t);
    t = setTimeout(() => {
      if (!win.isDestroyed()) prefs.overlayBounds = win.getBounds();
    }, 400);
  };
  // "move"/"resize" fire for drags and for programmatic moves (e.g. reset); "moved"/"resized" only after drags.
  for (const ev of ["move", "resize", "moved", "resized"] as const) win.on(ev as "move", persist);
  void win.loadURL(url(ctx, "overlay"));
  return win;
}

export function resetOverlay(win: BrowserWindow | null, prefs: Prefs) {
  prefs.overlayBounds = null;
  if (win && !win.isDestroyed()) win.setBounds(defaultOverlayBounds());
}

export const CONSENT_TALL_HEIGHT = 520; // when the popup also offers speaker identification
export const CONSENT_SIZE = { width: 420, height: 352 }; // fits the default content at 100–150% scaling; body scrolls only when "Change" expands

/**
 * Compact standalone consent popup used by the global shortcut and tray (never opens the dashboard).
 * Created hidden at app start and reused, so pressing the shortcut only has to show an already-rendered
 * window. It is not permanently topmost: it comes to the front when opened and stays there only while
 * focused, so it never blocks other apps.
 */
export function createConsentWindow(ctx: WindowContext): BrowserWindow {
  const win = new BrowserWindow({
    ...CONSENT_SIZE,
    show: false,
    frame: false,
    resizable: false,
    minimizable: true,
    maximizable: false,
    fullscreenable: false,
    skipTaskbar: false,
    title: "Start recording? — Vinxa",
    icon: ctx.icon,
    backgroundColor: "#ffffff",
    webPreferences: secureWebPreferences(ctx.preload),
  });
  win.on("blur", () => win.setAlwaysOnTop(false));
  void win.loadURL(url(ctx, "consent"));
  return win;
}

/** Center on the display under the cursor, fitted to that display's work area (DPI-independent DIPs). */
export function placeConsentWindow(win: BrowserWindow, tall = false) {
  const area = screen.getDisplayNearestPoint(screen.getCursorScreenPoint()).workArea;
  const width = Math.min(CONSENT_SIZE.width, area.width - 16);
  const height = Math.min(tall ? CONSENT_TALL_HEIGHT : CONSENT_SIZE.height, area.height - 16);
  win.setBounds({ x: Math.round(area.x + (area.width - width) / 2), y: Math.round(area.y + (area.height - height) / 2), width, height });
}

/** Small always-on-top indicator shown while capture is active and the caption overlay is hidden. */
export function createBadgeWindow(ctx: WindowContext): BrowserWindow {
  const area = screen.getPrimaryDisplay().workArea;
  const width = 188;
  const height = 40;
  const win = new BrowserWindow({
    x: area.x + area.width - width - 20,
    y: area.y + 20,
    width,
    height,
    show: false,
    frame: false,
    resizable: false,
    movable: true,
    minimizable: false,
    maximizable: false,
    fullscreenable: false,
    focusable: false,
    skipTaskbar: true,
    alwaysOnTop: true,
    backgroundColor: "#16161a",
    title: "Vinxa recording indicator",
    icon: ctx.icon,
    webPreferences: secureWebPreferences(ctx.preload),
  });
  win.setAlwaysOnTop(true, "screen-saver");
  win.setVisibleOnAllWorkspaces(true);
  void win.loadURL(url(ctx, "badge"));
  return win;
}

export function resourcesPath(appRoot: string, file: string) {
  return join(appRoot, "resources", file);
}
