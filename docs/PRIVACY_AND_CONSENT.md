# Privacy and consent note — submission draft and implementation requirements

Vinxa Desktop, Windows-first hackathon prototype | 2026-12-04 (updated: online STT provider is Gnani AI) | Describes intended behavior; revise against actual implementation and provider terms before showcase. Owner/mentor review pending. This is a product data-handling note, not a legal compliance certification.

## Public-facing summary (for jury)

Vinxa asks the user to confirm that participants know about and agree to recording before opening the microphone or selected playback endpoint. A visible recording indicator remains throughout capture, including when captions are hidden. The user can pause or stop at any time. In online mode, live audio is streamed to Gnani AI (Prisma v3.0 speech-to-text) and final transcript text is sent to Gnani AI Evon to generate notes; session records stay in a local database. Offline transcription is planned after core and will use a provisioned local multilingual Whisper model without cloud fallback; any future automatic switching will only move from online to offline, never silently to the cloud. Users can export their notes and permanently remove the app-managed session and associated transcript/notes. Deletion does not erase independently saved exports, provider-held records, OS backups or guarantee forensic erasure. The Phase 1 database is not encrypted at rest. Final provider names, policies and verified behavior must be filled before submission.

## Consent flow and wording

Every start path (dashboard, hotkey, tray) opens the same prompt before actual capture. Enumerate devices without recording. Consent dialog example:

> Vinxa will capture your microphone and all sound played through the selected Windows audio output, which may include notifications and other apps. In Online mode, live audio from both sources is streamed to Gnani AI for transcription, and finalized text is sent to Gnani AI (Evon) to generate notes. Sessions are saved on this device; online providers may retain data according to their policies. Please tell everyone being recorded and obtain their permission. Stop if anyone withdraws consent. Do not record sensitive or unauthorized conversations.
>
> [ ] I have informed the participants and have permission to record and process this conversation using the displayed mode and providers.
>
> [Cancel] [Start recording]

For offline mode, replace cloud notice with local-processing notice and confirm model is ready; never claim offline notes if unavailable. Consent button disabled until explicit check, default cancel; cancel or closing modal performs no capture. No permanent “always consent” preference. Record local receipt version, time, mode, selected devices and provider identity; do not store participant personal names solely as consent proof. Receipt is not evidence of other participants' actual permission; user must obtain it. Resume same session only with unchanged scope; if new participants/withdrawal, stop and re-confirm as appropriate. Auto-detection stretch only prompts, never auto-starts. Consent for diagnostic mic tests if they capture audio. No recordings of non-consenting bystanders in demo.

## Recording visibility

Indicator visible before opening sources and throughout active capture, including start/pausing transitions until capture confirmed off; explicitly distinguish paused, stopping, processing, error. Tray status and overlay are synchronized; if tray hidden by OS or overlay closed, maintain compact on-screen recording badge. No background capture without indicator. Pause releases/stops both streams, discards newly arriving frames, no data captured/sent for paused interval. Stop halts both immediately and boundedly finalizes already accepted audio. App quit cannot silently leave recording. If backend state unknown, show warning and terminate capture child safely. User can stop recording from hotkey, tray or visible controls; never require internet to stop.

## Data inventory and boundaries

| Data | Online mode | Offline mode after Phase 2 | Storage / retention |
|---|---|---|---|
| Microphone + system audio | Raw normalized frames to approved STT over TLS. Quiet computer audio is level-boosted in memory before sending (system source only, silence is not boosted) | Local model only | Bounded volatile buffers; no raw audio file by default, clear on stop; any future diagnostic audio explicitly consented and deleted |
| Audio diagnostics | Local only: levels, Windows volume/mute and per-device meter readings, device names. Vinxa reads these Windows settings but never changes them | Same | Volatile UI state, never stored |
| Speech activity cue / interim text | Gnani sends only "speech started/processing" signals, no partial text | Local generated partials (Phase 2) | Volatile UI/backend state, never stored |
| Final transcript | STT returns text; text sent to Gnani Evon for notes | Local STT and local notes only | SQLite, until user deletes |
| Notes/summary/actions | Gnani Evon returns structured notes | Local extractive/model if ready | SQLite, until user deletes |
| Session metadata | Local, minimum necessary | Local | Title/date/duration/mode/device labels/consent receipt, deleted with session |
| Search index | Local | Local | SQLite FTS5, deleted with session |
| API credentials (`GNANI_API_KEY`, notes key) | Trusted backend only; sent only as the Gnani `X-API-Key-ID` header over TLS | Not needed for offline inference | Development: repository-root `.env` (gitignored; `.env.example` has empty placeholders). Packaged builds never contain a key; the user supplies their own (OS credential store preferred). Never in renderer, URLs, logs, screenshots or Git history |
| Exports | User-selected local file | Same | User controls separate copy; not automatically removed |
| Logs | Metadata-only | Metadata-only | Rotate, no speech/notes/keys; no analytics/telemetry by default |
| Model files | Not needed | Explicit download/import before offline use | Local model folder, separate from sessions |

No accounts, hosted user database, hidden analytics, auto cloud sync or CRM in MVP. Online mode needs network and explicitly sends content to providers; local storage does not mean data never leaves device. Verify provider retention/processing, access controls, contractual terms and account-specific settings before real data. Do not claim zero retention, HIPAA/GDPR/DPDP compliance or end-to-end encryption merely because TLS is used. For demo use a consented fictional business conversation with no sensitive data. If organization forbids cloud processing, wait for verified offline mode.

## Provider register — must complete before build/demo

| Provider | Purpose | Data | Status / reference |
|---|---|---|---|
| Gnani AI (Prisma v3.0 Realtime, `api.vachana.ai`) — selected 2026-12-04 (sponsored credits) | Online STT | Two separate mono 16 kHz PCM streams (mic, system), including silence while recording; session request IDs | Key via `GNANI_API_KEY` in the trusted backend only. Sponsored key, credit balance and account data controls not yet verified. The Gnani API docs (https://docs.gnani.ai/) do not state audio/transcript retention, training use or processing location; obtain this from Gnani/the sponsor before real meetings and record it here. Batch diarization (would upload a full recording) is not used |
| Deepgram | — | — | Replaced by Gnani before any live use; no data was sent to Deepgram |
| Gnani AI Evon v3.5 (`api.vachana.ai/v1/chat/completions`, early access) — selected 2026-12-04 | Online notes (summary, decisions, action items) | Finalized transcript text with speaker labels (You/Remote), times and short segment IDs; never audio | Same sponsored Gnani key. Gnani screens requests for prompt injection and masks phone numbers, emails and ID numbers in replies (https://docs.gnani.ai/api/LLM/safety.md). Retention/training terms not stated in the API docs; obtain before real meetings. Users may configure another OpenAI-compatible provider, which must then be disclosed here |
| faster-whisper with a local multilingual Whisper model / model distributor | Local speech/model provisioning | Download model files only; local speech input | Phase 2; verify license, origin, network disabled inference https://github.com/SYSTRAN/faster-whisper |

Record chosen model, account configuration, endpoint, retention/training settings, documented deletion process, consent notice version and date. No external provider may be swapped without updating consent/architecture/docs. No offline-to-online fallback, no telemetry uploading transcript, no remote LLM from offline retry. Verify network with actual tests.

## Experimental speaker identification (optional, off by default)

- The feature is available only after the user downloads the voice model (explicit confirmation, size and licence shown, local, no API credits) and switches it on in Settings. The saved preference is not recording consent.
- Each recording that uses it needs an extra, unticked-by-default consent (notice version 1) in the consent window, in addition to the normal recording consent. Both versions and the time are saved with the session. Declining gives an ordinary You/Remote recording or cancel; no audio is recorded or analysed before consent.
- Voice characteristics (speaker embeddings) are computed on this PC from a copy of the remote audio kept in a 30-second memory buffer. They exist only for the session, are never written to disk, and are not used to recognise anyone across meetings. Buffers are cleared on pause, stop, cancel, failure and shutdown. No external speaker-recognition service is used; transcription still uses the online speech service.
- Speaker names are labels (Remote 1) or names the user types. Edits are saved locally on the session, and deleting a session removes them with the transcript.
- Participants must be told. Accuracy is limited and labels can be wrong.
- Notes for these sessions are written by the same notes provider as before. The provider receives the transcript text with stable speaker ids (YOU, R1, R2) instead of names; speaker names you give are never sent and are filled in on this PC when notes are shown. Regenerating notes after a speaker correction sends the transcript again, so it asks for confirmation first.
- Name suggestions are found on this PC by matching explicit self-introductions in the saved transcript. They need no network, no model and no voice data, are never applied without your confirmation, and are not remembered across meetings.
## Offline transcription (Phase 2)

- Offline mode is chosen explicitly for each recording and has its own consent wording: speech is transcribed on this PC, no audio or text is sent to any service, and no internet connection is used while recording. An offline recording is never sent to the online speech or notes providers, also not afterwards: its notes are the basic rule-based notes made on this PC. If the offline engine fails, the recording stops with an error; Vinxa does not switch to online processing.
- Audio is held in memory only while a phrase is being transcribed; nothing is written to disk or logged. The model pack is downloaded only after you confirm (about 148 MB, size and checksum verified) or imported from a folder you choose; removing it is refused while a recording uses it.
- The existing protections are unchanged: consent before any capture (including shortcuts and tray), no raw audio storage, no persistent voiceprints, no cross-meeting recognition.
- The optional mode suggestion (off by default) makes one TCP connection test to the online provider's host to see whether it can be reached. No audio, text or key is sent. It only advises; the mode never changes without your action, the consent for the mode you pick is still required, and a running offline recording is never moved to the cloud.
- The offline consent wording no longer mentions provider retention, because nothing is sent to a provider in offline mode.
- Experimental offline options (provisional captions, word-level speaker split) run on this PC with the same in-memory audio and the same model; they add no data to disk and no new network use. Offline notes are rule-based (not AI), are built from the saved transcript on this PC, and rebuilding them sends nothing anywhere.

- **Meeting-name suggestions (optional, not available yet).** A separate, unticked-by-default consent can let Vinxa read participant names and captions from one meeting window you choose, only to suggest names for speakers. It needs speaker identification, shows a persistent badge with Stop and Withdraw, and runs entirely on this PC: no screenshots or window contents are stored, nothing is sent to any service (names are also never sent to the notes provider), and only the suggested names and counts are kept until you accept or dismiss them. No meeting-application reader has been verified yet, so the option is not shown today.

## Permanent deletion workflow

User selects saved session → confirmation explains irreversible app-managed deletion and external copies → backend checks not active/processing (or cancels and waits for notes job safely) → delete canonical session, segments, notes and FTS rows in transaction → delete app-owned temporary audio and caches, purge renderer/main memory references → checkpoint/truncate journals if WAL, use SQLite secure-delete and supported FTS5 cleanup/compaction → verify lookup and search absent → notify UI success and refresh. If cleanup fails, do not claim permanent success; report specific retryable state, retain minimal non-content cleanup marker if necessary, retry safely. Test restart and search; use synthetic fixture for storage forensic checks. No soft-delete trash or hidden app backup. Do not delete unrelated files or user exports. No raw audio file by default, but if implementation adds managed files, deletion must include them and handle file locks. External provider retention/deletion follows provider policy; explicitly disclose inability to guarantee remote erasure. Secure-delete is best effort for SQLite; SSD wear leveling, OS snapshots, crash dumps and third-party copies limit forensic claims. SQLite references: https://www.sqlite.org/pragma.html ; https://www.sqlite.org/fts5.html .

## Technical safeguards and future work

Loopback-only local API with random per-launch token, IPC allowlist, Electron isolation, sandbox, CSP, validated sender, local paths, parameterized SQL, no untrusted HTML, secrets redaction, dependency review, source repo secret scan. Restrict DB permissions to current user where practical. No encryption at rest in Phase 1; consider SQLCipher + OS-protected key and migration/deletion tests only after core and offline. Local accounts/other processes may access data if machine compromised. Overlay may appear in screen sharing; disclose and test any exclusion feature. No speaker biometric identification; generic labels only. An experimental option to tell remote speakers apart (labels such as "Remote 1", "Remote 2") exists in the code. It is off and cannot be turned on from the app until an updated consent notice is added. When used, it analyses voice characteristics on this computer only. It keeps at most 30 seconds of remote audio in memory and voice measurements for that one session in memory. It writes neither to disk, logs or the database, and sends neither to any service. It never recognises people across meetings. Only the generic speaker labels and any names the user types are saved, and they are deleted with the session. Notes generated by AI may be wrong; evidence links and user review before sharing, no automated enterprise actions. Never send exports to CRM without explicit approval (Phase 3). Update this note, architecture, README and PROGRESS with every data/consent/provider change. Before submission replace proposed statements with verified behavior and list remaining limitations honestly.


## Meeting-reader safeguards and validation limits (2027-01-02)

No production reader is enabled. A future reader requires separate consent, a single selected window and an independently approved capability record. Raw meeting captions, participant IDs and the selection binding are transient. No screenshots, chat, arbitrary desktop searches or automatic speaker confirmation are permitted. An incomplete traversal cannot establish uniqueness.

The name-processing package has no direct native, filesystem or network adapter imports. The separate Windows helper exposes owner and visibility checks for the bound handle. The child clears its environment, suppresses standard output and errors, and applies a Python audit hook before constructing a source. Tests exercise denial of Python socket creation and file opening. These measures supplement code review. They cannot contain arbitrary malicious native code or certify a future UI Automation library. Only trusted, reviewed source factories may run. Native calls already dispatched to another application cannot be recalled. Vinxa terminates its own worker on pause, withdrawal or timeout and rejects late results.

Production approval requires supervised evidence that only the selected meeting subtree is accessed, that window replacement and tab changes fail safely, and that no unrelated content, network traffic or sensitive logs result. Testing to date used synthetic inputs only.
