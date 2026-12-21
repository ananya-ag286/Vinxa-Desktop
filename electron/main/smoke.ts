// DEVELOPER-ONLY smoke run (unpackaged builds with VINXA_SMOKE_DIR set). Never active in packaged apps.
// Exercises the real desktop app with developer WAV replay devices and real Gnani/Evon:
// global shortcuts pressed from another focused app (synthetic keystrokes), the standalone consent
// popup, the always-on-top caption window (real Win32 visibility, topmost flag and z-order), hide/show,
// audio restart and device rescan during a session, pause/resume, stop and notes.
import { spawnSync } from "node:child_process";
import type { BrowserWindow } from "electron";
import { mkdirSync, readFileSync, writeFileSync } from "node:fs";
import { join } from "node:path";
import type { Session, ShortcutStatus, Snapshot } from "../shared/contract";
import type { Backend } from "./backend";

export interface SmokeDeps {
  dir: string;
  appRoot: string;
  userData: string;
  backend: Backend;
  windows: () => { main: BrowserWindow | null; overlay: BrowserWindow | null; badge: BrowserWindow | null; consent: BrowserWindow | null };
  shortcuts: () => ShortcutStatus[];
  log: (line: string) => void;
}

const sleep = (ms: number) => new Promise((r) => setTimeout(r, ms));

interface WinState {
  launched_pid?: number;
  foreground: { title: string; process: string; rank: number };
  windows: { hwnd: string; title: string; visible: boolean; topmost: boolean; rank: number }[];
}

/** SendKeys syntax from an Electron accelerator, e.g. "Control+Alt+R" -> "^%r". */
function sendKeys(acc: string): string {
  const parts = acc.split("+");
  const key = parts.pop()!.toLowerCase();
  return parts.map((m) => ({ Control: "^", Alt: "%", Shift: "+" })[m] ?? "").join("") + key;
}

export async function runSmoke(d: SmokeDeps): Promise<boolean> {
  mkdirSync(d.dir, { recursive: true });
  let ok = true;
  const check = (cond: boolean, what: string) => {
    d.log(`${cond ? "PASS" : "FAIL"} ${what}`);
    if (!cond) ok = false;
  };
  const shot = async (win: BrowserWindow | null, name: string) => {
    if (!win || win.isDestroyed()) return;
    const img = await win.webContents.capturePage();
    writeFileSync(join(d.dir, `${name}.png`), img.toPNG());
  };
  const hwnd = (w: BrowserWindow | null) => (w && !w.isDestroyed() ? w.getNativeWindowHandle().readBigUInt64LE(0).toString() : "0");
  const win32 = (args: string[]): WinState => {
    const r = spawnSync("powershell", ["-NoProfile", "-ExecutionPolicy", "Bypass", "-File", join(d.appRoot, "scripts", "win-windows.ps1"), ...args],
      { encoding: "utf8", timeout: 30_000 });
    return JSON.parse(r.stdout.trim().split(/\r?\n/).pop() || "{}") as WinState;
  };
  const accel = (action: ShortcutStatus["action"]) => d.shortcuts().find((s) => s.action === action && s.registered)?.accelerator;
  const snap = () => d.backend.request<Snapshot>("GET", "/recording");
  const waitFor = async (fn: () => boolean | Promise<boolean>, ms: number) => {
    const end = Date.now() + ms;
    while (Date.now() < end) {
      if (await fn()) return true;
      await sleep(200);
    }
    return false;
  };

  const launched = { pid: 0 };
  try {
    const w = d.windows();
    await sleep(2500);
    // The user has closed the dashboard (tray lifecycle): it must stay hidden throughout.
    w.main?.hide();
    for (const a of ["start", "pauseResume", "stop", "toggleCaptions"] as const) check(!!accel(a), `shortcut ${a} registered (${accel(a) ?? "none"})`);

    // ---------------- E-01: shortcut from another app opens only the compact consent popup
    const startKey = sendKeys(accel("start")!);
    // Use whatever ordinary app the user has focused; if Vinxa itself is focused, open Notepad instead.
    let st = win32([]);
    if (st.foreground.process.toLowerCase().startsWith("electron") || !st.foreground.process) {
      st = win32(["-Launch", "notepad"]);
      launched.pid = st.launched_pid ?? 0;
    }
    d.log(`other app in foreground: ${st.foreground.process}`);
    check(!!st.foreground.process && !st.foreground.process.toLowerCase().startsWith("electron"),
      `another app (${st.foreground.process}) has keyboard focus before the shortcut`);
    st = win32(["-Keys", startKey]);
    check(await waitFor(() => !!d.windows().consent?.isVisible(), 5000), "E-01 shortcut opened the standalone consent popup");
    check(!d.windows().main?.isVisible(), "E-01 dashboard stayed hidden");
    await sleep(800);
    await shot(d.windows().consent, "01-consent-popup");
    const before = await snap();
    check(before.state === "idle" && !before.capture_active, "E-01 nothing captured while the popup is open");

    // Cancel path
    await d.windows().consent!.webContents.executeJavaScript(`[...document.querySelectorAll("button")].find(b => b.textContent.trim() === "Cancel").click()`, true);
    check(await waitFor(() => !d.windows().consent, 3000), "E-01 Cancel closes the popup");
    check((await snap()).state === "idle", "E-01 Cancel starts nothing");

    // Accept path
    win32(["-Keys", startKey]);
    check(await waitFor(() => !!d.windows().consent?.isVisible(), 5000), "E-01 popup reopened by shortcut");
    const cw = d.windows().consent!;
    await waitFor(async () => (await cw.webContents.executeJavaScript(`!!document.querySelector("input[type=checkbox]")`, true)) as boolean, 8000);
    const disabled = await cw.webContents.executeJavaScript(`[...document.querySelectorAll("button")].find(b => b.textContent.includes("Start recording")).disabled`, true);
    check(disabled === true, "E-01 Start disabled until consent ticked");
    await cw.webContents.executeJavaScript(`document.querySelector("input[type=checkbox]").click()`, true);
    await sleep(200);
    await cw.webContents.executeJavaScript(`[...document.querySelectorAll("button")].find(b => b.textContent.includes("Start recording")).click()`, true);
    check(await waitFor(async () => (await snap()).state === "recording", 15000), "E-01 accepting consent started recording");
    const sid = (await snap()).active_session?.id ?? "";
    check(await waitFor(() => !d.windows().consent, 3000), "E-01 popup closed after start");
    check(!d.windows().main?.isVisible(), "E-01 dashboard still hidden after start");

    // ---------------- E-03: overlay visible, topmost, above the focused app, focus not stolen
    await sleep(1500);
    const ov = () => d.windows().overlay;
    st = win32(["-Hwnds", hwnd(ov())]);
    const o = st.windows[0];
    check(!!o?.visible, "E-03 caption window visible (Win32 IsWindowVisible)");
    check(!!o?.topmost, "E-03 caption window has WS_EX_TOPMOST");
    check(!!o && o.rank >= 0 && o.rank < st.foreground.rank, `E-03 caption window above the focused app in z-order (overlay rank ${o?.rank}, ${st.foreground.process} rank ${st.foreground.rank})`);
    check(!st.foreground.process.toLowerCase().startsWith("electron"), `E-03 focus not stolen (foreground: ${st.foreground.process})`);
    await shot(ov(), "02-overlay-listening");

    // Silence: before any speech arrives and between lines the overlay stays up with a status
    const statusText = await ov()!.webContents.executeJavaScript(`document.body.innerText`, true) as string;
    check(/Listening|Speaking|Transcribing/.test(statusText), "E-03 overlay shows a live status while no caption is on screen yet");

    // Drag/resize (programmatic window move, like a drag ends) and persistence
    ov()!.setBounds({ x: 80, y: 80, width: 560, height: 200 });
    await sleep(1200);
    const prefs = JSON.parse(readFileSync(join(d.userData, "preferences.json"), "utf8")) as { overlayBounds?: { x: number; width: number } };
    const near = (a: number | undefined, b: number) => a !== undefined && Math.abs(a - b) <= 4; // DPI scaling rounds by 1–2 px
    check(near(prefs.overlayBounds?.x, 80) && near(prefs.overlayBounds?.width, 560),
      `E-03 moved/resized bounds remembered (${JSON.stringify(prefs.overlayBounds)})`);
    check(ov()!.isResizable() && ov()!.isMovable(), "E-03 caption window is movable and resizable");

    // Hide / restore with the captions shortcut from the other app
    const capKey = sendKeys(accel("toggleCaptions")!);
    win32(["-Keys", capKey]);
    check(await waitFor(() => !ov()!.isVisible(), 3000), "E-03 captions shortcut hides only the caption window");
    st = win32(["-Hwnds", hwnd(d.windows().badge)]);
    check(!!st.windows[0]?.visible && !!st.windows[0]?.topmost, "E-03 recording badge visible and topmost while captions hidden");
    check((await snap()).state === "recording", "E-03 recording continues while captions hidden");
    check(!d.windows().main?.isVisible(), "E-03 dashboard not opened by captions shortcut");
    win32(["-Keys", capKey]);
    check(await waitFor(() => ov()!.isVisible(), 3000), "E-03 captions shortcut restores the caption window");

    // ---------------- E-02: rescan and audio restart during the session
    const dev = await d.backend.request<{ devices: unknown[]; scanned_at: string }>("GET", "/devices");
    check(dev.devices.length >= 2 && !!dev.scanned_at, "E-02 device rescan works during a recording (no restart)");
    await d.backend.request("POST", "/recording/restart-audio", { session_id: sid });
    const after = await snap();
    check(after.state === "recording" && after.active_session?.id === sid, "E-02 audio restart keeps the same session");

    // Captions from real Gnani on replayed audio
    check(await waitFor(async () => (await d.backend.request<{ total: number }>("GET", `/sessions/${sid}/segments`)).total >= 3, 30000),
      "captions transcribed after restart");
    await shot(ov(), "03-overlay-captions");

    // Pause / resume via shortcut from the other app
    const prKey = sendKeys(accel("pauseResume")!);
    win32(["-Keys", prKey]);
    check(await waitFor(async () => (await snap()).state === "paused", 8000), "pause shortcut pauses");
    check(ov()!.isVisible(), "E-03 caption window stays visible while paused");
    await shot(ov(), "04-overlay-paused");
    win32(["-Keys", prKey]);
    check(await waitFor(async () => (await snap()).state === "recording", 15000), "pause shortcut resumes");

    // Bring the "other app" to the front again and confirm captions are still on top.
    st = win32(["-Hwnds", hwnd(ov())]);
    check(!!st.windows[0] && st.windows[0].rank < st.foreground.rank, `E-03 still above ${st.foreground.process} after more interaction`);

    await sleep(12000);
    win32(["-Keys", sendKeys(accel("stop")!)]);
    check(await waitFor(async () => (await snap()).state === "idle", 15000), "stop shortcut saves the session");
    check(!d.windows().main?.isVisible(), "dashboard still hidden after stop");

    let session: Session | null = null;
    await waitFor(async () => {
      session = (await d.backend.request<{ session: Session }>("GET", `/sessions/${sid}`)).session;
      return session.notes_status === "ready" || session.notes_status === "failed";
    }, 90000);
    const s = session as Session | null;
    check(!!s && s.segment_count > 0, `transcript saved (${s?.segment_count ?? 0} lines)`);
    check(s?.notes_status === "ready", `notes ${s?.notes_status}`);
    check(await waitFor(() => !ov()!.isVisible(), 9000), "caption window hides itself a few seconds after stop");
  } catch (e) {
    d.log(`FAIL exception ${e instanceof Error ? e.message : String(e)}`);
    ok = false;
  } finally {
    if (launched.pid) spawnSync("taskkill", ["/PID", String(launched.pid), "/F"]); // only the Notepad this run opened
  }
  d.log(ok ? "SMOKE PASS" : "SMOKE FAIL");
  return ok;
}
