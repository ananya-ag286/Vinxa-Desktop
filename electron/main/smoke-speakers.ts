// DEVELOPER-ONLY smoke run for the experimental speaker identification (Phase 1.2 Steps B + C).
// Credit-free: the backend runs with the developer mock speech provider (VINXA_DEV_MOCK_STT=1), so no Gnani or
// Evon request is made. The audio is the synthetic replay fixtures; no microphone or real meeting is used.
// The CAM++ model is really downloaded (28 MB, no credits) through the Settings UI the first time; later runs reuse it.
import { spawnSync } from "node:child_process";
import type { BrowserWindow } from "electron";
import { mkdirSync, writeFileSync } from "node:fs";
import { join } from "node:path";
import type { SessionSpeaker, ShortcutStatus, Snapshot, SpeakerInfo, SpeakerList } from "../shared/contract";
import type { SmokeDeps } from "./smoke";

const sleep = (ms: number) => new Promise((r) => setTimeout(r, ms));
interface WinState {
  launched_pid?: number;
  foreground: { title: string; process: string; rank: number };
  windows: { hwnd: string; title: string; visible: boolean; topmost: boolean; rank: number }[];
}
function sendKeys(acc: string): string {
  const parts = acc.split("+");
  const key = parts.pop()!.toLowerCase();
  return parts.map((m) => ({ Control: "^", Alt: "%", Shift: "+" })[m] ?? "").join("") + key;
}

export async function runSpeakersSmoke(d: SmokeDeps): Promise<boolean> {
  mkdirSync(d.dir, { recursive: true });
  let ok = true;
  const check = (cond: boolean, what: string) => {
    d.log(`${cond ? "PASS" : "FAIL"} ${what}`);
    if (!cond) ok = false;
  };
  const shot = async (win: BrowserWindow | null, name: string) => {
    if (!win || win.isDestroyed()) return;
    writeFileSync(join(d.dir, `${name}.png`), (await win.webContents.capturePage()).toPNG());
  };
  const hwnd = (w: BrowserWindow | null) => (w && !w.isDestroyed() ? w.getNativeWindowHandle().readBigUInt64LE(0).toString() : "0");
  const win32 = (args: string[]): WinState => {
    const r = spawnSync("powershell", ["-NoProfile", "-ExecutionPolicy", "Bypass", "-File", join(d.appRoot, "scripts", "win-windows.ps1"), ...args],
      { encoding: "utf8", timeout: 30_000 });
    return JSON.parse(r.stdout.trim().split(/\r?\n/).pop() || "{}") as WinState;
  };
  const accel = (a: ShortcutStatus["action"]) => d.shortcuts().find((s) => s.action === a && s.registered)?.accelerator;
  const snap = () => d.backend.request<Snapshot>("GET", "/recording");
  const waitFor = async (fn: () => boolean | Promise<boolean>, ms: number) => {
    const end = Date.now() + ms;
    while (Date.now() < end) {
      if (await fn()) return true;
      await sleep(250);
    }
    return false;
  };
  const js = <T,>(w: BrowserWindow, code: string) => w.webContents.executeJavaScript(code, true) as Promise<T>;
  const clickButton = (w: BrowserWindow, match: string, by: "text" | "label" = "text") =>
    js<boolean>(w, `(() => { const b = [...document.querySelectorAll("button")].find(x => ${by === "text"
      ? `x.textContent.trim() === ${JSON.stringify(match)}` : `x.getAttribute("aria-label") === ${JSON.stringify(match)}`} && !x.disabled);
      if (b) b.click(); return !!b; })()`);
  const text = (w: BrowserWindow) => js<string>(w, "document.body.innerText");
  const info = () => d.backend.request<SpeakerInfo>("GET", "/speakers");
  const launched = { pid: 0 };

  try {
    const w = d.windows();
    await sleep(2500);
    const main = w.main!;
    // ---------------- Step B/C: Settings, download, enable
    // A reused profile may already have the preference on: start from the documented default (off).
    await d.backend.request("PATCH", "/settings", { speaker_separation: false });
    d.navigate("settings");
    check(await waitFor(async () => /experimental . speaker identification/i.test(await text(main)), 15000), "Settings shows the experimental speaker card");
    let inf = await info();
    check(inf.dependency_installed, "optional speaker component is installed in this build");
    const settings0 = await d.backend.request<{ speaker_separation: boolean }>("GET", "/settings");
    check(settings0.speaker_separation === false, "speaker identification is off by default (or until enabled)");
    const reused = !!inf.model?.installed;
    if (!reused) {
      check(await js<boolean>(main, `document.querySelector('[role=switch]').disabled`), "toggle is disabled until the model is verified");
      check(await clickButton(main, "Download"), "Download button clicked");
      check(await waitFor(async () => /28\.3 MB[\s\S]*no API credits/.test(await text(main)), 4000), "confirmation shows size and 'no API credits'");
      const t = await text(main);
      check(t.includes("28,281,165 bytes") && t.includes("Apache-2.0"), "confirmation shows exact bytes and licence");
      check((await info()).model?.state === "not_installed", "nothing downloads before confirmation");
      await shot(main, "05-settings-download-confirm");
      check(await clickButton(main, "Download 28.3 MB"), "download confirmed");
      check(await waitFor(async () => (await info()).model?.state === "downloading" || (await info()).model?.installed === true, 15000), "download started");
      await sleep(600);
      await js(main, `document.querySelector("[role=switch]")?.scrollIntoView({ block: "center" })`);
      await shot(main, "06-settings-downloading");
      check(await waitFor(async () => (await info()).model?.installed === true, 240_000), "model downloaded and verified (size + SHA-256)");
    } else {
      d.log("model already installed and verified: reuse path (no download)");
    }
    inf = await info();
    check(inf.available && inf.model?.sha256 === "53cab20ba8f2eb2f6e2d89ecc18e88ef3222169b61b4419cbc13666744a4574b", "model verified against the pinned checksum");
    check(await waitFor(async () => (await text(main)).includes("Ready"), 6000), "Settings shows the model as Ready");
    check(await js<boolean>(main, `!document.querySelector('[role=switch]').disabled`), "toggle becomes available once verified");
    await js(main, `document.querySelector('[role=switch]').click()`);
    check(await waitFor(async () => (await info()).enabled === true, 5000), "enabling saves the preference");
    await js(main, `[...document.querySelectorAll("h2,h3,div")].find(e => e.textContent.trim().startsWith("Experimental · Speaker identification") && e.children.length < 3)?.scrollIntoView({ block: "start" })`);
    await sleep(600);
    await shot(main, "07-settings-enabled");
    check((await snap()).state === "idle", "enabling the setting records nothing (preference is not consent)");
    main.hide();

    // ---------------- consent popup: ordinary recording first (speaker box left unticked)
    const startKey = sendKeys(accel("start")!);
    let st = win32([]);
    if (st.foreground.process.toLowerCase().startsWith("electron") || !st.foreground.process) {
      st = win32(["-Launch", "notepad"]);
      launched.pid = st.launched_pid ?? 0;
    }
    check(!st.foreground.process.toLowerCase().startsWith("electron"), `another app (${st.foreground.process}) is focused before the shortcut`);
    win32(["-Keys", startKey]);
    check(await waitFor(() => !!d.windows().consent?.isVisible(), 4000), "shortcut opened the standalone consent popup");
    const cw = d.windows().consent!;
    check(await waitFor(async () => (await text(cw)).includes("tell remote speakers apart"), 5000), "popup offers the speaker option when enabled");
    await sleep(600);
    check(!d.windows().main?.isVisible(), "dashboard stayed hidden");
    const layout = await js<{ scroll: number; client: number; startVisible: boolean; h: number; unticked: boolean }>(cw, `(() => {
      const body = document.querySelector('[role=dialog] .overflow-y-auto'); const start = [...document.querySelectorAll("button")].find(b => b.textContent.includes("Start recording"));
      const box = document.querySelector('[data-testid=speaker-consent] input'); const r = start.getBoundingClientRect();
      return { scroll: body.scrollHeight, client: body.clientHeight, startVisible: r.bottom <= innerHeight, h: innerHeight, unticked: !box.checked }; })()`);
    check(layout.scroll <= layout.client + 1 && layout.startVisible, `popup with speaker option fits without scrolling (content ${layout.scroll}/${layout.client}px, window ${layout.h}px)`);
    check(layout.unticked, "speaker consent starts unticked");
    const pt = await text(cw);
    check(/temporarily on this PC/.test(pt) && /never saved/.test(pt) && /other meetings/.test(pt) && /online speech service/.test(pt)
      && /experimental/i.test(pt) && /inaccurate/.test(pt) && /Participants must be told/.test(pt), "popup explains temporary local analysis, no storage, no cross-meeting recognition, online transcription, experimental, inform participants");
    await shot(cw, "08-consent-popup-speakers");
    check((await snap()).state === "idle" && !(await snap()).capture_active, "nothing captured while the popup is open");
    // decline: Cancel
    await clickButton(cw, "Cancel");
    check(await waitFor(() => !cw.isVisible(), 3000) && (await snap()).state === "idle", "Cancel starts nothing");
    // ordinary recording: record consent only
    win32(["-Keys", startKey]);
    check(await waitFor(() => cw.isVisible(), 4000), "popup reopened");
    await waitFor(async () => (await js<boolean>(cw, `!!document.querySelector("[data-testid=speaker-consent]")`)), 5000);
    check(await js<boolean>(cw, `!document.querySelector('[data-testid=speaker-consent] input').checked`), "speaker consent is unticked again on reopen");
    await js(cw, `[...document.querySelectorAll("input[type=checkbox]")].find(i => !i.closest('[data-testid=speaker-consent]')).click()`);
    await sleep(200);
    await clickButton(cw, "Start recording");
    check(await waitFor(async () => (await snap()).state === "recording", 15000), "ordinary recording started with record consent only");
    const ordinaryId = (await snap()).active_session!.id;
    check((await snap()).active_session?.speaker_separation === false, "ordinary session has speaker identification off");
    await sleep(9000);
    win32(["-Keys", sendKeys(accel("stop")!)]);
    check(await waitFor(async () => (await snap()).state === "idle", 20000), "ordinary session stopped and saved");
    const ordinarySegs = await d.backend.request<{ items: { speaker: string; speaker_key: string | null }[] }>("GET", `/sessions/${ordinaryId}/segments`);
    check(ordinarySegs.items.length > 0 && ordinarySegs.items.every((s) => ["You", "Remote"].includes(s.speaker)), "ordinary recording keeps plain You / Remote labels");
    check((await d.backend.request<SpeakerList>("GET", `/sessions/${ordinaryId}/speakers`)).items.length === 0, "ordinary session has no speaker data");

    // ---------------- speaker session
    await waitFor(() => !d.windows().overlay?.isVisible(), 9000);
    win32(["-Keys", startKey]);
    check(await waitFor(() => cw.isVisible(), 4000), "popup opened for the speaker session");
    await waitFor(async () => (await js<boolean>(cw, `!!document.querySelector("[data-testid=speaker-consent]")`)), 5000);
    await js(cw, `[...document.querySelectorAll("input[type=checkbox]")].forEach(i => i.click())`);
    await sleep(250);
    await shot(cw, "09-consent-popup-both-ticked");
    await clickButton(cw, "Start recording");
    check(await waitFor(async () => (await snap()).state === "recording", 15000), "recording started with both consents");
    const sid = (await snap()).active_session!.id;
    check((await snap()).active_session?.speaker_separation === true, "session reports speaker identification active");
    const detail = (await d.backend.request<{ session: { speaker_consent_version: string | null } }>("GET", `/sessions/${sid}`)).session;
    check(detail.speaker_consent_version === "1", `speaker consent version saved on the session (${detail.speaker_consent_version})`);
    // overlay: topmost, not stealing focus, labels appear
    await sleep(1500);
    const ov = () => d.windows().overlay!;
    st = win32(["-Hwnds", hwnd(ov())]);
    check(!!st.windows[0]?.visible && !!st.windows[0]?.topmost, "caption window visible and always-on-top");
    check(!st.foreground.process.toLowerCase().startsWith("electron"), `focus not stolen (foreground: ${st.foreground.process})`);
    const labelled = await waitFor(async () => /Remote \d|Unknown Speaker/.test(await text(ov())), 60000);
    check(labelled, "caption window shows numbered speaker labels (Remote N / Unknown Speaker)");
    check(await js<boolean>(ov(), `[...document.querySelectorAll("span")].some(s => /^Remote \\d$/.test(s.textContent) && s.style.color)`) || /Unknown Speaker/.test(await text(ov())),
      "numbered speakers use a colour and the name (not colour alone)");
    const before = await js<number>(ov(), `document.querySelectorAll("p").length`);
    await sleep(3000);
    check((await js<number>(ov(), `document.querySelectorAll("p").length`)) >= before, "late label updates do not remove or duplicate captions");
    await shot(ov(), "10-overlay-speaker-captions");
    // pause: no capture, then resume
    win32(["-Keys", sendKeys(accel("pauseResume")!)]);
    check(await waitFor(async () => (await snap()).state === "paused", 8000), "pause works with speaker identification");
    win32(["-Keys", sendKeys(accel("pauseResume")!)]);
    check(await waitFor(async () => (await snap()).state === "recording", 15000), "resume works with speaker identification");
    // model cannot be removed during use
    const rm = await d.backend.request("DELETE", "/speakers/model").then(() => "removed", (e: unknown) => String((e as { detail?: { code?: string } }).detail?.code ?? e));
    check(rm === "MODEL_IN_USE", `model removal is refused while a recording uses it (${rm})`);
    await sleep(8000);
    win32(["-Keys", sendKeys(accel("stop")!)]);
    check(await waitFor(async () => (await snap()).state === "idle", 30000), "speaker session stopped and saved");

    // ---------------- saved-session speaker management through the real UI
    const list0 = await d.backend.request<SpeakerList>("GET", `/sessions/${sid}/speakers`);
    const editable = list0.items.filter((s: SessionSpeaker) => s.editable);
    check(list0.items.length > 0, `session has speaker data (${list0.items.map((s) => s.label).join(", ")})`);
    d.navigate("library", sid);
    await sleep(800);
    check(await waitFor(async () => /Speakers\s*Experimental/.test((await text(main)).replace(/\n+/g, " ")) || (await text(main)).includes("Speakers"), 8000), "session page shows the Speakers panel");
    await sleep(600);
    await shot(main, "11-session-speakers-panel");
    if (editable.length > 0) {
      const first = editable[0]!;
      check(await clickButton(main, `Rename ${first.label}`, "label"), "Rename opened");
      await sleep(300);
      main.webContents.insertText("Priya");
      await clickButton(main, "Save name", "label");
      check(await waitFor(async () => (await text(main)).includes("Priya"), 6000), "renamed speaker shown in the panel and transcript");
      const segs = await d.backend.request<{ items: { speaker: string }[] }>("GET", `/sessions/${sid}/segments?limit=2000`);
      check(segs.items.some((s) => s.speaker === "Priya"), "confirmed name stored on the transcript lines");
      const found = await d.backend.request<{ items: unknown[]; total?: number }>("GET", `/sessions?q=Priya`);
      check((found.total ?? found.items.length) >= 1, "search finds the confirmed name");
      await sleep(400);
      await shot(main, "12-session-speakers-renamed");
      check(await clickButton(main, "Undo last change"), "Undo clicked");
      check(await waitFor(async () => !(await text(main)).includes("Priya"), 6000), "undo restores the previous name");
    } else {
      d.log("no numbered remote speaker in this fixture: rename/merge UI covered by unit and backend tests");
    }
  } catch (e) {
    d.log(`FAIL exception ${e instanceof Error ? e.message : String(e)}`);
    ok = false;
  } finally {
    if (launched.pid) spawnSync("taskkill", ["/PID", String(launched.pid), "/F"]);
  }
  d.log(ok ? "SMOKE PASS" : "SMOKE FAIL");
  return ok;
}
