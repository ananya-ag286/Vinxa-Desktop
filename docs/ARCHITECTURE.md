# System architecture

Windows-first Electron + Python local desktop application. This document is the submission architecture diagram and the engineering reference. Render Mermaid on GitHub or export it to PNG/PDF for the jury. There is no hosted infrastructure: everything runs on the user's PC except the two disclosed cloud APIs used in online mode.

Online speech-to-text uses **Gnani AI Prisma v3.0** over the Gnani Realtime WebSocket API (sponsored Escape Velocity 2.0 credits; changed from Deepgram on 2026-12-04 before any live use). Offline speech-to-text (Phase 2) uses a local multilingual Whisper model through faster-whisper.

## 1. End-to-end component and data-flow diagram

```mermaid
flowchart TD
  subgraph W[Windows device - trusted local app]
    MIC[Microphone] --> CAP[PyAudioWPatch capture]
    APPS[Meet / Teams / Zoom / other playback] --> EP[Selected WASAPI render endpoint]
    EP --> CAP
    CAP --> P[Per-source bounded queues + PCM conversion + clock mapping]
    P --> R{Selected STT adapter}
    R -->|Phase 2 local| OFF[Local multilingual Whisper - faster-whisper]
    OFF --> N[Canonical transcript events]
    N --> DB[(SQLite + FTS5 in user data)]
    N --> EV[FastAPI event hub]
    DB --> NOTES{Notes adapter on stop}
    NOTES -->|Phase 2 local| LOCAL[Local notes engine]
    LOCAL --> DB
    DB --> API[FastAPI REST]
    EV --> MAIN[Electron main: authenticated local WS/REST client]
    MAIN <--> API
    MAIN <--> PRE[Restricted preload IPC]
    PRE <--> UI[React dashboard / library / settings / captions]
    HOT[Tray + global hotkeys] --> MAIN
    UI --> CONSENT[Consent confirmation]
    CONSENT --> PRE
    MAIN -->|native Save dialog| EXPORT[User-selected Markdown file]
  end
  subgraph CLOUD[Third-party cloud - online mode only]
    GN[Gnani AI Prisma v3.0 Realtime STT<br/>wss://api.vachana.ai/stt/v3/stream]
    LLM[Gnani Evon v3.5 notes - OpenAI-compatible Chat Completions<br/>api.vachana.ai/v1]
  end
  R -->|Online: 16 kHz PCM, 1,024-byte frames every 32 ms, one WSS per source| GN
  GN -->|Final text per utterance + speech activity| N
  NOTES -->|Online: finalized text only| LLM
  LLM -->|Validated structured notes| DB
```

No raw audio file by default. Only in-memory bounded audio buffers are needed; diagnostic recordings, if ever enabled, require separate explicit consent and local deletion. Offline uses the same local capture/DB/UI, not the cloud branches. No remote backend, user accounts, hosted database or CRM in MVP. “Local” describes storage and local API, not online inference.

## 2. Responsibilities and folder boundaries

| Layer | Owns | Must not own |
|---|---|---|
| React renderer(s) | UI, presentation state, transcript rendering, controls, accessible consent dialog | API keys, shell, DB, direct cloud calls, raw audio |
| Electron preload | Typed allowlisted IPC bridge and event subscriptions | Generic IPC/shell or file access |
| Electron main | Single instance, process lifecycle, trusted REST/WS, IPC validation, tray, global shortcuts, window placement, save dialog | Audio processing, notes model logic, DB writes |
| FastAPI local backend | Single authoritative recording state, validation, orchestration, events, session data | Native desktop window management |
| Capture workers | Mic + loopback streams, sample clocks, bounded queues | Network requests, DB writes, blocking async loop |
| STT adapters (Gnani online; Whisper offline in Phase 2) | Provider protocol, frame pacing, reconnect/rotation, timestamp derivation, normalized activity/interim/final results with declared capabilities | UI-specific behavior, session state ownership |
| Repository layer | Transactions, migrations, FTS index, safe deletion | Provider credentials, raw audio capture |
| Notes service | Structured outputs, evidence, retries, local/cloud routing | External side effects, CRM calls, invented facts |

## 3. Process lifecycle and trust boundaries

Electron starts only one backend child; use a Windows-compatible spawn with explicit executable/args, no shell. Choose an ephemeral port by binding in backend (not guessing a free port), report a ready message to main through controlled stdout/pipe. Main generates a random per-launch bearer token (at least 256 bits), passes it privately to child, never renderer. Bind 127.0.0.1, single Uvicorn worker, authenticate all endpoints including WS upgrade; reject unexpected origins/hosts, no permissive CORS. Renderer has no direct access to backend token or cloud key; Electron main makes authenticated requests and fans out typed events. Local token protects against incidental loopback callers, not an attacker with same-user memory access. Use dedicated main/preload code, context isolation, sandbox, nodeIntegration false, CSP, packaged local content, validate IPC sender and args.

**As built (Phase 1):**

- Electron main spawns `backend\.venv\Scripts\python.exe -m app.main --data-dir <userData>\data` with no shell. It writes a random 256-bit token as the first stdin line and keeps stdin open. The backend binds `127.0.0.1:0` and prints `VINXA_READY {"port":N}`. If stdin closes (quit or Electron crash), the backend saves and exits, so no orphaned capture process is left (verified by hard-killing Electron).
- Every REST call and the event WebSocket carry `Authorization: Bearer <token>`. The backend rejects any request with a browser `Origin` header or a non-loopback `Host`.
- An OS file lock on `data\backend.lock` prevents a second backend from opening the same database. Electron also enforces a single app instance.
- The renderer is served from a custom `app://vinxa` protocol (path-traversal checked), with a strict CSP (`script-src 'self'`), `sandbox`, `contextIsolation` and no Node integration. Navigation, new windows, webviews and permission requests are denied. IPC handlers check that the sender is a Vinxa window on an allowed origin and validate every argument.
- Phase 1.1 behaviour:
  - The start shortcut and the tray open a compact standalone consent window; the dashboard is never shown or focused.
  - Every new recording shows the caption window, which re-asserts its topmost z-order every 1.5 s while recording and hides itself 5 s after stop.
  - The consent window is created hidden at startup and reused, so it appears in well under 300 ms. It is minimizable, topmost only while shown, and hides before captions appear so focus returns to the previous app.
  - Electron main caches the device list (warmed at startup, refreshed in the background) and serves it to every window. The backend scans in-process when no stream is open, and in a short-lived subprocess while capturing, because PortAudio's in-process list goes stale while streams are open. Scans are single-flight with timeouts; a failed scan keeps the previous list.
  - If a capture stream dies or stalls, both capture streams are reopened in the same session and epoch (Gnani connections stay open, the gap is reported). Switching devices mid-session needs a fresh consent receipt. The "Windows default output" choice follows the current default endpoint and reopens capture when it changes.
  - Quiet computer audio is level-normalized in memory (system source only, gated so silence is not boosted) before it is sent to Gnani. Read-only Windows volume, mute and per-device meter readings feed the "too quiet" and "playing on another device" hints. Vinxa never changes Windows settings.
  - Both Gnani connections open in parallel. The language defaults to Gnani auto-detect, which keeps each phrase in the language spoken.
- Experimental remote speaker separation (Phase 1.2, optional, off by default, controlled from Settings and a per-recording consent):
  - A local CPU speaker model (3D-Speaker CAM++ via sherpa-onnx) works on a copy of the remote audio held in a 30-second in-memory ring buffer, on its own worker thread.
  - Each Gnani phrase gets a session-scoped label ("Remote 1", "Remote 2", "Unknown Speaker") within at most 250 ms, or is updated afterwards. Phrase text is never split.
  - At stop, labels are corrected once, without overriding user assignments. Then the buffer and all voice measurements are released.
  - In these sessions only, the remote stream uses 400 ms end-of-phrase silence. If the model is missing or fails, recording continues with You/Remote labels.
  - The voice model (28.3 MB, pinned SHA-256) is downloaded from Settings after an explicit confirmation, into the app data folder, through a temporary file that is verified (size and checksum) before use. It is never part of the repository or installer. The sherpa-onnx component is an optional dependency (`backend/requirements-speakers.txt`).
  - Speakers can be renamed, merged and reassigned per saved session. Edits are stored as names on transcript lines plus a small undo log (no voice data), so search and Markdown export show the confirmed names.
  - Speaker-aware notes use stable ids in the provider prompt, store speaker keys, and resolve display names when read (so renames, search and export agree). Merges and reassignments mark the notes for review. Name suggestions are derived on request from the saved transcript with local text rules; only dismissals are stored.
- Offline transcription (Phase 2): LocalWhisperProvider implements the same SttProvider interface as Gnani (faster-whisper base, CPU INT8, English, one shared model and one decode worker; a Silero VAD per source ends phrases; final captions only). The session mode (online or offline) is chosen explicitly and fixed for the session; the orchestrator selects the provider per session and never falls back. Offline sessions use rule-based local notes (
otes/offline.py) instead of the online notes provider. The model pack (	ranscription/offline_models.py) is pinned by size and SHA-256, downloaded only after confirmation or imported from a folder, and cannot be removed while in use.
- Windows: the dashboard (custom title bar), an independent frameless caption overlay (`alwaysOnTop` at `screen-saver` level, skip-taskbar, shown inactive so it never steals focus, placement remembered and recovered if off-screen), and a small non-focusable recording badge. The badge appears whenever capture is active and the overlay is hidden. A tray icon reflects the recording state.

Main waits for health/contract version, then enables controls. If child crashes, show backend disconnected, stop recording indicator only when capture known stopped (or clearly say unknown/error), recover persisted segments on restart; no automatic recording restart. Main quit requests bounded shutdown and kills orphan child if necessary; Windows child/job cleanup needs verification. Prevent multiple app instances and multiple active sessions. During recording dashboard close hides; explicit Quit asks stop/save or cancel.

## 4. State machine (backend authority)

```mermaid
stateDiagram-v2
  [*] --> idle
  idle --> starting: confirmed consent + start
  starting --> recording: both sources + adapter ready
  starting --> error: setup failed / release resources
  recording --> pausing: pause
  pausing --> paused: capture halted + queued audio drained
  paused --> starting: resume same session
  recording --> stopping: stop
  paused --> stopping: stop
  starting --> stopping: cancel active start/resume
  pausing --> stopping: stop request serialized
  recording --> error: capture/provider failure + cleanup
  pausing --> error: failure
  paused --> error: failure
  stopping --> idle: transcript persisted; notes queued
  stopping --> error: cleanup/storage failure
  error --> idle: acknowledge after cleanup
```

Only backend controls transitions. UI consent modal is separate, no capture while pending. Each session has independent durable status `recording`, `paused`, `processing`, `completed`, `partial`, `failed`; notes status `pending`, `generating`, `ready`, `failed`, `unavailable`. `idle` after stop means capture is available; a prior notes job may still run, with a separate session indicator. Limit notes workers to one; deletion disabled while processing or cancel job safely then delete. Never treat notes failure as lost transcript. Error cleanup preserves committed segments, marks interrupted session partial (or failed if none), and requires explicit new start. Serialize requests via lock; use request IDs and state checks. See API_CONTRACT.

## 5. Capture → caption sequence

```mermaid
sequenceDiagram
  participant U as User
  participant E as Electron main/UI
  participant B as Python orchestrator
  participant A as Two audio workers
  participant S as STT adapter
  participant D as SQLite
  U->>E: Start (hotkey / tray / dashboard)
  E->>U: Consent and selected mode/devices
  U->>E: Confirm
  E->>B: Start with consent receipt
  B->>B: Validate readiness, create session
  B->>S: Open source streams
  B->>A: Open mic + loopback
  B-->>E: recording state / visible indicator
  loop During recording
    A->>S: Normalized PCM frames per source (paced 32 ms, silence-padded)
    S-->>B: Speech activity (speech_start / processing)
    S-->>B: Final result per utterance (Gnani has no interim text)
    opt Final
      B->>D: Commit idempotent segment + search data
    end
    B-->>E: Canonical transcript event
  end
  U->>E: Stop
  E->>B: Stop request
  B->>A: Halt capture immediately
  B->>S: Drain / finalize with deadline
  S-->>B: Remaining final text
  B->>D: Persist session, queue notes job
  B-->>E: Idle + session processing
  B->>D: Save notes or failure state
  B-->>E: Session updated
```

## 6. Timing, concurrency and recovery

Capture workers never await network/DB. Bounded per-source FIFO queues; convert native PCM to normalized 16 kHz mono signed 16-bit little-endian for online; use continuous resampler state, not isolated chunks. Gnani requires exactly 1,024-byte frames at real-time cadence, so a paced sender emits one frame every 32 ms and inserts silence when the device delivers nothing (WASAPI loopback is silent when nothing plays). Attach stream epoch, frame/sample count and monotonic session clock.

Gnani returns no word or offset timestamps, only the utterance's `audio_duration_ms`. Vinxa derives utterance timestamps from the number of audio bytes it has sent on the connection when the end-of-speech (`processing`) message arrives, minus the configured VAD silence, then subtracts the duration for the start. Each connection's first-frame time is mapped to elapsed session ms including pause gaps; keep `active_duration_ms` separate. Timestamps are utterance-level and approximate (target error ≤1 s); never claim word alignment across streams. Final segments have stable IDs (Gnani `segment_id` is the dedupe key), order by start time, persist before the final event.

Gnani sessions end after 15 minutes, so each source connection is rotated at 14 minutes: a new connection is opened and confirmed first, audio switches over at a frame boundary, and the old one is flushed with `commit`. Network failures get three reconnect attempts with a recorded gap; then both sources stop and the session is saved as partial. Bounded history and event queue, reconnect via authoritative snapshot and persisted finals. Do not try to replay unbounded audio on reconnect. Explicitly report lost intervals, stop both streams on fatal error. Stop has timeouts; no indefinite wait on cloud.

## 7. Storage, failure and risk

SQLite under the private app data dir (`%APPDATA%\Vinxa Desktop\data\vinxa.db`); one writer with short transactions, migration versions, foreign keys, FTS index synchronized transactionally. Persist finals incrementally for crash recovery. Active session rows on startup become partial/failed, notes jobs pending become failed/retryable. No hidden backups or autosync. Deletion clears related rows, FTS, temp and caches; best-effort secure SQLite cleanup with verification and external copy limits. See BACKEND and PRIVACY.

Known provider limitations (Gnani Realtime, checked 2026-12-04): no interim text (captions appear when each utterance ends; the overlay shows a live "Speaking…" cue meanwhile); no diarization (labels are You for the microphone and Remote for system audio; several remote voices share Remote); no word timestamps; mono only; 15-minute sessions; 1 request/s and 20 concurrent WebSockets per key on Free/Pay-as-you-go plans. Two connections per session fit these limits. Billing is per hour of audio per connection.

Risk mitigations: verify the sponsored key's STT scope, Prisma v3.0 access and credit balance before the demo; Gnani does not support multichannel Realtime audio, so two mono connections are the only source-preserving design. Headphones reduce echo; endpoint changes halt safely; full-screen/secure desktop may cover overlay; target ordinary windows only. Model failure preserves transcript; long notes input bounded and evidence validated. Phase 2 local CPU load may cause lag: benchmark, cap queues, show backlog; do not promise word-by-word streaming. Packaging failure: provide verified source run instructions before attempting installer. Research sources are in CONTEXT; actual implementation and version decisions must be reflected here as they change.

## Phase 2 enhancements (offline mode)
- **Decoder queue:** one shared Whisper model and one decode worker with two priorities. Final captions always run before optional provisional captions (off by default). A provisional caption is skipped when finals are waiting, when a previous one is outstanding or when the last one was slow, and a result for a phrase that has already finished is discarded. If more than 20 phrases wait for the decoder, a new phrase is reported as a visible gap instead of being silently dropped.
- **Word-level speaker split (experimental, off by default):** only for offline sessions with speaker identification. Whisper word times plus the voice-embedding windows already computed for the phrase can show exactly one clean change of voice; the phrase is then cut at the nearest word boundary into two lines (same words, punctuation and order). Anything less clear keeps the whole phrase with its "mixed speakers" marker. Overlapping speech is not separated.
- **Mode advice:** the readiness response explains why Offline is unavailable; an optional suggestion compares connectivity and local model availability and never switches modes.


## Meeting-window reader infrastructure (2027-01-02)

Production has no registered meeting reader. The desktop continues to work without accessibility libraries. Future integration requires a verified binding between the owner's selected window and a single approved reader. A title or numeric window handle alone cannot establish that a tab still contains the intended meeting.

The recording orchestrator gates analysis with separate consent. The name-analysis session owns the reader lifecycle. The reader issues one request at a time to a disposable local worker through a private pipe. A narrow Windows adapter checks the selected handle's process, thread, visibility and minimized state. The platform source must independently check the window instance, meeting context and expected layout before projecting evidence. No platform source ships yet.

Only bounded JSON snapshots of participant and caption evidence return to the reader. Raw accessibility objects stay in the worker. Analysis keeps a bounded in-memory inbox and persists suggestion aggregates for explicit review. Pausing signals worker termination. Resuming creates a fresh worker, checks the original selection and suppresses the first visible caption set. Withdrawal interrupts the worker before clearing evidence. A timed-out operation ends the worker and cannot be retried against another window. An unconfirmed shutdown is a failure. Synthetic worker tests exercise these paths. Real accessibility compatibility remains unverified.
