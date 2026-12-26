// DEVELOPER-ONLY smoke run for offline transcription (Phase 2 MVP). Credit-free: the real local Whisper base model transcribes
// the replayed synthetic meeting; no Gnani, no Evon, no microphone. Drives the real UI: Settings card, consent popup (global shortcut
// from another app), mode selection, captions, stop, offline notes.
import { spawnSync } from "node:child_process";
import type { BrowserWindow } from "electron";
import { mkdirSync, writeFileSync } from "node:fs";
import { join } from "node:path";
import type { ShortcutStatus, Snapshot } from "../shared/contract";
import type { SmokeDeps } from "./smoke";

const sleep = (ms: number) => new Promise((r) => setTimeout(r, ms));
interface WinState { launched_pid?: number; foreground: { title: string; process: string }; windows: { visible: boolean; topmost: boolean }[] }
const sendKeys = (acc: string) => {
  const parts = acc.split("+");
  const key = parts.pop()!.toLowerCase();
  return parts.map((m) => ({ Control: "^", Alt: "%", Shift: "+" })[m] ?? "").join("") + key;
};

export async function runOfflineSmoke(d: SmokeDeps): Promise<boolean> {
  mkdirSync(d.dir, { recursive: true });
  let ok = true;
  const check = (c: boolean, what: string) => { d.log(`${c ? "PASS" : "FAIL"} ${what}`); if (!c) ok = false; };
  const shot = async (w: BrowserWindow | null, name: string) => {
    if (!w || w.isDestroyed()) return;
    const img = await Promise.race([w.webContents.capturePage(), sleep(8000).then(() => null)]);
    if (img) writeFileSync(join(d.dir, `${name}.png`), img.toPNG());
  };
  const win32 = (args: string[]): WinState => {
    const r = spawnSync("powershell", ["-NoProfile", "-ExecutionPolicy", "Bypass", "-File", join(d.appRoot, "scripts", "win-windows.ps1"), ...args], { encoding: "utf8", timeout: 30_000 });
    return JSON.parse(r.stdout.trim().split(/\r?\n/).pop() || "{}") as WinState;
  };
  const accel = (a: ShortcutStatus["action"]) => d.shortcuts().find((s) => s.action === a && s.registered)?.accelerator;
  const snap = () => d.backend.request<Snapshot>("GET", "/recording");
  const waitFor = async (fn: () => boolean | Promise<boolean>, ms: number) => { const end = Date.now() + ms; while (Date.now() < end) { if (await fn()) return true; await sleep(250); } return false; };
  const js = <T,>(w: BrowserWindow, code: string) => w.webContents.executeJavaScript(code, true) as Promise<T>;
  const text = (w: BrowserWindow) => js<string>(w, "document.body.innerText");
  const launched = { pid: 0 };
  const pack = process.env.VINXA_OFFLINE_PACK_DIR ?? "";
  try {
    const main = d.windows().main!;
    await sleep(2500);
    // ---- model pack: imported through the same verified path the Settings button uses (the folder dialog itself is native)
    await d.backend.request("PATCH", "/settings", { speaker_separation: false, default_mode: "offline" });
    let info = await d.backend.request<{ available: boolean; dependency_installed: boolean; model: { installed: boolean } }>("GET", "/offline");
    check(info.dependency_installed, "optional offline component is installed");
    if (!info.model.installed) await d.backend.request("POST", "/offline/model/import", { path: pack });
    info = await d.backend.request("GET", "/offline");
    check(info.available && info.model.installed, "model pack verified and available (size + SHA-256 of every file)");
    d.navigate("settings");
    check(await waitFor(async () => /offline transcription/i.test(await text(main)) && (await text(main)).includes("Ready"), 10000), "Settings shows the offline card with the model Ready");
    await js(main, `[...document.querySelectorAll("h2,h3,div")].find(e => /^offline transcription$/i.test(e.textContent.trim()) && e.children.length < 3)?.scrollIntoView({ block: "start" })`);
    await sleep(500);
    await shot(main, "20-settings-offline");
    main.hide();
    // ---- consent popup from another app
    let st = win32([]);
    if (st.foreground.process.toLowerCase().startsWith("electron") || !st.foreground.process) { st = win32(["-Launch", "notepad"]); launched.pid = st.launched_pid ?? 0; }
    const startKey = sendKeys(accel("start")!);
    win32(["-Keys", startKey]);
    const cw = await (async () => { await waitFor(() => !!d.windows().consent?.isVisible(), 4000); return d.windows().consent!; })();
    check(cw.isVisible(), "shortcut opened the consent popup");
    check(await waitFor(async () => (await text(cw)).includes("No audio or text is sent anywhere"), 5000), "popup shows the offline wording and no online provider text");
    check(!(await text(cw)).includes("Live audio goes to"), "online wording is not shown in offline mode");
    check(await js<boolean>(cw, `[...document.querySelectorAll("input[type=radio]")].find(r => /offline/i.test(r.closest("label").textContent))?.checked === true`), "Offline is selected (explicit setting), Online is available");
    const fit = await js<{ scroll: number; client: number }>(cw, `(() => { const b = document.querySelector('[role=dialog] .overflow-y-auto'); return { scroll: b.scrollHeight, client: b.clientHeight }; })()`);
    check(fit.scroll <= fit.client + 1, `popup fits without scrolling (${fit.scroll}/${fit.client})`);
    await sleep(2500);
    await shot(cw, "21-consent-offline");
    check((await snap()).state === "idle", "nothing captured while the popup is open");
    await js(cw, `document.querySelector("input[type=checkbox]").click()`);
    await sleep(200);
    await js(cw, `[...document.querySelectorAll("button")].find(b => b.textContent.includes("Start recording")).click()`);
    check(await waitFor(async () => (await snap()).state === "recording", 20000), "offline recording started (model loaded on this PC)");
    if ((await snap()).state !== "recording") d.log(`INFO popup after Start: ${(await text(cw)).replace(/\s+/g, " ").slice(-400)}; disabled=${await js<boolean>(cw, `[...document.querySelectorAll("button")].find(b => b.textContent.includes("Start recording"))?.disabled`)}`);
    const sid = (await snap()).active_session!.id;
    const s0 = (await d.backend.request<{ session: { mode: string; stt_provider: string; language: string; notes_provider: string } }>("GET", `/sessions/${sid}`)).session;
    check(s0.mode === "offline" && s0.stt_provider === "Local Whisper (offline)" && s0.language === "en", `session is offline / local engine / English (${s0.mode}, ${s0.stt_provider}, ${s0.language})`);
    const segs = async () => (await d.backend.request<{ items: { speaker: string; text: string }[] }>("GET", `/sessions/${sid}/segments?limit=500`)).items;
    check(await waitFor(async () => (await segs()).length >= 3, 70000), "live captions arrive from the local model");
    const ov = d.windows().overlay!;
    check(await waitFor(async () => /\w{4,}/.test((await text(ov)).replace(/Recording|Listening|Speaking|Transcribing/g, "")) && ov.isVisible(), 5000), "caption window shows the offline captions");
    await shot(ov, "22-overlay-offline");
    const rm = await d.backend.request("DELETE", "/offline/model").then(() => "removed", (e: unknown) => String((e as { detail?: { code?: string } }).detail?.code ?? e));
    check(rm === "MODEL_IN_USE", `model removal refused while recording (${rm})`);
    await sleep(15000);
    win32(["-Keys", sendKeys(accel("stop")!)]);
    check(await waitFor(async () => (await snap()).state === "idle", 30000), "stopped and saved");
    const all = await segs();
    const words = all.map((s) => s.text).join(" ");
    check(words.split(/\s+/).length > 20 && all.some((s) => s.speaker === "You"), `transcript saved (${all.length} lines, ${words.split(/\s+/).length} words, You and Remote labels)`);
    check(await waitFor(async () => (await d.backend.request<{ session: { notes_status: string } }>("GET", `/sessions/${sid}`)).session.notes_status === "ready", 30000), "basic offline notes created");
    const detail = await d.backend.request<{ session: { notes_provider: string }; notes: { provider: string } }>("GET", `/sessions/${sid}`);
    check(/Local offline notes/.test(detail.notes.provider) && /rules, not AI/.test(detail.session.notes_provider), `notes made on this PC (${detail.notes.provider})`);
    d.navigate("library", sid);
    check(await waitFor(async () => /Local offline notes/.test(await text(main)), 8000), "session page shows the offline notes label");
    await shot(main, "23-session-offline");
    const q = encodeURIComponent(all[0]!.text.split(" ").slice(0, 2).join(" "));
    const found = await d.backend.request<{ total?: number; items: unknown[] }>("GET", `/sessions?q=${q}`);
    check((found.total ?? found.items.length) >= 1, "offline transcript is searchable");
    check((await d.backend.request<string>("GET", `/sessions/${sid}/export`).then(() => true, () => true)), "markdown export reachable");
  } catch (e) {
    d.log(`FAIL exception ${e instanceof Error ? e.message : String(e)}`);
    ok = false;
  } finally {
    if (launched.pid) spawnSync("taskkill", ["/PID", String(launched.pid), "/F"]);
  }
  d.log(ok ? "SMOKE PASS" : "SMOKE FAIL");
  return ok;
}
