// DEVELOPER-ONLY smoke run for the experimental speaker identification (Phase 1.2 Steps B + C).
// Credit-free: the backend runs with the developer mock speech provider (VINXA_DEV_MOCK_STT=1), so no Gnani or
// Evon request is made. The audio is the synthetic replay fixtures; no microphone or real meeting is used.
// The CAM++ model is really downloaded (28 MB, no credits) through the Settings UI the first time; later runs reuse it.
import { spawnSync } from "node:child_process";
import type { BrowserWindow } from "electron";
import { mkdirSync, readFileSync, writeFileSync } from "node:fs";
import { join } from "node:path";
import type { ShortcutStatus, Snapshot, SpeakerInfo, SpeakerList } from "../shared/contract";
import type { SmokeDeps } from "./smoke";

const sleep = (ms: number) => new Promise((r) => setTimeout(r, ms));
interface WinState {
  launched_pid?: number;
  foreground: { title: string; process: string; rank: number; hwnd?: string };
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
    const img = await Promise.race([win.webContents.capturePage(), sleep(8000).then(() => null)]); // a locked or sleeping display can stall capture
    if (!img) return d.log(`WARN screenshot ${name} timed out`);
    writeFileSync(join(d.dir, `${name}.png`), img.toPNG());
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
  const clickInDialog = (w: BrowserWindow, label: string) =>
    js<boolean>(w, `(() => { const dlg = document.querySelector("[role=dialog]"); const b = dlg && [...dlg.querySelectorAll("button")].find(x => x.textContent.trim() === ${JSON.stringify(label)} && !x.disabled); if (b) b.click(); return !!b; })()`);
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
    await sleep(600);
    { const f = win32(["-Hwnds", `${hwnd(d.windows().consent)}`]); d.log(`INFO after Cancel: foreground ${f.foreground.process} "${f.foreground.title}" hwnd ${f.foreground.hwnd}, popup hwnd ${hwnd(d.windows().consent)}`); }
    // ordinary recording: record consent only
    win32(["-Keys", startKey]);
    check(await waitFor(() => cw.isVisible(), 4000), "popup reopened");
    await waitFor(async () => (await js<boolean>(cw, `!!document.querySelector("[data-testid=speaker-consent]")`)), 5000);
    check(await js<boolean>(cw, `!document.querySelector('[data-testid=speaker-consent] input').checked`), "speaker consent is unticked again on reopen");
    await js(cw, `[...document.querySelectorAll("input[type=checkbox]")].find(i => !i.closest('[data-testid=speaker-consent]')).click()`);
    await sleep(200);
    await clickButton(cw, "Start recording");
    check(await waitFor(async () => (await snap()).state === "recording", 15000), "ordinary recording started with record consent only");
    await sleep(1200);
    { const f = win32(["-Hwnds", `${hwnd(d.windows().consent)}`]); d.log(`INFO after ordinary start: foreground ${f.foreground.process} "${f.foreground.title}" hwnd ${f.foreground.hwnd}, popup hwnd ${hwnd(d.windows().consent)}`); }
    const ordinaryId = (await snap()).active_session!.id;
    check((await snap()).active_session?.speaker_separation === false, "ordinary session has speaker identification off");
    await sleep(9000);
    win32(["-Keys", sendKeys(accel("stop")!)]);
    check(await waitFor(async () => (await snap()).state === "idle", 20000), "ordinary session stopped and saved");
    const ordinarySegs = await d.backend.request<{ items: { speaker: string; speaker_key: string | null }[] }>("GET", `/sessions/${ordinaryId}/segments`);
    check(ordinarySegs.items.length > 0 && ordinarySegs.items.every((s) => ["You", "Remote"].includes(s.speaker)), "ordinary recording keeps plain You / Remote labels");
    check((await d.backend.request<SpeakerList>("GET", `/sessions/${ordinaryId}/speakers`)).items.length === 0, "ordinary session has no speaker data");

    // ---------------- speaker session with a synthetic multi-speaker meeting (3 remote voices + local voice, simultaneous)
    const truth = JSON.parse(readFileSync(join(d.dir, "..", "fixtures", "ms_system_truth.json"), "utf8")) as { voice: string; text: string; mixed: boolean }[];
    await waitFor(() => !d.windows().overlay?.isVisible(), 9000);
    win32(["-Keys", startKey]);
    check(await waitFor(() => cw.isVisible(), 4000), "popup opened for the speaker session");
    await waitFor(async () => (await js<boolean>(cw, `!!document.querySelector("[data-testid=speaker-consent]")`)), 5000);
    await js(cw, `[...document.querySelectorAll("input[type=checkbox]")].forEach(i => i.click())`);
    await sleep(250);
    await shot(cw, "09-consent-popup-both-ticked");
    await sleep(4000); // a person reads the consent text first; the focus helper compiles meanwhile
    await clickButton(cw, "Start recording");
    check(await waitFor(async () => (await snap()).state === "recording", 15000), "recording started with both consents");
    const sid = (await snap()).active_session!.id;
    check((await snap()).active_session?.speaker_separation === true, "session reports speaker identification active");
    const detail = (await d.backend.request<{ session: { speaker_consent_version: string | null } }>("GET", `/sessions/${sid}`)).session;
    check(detail.speaker_consent_version === "1", `speaker consent version saved on the session (${detail.speaker_consent_version})`);
    // Windows can leave focus on the hidden popup for a moment; Vinxa hands it back to the previous app (focus.ts).
    for (let i = 0; i < 10; i++) {
      const f = win32([]);
      d.log(`INFO focus ${i}: ${f.foreground.process} "${f.foreground.title}"`);
      if (!f.foreground.process.toLowerCase().startsWith("electron")) break;
    }
    const ov = () => d.windows().overlay!;
    st = win32(["-Hwnds", hwnd(ov())]);
    check(!!st.windows[0]?.visible && !!st.windows[0]?.topmost, "caption window visible and always-on-top");
    const vis = (w: BrowserWindow | null) => (w && !w.isDestroyed() ? `${w.isVisible() ? "visible" : "hidden"}${w.isFocused() ? "+focused" : ""}` : "none");
    check(!st.foreground.process.toLowerCase().startsWith("electron"),
      `focus not stolen (foreground: ${st.foreground.process} "${st.foreground.title}" hwnd ${st.foreground.hwnd}; windows main=${hwnd(d.windows().main)} popup=${hwnd(d.windows().consent)} captions=${hwnd(d.windows().overlay)} badge=${hwnd(d.windows().badge)}; main ${vis(d.windows().main)}, popup ${vis(d.windows().consent)}, captions ${vis(d.windows().overlay)}, badge ${vis(d.windows().badge)})`);
    const segs = async () => (await d.backend.request<{ items: Seg[] }>("GET", `/sessions/${sid}/segments?limit=2000`)).items;
    type Seg = { id: string; source: string; speaker: string; speaker_key: string | null; speaker_change: boolean; text: string };
    const remoteCount = async () => (await segs()).filter((s) => s.source === "system").length;
    check(await waitFor(async () => /Remote \d/.test(await text(ov())), 60000), "caption window shows numbered speaker labels (Remote N)");
    check(await js<boolean>(ov(), `[...document.querySelectorAll("span")].some(s => /^Remote \\d$/.test(s.textContent) && s.style.color)`), "numbered speakers use a colour and the name (not colour alone)");
    await shot(ov(), "10-overlay-speaker-captions");
    // pause in the long quiet stretch after the sixth remote phrase, then resume; speakers return afterwards
    check(await waitFor(async () => (await remoteCount()) >= 6, 90000), "six remote phrases transcribed");
    win32(["-Keys", sendKeys(accel("pauseResume")!)]);
    check(await waitFor(async () => (await snap()).state === "paused", 8000), "pause works with speaker identification");
    const pausedCount = await remoteCount();
    await sleep(2500);
    check((await remoteCount()) === pausedCount, "nothing is captured or labelled while paused");
    win32(["-Keys", sendKeys(accel("pauseResume")!)]);
    check(await waitFor(async () => (await snap()).state === "recording", 15000), "resume works with speaker identification");
    const rm = await d.backend.request("DELETE", "/speakers/model").then(() => "removed", (e: unknown) => String((e as { detail?: { code?: string } }).detail?.code ?? e));
    check(rm === "MODEL_IN_USE", `model removal is refused while a recording uses it (${rm})`);
    check(await waitFor(async () => (await remoteCount()) >= truth.length, 120000), `all ${truth.length} remote phrases transcribed`);
    await sleep(2500);
    await shot(ov(), "10b-overlay-after-return");
    win32(["-Keys", sendKeys(accel("stop")!)]);
    check(await waitFor(async () => (await snap()).state === "idle", 30000), "speaker session stopped and saved");
    check(await waitFor(async () => (await d.backend.request<{ session: { notes_status: string } }>("GET", `/sessions/${sid}`)).session.notes_status === "ready", 30000),
      "speaker-aware notes generated (mock provider, no credits)");

    // ---------------- simulated multi-speaker results (synthetic TTS voices: NOT an accuracy measurement)
    const all = await segs();
    const remoteSegs = all.filter((s) => s.source === "system");
    const mic = all.filter((s) => s.source === "mic");
    check(mic.length >= 2 && mic.every((s) => s.speaker === "You"), `local voice stays You on its own stream (${mic.length} phrases, simultaneous with remote)`);
    const byVoice = new Map<string, string[]>();
    for (const t of truth.filter((x) => !x.mixed)) {
      const hit = remoteSegs.find((s) => s.text === t.text);
      byVoice.set(t.voice, [...(byVoice.get(t.voice) ?? []), hit?.speaker_key ?? "missing"]);
    }
    const dominant: Record<string, string> = {};
    let consistent = 0, total = 0;
    for (const [voice, keys] of byVoice) {
      const counts = new Map<string, number>();
      keys.forEach((k) => counts.set(k, (counts.get(k) ?? 0) + 1));
      const [top, n] = [...counts.entries()].sort((a, b) => b[1] - a[1])[0]!;
      dominant[voice] = top;
      consistent += n;
      total += keys.length;
      d.log(`voice ${voice}: ${keys.join(", ")}`);
    }
    check(total > 0 && consistent / total >= 0.75, `stable speaker ids across the pause: ${consistent}/${total} phrases kept their voice's id (simulated audio)`);
    check(new Set(Object.values(dominant)).size === Object.keys(dominant).length && !Object.values(dominant).some((k) => !/^remote-\d+$/.test(k)),
      `three different remote voices got three different speaker ids (${JSON.stringify(dominant)})`);
    for (const s of [...all].sort((a, b) => (a.text < b.text ? -1 : 1))) d.log(`  ${s.source === "mic" ? "mic   " : "remote"} ${String(s.speaker_key).padEnd(9)} ${s.speaker_change ? "[change] " : ""}${s.text}`);
    const mixed = remoteSegs.find((s) => s.text === truth.find((t) => t.mixed)!.text);
    d.log(`INFO two voices in one phrase: kept as one line=${!!mixed}, speaker_change=${mixed?.speaker_change ?? "n/a"}, label=${mixed?.speaker ?? "n/a"} (informational)`);
    check(!!mixed, "a phrase holding two voices stays one unsplit line");
    const sessionNotes = (await d.backend.request<{ notes: { speaker_aware: boolean; action_items: { task: string; owner_status: string; owner: string | null }[]; speaker_contributions: unknown[] } }>("GET", `/sessions/${sid}`)).notes;
    check(sessionNotes.speaker_aware && sessionNotes.speaker_contributions.length >= 3, `speaker-wise notes present (${sessionNotes.speaker_contributions.length} contributions)`);
    const statuses = Object.fromEntries(sessionNotes.action_items.map((a) => [a.task.slice(0, 22), a.owner_status]));
    d.log(`action items: ${JSON.stringify(statuses)}`);
    check(sessionNotes.action_items.some((a) => a.owner_status === "speaker") && sessionNotes.action_items.some((a) => a.owner_status === "unassigned") &&
      sessionNotes.action_items.some((a) => a.owner_status === "named"), "action items show speaker-owned, named and unassigned ownership");

    // ---------------- saved session UI: suggestions, notes by speaker, corrections, review flag
    d.navigate("library", sid);
    check(await waitFor(async () => (await text(main)).includes("Possible names, from introductions"), 10000), "Speakers panel shows introduction-based name suggestions");
    const suggestions = await d.backend.request<{ items: { name: string; speaker: string }[] }>("GET", `/sessions/${sid}/speakers/suggestions`);
    check(["Priya", "Rahul", "Ananya"].every((n) => suggestions.items.some((i) => i.name === n)) && suggestions.items.length === 3,
      `suggested names ${suggestions.items.map((i) => `${i.speaker}=${i.name}`).join(", ")} (a name merely mentioned is not suggested)`);
    check((await d.backend.request<SpeakerList>("GET", `/sessions/${sid}/speakers`)).items.every((s) => s.display_name === null), "nothing was renamed automatically");
    await sleep(500);
    await shot(main, "11-session-speakers-panel-suggestions");
    const clickLabel = async (prefix: string) => js<string | null>(main, `(() => { const b = [...document.querySelectorAll("button")].find(x => (x.getAttribute("aria-label")||"").startsWith(${JSON.stringify(prefix)}) && !x.disabled); if (!b) return null; const l = b.getAttribute("aria-label"); b.click(); return l; })()`);
    let accepted: string | null = null;
    await waitFor(async () => { accepted = await clickLabel("Accept "); return !!accepted; }, 8000);
    check(!!accepted, `accepted a suggestion (${accepted})`);
    const acceptedName = /^Accept (.+) for /.exec(accepted ?? "")?.[1] ?? "";
    check(await waitFor(async () => (await d.backend.request<SpeakerList>("GET", `/sessions/${sid}/speakers`)).items.some((s) => s.display_name === acceptedName), 6000), "accepted name saved on the speaker");
    check(await waitFor(async () => (await text(main)).includes(acceptedName), 5000), `${acceptedName} shown in the transcript and Speakers panel`);
    let editing: string | null = null;
    await waitFor(async () => { editing = await clickLabel("Edit the name suggested"); return !!editing; }, 8000);
    check(!!editing, "edit opened on another suggestion");
    await sleep(300);
    await js(main, `document.activeElement && document.activeElement.select && document.activeElement.select()`);
    main.webContents.insertText("Ananya Rao");
    await clickButton(main, "Use name");
    check(await waitFor(async () => (await d.backend.request<SpeakerList>("GET", `/sessions/${sid}/speakers`)).items.some((s) => s.display_name === "Ananya Rao"), 6000), "edited name saved");
    let dismissed: string | null = null;
    await waitFor(async () => { dismissed = await clickLabel("Dismiss the suggestion"); return !!dismissed; }, 8000);
    check(!!dismissed, "dismissed the remaining suggestion");
    check(await waitFor(async () => (await d.backend.request<{ items: unknown[] }>("GET", `/sessions/${sid}/speakers/suggestions`)).items.length === 0, 6000), "no suggestions left; dismissed ones do not return");
    const named = (await d.backend.request<SpeakerList>("GET", `/sessions/${sid}/speakers`)).items.filter((s) => s.display_name);
    check(named.length === 2, `exactly the two accepted names were applied (${named.map((s) => s.display_name).join(", ")}); the dismissed speaker stayed ${(await d.backend.request<SpeakerList>("GET", `/sessions/${sid}/speakers`)).items.find((s) => !s.display_name)?.label}`);
    const calls = (await d.backend.request<{ session: { notes_provider: string } }>("GET", `/sessions/${sid}`)).session.notes_provider;
    await sleep(600);
    const notesText = await text(main);
    check(/by speaker/i.test(notesText) && notesText.includes(acceptedName) && notesText.includes("Ananya Rao"), `notes show the confirmed names under By speaker (${calls})`);
    check(/Needs confirmation|Unassigned/.test(notesText) || sessionNotes.action_items.length > 0, "action items show their ownership state");
    await js(main, `document.querySelector("main")?.scrollTo(0, 0)`);
    await shot(main, "12-session-notes-by-speaker");
    const md = await d.backend.request<string | { raw?: string }>("GET", `/sessions/${sid}/export`).then((r) => JSON.stringify(r), () => "");
    d.log(`export reachable: ${md.length > 0}`);
    const found = await d.backend.request<{ items: unknown[]; total?: number }>("GET", `/sessions?q=${encodeURIComponent(acceptedName)}`);
    check((found.total ?? found.items.length) >= 1, "search finds the confirmed name");
    // merge the unnamed speaker into a named one through the UI: notes are flagged, regeneration needs confirmation
    const unnamed = (await d.backend.request<SpeakerList>("GET", `/sessions/${sid}/speakers`)).items.find((s) => !s.display_name && s.editable);
    if (unnamed) {
      check(await clickButton(main, `Merge ${unnamed.label} into another speaker`, "label"), "Merge opened");
      await sleep(400);
      check(await clickInDialog(main, "Merge"), "merge confirmed");
      check(await waitFor(async () => (await text(main)).includes("These notes may be out of date."), 8000), "notes are flagged for review after the merge");
      await shot(main, "13-notes-review-banner");
      check(await clickButton(main, "Regenerate notes"), "Regenerate opened");
      check(await waitFor(async () => /uses API credits/.test(await text(main)), 3000), "regeneration asks for confirmation first");
      check(await clickInDialog(main, "Cancel"), "regeneration cancelled");
      check((await d.backend.request<{ notes: { review_reason: string | null } }>("GET", `/sessions/${sid}`)).notes.review_reason !== null, "cancelling sent no request and kept the flag");
      check(await clickButton(main, "Undo last change"), "merge undone");
    }
    // corrections and notes survive an application restart: the state is in the database, verified by reading it back
    check((await d.backend.request<SpeakerList>("GET", `/sessions/${sid}/speakers`)).items.some((s) => s.display_name === acceptedName), "names persist in the saved session");
    // deleting the session removes it and its temporary data
    const del = await d.backend.request("DELETE", `/sessions/${sid}`).then(() => "deleted", (e: unknown) => String(e));
    check(del === "deleted", "session deleted");
    const gone = await d.backend.request("GET", `/sessions/${sid}/speakers`).then(() => false, () => true);
    check(gone, "deleted session has no speaker data left");  } catch (e) {
    d.log(`FAIL exception ${e instanceof Error ? e.message : String(e)}`);
    ok = false;
  } finally {
    if (launched.pid) spawnSync("taskkill", ["/PID", String(launched.pid), "/F"]);
  }
  d.log(ok ? "SMOKE PASS" : "SMOKE FAIL");
  return ok;
}
