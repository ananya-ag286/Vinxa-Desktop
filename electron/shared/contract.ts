// Wire types shared by Electron main, preload and the renderer.
// Mirrors backend/app/models.py and docs/API_CONTRACT.md. Keep them in sync.

export type Mode = "online" | "offline";
export type Source = "mic" | "system";
export type Language = "auto" | "en" | "hi" | "hinglish";
export type RecordingState = "idle" | "starting" | "recording" | "pausing" | "paused" | "stopping" | "error";
export type SessionStatus = "recording" | "paused" | "processing" | "completed" | "partial" | "failed";
export type NotesStatus = "pending" | "generating" | "ready" | "failed" | "unavailable";
export type Activity = "speaking" | "transcribing" | "reconnecting" | "idle";
export type RecoveryStatus = "restarting" | "recovered" | "failed";

export interface OutputVolume {
  volume_percent: number;
  muted: boolean;
}

export interface DeviceList {
  devices: Device[];
  output_volume: OutputVolume | null;
  scanned_at: string;
}

/** Device cache in Electron main. `error` is set when the latest refresh failed (list may be stale). */
export interface CachedDevices {
  list: DeviceList | null;
  scanning: boolean;
  error: string | null;
  scan_ms: number | null;
}

export interface Latency {
  shortcut_to_popup_ms: number[]; // shortcut press -> consent popup painted
  device_scan_ms: number[];
  start_ms: number[]; // consent "Start recording" -> capture confirmed
}

export interface SourceDiagnostics {
  frames_per_s: number;
  peak_dbfs: number | null; // measured before any level normalization
  last_frame_ms_ago: number;
  quiet_for_s: number;
  gain_db?: number; // system source: current level-normalizer gain
  device?: string; // system source: endpoint actually captured (resolves "Windows default output")
}

export interface RenderEndpoint {
  name: string;
  is_default: boolean;
  volume_percent: number;
  muted: boolean;
  peak: number; // Windows' own meter for that device, 0..1
}

export interface AudioDiagnostics {
  sources: Partial<Record<Source, SourceDiagnostics>>;
  output_volume: OutputVolume | null;
  hints: { code: string; message: string }[];
  endpoints?: RenderEndpoint[];
}

export interface RestartAudioRequest {
  mic_device_id?: string;
  system_device_id?: string;
  consented?: boolean;
}

export interface Device {
  id: string;
  name: string;
  source: Source;
  is_default: boolean;
  sample_rate: number;
  channels: number;
  available: boolean;
}

export interface Segment {
  id: string;
  session_id: string;
  source: Source;
  speaker: string;
  stream_epoch: number;
  start_ms: number;
  end_ms: number;
  text: string;
  confidence: number | null;
  language_detected: string | null;
  // Experimental speaker separation (Phase 1.2 Step A; no UI yet). null/false in normal sessions.
  speaker_key?: string | null; // "you" | "remote-N" | "unknown" | "remote" | "pending"
  speaker_change?: boolean; // the phrase likely holds more than one voice (text is never split)
  speaker_locked?: boolean; // assigned by the user; automatic correction never changes it
}

export interface Interim {
  utterance_id: string;
  session_id: string;
  source: Source;
  speaker: string;
  stream_epoch: number;
  start_ms: number;
  end_ms: number;
  text: string;
}

export interface Session {
  id: string;
  title: string;
  mode: Mode;
  language: string;
  created_at: string;
  ended_at: string | null;
  elapsed_ms: number;
  active_duration_ms: number;
  status: SessionStatus;
  notes_status: NotesStatus;
  notes_error: string | null;
  partial_reason: string | null;
  /** The user also consented to reading participant names from one meeting window for this session. */
  name_analysis?: boolean;
  mic_name: string;
  system_name: string;
  stt_provider: string;
  notes_provider: string | null;
  segment_count: number;
  speaker_separation?: boolean;
}

export interface EvidenceStatement {
  text: string;
  evidence_segment_ids: string[];
  /** Speaker-aware notes: stable speaker keys and their current display names. */
  speaker_keys?: string[];
  speakers?: string[];
}
/** `speaker` = a speaker who clearly took it; `named` = a name said in the transcript (not matched to a voice);
 * `needs_confirmation` = ownership is uncertain (`owner` is then only a possible owner); `unassigned` = nobody. */
export type OwnerStatus = "speaker" | "named" | "needs_confirmation" | "unassigned";
export interface SpeakerContribution {
  speaker_key: string;
  speaker: string;
  text: string;
  evidence_segment_ids: string[];
}

export interface ActionItem {
  task: string;
  owner: string | null;
  due_date_text: string | null;
  evidence_segment_ids: string[];
  owner_status?: OwnerStatus | null;
  owner_key?: string | null;
}

export interface Notes {
  schema_version: 1;
  provider: string;
  model: string;
  generated_at: string;
  summary: EvidenceStatement[];
  decisions: EvidenceStatement[];
  action_items: ActionItem[];
  speaker_aware?: boolean;
  speaker_contributions?: SpeakerContribution[];
  /** Set when speaker assignments changed after the notes were written. */
  review_reason?: string | null;
}

export interface ApiErrorDetail {
  code: string;
  message: string;
  retryable: boolean;
  request_id: string | null;
}

export interface Snapshot {
  backend_instance_id: string;
  last_seq: number;
  state: RecordingState;
  active_session: Session | null;
  capture_active: boolean;
  elapsed_ms: number;
  active_duration_ms: number;
  interims: Interim[];
  error: ApiErrorDetail | null;
  replay_mode: boolean;
}

export interface Readiness {
  online_ready: boolean;
  offline_ready: boolean;
  /** Why offline cannot start (null when ready). Shown instead of silently switching to online. */
  offline_unavailable_reason?: { code: string; message: string } | null;
  notes_ready: boolean;
  stt_provider: string | null;
  stt_model: string | null;
  notes_provider: string | null;
  languages: Language[];
  capabilities: { interim_results: boolean; diarization: boolean; word_timestamps: boolean };
  notice_version: string;
  replay_mode: boolean;
  issues: { code: string; message: string }[];
  speaker_separation?: SpeakerInfo;
  name_analysis?: NameAnalysisInfo;
}

/** Experimental speaker identification (Phase 1.2): the feature-specific notice the user accepts per recording. */
export const SPEAKER_NOTICE_VERSION = "1";

/** Optional meeting-name analysis (Phase 3.1): its own notice and its own per-recording consent. */
export const NAME_NOTICE_VERSION = "1";
export interface NameAnalysisInfo {
  /** A meeting-window reader exists in this build. False means the option is not offered at all. */
  available: boolean;
  notice_version: string;
  readers: { reader_id: string; label: string; kind: string; platforms: string[]; verified: boolean }[];
  reason: string | null;
}
/** A top-level window the user may pick. The id is opaque; the title is shown once and never stored. */
export interface MeetingWindow { id: string; title: string }
export type NamesState = "off" | "starting" | "active" | "suspended" | "stopped" | "revoked" | "window_closed" | "failed";
/** What the persistent "reading names" indicator shows. */
export interface NamesStatus {
  state: NamesState;
  reader: string | null;
  window_title: string;
  message: string;
  suggestions: number;
  dropped: number;
  /** Suggestions offered earlier and withdrawn because newer evidence disagreed. */
  withdrawn?: number;
  /** Names with evidence that are deliberately not suggested because the meeting window cannot confirm they are unique. */
  withheld?: number;
  reading: boolean;
}

export type SpeakerModelState = "not_installed" | "downloading" | "verifying" | "ready" | "error";
export interface SpeakerModelStatus {
  state: SpeakerModelState;
  installed: boolean;
  downloaded_bytes: number;
  size_bytes: number;
  error: string | null;
  name: string;
  source_url: string;
  licence: string;
  licence_url: string;
  attribution: string;
  sha256: string;
  runs_locally: boolean;
  in_use: boolean;
}
/** Availability of the optional component, the model and the saved preference. Never contains voice data. */
export interface SpeakerInfo {
  experimental: boolean;
  supported: boolean;
  dependency_installed: boolean;
  model: SpeakerModelStatus | null;
  available: boolean;
  unavailable_code: string | null;
  unavailable_reason: string | null;
  enabled: boolean;
}
export interface SessionSpeaker {
  speaker_key: string;
  label: string;
  display_name: string | null;
  name_confirmed: boolean;
  color_index: number | null;
  first_ms: number;
  segment_count: number;
  speech_ms: number;
  editable: boolean;
}
/** A name suggested from an explicit self-introduction. Never applied without the user's confirmation. */
export interface NameSuggestion {
  segment_id: string;
  speaker_key: string;
  speaker: string;
  name: string;
  phrase: string;
  start_ms: number;
  status: "suggested" | "conflict";
  names: string[];
  /** "meeting_window" suggestions come from repeated, matching evidence in the chosen meeting window (aggregates only). */
  source?: "introduction" | "meeting_window";
  /** Identifies the name shown; sent back on accept and dismiss so a changed or withdrawn suggestion cannot be applied by mistake. */
  name_key?: string;
  evidence?: { tier?: string; confidence?: string; units?: number; seconds?: number; groups?: number; kinds?: string[]; revision?: number };
}
/** Offline transcription (Phase 2): optional component and local model pack. */
export interface OfflineInfo {
  supported: boolean;
  dependency_installed: boolean;
  model: SpeakerModelStatus | null;
  available: boolean;
  unavailable_code: string | null;
  unavailable_reason: string | null;
  languages: string[];
  provider: string | null;
  notes: string;
}
export interface SpeakerList {
  items: SessionSpeaker[];
  undo: { available: boolean; summary: string | null };
  summary?: string | null;
}

export interface Settings {
  mic_device_id: string | null;
  system_device_id: string | null;
  language: Language;
  language_manual?: boolean;
  default_mode: Mode;
  /** Experimental speaker identification preference. Saving it is not consent: each recording asks again. */
  speaker_separation?: boolean;
  /** Show a suggestion (never an automatic switch) for the recording mode. */
  mode_recommendation?: boolean;
  /** Experimental: provisional offline captions. Off by default. */
  offline_interim?: boolean;
  /** Experimental: word-level speaker split for offline speaker sessions. Off by default. */
  offline_word_split?: boolean;
}
export interface ModeRecommendation {
  enabled: boolean;
  recommended: Mode | null;
  reason: string;
  online_configured?: boolean;
  online_reachable?: boolean;
  offline_available?: boolean;
}

export interface SessionListItem {
  session: Session;
  snippet: string | null;
}

export interface Page<T> {
  items: T[];
  total: number;
  limit: number;
  offset: number;
}

export interface EventEnvelope<T = Record<string, unknown>> {
  v: 1;
  backend_instance_id: string;
  seq: number;
  type: string;
  session_id: string | null;
  at: string;
  payload: T;
}

// ---- app-level (Electron main) types ----

export type BackendStatus = "starting" | "ready" | "failed" | "stopped";

export interface AppStatus {
  backend: BackendStatus;
  backend_error: string | null;
  events_connected: boolean;
  shortcuts: ShortcutStatus[];
  data_dir: string;
  version: string;
  latency: Latency;
}

export interface ShortcutStatus {
  action: "start" | "pauseResume" | "stop" | "toggleCaptions";
  accelerator: string;
  label: string;
  registered: boolean;
}

export interface OverlayPrefs {
  fontSize: number; // px, 14-28
  opacity: number; // background opacity 0.6-1
}

export interface StartRequest {
  /** Transcription mode for this recording, chosen explicitly (default online). Offline never uses the network. */
  mode?: Mode;
  mic_device_id: string;
  system_device_id: string;
  language: Language;
  title?: string;
  /** The user ticked the separate meeting-name consent and chose one window. Both are required, neither is remembered. */
  name_analysis?: boolean;
  name_window?: MeetingWindow;
  /** The user ticked the extra speaker-identification consent for this recording. */
  speaker_separation?: boolean;
}

// Result envelope for every IPC call. The renderer never sees raw exceptions.
export type IpcResult<T> = { ok: true; data: T } | { ok: false; error: ApiErrorDetail };

// Messages pushed from main to renderers.
export type MainPush =
  | { kind: "event"; event: EventEnvelope }
  | { kind: "snapshot"; snapshot: Snapshot }
  | { kind: "app-status"; status: AppStatus }
  | { kind: "open-consent" }
  | { kind: "navigate"; to: "record" | "library" | "settings"; sessionId?: string }
  | { kind: "overlay-prefs"; prefs: OverlayPrefs }
  | { kind: "devices"; cache: CachedDevices }
  | { kind: "consent-open"; openId: number }
  | { kind: "overlay-collapsed"; collapsed: boolean };

export const NOTICE_VERSION = "1";
export const LANGUAGE_LABELS: Record<Language, string> = { auto: "Auto-detect", en: "English", hi: "Hindi", hinglish: "Hinglish" };

export interface VinxaBridge {
  getAppStatus(): Promise<IpcResult<AppStatus>>;
  getReadiness(): Promise<IpcResult<Readiness>>;
  listDevices(): Promise<IpcResult<DeviceList>>;
  getSettings(): Promise<IpcResult<Settings>>;
  updateSettings(patch: Partial<Settings>): Promise<IpcResult<Settings>>;
  getSnapshot(): Promise<IpcResult<Snapshot>>;
  confirmConsentAndStart(req: StartRequest): Promise<IpcResult<{ session_id: string; state: RecordingState }>>;
  pause(): Promise<IpcResult<{ state: RecordingState }>>;
  resume(): Promise<IpcResult<{ state: RecordingState }>>;
  stop(): Promise<IpcResult<{ session_id: string; state: RecordingState }>>;
  acknowledgeError(): Promise<IpcResult<Snapshot>>;
  listSessions(q: string, offset: number): Promise<IpcResult<Page<SessionListItem>>>;
  getSession(id: string): Promise<IpcResult<{ session: Session; notes: Notes | null }>>;
  listSegments(id: string): Promise<IpcResult<Page<Segment>>>;
  renameSession(id: string, title: string): Promise<IpcResult<Session>>;
  retryNotes(id: string): Promise<IpcResult<{ session_id: string }>>;
  exportMarkdown(id: string): Promise<IpcResult<{ saved: boolean; path: string | null }>>;
  deleteSession(id: string): Promise<IpcResult<{ deleted: boolean }>>;
  showCaptions(): Promise<IpcResult<null>>;
  hideCaptions(): Promise<IpcResult<null>>;
  showDashboard(): Promise<IpcResult<null>>;
  getOverlayPrefs(): Promise<IpcResult<OverlayPrefs>>;
  setOverlayPrefs(prefs: Partial<OverlayPrefs>): Promise<IpcResult<OverlayPrefs>>;
  resetOverlayPosition(): Promise<IpcResult<null>>;
  openDataFolder(): Promise<IpcResult<null>>;
  /** Reopen capture during a session. Switching devices needs `consented: true` from a fresh consent dialog. */
  restartAudio(req: RestartAudioRequest): Promise<IpcResult<{ state: RecordingState }>>;
  /** Close the standalone consent popup (cancel or after a successful start). */
  closeConsent(): Promise<IpcResult<null>>;
  /** Minimize the consent popup to the taskbar; the start shortcut or tray restores it. */
  minimizeConsent(): Promise<IpcResult<null>>;
  /** Renderer reports the first painted frame after an open request (latency measurement). */
  consentPainted(openId: number): Promise<IpcResult<null>>;
  /** Last successful device scan held by Electron main, returned immediately (never scans). */
  getCachedDevices(): Promise<IpcResult<CachedDevices>>;
  /** Collapse the caption window to its title bar (minimize) or expand it again. */
  setOverlayCollapsed(collapsed: boolean): Promise<IpcResult<null>>;
  /** Make the consent popup taller when it also offers speaker identification (so it never scrolls). */
  setConsentTall(tall: boolean): Promise<IpcResult<null>>;
  getSpeakerInfo(): Promise<IpcResult<SpeakerInfo>>;
  /** Download the speaker model. `expectedBytes` must equal the size the user was shown and confirmed. */
  downloadSpeakerModel(expectedBytes: number): Promise<IpcResult<SpeakerInfo>>;
  cancelSpeakerModelDownload(): Promise<IpcResult<SpeakerInfo>>;
  removeSpeakerModel(): Promise<IpcResult<SpeakerInfo>>;
  listSessionSpeakers(id: string): Promise<IpcResult<SpeakerList>>;
  renameSpeaker(id: string, key: string, name: string | null): Promise<IpcResult<SpeakerList>>;
  mergeSpeakers(id: string, source: string, target: string): Promise<IpcResult<SpeakerList>>;
  reassignSegment(id: string, segmentId: string, speakerKey: string): Promise<IpcResult<SpeakerList>>;
  undoSpeakerEdit(id: string): Promise<IpcResult<SpeakerList>>;
  getOfflineInfo(): Promise<IpcResult<OfflineInfo>>;
  /** Titles of the open windows, for the user's choice. Only called after the user ticked the name-analysis consent. */
  listMeetingWindows(): Promise<IpcResult<MeetingWindow[]>>;
  getNamesStatus(): Promise<IpcResult<NamesStatus>>;
  /** Stop reading the meeting window now (suggestions so far stay for review). */
  stopNames(): Promise<IpcResult<NamesStatus>>;
  /** Withdraw consent: stop reading, discard all evidence and every unaccepted suggestion. */
  revokeNames(): Promise<IpcResult<NamesStatus>>;
  getModeRecommendation(): Promise<IpcResult<ModeRecommendation>>;
  /** `expectedBytes` must equal the size the user was shown and confirmed. */
  downloadOfflineModel(expectedBytes: number): Promise<IpcResult<OfflineInfo>>;
  cancelOfflineModelDownload(): Promise<IpcResult<OfflineInfo>>;
  /** Opens a folder picker (main process) and imports a verified model pack from it. Resolves with null if cancelled. */
  importOfflineModel(): Promise<IpcResult<OfflineInfo | null>>;
  removeOfflineModel(): Promise<IpcResult<OfflineInfo>>;
  listSpeakerSuggestions(id: string): Promise<IpcResult<{ items: NameSuggestion[] }>>;
  /** `expected` = the shown `name_key`, paired with its evidence revision; meeting-window suggestions are refused (SUGGESTION_STALE) if they changed since. */
  acceptSpeakerSuggestion(id: string, segmentId: string, name?: string, expected?: string, revision?: number): Promise<IpcResult<SpeakerList & { suggestions: NameSuggestion[] }>>;
  dismissSpeakerSuggestion(id: string, segmentId: string, expected?: string, revision?: number): Promise<IpcResult<{ items: NameSuggestion[] }>>;
  /** Write the notes again. Sends the transcript text to the notes provider again; the caller must have asked the user first. */
  regenerateNotes(id: string): Promise<IpcResult<{ session_id: string }>>;
  onPush(listener: (msg: MainPush) => void): () => void;
}

// IPC channel names (allowlist). Main rejects anything else.
export const IPC = {
  getAppStatus: "vinxa:get-app-status",
  getReadiness: "vinxa:get-readiness",
  listDevices: "vinxa:list-devices",
  getSettings: "vinxa:get-settings",
  updateSettings: "vinxa:update-settings",
  getSnapshot: "vinxa:get-snapshot",
  confirmConsentAndStart: "vinxa:consent-start",
  pause: "vinxa:pause",
  resume: "vinxa:resume",
  stop: "vinxa:stop",
  acknowledgeError: "vinxa:ack-error",
  listSessions: "vinxa:list-sessions",
  getSession: "vinxa:get-session",
  listSegments: "vinxa:list-segments",
  renameSession: "vinxa:rename-session",
  retryNotes: "vinxa:retry-notes",
  exportMarkdown: "vinxa:export-markdown",
  deleteSession: "vinxa:delete-session",
  showCaptions: "vinxa:show-captions",
  hideCaptions: "vinxa:hide-captions",
  showDashboard: "vinxa:show-dashboard",
  getOverlayPrefs: "vinxa:get-overlay-prefs",
  setOverlayPrefs: "vinxa:set-overlay-prefs",
  restartAudio: "vinxa:restart-audio",
  closeConsent: "vinxa:close-consent",
  minimizeConsent: "vinxa:minimize-consent",
  consentPainted: "vinxa:consent-painted",
  getCachedDevices: "vinxa:get-cached-devices",
  setOverlayCollapsed: "vinxa:set-overlay-collapsed",
  setConsentTall: "vinxa:set-consent-tall",
  getSpeakerInfo: "vinxa:get-speaker-info",
  downloadSpeakerModel: "vinxa:download-speaker-model",
  cancelSpeakerModelDownload: "vinxa:cancel-speaker-model",
  removeSpeakerModel: "vinxa:remove-speaker-model",
  listSessionSpeakers: "vinxa:list-session-speakers",
  renameSpeaker: "vinxa:rename-speaker",
  mergeSpeakers: "vinxa:merge-speakers",
  reassignSegment: "vinxa:reassign-segment",
  undoSpeakerEdit: "vinxa:undo-speaker-edit",
  getOfflineInfo: "vinxa:get-offline-info",
  listMeetingWindows: "vinxa:list-meeting-windows",
  getNamesStatus: "vinxa:get-names-status",
  stopNames: "vinxa:stop-names",
  revokeNames: "vinxa:revoke-names",
  getModeRecommendation: "vinxa:get-mode-recommendation",
  downloadOfflineModel: "vinxa:download-offline-model",
  cancelOfflineModelDownload: "vinxa:cancel-offline-model",
  importOfflineModel: "vinxa:import-offline-model",
  removeOfflineModel: "vinxa:remove-offline-model",
  listSpeakerSuggestions: "vinxa:list-speaker-suggestions",
  acceptSpeakerSuggestion: "vinxa:accept-speaker-suggestion",
  dismissSpeakerSuggestion: "vinxa:dismiss-speaker-suggestion",
  regenerateNotes: "vinxa:regenerate-notes",
  resetOverlayPosition: "vinxa:reset-overlay-position",
  openDataFolder: "vinxa:open-data-folder",
  push: "vinxa:push",
} as const;
