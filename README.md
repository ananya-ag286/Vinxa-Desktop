# Vinxa Desktop — Every call, every app, one transcript

**Escape Velocity 2.0 · Vinxa Live, Desktop track · Windows 10/11 x64**

> **Status (21 December 2026): Phase 1 MVP and the Phase 1.1 fixes implemented, awaiting manual acceptance testing.** All Phase 1 features are built and pass automated tests and live provider tests. Testing with real meetings on real devices is still in progress. See [Verification status](#verification-status) for what has been proven and how.

## What it does

Vinxa Desktop is a Windows notetaker that works with any meeting app (Meet, Teams, Zoom or anything else that plays audio). It records your microphone and the selected Windows playback device at the same time, with no meeting bot or plugin.

- Live captions in a floating, draggable, resizable, always-on-top window, labelled **You** (microphone) and **Remote** (computer audio), with timestamps.
- English, Hindi and Hinglish transcription through Gnani AI Prisma v3.0. The language is detected automatically for each phrase and kept as spoken, with no translation. A fixed language can be set under Settings → Advanced.
- Global shortcuts and a tray menu to start, pause, resume and stop, even while another app is focused.
- A consent prompt before every recording, and a recording indicator that stays on screen even when captions are hidden.
- After you stop: an AI summary, key decisions and action items (owners only when someone was named), stored locally.
- A local library with full-text search, Markdown export and permanent deletion.

Phase 1 uses online speech-to-text. Phase 2 (planned, not started) adds offline transcription with a local Whisper model.

## Technology

| Layer | Choice |
|---|---|
| Desktop shell | Electron 45 (main process, sandboxed renderer, restricted preload) |
| UI | React 19, TypeScript, Vite, Tailwind CSS 4, Lucide icons |
| Local backend | Python 3.14, FastAPI, Uvicorn (one process, loopback only, started by Electron) |
| Audio capture | PyAudioWPatch, WASAPI loopback + microphone, NumPy resampling to 16 kHz mono |
| Online speech-to-text | [Gnani AI](https://docs.gnani.ai/) Prisma v3.0, Realtime WebSocket API, one stream per audio source |
| Meeting notes | Gnani AI Evon v3.5 (OpenAI-compatible Chat Completions, same Gnani key); other OpenAI-compatible APIs configurable |
| Storage and search | SQLite with FTS5, in your Windows user profile |
| Offline speech-to-text (Phase 2) | faster-whisper with a local multilingual Whisper model |

Architecture: [docs/ARCHITECTURE.md](docs/ARCHITECTURE.md). Privacy and data handling: [docs/PRIVACY_AND_CONSENT.md](docs/PRIVACY_AND_CONSENT.md). Product summary: [docs/PRD.md](docs/PRD.md).

### Speech-to-text limitations (Gnani Realtime)

- Captions appear when each phrase ends, not word by word (measured: about 1 s after the phrase ends). A "speaking…" cue shows while a phrase is in progress.
- Auto-detect and Hinglish use code-mixed output: Hindi in Devanagari, English words in Latin script.
- Gnani gives no speaker diarization: by default all remote participants appear as **Remote**. An optional, **experimental** on-device speaker separation (below) can label them Remote 1, Remote 2 and so on.
- Timestamps are per phrase and approximate (no word-level timestamps).
- Gnani limits each stream to 15 minutes; Vinxa opens a fresh stream automatically before the limit.

## Prerequisites

- Windows 10 or 11, x64. Developed on Windows 11 Home (build 26200).
- Python 3.14 x64 from python.org (`py -3.14`). PyAudioWPatch 0.2.12.9 ships wheels for CPython 3.9–3.15, so no C++ build tools are needed.
- Node.js 22.12 or newer and npm (developed with Node 22.19.0, npm 10.9.3).
- Git.
- A Gnani AI API key with Speech-to-Text access (https://app.gnani.ai/voice). AI notes use Gnani Evon with the same key, which needs Evon early access. Without it, transcripts still work and notes show as unavailable.
- Headphones are recommended so the microphone does not pick up remote speakers.
- Windows microphone access must be on: Settings → Privacy & security → Microphone → "Let desktop apps access your microphone".

## Setup

```powershell
git clone https://github.com/ananya-ag286/Vinxa-Desktop.git
cd Vinxa-Desktop

# Python backend
py -3.14 -m venv backend\.venv
backend\.venv\Scripts\python.exe -m pip install -r backend\requirements-dev.txt

# Desktop app
npm ci

# Keys: copy the template, then open .env and paste your Gnani key after GNANI_API_KEY=
Copy-Item .env.example .env
```

## Run

```powershell
npm run dev      # development: Vite + Electron with reload; Electron starts the Python backend itself
npm start        # production build of the renderer and Electron, then launch
```

Do not start the Python backend separately; Electron launches it with a private token. Closing the main window keeps Vinxa in the system tray. Use **Quit Vinxa** in the tray menu to exit. If a recording is running, Vinxa asks before stopping and saving it.

### Using it

1. On **Record**, check the microphone and the computer audio output, then select **Start recording**. **Windows default output** follows whatever device Windows plays through, including when it changes mid-meeting. Use **Refresh devices** after plugging in a headset: it shows "Refreshing…" and then how many devices it found. If a scan fails, the previous list stays and is marked out of date.
2. Confirm consent. Or, from any app, press `Ctrl+Alt+R`: a small consent popup opens at once and the dashboard stays hidden. You can minimize it (press the shortcut again to bring it back) or dismiss it with Escape or Cancel. After you confirm, only the caption window appears. It stays on top of other apps; drag or resize it anywhere and Vinxa remembers where. Its minimize button collapses it to its title bar. Hiding captions keeps recording, and a small indicator stays visible.
3. If a device stops responding or is replaced mid-meeting, Vinxa restarts the audio streams in the same session (a second or two may be missing) and tells you. You can also use **Restart audio** or **Change devices…** on the live card. Changing devices asks for consent again.
4. Pause, resume and stop from the caption window, the dashboard, the tray or the shortcuts below. After stopping, the session opens and notes appear a few seconds later.
5. **Library** searches titles, transcripts, summaries, decisions and action items. Open a session to export Markdown or delete it permanently.

| Action | Shortcut (fallback if another app holds it) |
|---|---|
| Start recording (opens the consent popup only) | `Ctrl+Alt+R` (`Ctrl+Shift+Alt+R`) |
| Pause / resume | `Ctrl+Alt+P` (`Ctrl+Shift+Alt+P`) |
| Stop and save | `Ctrl+Alt+S` (`Ctrl+Alt+X`, `Ctrl+Shift+Alt+S`) |
| Show / hide captions | `Ctrl+Alt+C` (`Ctrl+Shift+Alt+C`) |

Settings and the Record screen show which shortcut Windows actually granted.

### Experimental: tell remote speakers apart (optional)

Off by default and experimental: in our tests it labelled about 88% of speech correctly on clean English, 81% on mixed English and Hindi, 77% on Hindi and 65% with noise, and 65-71% on real meetings. It can mix up voices; unsure phrases show as **Unknown Speaker**. Labels are Remote 1, Remote 2 and so on, never real identities.

1. Install the optional component once: `cd backend` then `.venv\Scripts\python.exe -m pip install -r requirements-speakers.txt`. Without it everything else works as usual.
2. In **Settings > Experimental speaker identification**, choose **Download** and confirm. The voice model is 28.3 MB (Apache-2.0, 3D-Speaker CAM++ by Alibaba, ONNX by sherpa-onnx), runs on your PC and uses no API credits. You can cancel, retry or remove it. It is checked against a fixed SHA-256 before use.
3. Switch on **Offer speaker identification when I start a recording**. Saving this is not consent.
4. When you start a recording, the consent window shows an extra, unticked box. Tick it to use the feature for that recording only. Voice characteristics are analysed temporarily on your PC, kept only for that recording, never saved and never used to recognise anyone in other meetings. Transcription still uses the online speech service. Tell the participants.
5. After the meeting, open the session: the **Speakers** panel lets you rename, merge and undo, and clicking a speaker name in the transcript moves that line to someone else. Names show in the transcript, search and Markdown export.
6. **Possible names.** If someone introduces themselves ("I'm Priya", "my name is Rahul", "main Ananya hoon", "mera naam Rohan hai"), the Speakers panel suggests that name with the phrase it came from. Nothing is renamed until you Accept, Edit or Dismiss it. A name merely mentioned by someone else is never suggested, and two different names for one speaker give no suggestion.
7. **Notes by speaker.** For these sessions the notes gain a "By speaker" section, speakers on decisions, and an owner for each action item. Ownership that the conversation does not clearly support is shown as "Needs confirmation" or "Unassigned", never guessed. Renaming a speaker updates the notes at once. If you merge speakers or move lines, the notes are marked "may be out of date"; regenerating them sends the transcript to the notes provider again, so Vinxa asks first.
### Offline transcription (optional, English only)

Offline mode transcribes on your PC with a downloaded speech model (Whisper base, about 148 MB, MIT licence). No audio or text is sent anywhere and no internet is used while recording; you choose **Online** or **Offline** for every recording and Vinxa never switches between them by itself.

1. Install the optional component once: `cd backend` then `.venv\Scripts\python.exe -m pip install -r requirements-offline.txt`. Online recording does not need it.
2. In **Settings > Offline transcription** choose **Download** (you confirm the size, source and licence; every file is checked against a fixed size and checksum) or **Import from folder...** for files you already have.
3. When you start a recording (dashboard or `Ctrl+Alt+R`), pick **Offline** in the consent window. The wording changes to say that nothing leaves this PC.

What to expect: English only (Hindi and Hinglish need online mode); captions about 1-2 seconds after each phrase ends; lower accuracy than online (roughly 5-11% of words wrong on clear English in our tests, more in noisy meetings); notes are basic (key lines, explicitly stated decisions and tasks) and made on this PC, not AI-written. Remote speaker identification (experimental) works the same way. Offline needs about 0.35 GB of memory and some CPU while recording.

Mode choices stay with you. A saved Offline preference that cannot run (for example the model was removed) stays selected and the app explains why; it never switches to Online by itself, and an offline recording is never sent to the cloud. Sessions and library rows show an Online or Offline badge, and the floating captions show the active mode. Optional settings (all off by default, in **Settings > Mode options**): a mode suggestion before you start (a connection test only, nothing is sent), experimental provisional offline captions, and an experimental word-level speaker split for offline recordings with speaker identification. Offline notes add per-speaker key lines when speakers were identified, mark uncertain owners as "Needs confirmation", and can be rebuilt on this PC at any time.

## Configuration

Keys are read only by the local Python backend from `.env` in the repository root. `.env` is gitignored; never commit it.

| Variable | Purpose |
|---|---|
| `GNANI_API_KEY` | Gnani AI key (required to record) |
| `GNANI_MODEL` | Optional, defaults to `prisma-v3.0` |
| `NOTES_BASE_URL`, `NOTES_MODEL` | Notes provider; defaults to Gnani Evon (`https://api.vachana.ai/v1`, `evon-v3.5`) |
| `NOTES_API_KEY` | Leave empty for Gnani Evon (reuses `GNANI_API_KEY`); set it for another provider |
| `NOTES_REASONING_EFFORT` | Optional; Gnani Evon defaults to `none` (faster, cheaper JSON) |
| `VINXA_LOG_LEVEL` | Metadata-only logging level |

Packaged builds never contain API keys. The local API between Electron and Python is bound to 127.0.0.1 and protected by a random token generated at each launch. The renderer never sees that token or any API key.

## Tests

```powershell
npm run test:all       # typecheck + lint + frontend tests + backend tests + build
npm test               # frontend unit/component tests (Vitest)
npm run test:backend   # backend unit/integration tests (pytest)
```

Routine tests use synthetic WAV fixtures (Windows text-to-speech, no real voices) and fake providers. They make no network calls and open no audio devices. Opt-in suites:

```powershell
# Real Gnani STT + Evon calls with short synthetic/sample audio (uses a few minutes of credits)
cd backend; $env:VINXA_LIVE_TESTS = "1"; $env:PYTHONIOENCODING = "utf-8"; .venv\Scripts\python.exe -m pytest -m live -s

# Opens your real microphone and playback device for 2 seconds
cd backend; $env:VINXA_HARDWARE_TESTS = "1"; .venv\Scripts\python.exe -m pytest -m hardware -s

# Full desktop app, real Gnani, audio replayed from fixture files, screenshots in test-results\smoke
# (Developer, no credits) speaker identification smoke with a mock speech provider; downloads the 28 MB model once:
#   npm run smoke:speakers   (3 synthetic remote voices + a local voice, mock providers; stops its own processes)
npm run smoke:live
```

The live smoke run uses a separate profile under `test-results\smoke\profile`, so it never adds sessions to your library. Replay audio sources exist only in development builds and are labelled **Developer replay** in the UI.

## Verification status

| Evidence | Covers |
|---|---|
| Automated routine tests (87 backend + 28 frontend, all passing; 14 more backend tests are opt-in live/hardware) | State machine, consent gating, pause captures nothing, storage, search (incl. Devanagari), deletion down to file bytes, export, notes validation, Gnani protocol against a fake server, overlay and consent UI |
| Live Gnani tests (synthetic and official sample audio) | Authentication, Prisma v3.0, English/Hindi/Hinglish (exact on samples), auto-detect switching English → Hindi → Hinglish within one stream, two simultaneous streams, ~1 s caption lag, phrase timestamps within 0.2 s, no duplicate captions, reconnect after a dropped connection, Evon notes with correct owners and an unassigned task |
| Live desktop smoke (real Electron windows, real Gnani, replayed audio, real Windows keystrokes sent to another focused app) | Shortcut opens the consent popup in under 100 ms with the dashboard hidden; the popup fits without scrolling, minimizes, restores and closes with Escape; Refresh devices reports its result; Cancel starts nothing; accepting starts recording and shows only the caption window; caption window is visible, topmost and above the focused app without taking focus; position and size remembered; captions shortcut hides and restores it while the indicator stays; device rescan and audio restart mid-session keep the same session; pause, resume and stop by shortcut; notes generated |
| **Pending manual tests** | Real microphone + real meeting audio, Meet/Teams/Zoom, unplugging a real headset mid-meeting, mouse dragging and resizing, multi-monitor, 30-minute session |

## Troubleshooting

| Problem | Fix |
|---|---|
| "Vinxa’s background service is not running" | Check that `backend\.venv` exists (see Setup). Run `npm run test:backend` to confirm Python works. |
| "Online transcription is not configured" | Add `GNANI_API_KEY` to `.env` in the repository root and restart Vinxa. |
| "Gnani rejected the API key" / "no Speech-to-Text access or no credits" | Generate a new key at app.gnani.ai and check its scopes and credit balance. |
| Remote captions never appear, or the Remote meter barely moves | Open **Audio diagnostics** on the live card. It shows which device Vinxa is listening to, the measured level, the level boost, and a warning if the sound is playing on a different device. On some audio drivers (including the Realtek driver Vinxa was developed on), computer audio is captured **after** the volume slider. Vinxa boosts quiet computer audio by up to 24 dB in memory, but near-zero volume (about 2%) or mute is still too quiet; raise it. Vinxa never changes your Windows volume or devices. Also pick the output device your meeting app actually plays through. Bluetooth headsets often have two devices (stereo and hands-free); select the one in use. Protected (DRM) audio cannot be captured. |
| Your own voice also appears as Remote | Use headphones; speakers feed your voice back into the computer audio. |
| A shortcut shows "Unavailable" | Another app holds it. Vinxa tries a fallback; otherwise use the tray menu. |
| Captions window is off-screen | Settings → Caption window → **Reset to bottom center**. |
| "Another copy of Vinxa is already using your sessions" | Quit the other Vinxa from its tray icon, then start again. |
| Hindi text shows as boxes | Windows needs the Nirmala UI font (installed by default on Windows 10/11). |

## Data and privacy

Sessions are stored in `%APPDATA%\Vinxa Desktop\data` on your PC. Raw audio is never saved. In online mode, audio is streamed to Gnani AI while recording (never while paused), and finished transcript text is sent to Gnani AI Evon (or the notes provider you configure) to write notes. Deleting a session removes its transcript, notes and search index from the app; it does not delete files you exported or data held by the providers. See [docs/PRIVACY_AND_CONSENT.md](docs/PRIVACY_AND_CONSENT.md).

## AI-assisted development

This project is built with AI coding assistance (Kiro), under the team's supervision and review.

## License

Not yet chosen.
