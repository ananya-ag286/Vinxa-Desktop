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

export function startRequest(v: unknown): StartRequest {
  if (!v || typeof v !== "object") throw new InvalidInput("Invalid request.");
  const o = v as Record<string, unknown>;
  const title = o.title === undefined || o.title === "" ? undefined : text(o.title, 120);
  return { mic_device_id: deviceId(o.mic_device_id), system_device_id: deviceId(o.system_device_id), language: language(o.language), title };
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
