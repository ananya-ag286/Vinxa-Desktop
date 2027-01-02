"""Recording orchestrator: the single authority for recording state.

Mutations (start/pause/resume/stop/fail) are serialized by one asyncio lock. Capture threads only
hand frames to the event loop via call_soon_threadsafe; nothing here blocks on the network while
holding audio callbacks. Pause closes capture and STT streams (nothing is captured or sent while
paused); resume opens new streams with a new epoch whose provider timestamps are mapped onto the
session clock.
"""
from __future__ import annotations

import asyncio
import logging
import math
import time
import uuid
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
from typing import Callable

from ..audio.capture import CaptureSource, DeviceProvider
from ..errors import ApiError, invalid_state
from ..events import EventHub
from ..models import (ApiErrorDetail, ConsentRequest, Interim, RecordingState, Segment, Snapshot, Source,
                      StartRequest)
from ..storage.repository import Repository, utc_now
from ..speakers import EngineUnavailable, LabelResult, SessionSpeakers, SpeakerService
from ..speakers.separator import FALLBACK_KEY, FALLBACK_LABEL, PENDING_KEY
from ..speakers.wordsplit import split_at_change
from ..transcription.base import SttFailure, SttProvider, SttResult, SttStream
from ..names.engine import Turn
from ..names.reader import ReaderRegistry, WindowRef
from ..names.session import NameAnalysis

log = logging.getLogger("vinxa.recording")

NOTICE_VERSION = "1"
# Feature-specific notice for experimental speaker identification (separate from recording consent). Bump it
# whenever the wording the user sees in the consent popup/dialog changes materially.
SPEAKER_NOTICE_VERSION = "1"
# Separate, optional notice for reading participant names from one meeting window (Phase 3.1).
NAME_NOTICE_VERSION = "1"
CONSENT_TTL_S = 120
FINISH_TIMEOUT_S = 6.0
LEVEL_INTERVAL_S = 0.15
WATCHDOG_INTERVAL_S = 1.0
DIAG_INTERVAL_S = 3.0
MIC_STALL_S = 3.0          # microphones deliver frames continuously; none for 3 s means the stream died
RECOVERY_ATTEMPTS = 3
RECOVERY_DELAY_S = 1.0
QUIET_DBFS = -60.0         # below this the computer audio is too quiet to transcribe
QUIET_HINT_S = 20.0
SOURCES: tuple[Source, ...] = ("mic", "system")
# Experimental speaker separation (Phase 1.2), owner-approved values.
SPEAKER_LABEL_WAIT_S = 0.25      # a caption waits at most this long for its speaker label
SEPARATION_SILENCE_MS = 400      # remote-stream end-of-phrase silence, only in separation sessions
CORRECTION_TIMEOUT_S = 5.0


@dataclass
class ConsentReceipt:
    id: str
    mode: str
    mic_device_id: str
    system_device_id: str
    notice_version: str
    accepted_at: str
    expires: float
    speaker_separation: bool = False   # this receipt also carries the user's speaker-identification consent
    speaker_notice_version: str | None = None
    name_analysis: bool = False        # ... and the separate consent to read participant names from one window


@dataclass
class SourceRuntime:
    source: Source
    capture: CaptureSource
    stream: SttStream
    epoch: int
    first_frame_ms: int | None = None
    level_rms: float = 0.0
    level_peak: float = 0.0
    last_frame_at: float = 0.0       # monotonic time of the last captured frame
    frames: int = 0                   # frames since the last diagnostics report
    diag_peak: float = 0.0            # max peak since the last diagnostics report
    quiet_since: float | None = None  # system source: start of a run of near-silent audio


@dataclass
class ActiveSession:
    id: str
    mic_device_id: str
    system_device_id: str
    mic_name: str
    system_name: str
    language: str
    started_mono: float
    epoch: int = 0
    paused_total_s: float = 0.0
    paused_since: float | None = None
    runtimes: dict[str, SourceRuntime] = field(default_factory=dict)
    interims: dict[str, Interim] = field(default_factory=dict)
    offsets: dict[tuple[str, int], int] = field(default_factory=dict)
    utterance_n: dict[str, int] = field(default_factory=dict)
    final_count: int = 0
    separation: bool = False                       # experimental speaker separation for this session
    speakers: SessionSpeakers | None = None        # its RAM-only processor (None after stop/failure)
    pending_words: dict[str, tuple] = field(default_factory=dict)   # experimental word split: late-labelled lines awaiting their label
    remote_starts: dict[str, int] = field(default_factory=dict)  # remote segment id -> start_ms
    speakers_notified: bool = False
    names: NameAnalysis | None = None              # consent-gated meeting-name analysis (RAM only; None when not consented)
    labels_changed: bool = False                   # stop-time correction moved lines to other speakers
    provider: object = None                        # the speech provider chosen for this session (online or offline)


class Orchestrator:
    def __init__(self, repo: Repository, hub: EventHub, devices: DeviceProvider, stt: SttProvider | None,
                 on_session_saved: Callable[[str], None], notes_provider_name: str | None,
                 clock: Callable[[], float] = time.monotonic, speakers: SpeakerService | None = None,
                 offline_stt: SttProvider | None = None, offline_notes_name: str = "Local offline notes (rules, not AI)",
                 name_readers: ReaderRegistry | None = None) -> None:
        self.name_readers = name_readers or ReaderRegistry()
        self.offline_stt = offline_stt
        self.offline_notes_name = offline_notes_name
        self.repo = repo
        self.hub = hub
        self.devices = devices
        self.stt = stt
        self.on_session_saved = on_session_saved
        self.notes_provider_name = notes_provider_name
        self.clock = clock
        self.state: RecordingState = "idle"
        self.error: ApiErrorDetail | None = None
        self.active: ActiveSession | None = None
        self._lock = asyncio.Lock()
        self._receipts: dict[str, ConsentReceipt] = {}
        self._loop: asyncio.AbstractEventLoop | None = None
        self._ticker: asyncio.Task | None = None
        self._failing = False
        self._recovering = False
        self.output_volume: dict | None = None
        self.speakers = speakers

    # ------------------------------------------------------------------ helpers
    def _elapsed_ms(self) -> int:
        a = self.active
        return 0 if a is None else int((self.clock() - a.started_mono) * 1000)

    def _active_ms(self) -> int:
        a = self.active
        if a is None:
            return 0
        paused = a.paused_total_s + ((self.clock() - a.paused_since) if a.paused_since is not None else 0.0)
        return max(0, int((self.clock() - a.started_mono - paused) * 1000))

    @property
    def capture_active(self) -> bool:
        return self.active is not None and bool(self.active.runtimes)

    def snapshot(self) -> Snapshot:
        session = self.repo.get_session(self.active.id) if self.active else None
        return Snapshot(backend_instance_id=self.hub.instance_id, last_seq=self.hub.seq, state=self.state,
                        active_session=session, capture_active=self.capture_active,
                        elapsed_ms=self._elapsed_ms(), active_duration_ms=self._active_ms(),
                        interims=list(self.active.interims.values()) if self.active else [], error=self.error,
                        replay_mode=self.devices.is_replay)

    def _set_state(self, state: RecordingState) -> None:
        self.state = state
        session = self.repo.get_session(self.active.id) if self.active else None
        self.hub.emit("recording.state", self.active.id if self.active else None, {
            "state": state, "capture_active": self.capture_active, "elapsed_ms": self._elapsed_ms(),
            "active_duration_ms": self._active_ms(),
            "active_session": session.model_dump() if session else None,
            "error": self.error.model_dump() if self.error else None,
        })

    def _require_session(self, session_id: str) -> ActiveSession:
        if self.active is None or self.active.id != session_id:
            raise invalid_state("No matching active recording.")
        return self.active

    def _device_name(self, source: Source, device_id: str, scan: list | None = None) -> str:
        for d in (scan if scan is not None else self.devices.list_devices()):
            if d.id == device_id and d.source == source:
                return d.name
        kind = "microphone" if source == "mic" else "playback device"
        raise ApiError(503, "DEVICE_UNAVAILABLE", f"The selected {kind} is not available. Refresh devices.", True)

    # ------------------------------------------------------------------ consent
    def speakers_in_use(self) -> bool:
        """True while a recording is using the speaker model (it must not be removed then)."""
        return self.active is not None and self.active.speakers is not None

    def _require_speakers_ready(self) -> None:
        svc = self.speakers
        problem = (("SPEAKERS_UNAVAILABLE", "Speaker identification is not available in this version.") if svc is None
                   else svc.unavailable())
        if problem is None and not self.repo.get_settings().get("speaker_separation"):
            problem = ("SPEAKERS_DISABLED", "Turn on Experimental speaker identification in Settings first.")
        if problem is not None:
            raise ApiError(409, problem[0], problem[1])

    def create_consent(self, req: ConsentRequest) -> ConsentReceipt:
        if req.notice_version != NOTICE_VERSION:
            raise ApiError(409, "CONSENT_OUTDATED", "The consent notice changed. Review it again.")
        if req.mode == "offline":
            problem = self.offline_stt.unavailable() if self.offline_stt is not None and hasattr(self.offline_stt, "unavailable") else (
                "MODE_UNAVAILABLE", "Offline mode is not available in this build.")
            if problem:
                raise ApiError(409, problem[0], problem[1])
        if req.speaker_separation:
            # Feature-specific consent: needs the notice the user actually saw, the saved opt-in and a usable model.
            if req.speaker_notice_version != SPEAKER_NOTICE_VERSION:
                raise ApiError(409, "CONSENT_OUTDATED", "The speaker identification notice changed. Review it again.")
            self._require_speakers_ready()
        if req.name_analysis:
            # Separate consent: needs the notice the user saw, speaker identification (voice clusters to attach names to)
            # and a reader that is actually available. Never implied by any other consent or setting.
            if req.name_notice_version != NAME_NOTICE_VERSION:
                raise ApiError(409, "CONSENT_OUTDATED", "The meeting-name notice changed. Review it again.")
            if not req.speaker_separation:
                raise ApiError(409, "NAME_ANALYSIS_NEEDS_SPEAKERS", "Name detection needs speaker identification for this recording.")
            if not self.name_readers.available():
                raise ApiError(409, "NAME_READER_UNAVAILABLE", "No meeting-window reader is available in this build.")
        now = time.monotonic()
        self._receipts = {k: r for k, r in self._receipts.items() if r.expires > now}
        receipt = ConsentReceipt(id=str(uuid.uuid4()), mode=req.mode, mic_device_id=req.mic_device_id,
                                 system_device_id=req.system_device_id, notice_version=req.notice_version,
                                 accepted_at=utc_now(), expires=now + CONSENT_TTL_S,
                                 speaker_separation=req.speaker_separation,
                                 speaker_notice_version=SPEAKER_NOTICE_VERSION if req.speaker_separation else None,
                                 name_analysis=req.name_analysis)
        self._receipts[receipt.id] = receipt
        return receipt

    @staticmethod
    def receipt_expiry_iso(receipt: ConsentReceipt) -> str:
        left = max(0.0, receipt.expires - time.monotonic())
        return (datetime.now(timezone.utc) + timedelta(seconds=left)).isoformat(timespec="seconds").replace("+00:00", "Z")

    def _consume_receipt(self, req: StartRequest) -> ConsentReceipt:
        receipt = self._receipts.pop(req.receipt_id, None)
        if receipt is None:
            raise ApiError(403, "CONSENT_REQUIRED", "Recording consent is required before starting.")
        if receipt.expires < time.monotonic():
            raise ApiError(403, "CONSENT_EXPIRED", "Consent expired. Confirm again to start.")
        if (receipt.mode, receipt.mic_device_id, receipt.system_device_id) != (req.mode, req.mic_device_id,
                                                                                req.system_device_id):
            raise ApiError(403, "CONSENT_REQUIRED", "Consent does not match the selected devices or mode.")
        return receipt

    # ------------------------------------------------------------------ lifecycle commands
    async def start(self, req: StartRequest) -> str:
        async with self._lock:
            if self.state != "idle":
                raise ApiError(409, "RECORDING_ACTIVE" if self.active else "INVALID_STATE",
                               "A recording is already in progress." if self.active else
                               "Acknowledge the previous error before starting.")
            receipt = self._consume_receipt(req)
            rewind = getattr(self.devices, "rewind", None)
            if rewind is not None:
                rewind()  # developer replay only: every new recording plays the files from their start
            offline = req.mode == "offline"
            provider = self.offline_stt if offline else self.stt
            if offline:
                if req.language in ("hi", "hinglish"):
                    raise ApiError(409, "LANGUAGE_UNSUPPORTED_OFFLINE", "Offline mode supports English only. Use online mode for Hindi or Hinglish.")
                req = req.model_copy(update={"language": "en"})   # fixed English (auto-detect is unreliable offline)
            if provider is None:
                raise ApiError(503, "PROVIDER_NOT_CONFIGURED",
                               "Offline transcription is not available in this build." if offline else
                               "Online transcription is not configured. Add GNANI_API_KEY to .env and restart.")
            # Validate both selections against one fresh scan (a cached UI list may be out of date).
            scan = await asyncio.to_thread(self.devices.list_devices)
            mic_name = self._device_name("mic", req.mic_device_id, scan)
            system_name = self._device_name("system", req.system_device_id, scan)
            title = (req.title or "").strip() or f"Meeting {datetime.now().strftime('%d %b %Y, %H:%M')}"
            separation, speakers_error = await self._separation_wanted(receipt)
            window = WindowRef(req.name_window.id, req.name_window.title) if req.name_window is not None else None
            if receipt.name_analysis and window is None:
                raise ApiError(409, "NAME_WINDOW_REQUIRED", "Choose the meeting window to read names from, or turn name detection off.")
            if receipt.name_analysis and window and self.name_readers.select(window) is None:
                raise ApiError(409, "NAME_READER_UNAVAILABLE", "Choose a window with one verified reader.")
            names_on = bool(receipt.name_analysis and window is not None and separation and self.name_readers.available())
            session_id = self.repo.create_session(
                title=title[:120], mode=req.mode, language=req.language, consent_version=receipt.notice_version,
                consent_at=receipt.accepted_at, mic_device_id=req.mic_device_id, mic_name=mic_name,
                system_device_id=req.system_device_id, system_name=system_name, stt_provider=provider.name,
                notes_provider=self.offline_notes_name if offline else self.notes_provider_name, speaker_separation=separation,
                speaker_consent_version=receipt.speaker_notice_version if separation else None,
                speaker_consent_at=receipt.accepted_at if separation else None,
                name_analysis=names_on, names_consent_version=NAME_NOTICE_VERSION if names_on else None,
                names_consent_at=receipt.accepted_at if names_on else None)
            self._loop = asyncio.get_running_loop()
            self.active = ActiveSession(id=session_id, mic_device_id=req.mic_device_id,
                                        system_device_id=req.system_device_id, mic_name=mic_name,
                                        system_name=system_name, language=req.language, started_mono=self.clock(), provider=provider)
            if separation and self.speakers is not None:
                self.active.separation = True
                self.active.speakers = self.speakers.create_session()
                if offline and self.repo.get_settings().get("offline_word_split"):
                    self.active.speakers.word_split = True      # experimental; also needs Whisper word times (set below)
                self.hub.emit("speakers.status", session_id, {"state": "active", "message": None})
            elif speakers_error:
                self.hub.emit("speakers.status", session_id, {"state": "unavailable", "message": speakers_error})
            if offline and hasattr(provider, "interim"):
                provider.interim = bool(self.repo.get_settings().get("offline_interim"))   # experimental, off by default
            if offline and hasattr(provider, "word_timestamps"):
                provider.word_timestamps = bool(self.active.speakers is not None and self.active.speakers.word_split)
            self.error = None
            self._set_state("starting")
            try:
                await self._open_epoch()
            except Exception as exc:
                if self.active is not None:
                    await self._finish_speakers(self.active, correct=False)
                self.active = None
                self.repo.delete_session(session_id)  # nothing was captured; leave no empty record
                self._set_state("idle")
                if isinstance(exc, ApiError):
                    raise
                log.exception("start failed")
                raise ApiError(500, "INTERNAL_ERROR", "Recording could not start.") from None
            self._set_state("recording")
            self._ticker = asyncio.create_task(self._tick())
            if receipt.name_analysis:
                await self._start_names(self.active, window if names_on else None)
            return session_id

    async def pause(self, session_id: str) -> None:
        async with self._lock:
            a = self._require_session(session_id)
            if self.state != "recording":
                raise invalid_state()
            if a.names is not None:
                await a.names.pause()                       # nothing is read from the meeting window while recording is paused
            self._set_state("pausing")
            await self._close_epoch(graceful=True)
            if a.speakers is not None:
                a.speakers.clear_audio()  # nothing is captured while paused; drop the buffered audio too
            a.paused_since = self.clock()
            self.repo.update_session(a.id, status="paused")
            self._set_state("paused")

    async def resume(self, session_id: str) -> None:
        async with self._lock:
            a = self._require_session(session_id)
            if self.state != "paused":
                raise invalid_state()
            self._set_state("starting")
            try:
                await self._open_epoch()
            except Exception as exc:
                # Stay paused: nothing is capturing. The user can retry resume or stop to save.
                self._set_state("paused")
                if isinstance(exc, ApiError):
                    raise
                log.exception("resume failed")
                raise ApiError(500, "INTERNAL_ERROR", "Recording could not resume.") from None
            if a.paused_since is not None:
                a.paused_total_s += self.clock() - a.paused_since
                a.paused_since = None
            self.repo.update_session(a.id, status="recording")
            if a.names is not None:
                await a.names.resume()
            self._set_state("recording")

    async def restart_audio(self, session_id: str, mic_device_id: str | None = None,
                            system_device_id: str | None = None, receipt_id: str | None = None) -> None:
        """Reopen audio capture without ending the session (same session, same STT streams).

        Switching to a different device needs a fresh consent receipt bound to the new devices, because
        the consent notice names the devices being captured. Restarting the same devices does not.
        """
        async with self._lock:
            a = self._require_session(session_id)
            if self.state not in ("recording", "paused"):
                raise invalid_state()
            new_mic = mic_device_id or a.mic_device_id
            new_sys = system_device_id or a.system_device_id
            if (new_mic, new_sys) != (a.mic_device_id, a.system_device_id):
                receipt = self._receipts.pop(receipt_id or "", None)
                if receipt is None or receipt.expires < time.monotonic() or \
                        (receipt.mic_device_id, receipt.system_device_id) != (new_mic, new_sys):
                    raise ApiError(403, "CONSENT_REQUIRED", "Confirm consent for the new devices first.")
                mic_name = self._device_name("mic", new_mic)
                sys_name = self._device_name("system", new_sys)
                a.mic_device_id, a.system_device_id, a.mic_name, a.system_name = new_mic, new_sys, mic_name, sys_name
                self.repo.update_session(a.id, mic_device_id=new_mic, mic_name=mic_name,
                                         system_device_id=new_sys, system_name=sys_name)
                self._emit_session(a.id)
            if self.state == "paused":
                return  # nothing is capturing; resume opens the (new) devices
            await self._reopen_capture(a, reason="USER_RESTART")

    def _emit_session(self, session_id: str) -> None:
        session = self.repo.get_session(session_id)
        if session is not None:
            self._set_state(self.state)

    async def _reopen_capture(self, a: ActiveSession, reason: str) -> None:
        """Close both capture streams (so PortAudio rescans devices), then reopen them. Lock must be held.

        STT connections stay open; the paced sender fills the gap with silence, and the gap is reported.
        """
        self._recovering = True
        runtimes = list(a.runtimes.values())
        self.hub.emit("audio.recovery", a.id, {"status": "restarting", "reason": reason, "message": None})
        gap_start = self._elapsed_ms()
        for rt in runtimes:
            try:
                await asyncio.to_thread(rt.capture.close)
            except Exception:
                log.exception("capture close failed during recovery")
        last_error: ApiError | None = None
        try:
            for attempt in range(RECOVERY_ATTEMPTS):
                opened: list[CaptureSource] = []
                try:
                    for rt in runtimes:
                        device_id = a.mic_device_id if rt.source == "mic" else a.system_device_id
                        rt.capture = self.devices.create(rt.source, device_id)
                        rt.last_frame_at = self.clock()
                        await asyncio.to_thread(rt.capture.open, self._frame_handler(rt))
                        opened.append(rt.capture)
                    break
                except ApiError as exc:
                    last_error = exc
                    for c in opened:
                        await asyncio.to_thread(c.close)
                    await asyncio.sleep(RECOVERY_DELAY_S)
            else:
                message = (last_error.message if last_error else "Audio could not be restarted.") + \
                    " Transcript up to this point was saved."
                self.hub.emit("audio.recovery", a.id, {"status": "failed", "reason": reason, "message": message})
                self._recovering = False
                self._fail_locked("DEVICE_UNAVAILABLE", message)
                return
        finally:
            self._recovering = False
        gap_end = self._elapsed_ms()
        for rt in runtimes:
            self.hub.emit("recording.gap", a.id, {"source": rt.source, "start_ms": gap_start, "end_ms": gap_end,
                                                  "reason": f"AUDIO_{reason}"})
        self.hub.emit("audio.recovery", a.id, {"status": "recovered", "reason": reason, "message": None})

    async def _auto_recover(self, reason: str) -> None:
        if self._recovering or self._failing:
            return
        async with self._lock:
            a = self.active
            if a is None or self.state != "recording" or not a.runtimes:
                return
            log.warning("audio stream lost (%s); restarting capture", reason)
            await self._reopen_capture(a, reason=reason)

    async def stop(self, session_id: str) -> None:
        async with self._lock:
            self._require_session(session_id)
            if self.state not in ("recording", "paused"):
                raise invalid_state()
            self._set_state("stopping")
            if self.active is not None and self.active.names is not None:
                await self.active.names.halt()        # stop reading the meeting window first; evidence is kept for one last evaluation
            await self._close_epoch(graceful=True)
            if self.active is not None:
                await self._finish_speakers(self.active, correct=True)
                await self._finish_names(self.active, final=True)     # uses the corrected speaker labels, then forgets everything
            self._finalize_session(partial_reason=None)
            self._set_state("idle")

    async def acknowledge_error(self) -> None:
        async with self._lock:
            if self.state != "error":
                raise invalid_state("There is no error to acknowledge.")
            self.error = None
            self._set_state("idle")

    async def shutdown(self) -> None:
        """Bounded stop on process exit. Saves what was finalized."""
        async with self._lock:
            if self.active is None:
                return
            self.state = "stopping"
            if self.active.names:
                await self.active.names.halt()
            await self._close_epoch(graceful=True, timeout_s=3.0)
            await self._finish_names(self.active, final=False)
            await self._finish_speakers(self.active, correct=False)
            self._finalize_session(partial_reason="The app closed while recording.")
            self.state = "idle"

    async def _fail(self, code: str, message: str) -> None:
        if self._failing:
            return
        self._failing = True
        try:
            async with self._lock:
                await self._fail_inner(code, message)
        finally:
            self._failing = False

    def _fail_locked(self, code: str, message: str) -> None:
        """Called with the lock already held (from recovery)."""
        asyncio.ensure_future(self._fail_inner_guarded(code, message))

    async def _fail_inner_guarded(self, code: str, message: str) -> None:
        if self._failing:
            return
        self._failing = True
        try:
            async with self._lock:
                await self._fail_inner(code, message)
        finally:
            self._failing = False

    async def _fail_inner(self, code: str, message: str) -> None:
        if self.active is None or self.state not in ("recording", "starting", "pausing"):
            return
        log.warning("recording failed: %s", code)
        if self.active.names:
            await self.active.names.halt()
        await self._close_epoch(graceful=False)
        await self._finish_names(self.active, final=False)
        await self._finish_speakers(self.active, correct=False)
        self.error = ApiErrorDetail(code=code, message=message, retryable=True)
        has_text = self.active.final_count > 0
        session_id = self.active.id
        self._finalize_session(partial_reason=message if has_text else None, failed=not has_text)
        self.hub.emit("recording.error", session_id, {"error": self.error.model_dump(), "partial": has_text})
        self._set_state("error")

    # ------------------------------------------------------------------ epochs
    async def _open_epoch(self) -> None:
        a = self.active
        assert a is not None and a.provider is not None and self._loop is not None
        a.epoch += 1
        epoch = a.epoch
        runtimes: dict[str, SourceRuntime] = {}
        streams: list[SttStream] = []
        captures: list[CaptureSource] = []
        try:
            for source in SOURCES:
                # Shorter end-of-phrase silence only on the remote stream of speaker-separation sessions
                # (fewer two-speaker phrases); normal sessions keep the provider default (600 ms).
                extra = {"min_silence_ms": SEPARATION_SILENCE_MS} if (source == "system" and a.speakers) else {}
                streams.append(a.provider.create_stream(source, a.language, self._result_handler(source, epoch),
                                                      self._failure_handler(epoch),
                                                      on_activity=self._activity_handler(source, epoch),
                                                      on_gap=self._gap_handler(source, epoch),
                                                      request_id=f"{a.id}-{source}-{epoch}", **extra))
            # Both provider connections open in parallel (~1.3 s each live; sequential doubled start time).
            results = await asyncio.gather(*(s.connect() for s in streams), return_exceptions=True)
            failed = next((r for r in results if isinstance(r, BaseException)), None)
            if failed is not None:
                raise failed
            for source, stream in zip(SOURCES, streams):
                device_id = a.mic_device_id if source == "mic" else a.system_device_id
                capture = self.devices.create(source, device_id)
                runtimes[source] = SourceRuntime(source=source, capture=capture, stream=stream, epoch=epoch,
                                                 last_frame_at=self.clock())
            a.runtimes = runtimes
            for source in SOURCES:
                rt = runtimes[source]
                rt.capture.open(self._frame_handler(rt))
                captures.append(rt.capture)
        except BaseException:
            a.runtimes = {}
            for c in captures:
                await asyncio.to_thread(c.close)
            for s in streams:
                await s.abort()
            raise

    async def _close_epoch(self, graceful: bool, timeout_s: float = FINISH_TIMEOUT_S) -> None:
        a = self.active
        if a is None or not a.runtimes:
            return
        runtimes = list(a.runtimes.values())
        # 1) Stop capture first so no new audio is accepted (privacy: pause/stop is immediate).
        for rt in runtimes:
            try:
                await asyncio.to_thread(rt.capture.close)
            except Exception:
                log.exception("capture close failed")
        a.runtimes = {}
        # 2) Drain already-accepted audio and collect remaining finals, bounded.
        if graceful:
            await asyncio.gather(*(rt.stream.finish(timeout_s) for rt in runtimes), return_exceptions=True)
        else:
            await asyncio.gather(*(rt.stream.abort() for rt in runtimes), return_exceptions=True)
        a.interims.clear()
        self.hub.emit("transcript.clear_interims", a.id, {"source": None, "stream_epoch": None})

    def _finalize_session(self, partial_reason: str | None, failed: bool = False) -> None:
        a = self.active
        assert a is not None
        if self._ticker is not None:
            self._ticker.cancel()
            self._ticker = None
        if a.paused_since is not None:
            a.paused_total_s += self.clock() - a.paused_since
            a.paused_since = None
        status = "failed" if failed else ("partial" if partial_reason else "processing")
        self.repo.update_session(a.id, ended_at=utc_now(), elapsed_ms=self._elapsed_ms(),
                                 active_duration_ms=self._active_ms(), status=status,
                                 partial_reason=partial_reason)
        self.repo.rebuild_search(a.id)
        session_id = a.id
        self.active = None
        session = self.repo.get_session(session_id)
        if session is not None:
            self.hub.emit("session.updated", session_id, {"session": session.model_dump()})
        self.on_session_saved(session_id)

    # ------------------------------------------------------------------ callbacks
    def _frame_handler(self, rt: SourceRuntime) -> Callable[[bytes, float, float], None]:
        loop = self._loop
        assert loop is not None

        def on_loop(pcm: bytes, rms: float, peak: float) -> None:
            a = self.active
            if a is None or a.runtimes.get(rt.source) is not rt:
                return  # stale epoch or paused: drop, never forward
            if rt.first_frame_ms is None:
                rt.first_frame_ms = self._elapsed_ms()
                a.offsets[(rt.source, rt.epoch)] = rt.first_frame_ms
            rt.level_rms = max(rt.level_rms, rms)
            rt.level_peak = max(rt.level_peak, peak)
            rt.diag_peak = max(rt.diag_peak, peak)
            rt.frames += 1
            rt.last_frame_at = self.clock()
            if rt.source == "system" and a.speakers is not None:
                a.speakers.feed(pcm, self._elapsed_ms())  # copy into the bounded RAM ring; never blocks
            if not rt.stream.feed(pcm):
                asyncio.ensure_future(self._fail("AUDIO_BACKLOG",
                                                 "Audio could not be sent fast enough. The recording was stopped."))

        def from_thread(pcm: bytes, rms: float, peak: float) -> None:
            try:
                loop.call_soon_threadsafe(on_loop, pcm, rms, peak)
            except RuntimeError:
                pass  # loop closed during shutdown

        return from_thread

    def _failure_handler(self, epoch: int):
        async def handler(failure: SttFailure) -> None:
            if self.active is None or self.active.epoch != epoch or not self.active.runtimes:
                return
            await self._fail(failure.code, f"{failure.message} Transcript up to this point was saved.")
        return handler

    def _result_handler(self, source: Source, epoch: int):
        async def handler(result: SttResult) -> None:
            a = self.active
            if a is None or a.epoch != epoch:
                return
            # Provider timestamps are relative to the first audio sent on this stream (epoch).
            offset = a.offsets.get((source, epoch), self._elapsed_ms())
            if source == "system" and result.is_final and a.speakers is not None:
                await self._apply_remote_final(a, epoch, offset, result)
                return
            self._apply_result(a, source, epoch, offset, result)
        return handler

    # ------------------------------------------------------------------ experimental speaker separation
    async def _separation_wanted(self, receipt: ConsentReceipt) -> tuple[bool, str | None]:
        """True only when this session's consent receipt carries the speaker consent, the saved opt-in is still
        on, the feature is available and the engine loads. The saved preference alone never activates anything.
        Never raises: any problem means an ordinary You/Remote session."""
        svc = self.speakers
        if svc is None or not receipt.speaker_separation:
            return False, None
        problem = svc.unavailable() or (None if self.repo.get_settings().get("speaker_separation") else
                                       ("SPEAKERS_DISABLED", "Speaker identification was turned off."))
        if problem is not None:
            return False, f"{problem[1]} Recording continues with You and Remote labels."
        try:
            await asyncio.to_thread(svc.engine)  # first call verifies and loads the model (off the loop)
            return True, None
        except EngineUnavailable as exc:
            log.warning("speaker separation unavailable; recording with You/Remote labels")
            return False, f"{exc} Recording continues with You and Remote labels."
        except Exception:
            log.exception("speaker engine failed to load")
            return False, "Speaker separation could not start. Recording continues with You and Remote labels."

    async def _apply_remote_final(self, a: ActiveSession, epoch: int, offset_ms: int, r: SttResult) -> None:
        """Store a remote final with its speaker label, waiting at most SPEAKER_LABEL_WAIT_S for it.
        Gnani gives no word timestamps, so the phrase text is never split between speakers."""
        assert a.speakers is not None
        key = f"system:{epoch}"
        a.utterance_n["system"] = a.utterance_n.get("system", 0) + 1
        cleared = a.interims.pop(key, None)
        start_ms = offset_ms + int(r.start_s * 1000)
        end_ms = max(start_ms, offset_ms + int(r.end_s * 1000))
        segment_id = str(uuid.uuid4())
        fut = a.speakers.request_label(segment_id, start_ms, end_ms)
        res: LabelResult | None = None
        try:
            res = await asyncio.wait_for(asyncio.shield(asyncio.wrap_future(fut)), SPEAKER_LABEL_WAIT_S)
        except (asyncio.TimeoutError, TimeoutError):
            res = None  # show the caption now; the label follows as segment.speaker_updated
        except Exception:
            res = LabelResult(FALLBACK_KEY, FALLBACK_LABEL, failed=True)
        if res is not None:
            self._note_speaker(a, res, start_ms)
            spk_key, spk_text, change = res.key, self.repo.speaker_display(a.id, res.key, res.label), res.speaker_change
        else:
            spk_key, spk_text, change = PENDING_KEY, FALLBACK_LABEL, False
        cut = self._word_split(res, r, offset_ms, start_ms, end_ms)
        if cut is not None and res is not None and res.split is not None:
            await self._insert_split_final(a, epoch, r, res, cut, segment_id, start_ms, end_ms, cleared)
            return
        segment = Segment(id=segment_id, session_id=a.id, source="system", speaker=spk_text, stream_epoch=epoch,
                          start_ms=start_ms, end_ms=end_ms, text=r.text, confidence=r.confidence,
                          language_detected=r.language, speaker_key=spk_key, speaker_change=change)
        if not self.repo.insert_segment(segment, f"system:{epoch}:{r.result_key}:0"):
            return
        if res is None and r.words and a.speakers is not None and a.speakers.word_split:
            a.pending_words[segment_id] = (r, offset_ms, start_ms, end_ms, epoch)     # a late label may still split this line
        a.final_count += 1
        a.remote_starts[segment_id] = start_ms
        self.hub.emit("transcript.final", a.id, {"segment": segment.model_dump(),
                                                 "clears_utterance_id": cleared.utterance_id if cleared else None})
        if res is None and self._loop is not None:
            loop, session_id = self._loop, a.id
            fut.add_done_callback(lambda f: loop.call_soon_threadsafe(self._apply_late_label, a, session_id,
                                                                     segment_id, start_ms, f))

    @staticmethod
    def _word_split(res: LabelResult | None, r: SttResult, offset_ms: int, start_ms: int, end_ms: int):
        if res is None or res.split is None or not r.words:
            return None
        return split_at_change(r.text, r.words, offset_ms, start_ms, end_ms, res.split.switch_ms)

    async def _insert_split_final(self, a: ActiveSession, epoch: int, r: SttResult, res: LabelResult, cut, segment_id: str,
                                  start_ms: int, end_ms: int, cleared) -> None:
        """Experimental: store one remote phrase as two lines, each with its own speaker. The words are exactly the original ones."""
        plan = res.split
        assert plan is not None
        first_res = LabelResult(plan.first_key, plan.first_label)
        second_res = LabelResult(plan.second_key, plan.second_label)
        self._note_speaker(a, first_res, start_ms)
        self._note_speaker(a, second_res, cut.split_ms)
        first = Segment(id=segment_id, session_id=a.id, source="system", stream_epoch=epoch, start_ms=start_ms, end_ms=cut.split_ms,
                        speaker=self.repo.speaker_display(a.id, plan.first_key, plan.first_label), text=cut.first_text,
                        confidence=r.confidence, language_detected=r.language, speaker_key=plan.first_key)
        second = Segment(id=str(uuid.uuid4()), session_id=a.id, source="system", stream_epoch=epoch, start_ms=cut.split_ms, end_ms=end_ms,
                         speaker=self.repo.speaker_display(a.id, plan.second_key, plan.second_label), text=cut.second_text,
                         confidence=r.confidence, language_detected=r.language, speaker_key=plan.second_key)
        if not self.repo.insert_segment(first, f"system:{epoch}:{r.result_key}:0"):
            return
        self.repo.insert_segment(second, f"system:{epoch}:{r.result_key}:1")
        if a.speakers is not None:
            a.speakers.register_split(first.id, second.id)
        a.final_count += 2
        a.remote_starts[first.id] = start_ms
        a.remote_starts[second.id] = cut.split_ms
        self.hub.emit("transcript.final", a.id, {"segment": first.model_dump(),
                                                 "clears_utterance_id": cleared.utterance_id if cleared else None})
        self.hub.emit("transcript.final", a.id, {"segment": second.model_dump(), "clears_utterance_id": None})

    def _note_speaker(self, a: ActiveSession, res: LabelResult, start_ms: int) -> None:
        if res.failed:
            if not a.speakers_notified:
                a.speakers_notified = True
                self.hub.emit("speakers.status", a.id, {"state": "unavailable", "message":
                              "Speaker separation stopped. New lines use the Remote label; recording continues."})
            return
        self.repo.ensure_speaker(a.id, res.key, res.label, start_ms)

    def _apply_late_label(self, a: ActiveSession, session_id: str, segment_id: str, start_ms: int, fut) -> None:
        try:
            res: LabelResult = fut.result()
        except Exception:
            res = LabelResult(FALLBACK_KEY, FALLBACK_LABEL, failed=True)
        self._note_speaker(a, res, start_ms)
        pending = a.pending_words.pop(segment_id, None)
        if pending is not None and res.split is not None and not res.failed:
            r, offset_ms, s_ms, e_ms, epoch = pending
            cut = self._word_split(res, r, offset_ms, s_ms, e_ms)
            if cut is not None and self._apply_late_split(a, session_id, segment_id, r, res, cut, e_ms, epoch):
                return
        key, label = (FALLBACK_KEY, FALLBACK_LABEL) if res.failed else (res.key, res.label)
        if self.repo.assign_segment_speaker(session_id, segment_id, key, label, res.speaker_change):
            self.hub.emit("segment.speaker_updated", session_id, {
                "segment_id": segment_id, "speaker_key": key, "speaker": self.repo.speaker_display(session_id, key, label),
                "speaker_change": res.speaker_change})

    def _apply_late_split(self, a: ActiveSession, session_id: str, segment_id: str, r: SttResult, res: LabelResult, cut, end_ms: int, epoch: int) -> bool:
        plan = res.split
        assert plan is not None
        second = Segment(id=str(uuid.uuid4()), session_id=session_id, source="system", stream_epoch=epoch, start_ms=cut.split_ms, end_ms=end_ms,
                         speaker=self.repo.speaker_display(session_id, plan.second_key, plan.second_label), text=cut.second_text,
                         confidence=r.confidence, language_detected=r.language, speaker_key=plan.second_key)
        if not self.repo.split_segment(session_id, segment_id, r.text, cut.first_text, plan.first_key, plan.first_label, second,
                                       f"{segment_id}:split"):
            return False
        self._note_speaker(a, LabelResult(plan.second_key, plan.second_label), cut.split_ms)
        if a.speakers is not None:
            a.speakers.register_split(segment_id, second.id)
        a.remote_starts[second.id] = cut.split_ms
        self.hub.emit("segment.split", session_id, {
            "segment_id": segment_id, "text": cut.first_text, "end_ms": cut.split_ms, "speaker_key": plan.first_key,
            "speaker": self.repo.speaker_display(session_id, plan.first_key, plan.first_label), "speaker_change": False,
            "new_segment": second.model_dump()})
        return True

    # ------------------------------------------------------------------ meeting-name analysis (optional, separate consent)
    async def _start_names(self, a: ActiveSession, window: WindowRef | None) -> None:
        """Start the reader on the one window the user chose. Any problem only ends name analysis: recording is unaffected."""
        sid = a.id
        reader = self.name_readers.select(window) if window else None
        if window is None or reader is None:
            self.hub.emit("names.status", sid, {"state": "failed", "reader": None, "window_title": "", "suggestions": 0, "dropped": 0,
                                                "reading": False, "message": "Name detection could not start. Recording continues."})
            return
        a.names = NameAnalysis(
            session_id=sid, reader=reader, window=window, now_ms=self._elapsed_ms, emit=lambda t, p: self.hub.emit(t, sid, p),
            load_turns=lambda: self._name_turns(sid), load_context=lambda: self._name_context(sid),
            persist=lambda rows: self.repo.replace_name_suggestions(sid, rows))
        await a.names.start()

    async def _names_tick(self) -> None:
        a = self.active
        if a is not None and a.names is not None and self.state == "recording":
            try:
                await a.names.maybe_evaluate()
            except Exception:  # noqa: BLE001 - name analysis must never disturb recording
                log.warning("name evaluation failed")

    async def _finish_names(self, a: ActiveSession | None, final: bool) -> None:
        """Stop and forget: reader closed, buffers cleared. `final` = one last evaluation with the corrected labels first."""
        n = None if a is None else a.names
        if a is None or n is None:
            return
        try:
            await (n.finalize(labels_changed=a.labels_changed) if final else n.discard())
        except Exception:  # noqa: BLE001
            log.warning("could not finish name analysis")
        a.names = None

    def _name_turns(self, session_id: str) -> list[Turn]:
        segs, _ = self.repo.list_segments(session_id)
        out: list[Turn] = []
        for s in segs:
            if s.source == "mic":
                out.append(Turn(s.id, "you", s.start_ms, s.end_ms, s.text, True))
                continue
            key = s.speaker_key or "remote"
            out.append(Turn(s.id, key, s.start_ms, s.end_ms, s.text, key.startswith("remote-") and not s.speaker_change))
        return out

    def _name_context(self, session_id: str) -> tuple[dict[str, str], set[tuple[str, str]]]:
        confirmed = {s.speaker_key: s.display_name for s in self.repo.list_speakers(session_id) if s.name_confirmed and s.display_name}
        dismissed = {(seg[3:], nk) for seg, nk in self.repo.dismissed_suggestions(session_id) if seg.startswith("mw:")}
        return confirmed, dismissed

    async def _finish_speakers(self, a: ActiveSession, correct: bool) -> None:
        """Stop speaker processing for the session: drain, optionally correct labels, release all
        audio and embeddings. Bounded; failures only mean the live labels stay. Lock held by caller."""
        sp = a.speakers
        if sp is None:
            return
        a.speakers = None
        try:
            await asyncio.to_thread(sp.close)
            if correct and not sp.failed:
                before = {s.id: s.speaker_key for s in self.repo.list_segments(a.id)[0]} if a.names is not None else None
                locked = self.repo.locked_segment_ids(a.id)
                changes = await asyncio.wait_for(asyncio.to_thread(sp.correct, locked), CORRECTION_TIMEOUT_S)
                for segment_id, res in changes.items():
                    self.repo.ensure_speaker(a.id, res.key, res.label, a.remote_starts.get(segment_id, 0))
                    if self.repo.assign_segment_speaker(a.id, segment_id, res.key, res.label, res.speaker_change):
                        self.hub.emit("segment.speaker_updated", a.id, {
                            "segment_id": segment_id, "speaker_key": res.key,
                            "speaker": self.repo.speaker_display(a.id, res.key, res.label),
                            "speaker_change": res.speaker_change})
                self.repo.prune_speakers(a.id)
                if before is not None:    # did correction move any line to a different speaker? then older name evidence is stale
                    a.labels_changed = a.labels_changed or any(before.get(s.id) != s.speaker_key for s in self.repo.list_segments(a.id)[0])
        except Exception:
            log.exception("speaker correction failed; keeping live labels")
        finally:
            sp.release()
            a.remote_starts.clear()
            a.pending_words.clear()

    def _activity_handler(self, source: Source, epoch: int):
        async def handler(activity: str) -> None:
            a = self.active
            if a is None or a.epoch != epoch:
                return
            self.hub.emit("transcript.activity", a.id, {"source": source, "stream_epoch": epoch,
                                                        "activity": activity})
        return handler

    def _gap_handler(self, source: Source, epoch: int):
        async def handler(start_s: float, end_s: float, reason: str) -> None:
            a = self.active
            if a is None or a.epoch != epoch:
                return
            offset = a.offsets.get((source, epoch), 0)
            self.hub.emit("recording.gap", a.id, {"source": source, "start_ms": offset + int(start_s * 1000),
                                                  "end_ms": offset + int(end_s * 1000), "reason": reason})
        return handler

    @staticmethod
    def _speaker(source: Source, speaker: int | None) -> str:
        if source == "mic":
            return "You"
        return f"Remote Speaker {speaker + 1}" if speaker is not None else "Remote"

    def _apply_result(self, a: ActiveSession, source: Source, epoch: int, offset_ms: int, r: SttResult) -> None:
        key = f"{source}:{epoch}"
        rt_n = a.utterance_n.get(source, 0)
        utterance_id = f"{source}-{epoch}-{rt_n}"
        if not r.is_final:
            speaker = self._speaker(source, r.words[0].speaker if r.words else None)
            interim = Interim(utterance_id=utterance_id, session_id=a.id, source=source, speaker=speaker,
                              stream_epoch=epoch, start_ms=offset_ms + int(r.start_s * 1000),
                              end_ms=offset_ms + int(r.end_s * 1000), text=r.text)
            a.interims[key] = interim
            self.hub.emit("transcript.interim", a.id, interim.model_dump())
            return
        a.utterance_n[source] = rt_n + 1
        cleared = a.interims.pop(key, None)
        separation = a.separation
        for index, (speaker_n, text, start_s, end_s, conf) in enumerate(_split_by_speaker(r, source)):
            segment = Segment(id=str(uuid.uuid4()), session_id=a.id, source=source,
                              speaker=self._speaker(source, speaker_n), stream_epoch=epoch,
                              start_ms=offset_ms + int(start_s * 1000),
                              end_ms=max(offset_ms + int(start_s * 1000), offset_ms + int(end_s * 1000)),
                              text=text, confidence=conf, language_detected=r.language,
                              speaker_key="you" if (separation and source == "mic") else None)
            if self.repo.insert_segment(segment, f"{source}:{epoch}:{r.result_key}:{index}"):
                a.final_count += 1
                clears = cleared.utterance_id if (cleared is not None and index == 0) else None
                self.hub.emit("transcript.final", a.id, {"segment": segment.model_dump(), "clears_utterance_id": clears})

    # ------------------------------------------------------------------ ticker: levels, clock, watchdog
    async def _tick(self) -> None:
        last_watch = 0.0
        last_diag = self.clock()
        try:
            while True:
                await asyncio.sleep(LEVEL_INTERVAL_S)
                await self._names_tick()
                a = self.active
                if a is None:
                    return
                if self.state == "recording":
                    for rt in list(a.runtimes.values()):
                        self.hub.emit("audio.level", a.id, {"source": rt.source, "rms": round(rt.level_rms, 4),
                                                            "peak": round(rt.level_peak, 4)})
                        rt.level_rms = rt.level_peak = 0.0
                now = self.clock()
                if now - last_watch >= WATCHDOG_INTERVAL_S:
                    last_watch = now
                    self.hub.emit("recording.clock", a.id, {"elapsed_ms": self._elapsed_ms(),
                                                            "active_duration_ms": self._active_ms()})
                    if self.state == "recording" and not self._recovering:
                        for rt in list(a.runtimes.values()):
                            stalled = rt.source == "mic" and now - rt.last_frame_at > MIC_STALL_S
                            if not rt.capture.is_alive() or stalled:
                                asyncio.ensure_future(self._auto_recover(
                                    "DEVICE_LOST" if not rt.capture.is_alive() else "STREAM_STALLED"))
                                break
                if now - last_diag >= DIAG_INTERVAL_S and self.state == "recording":
                    window = now - last_diag
                    last_diag = now
                    await self._emit_diagnostics(a, now, window)
        except asyncio.CancelledError:
            pass

    async def _emit_diagnostics(self, a: ActiveSession, now: float, window: float) -> None:
        """Measured audio health per source (no audio content). Drives the 'too quiet' hints in the UI."""
        try:
            self.output_volume = await asyncio.to_thread(self.devices.output_volume)
        except Exception:
            self.output_volume = None
        sources = {}
        for rt in list(a.runtimes.values()):
            peak = rt.diag_peak
            dbfs = round(20 * math.log10(peak), 1) if peak > 0 else None
            if rt.source == "system":
                quiet = dbfs is None or dbfs < QUIET_DBFS
                rt.quiet_since = (rt.quiet_since or now) if quiet else None
            sources[rt.source] = {
                "frames_per_s": round(rt.frames / window, 1),
                "peak_dbfs": dbfs,
                "last_frame_ms_ago": int((now - rt.last_frame_at) * 1000),
                "quiet_for_s": int(now - rt.quiet_since) if rt.quiet_since else 0,
            }
            rt.frames = 0
            rt.diag_peak = 0.0
        sys_rt = a.runtimes.get("system")
        if sys_rt is not None and "system" in sources:
            sources["system"]["gain_db"] = getattr(sys_rt.capture, "gain_db", 0.0)
            sources["system"]["device"] = getattr(sys_rt.capture, "name", a.system_name)
        try:
            endpoints = await asyncio.to_thread(getattr(self.devices, "render_endpoints", lambda: []))
        except Exception:
            endpoints = []
        hints = []
        vol = self.output_volume
        listening_to = sources.get("system", {}).get("device") or a.system_name
        if vol and (vol["muted"] or vol["volume_percent"] < 10):
            hints.append({"code": "OUTPUT_VOLUME_LOW", "message": (
                "Windows output is muted." if vol["muted"] else
                f"Windows output volume is {vol['volume_percent']}%.") +
                " On this audio driver, Vinxa hears computer audio after the volume slider, so Remote speech may be "
                "too quiet to transcribe. Raise the volume or use headphones."})
        # Misrouting: sound is playing on another output than the one Vinxa captures.
        playing_elsewhere = [e for e in endpoints if e["name"] != listening_to and e["peak"] > 0.01]
        selected = next((e for e in endpoints if e["name"] == listening_to), None)
        if playing_elsewhere and (selected is None or selected["peak"] < 0.002):
            hints.append({"code": "SYSTEM_AUDIO_MISROUTED", "message":
                          f"Sound is playing on {playing_elsewhere[0]['name']}, but Vinxa is listening to {listening_to}. "
                          "Choose that device (or Windows default output) with Change devices."})
        sys_src = sources.get("system")
        if sys_src and selected and selected["peak"] > 0.01 and sys_src["peak_dbfs"] is None:
            hints.append({"code": "SYSTEM_CAPTURE_FAILING", "message":
                          f"Windows reports sound on {listening_to}, but Vinxa receives no audio from it. Select Restart audio."})
        if sys_src and sys_src["quiet_for_s"] >= QUIET_HINT_S and not hints:
            hints.append({"code": "SYSTEM_AUDIO_SILENT", "message":
                          f"No computer audio heard on {listening_to} for {sys_src['quiet_for_s']} s. "
                          "Check that the meeting plays through this device."})
        self.hub.emit("audio.diagnostics", a.id, {"sources": sources, "output_volume": vol, "hints": hints,
                                                  "endpoints": endpoints})
        # "Windows default output" follows the default device: if it changed, reopen capture on the new one.
        if a.system_device_id.endswith("@default") and vol and vol.get("name") and sys_rt is not None \
                and getattr(sys_rt.capture, "name", None) not in (None, vol["name"]):
            asyncio.ensure_future(self._auto_recover("DEFAULT_OUTPUT_CHANGED"))


def _split_by_speaker(r: SttResult, source: Source) -> list[tuple[int | None, str, float, float, float | None]]:
    """Split a final result at diarized speaker changes (system source only)."""
    if source == "mic" or not r.words or all(w.speaker is None for w in r.words):
        speaker = r.words[0].speaker if (source == "system" and r.words) else None
        return [(speaker, r.text, r.start_s, r.end_s, r.confidence)]
    groups: list[list] = []
    for w in r.words:
        if groups and groups[-1][0] == w.speaker:
            groups[-1][1].append(w)
        else:
            groups.append([w.speaker, [w]])
    out = []
    for speaker, words in groups:
        confs = [w.confidence for w in words if w.confidence is not None]
        out.append((speaker, " ".join(w.text for w in words), words[0].start_s, words[-1].end_s,
                    sum(confs) / len(confs) if confs else None))
    return out
