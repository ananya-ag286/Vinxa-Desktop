// DEVELOPER-ONLY smoke run (unpackaged builds with VINXA_SMOKE_DIR set). Never active in packaged apps.
// Drives the real backend through consent -> start -> captions -> pause/resume -> stop -> notes, using the
// developer WAV replay devices, and writes screenshots of each window to VINXA_SMOKE_DIR.
import type { BrowserWindow } from "electron";
import { mkdirSync, writeFileSync } from "node:fs";
import { join } from "node:path";
import type { MainPush, Session, Snapshot } from "../shared/contract";
import type { Backend } from "./backend";

export interface SmokeDeps {
  dir: string;
  backend: Backend;
  windows: () => { main: BrowserWindow | null; overlay: BrowserWindow | null; badge: BrowserWindow | null };
  push: (msg: MainPush, targets?: BrowserWindow[]) => void;
  showCaptions: (show: boolean) => void;
  log: (line: string) => void;
}

const sleep = (ms: number) => new Promise((r) => setTimeout(r, ms));

export async function runSmoke(d: SmokeDeps): Promise<boolean> {
  mkdirSync(d.dir, { recursive: true });
  const shot = async (win: BrowserWindow | null, name: string) => {
    if (!win || win.isDestroyed()) return;
    const img = await win.webContents.capturePage();
    writeFileSync(join(d.dir, `${name}.png`), img.toPNG());
    d.log(`screenshot ${name}.png ${img.getSize().width}x${img.getSize().height}`);
  };
  const w = d.windows();
  let ok = true;
  const check = (cond: boolean, what: string) => {
    d.log(`${cond ? "PASS" : "FAIL"} ${what}`);
    if (!cond) ok = false;
  };
  try {
    await sleep(2500);
    await shot(w.main, "01-record-idle");
    const devices = await d.backend.request<{ devices: { id: string; source: string }[] }>("GET", "/devices");
    const mic = devices.devices.find((x) => x.source === "mic")?.id;
    const sys = devices.devices.find((x) => x.source === "system")?.id;
    check(!!mic && !!sys, "replay devices listed");
    if (!mic || !sys) return false;

    // Drive the real UI: type a title, open consent, verify Start is disabled until the box is ticked, then confirm.
    const ui = (js: string) => w.main!.webContents.executeJavaScript(js, true);
    await ui(`(() => { const i = document.getElementById("rec-title"); const set = Object.getOwnPropertyDescriptor(HTMLInputElement.prototype, "value").set;
      set.call(i, "Launch plan review"); i.dispatchEvent(new Event("input", { bubbles: true })); })()`);
    d.push({ kind: "open-consent" });
    await sleep(800);
    await shot(w.main, "02-consent");
    const disabledBefore = await ui(`[...document.querySelectorAll('[role=dialog] button')].find(b => b.textContent.includes("Start recording"))?.disabled`);
    check(disabledBefore === true, "consent: Start disabled until participants' consent is confirmed");
    const before = await d.backend.request<Snapshot>("GET", "/recording");
    check(before.state === "idle" && !before.capture_active, "consent: nothing captured while dialog is open");
    await ui(`document.querySelector('[role=dialog] input[type=checkbox]').click()`);
    await sleep(200);
    await ui(`[...document.querySelectorAll('[role=dialog] button')].find(b => b.textContent.includes("Start recording")).click()`);
    let snap: Snapshot | null = null;
    for (let i = 0; i < 40; i++) {
      snap = await d.backend.request<Snapshot>("GET", "/recording");
      if (snap.state === "recording" || snap.state === "error") break;
      await sleep(250);
    }
    check(snap?.state === "recording", "recording started from the consent dialog (renderer -> IPC -> backend)");
    const start = { session_id: snap?.active_session?.id ?? "" };
    if (!start.session_id) return false;
    d.showCaptions(true);
    await sleep(16_000);
    await shot(w.main, "03-recording");
    await shot(w.overlay, "04-overlay");

    await d.backend.request("POST", "/recording/pause", { session_id: start.session_id });
    const paused = await d.backend.request<Snapshot>("GET", "/recording");
    check(paused.state === "paused" && !paused.capture_active, "pause closes capture");
    d.showCaptions(false);
    await sleep(800);
    check(!!w.badge?.isVisible(), "badge visible while captions hidden");
    await shot(w.badge, "05-badge");
    d.showCaptions(true);
    await d.backend.request("POST", "/recording/resume", { session_id: start.session_id });
    await sleep(20_000);
    await d.backend.request("POST", "/recording/stop", { session_id: start.session_id });

    let session: Session | null = null;
    for (let i = 0; i < 60; i++) {
      session = (await d.backend.request<{ session: Session }>("GET", `/sessions/${start.session_id}`)).session;
      if (session.notes_status === "ready" || session.notes_status === "failed") break;
      await sleep(1000);
    }
    check(!!session && session.segment_count > 0, `transcript saved (${session?.segment_count ?? 0} lines)`);
    check(session?.notes_status === "ready", `notes ${session?.notes_status}`);
    d.push({ kind: "navigate", to: "library", sessionId: start.session_id });
    await sleep(1500);
    await shot(w.main, "06-session");
    d.push({ kind: "navigate", to: "library" });
    await sleep(1000);
    await shot(w.main, "07-library");
    d.push({ kind: "navigate", to: "settings" });
    await sleep(1000);
    await shot(w.main, "08-settings");
  } catch (e) {
    d.log(`FAIL exception ${e instanceof Error ? e.message : String(e)}`);
    ok = false;
  }
  d.log(ok ? "SMOKE PASS" : "SMOKE FAIL");
  return ok;
}
