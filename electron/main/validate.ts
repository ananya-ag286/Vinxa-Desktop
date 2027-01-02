// Minimal, explicit validators for IPC payloads coming from renderers (untrusted input).
import type { Language, OverlayPrefs, RestartAudioRequest, Settings, StartRequest } from "../shared/contract";

export class InvalidInput extends Error {}

const LANGS: Language[] = ["auto", "en", "hi", "hinglish"];
const ID_RE = /^[0-9a-f-]{36}$/i;

export function sessionId(v: unknown): string {
  if (typeof v !== "string" || !ID_RE.test(v)) throw new InvalidInput("Invalid session id.");
  return v;
}

export function deviceId(v: unknown): string {
  if (typeof v !== "string" || v.length < 3 || v.length > 300) throw new InvalidInput("Invalid device.");
  return v;
}

export function text(v: unknown, max: number, { allowEmpty = false } = {}): string {
  if (typeof v !== "string") throw new InvalidInput("Invalid text.");
  const s = v.replace(/\s+/g, " ").trim();
  if ((!allowEmpty && !s) || s.length > max) throw new InvalidInput("Invalid text length.");
  return s;
}

export function offset(v: unknown): number {
  if (typeof v !== "number" || !Number.isInteger(v) || v < 0 || v > 1_000_000) throw new InvalidInput("Invalid offset.");
  return v;
}

export function language(v: unknown): Language {
  if (!LANGS.includes(v as Language)) throw new InvalidInput("Invalid language.");
  return v as Language;
}

const SPEAKER_KEY_RE = /^(remote-\d{1,3}|unknown|new)$/;
/** A numbered remote speaker; `unknown` and `new` only where the caller allows them (phrase reassignment). */
export function speakerKey(v: unknown, allow: { unknown?: boolean; fresh?: boolean } = {}): string {
  if (typeof v !== "string" || !SPEAKER_KEY_RE.test(v) || (v === "unknown" && !allow.unknown) || (v === "new" && !allow.fresh)) {
    throw new InvalidInput("Invalid speaker.");
  }
  return v;
}
/** A name-suggestion id: a transcript line id (introduction suggestions) or `mw:remote-N` (meeting-window suggestions). */
export function suggestionId(v: unknown): string {
  if (typeof v === "string" && (/^[0-9a-f]{8}-(?:[0-9a-f]{4}-){3}[0-9a-f]{12}$/i.test(v) || /^mw:remote-[1-9]\d{0,2}$/.test(v))) return v;
  throw new InvalidInput("Invalid suggestion.");
}
/** The key of the name the user was shown; the backend refuses to apply a suggestion that is no longer that one. */
export function nameKey(v: unknown): string | undefined {
  if (v === undefined || v === null) return undefined;
  if (typeof v !== "string" || [...v].length > 80 ||
      !/^(?:~conflict|[\p{L}\p{N}\u0900-\u097f]+(?: [\p{L}\p{N}\u0900-\u097f]+)*)$/u.test(v)) throw new InvalidInput("Invalid suggestion.");
  return v;
}
export function segmentId(v: unknown): string {
  if (typeof v !== "string" || !ID_RE.test(v)) throw new InvalidInput("Invalid line.");
  return v;
}
/** A speaker name typed by the user: plain text, whitespace collapsed, at most 60 characters; empty clears it. */
export function speakerName(v: unknown): string | null {
  if (v === null || v === undefined) return null;
  if (typeof v !== "string") throw new InvalidInput("Invalid name.");
  const s = v.replace(/\s+/g, " ").trim();
  if (s.length > 60) throw new InvalidInput("Names can have at most 60 characters.");
  return s || null;
}
export function modelBytes(v: unknown): number {
  if (typeof v !== "number" || !Number.isInteger(v) || v <= 0 || v > 10_000_000_000) throw new InvalidInput("Invalid size.");
  return v;
}
/** The one window chosen for name analysis: an opaque id (letters, digits and : _ - . only) and a display title. */
export function meetingWindow(v: unknown): { id: string; title: string } {
  if (!v || typeof v !== "object") throw new InvalidInput("Choose the meeting window first.");
  const o = v as Record<string, unknown>;
  if (typeof o.id !== "string" || !/^[A-Za-z0-9:_\-.]{1,120}$/.test(o.id)) throw new InvalidInput("Invalid window.");
  const title = typeof o.title === "string" ? o.title.replace(/\s+/g, " ").trim().slice(0, 200) : "";
  return { id: o.id, title };
}
export function startRequest(v: unknown): StartRequest {
  if (!v || typeof v !== "object") throw new InvalidInput("Invalid request.");
  const o = v as Record<string, unknown>;
  const title = o.title === undefined || o.title === "" ? undefined : text(o.title, 120);
  return {
    mic_device_id: deviceId(o.mic_device_id), system_device_id: deviceId(o.system_device_id), language: language(o.language), title,
    speaker_separation: o.speaker_separation === true,
    ...(o.name_analysis === true ? { name_analysis: true, name_window: meetingWindow(o.name_window) } : {}),
    mode: o.mode === "offline" ? "offline" : "online",
  };
}

export function restartAudio(v: unknown): RestartAudioRequest {
  if (v === undefined || v === null) return {};
  if (typeof v !== "object") throw new InvalidInput("Invalid request.");
  const o = v as Record<string, unknown>;
  const out: RestartAudioRequest = {};
  for (const key of Object.keys(o)) {
    if (key === "mic_device_id" || key === "system_device_id") out[key] = deviceId(o[key]);
    else if (key === "consented") out.consented = o[key] === true;
    else throw new InvalidInput("Unknown field.");
  }
  return out;
}

export function settingsPatch(v: unknown): Partial<Settings> {
  if (!v || typeof v !== "object") throw new InvalidInput("Invalid settings.");
  const o = v as Record<string, unknown>;
  const out: Partial<Settings> = {};
  for (const key of Object.keys(o)) {
    if (key === "mic_device_id" || key === "system_device_id") out[key] = deviceId(o[key]);
    else if (key === "language") out.language = language(o[key]);
    else if (key === "language_manual") out.language_manual = o[key] === true;
    else if (key === "speaker_separation") out.speaker_separation = o[key] === true; // availability is validated by the backend
    else if (key === "default_mode") out.default_mode = o[key] === "offline" ? "offline" : "online";   // explicit user choice
    else if (key === "mode_recommendation" || key === "offline_interim" || key === "offline_word_split") out[key] = o[key] === true;
    else throw new InvalidInput("Unknown setting.");
  }
  return out;
}

export function overlayPrefs(v: unknown): Partial<OverlayPrefs> {
  if (!v || typeof v !== "object") throw new InvalidInput("Invalid preferences.");
  const o = v as Record<string, unknown>;
  const out: Partial<OverlayPrefs> = {};
  for (const key of Object.keys(o)) {
    const n = o[key];
    if ((key === "fontSize" || key === "opacity") && typeof n === "number" && Number.isFinite(n)) out[key] = n;
    else throw new InvalidInput("Invalid preference.");
  }
  return out;
}
