# Vinxa Desktop — Every call, every app, one transcript

**Escape Velocity 2.0 · Vinxa Live, Desktop track · Windows 10/11 x64**

> **Status (4 December 2026): Phase 1 in development, not yet runnable end to end.** The Python backend is being built; the Electron app is not yet in the repository. Nothing in this README claims a verified feature until it is listed under [Verified functionality](#verified-functionality).

## What it does

Vinxa Desktop is a Windows notetaker that works with any meeting app (Meet, Teams, Zoom or anything else that plays audio). It records your microphone and the selected Windows playback device at the same time, with no meeting bot or plugin.

- Live captions in a floating, draggable, always-on-top window, labelled **You** (microphone) and **Remote** (computer audio), with timestamps.
- English, Hindi and Hinglish transcription through Gnani AI Prisma v3.0.
- Global hotkeys and a tray menu to start, pause, resume and stop.
- Consent prompt before every recording and a recording indicator that stays visible.
- After you stop: an AI summary, key decisions and action items (owners only when someone was named), stored locally.
- A local library with full-text search, Markdown export and permanent deletion.

Phase 1 uses online speech-to-text. Phase 2 (planned, not started) adds offline transcription with a local Whisper model.

## Technology

| Layer | Choice |
|---|---|
| Desktop shell | Electron (main process, restricted preload) |
| UI | React, TypeScript, Vite, Tailwind CSS |
| Local backend | Python 3.14, FastAPI, Uvicorn (one process, loopback only) |
| Audio capture | PyAudioWPatch, WASAPI loopback + microphone, NumPy resampling to 16 kHz mono |
| Online speech-to-text | [Gnani AI](https://docs.gnani.ai/) Prisma v3.0, Realtime WebSocket API, one stream per audio source |
| Meeting notes | Gnani AI Evon v3.5 (OpenAI-compatible Chat Completions, same Gnani key); other OpenAI-compatible APIs configurable |
| Storage and search | SQLite with FTS5, in your Windows user profile |
| Offline speech-to-text (Phase 2) | faster-whisper with a local multilingual Whisper model |

Architecture: [docs/ARCHITECTURE.md](docs/ARCHITECTURE.md). Privacy and data handling: [docs/PRIVACY_AND_CONSENT.md](docs/PRIVACY_AND_CONSENT.md). Product summary: [docs/PRD.md](docs/PRD.md).

### Speech-to-text limitations (Gnani Realtime)

- Captions appear when each phrase ends, not word by word (measured: about 1 s after the phrase ends). The caption window shows "speaking…" while a phrase is in progress.
- Hinglish uses Hindi with code-mixed output: Hindi in Devanagari, English words in Latin script.
- No live speaker diarization: several remote participants all appear as **Remote**.
- Timestamps are per phrase and approximate (no word-level timestamps).
- Each stream is limited to 15 minutes by Gnani; Vinxa reconnects automatically before the limit.

## Prerequisites

- Windows 10 or 11, x64. Developed on Windows 11 Home (build 26200).
- Python 3.14 x64 from python.org (`py -3.14`). PyAudioWPatch 0.2.12.9 ships wheels for CPython 3.9–3.15, so no C++ build tools are needed.
- Node.js 22.12 or newer and npm (developed with Node 22.19.0, npm 10.9.3).
- Git.
- A Gnani AI API key with Speech-to-Text access (https://app.gnani.ai/voice). AI notes use Gnani Evon with the same key, which needs Evon early access; without it, transcripts still work and notes show as unavailable.
- Headphones are recommended so the microphone does not pick up remote speakers.

## Setup (backend, current state)

```powershell
git clone https://github.com/ananya-ag286/Vinxa-Desktop.git
cd Vinxa-Desktop
py -3.14 -m venv backend\.venv
backend\.venv\Scripts\python.exe -m pip install -r backend\requirements-dev.txt
Copy-Item .env.example .env   # then edit .env and add your keys
```

Desktop app setup and the `npm run dev` command will be added here when the Electron app lands.

## Configuration

Keys are read only by the local Python backend from `.env` in the repository root. `.env` is gitignored; never commit it.

| Variable | Purpose |
|---|---|
| `GNANI_API_KEY` | Gnani AI key (required to record) |
| `GNANI_MODEL` | Optional, defaults to `prisma-v3.0` |
| `NOTES_API_KEY`, `NOTES_BASE_URL`, `NOTES_MODEL` | OpenAI-compatible notes provider |
| `NOTES_BASE_URL`, `NOTES_MODEL` | Notes provider; defaults to Gnani Evon (`https://api.vachana.ai/v1`, `evon-v3.5`) |
| `NOTES_API_KEY` | Leave empty for Gnani Evon (reuses `GNANI_API_KEY`); set it for another provider |
| `VINXA_DATA_DIR` | Optional storage location override |
| `VINXA_LOG_LEVEL` | Metadata-only logging level |

Packaged builds never contain API keys. The local API between Electron and Python is bound to 127.0.0.1 and protected by a random token generated at each launch.

## Tests

```powershell
cd backend
.venv\Scripts\python.exe -m pytest
```

Routine tests use synthetic WAV fixtures (generated with Windows text-to-speech) and fake providers; they make no network calls and open no audio devices. Opt-in suites:

```powershell
$env:VINXA_LIVE_TESTS = "1"      # real Gnani / notes API calls with synthetic audio (uses credits)
$env:VINXA_HARDWARE_TESTS = "1"  # opens your real microphone and playback device for 2 seconds
```

## Verified functionality

None yet. This section lists only features that passed a real Windows test.

## Data and privacy

Sessions are stored in `%LOCALAPPDATA%\VinxaDesktop\data` on your PC. Raw audio is not saved. In online mode, audio is streamed to Gnani AI and finished transcript text is sent to your configured notes provider. Deleting a session removes its transcript, notes and search index from the app; it does not delete files you exported or data held by the providers. See [docs/PRIVACY_AND_CONSENT.md](docs/PRIVACY_AND_CONSENT.md).

## AI-assisted development

This project is built with AI coding assistance (Kiro), under the team's supervision and review.

## License

Not yet chosen.
