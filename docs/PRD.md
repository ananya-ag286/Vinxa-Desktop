# Vinxa Desktop — One-page PRD (draft)

**Escape Velocity 2.0 · Desktop track · Windows-first · 4 December 2026**  
Product lead: TBD | Mentor review/sign-off: **pending** | Status: proposed, not implemented

## User, problem, job-to-be-done
A project lead switching between Meet, Teams and Zoom needs accurate, usable meeting records without taking notes while speaking or installing a separate bot for every app. When a meeting happens, the user wants to see captions anywhere on the desktop and afterward retrieve decisions and responsibilities quickly. Persona is hypothetical until validated with a real consenting teammate.

## Product promise
One desktop notetaker across ordinary meeting apps: simultaneously capture microphone and selected playback audio; show source/speaker-labeled, timestamped live text in a movable overlay; use global start/pause/stop and tray controls; automatically save searchable local notes with summary, decisions and action items; export and delete.

## Must ship — Phase 1
All 13 Desktop and common-track requirements: Windows app; simultaneous mic/system capture independent of meeting API; online live STT; floating captions; global controls; local searchable library; speaker labels; automatic grounded notes on stop (unknown owners remain unassigned); Markdown export; consent before any capture; persistent recording indicator; permanent in-app deletion. Languages: English, Hindi and Hinglish. Use Electron/React/TS, Python/FastAPI, WASAPI, Gnani AI Prisma v3.0 Realtime STT (sponsored credits), approved LLM and SQLite. Known provider limits: captions appear per finished phrase (no word-by-word interim text) and speaker labels are You/Remote by audio source (no live diarization). No fake or prerecorded substitute for live product.

## Roadmap after Phase 1 (each step needs explicit approval after manual testing)
- **Phase 1.1:** the captions shortcut only shows or hides the caption window, a Refresh Devices control (handles unplugged or new devices), and a hardened always-on-top caption overlay.
- **Phase 1.2:** separate labels for multiple remote participants. This comes after a privacy, cost and consent review, because Gnani's speaker labels need post-meeting processing of recorded audio. Names are used only when explicitly assigned.
- **Phase 2:** offline transcription with a local multilingual Whisper model.

## Next / non-goals
Phase 2 after core: user-selectable offline speech with a local multilingual Whisper model, no cloud fallback; automatic online→offline switching later. Phase 3 only if time: meeting detection, encryption, CRM. Not building macOS, mobile/web variants, accounts, cloud sync, meeting bots, cross-meeting AI, person identification or raw-audio playback in the MVP. PDF export optional if Markdown works. No pre-build product code.

## Proposed success criteria (targets, not results)
- All 13 mapped source requirements pass the relevant Windows acceptance tests, including at least two ordinary meeting apps and a real two-person call; no capture before consent or during pause.
- Target median caption lag ≤1.5 s and p95 ≤3 s from the end of each spoken phrase; measure on actual network/hardware, report misses. Target WER ≤20% on a small clear English reference sample; report Hindi, Hinglish and noisy results separately. Targets are our proposed Desktop measures, not official Desktop thresholds.
- All final transcript segments persist without duplicates; search returns expected known keywords; notes contain no unsupported owners/decisions in checked sample; export opens and deleted session is absent after relaunch.
- Normal user can start, pause, resume, stop and find notes without help; consent/indicator/deletion tested. Offline target only if implemented: local speech continues with network disabled and no cloud requests.

## Risks, evidence and approval
Audio routing/echo, provider limits, live latency, summary quality and packaging are key risks. Validate a thin capture→caption→notes loop early. Demo a real consented conversation and document actual metrics, not claims. Mentor must review before build; record approval, date, reviewer and changes here. Print/PDF one-page layout may require final typesetting after filling names; keep scope concise. Official event: https://velloe.tech/escape-velocity .
