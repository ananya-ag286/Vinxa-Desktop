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
from ..transcription.base import SttFailure, SttProvider, SttResult, SttStream

log = logging.getLogger("vinxa.recording")

NOTICE_VERSION = "1"
CONSENT_TTL_S = 120
FINISH_TIMEOUT_S = 6.0
LEVEL_INTERVAL_S = 0.15
WATCHDOG_INTERVAL_S = 1.0
SOURCES: tuple[Source, ...] = ("mic", "system")


@dataclass
class ConsentReceipt:
    id: str
    mode: str
    mic_device_id: str
    system_device_id: str
    notice_version: str
    accepted_at: str
    expires: float


@dataclass
class SourceRuntime:
    source: Source
    capture: CaptureSource
    stream: SttStream
    epoch: int
    first_frame_ms: int | None = None
    level_rms: float = 0.0
    level_peak: float = 0.0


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


class Orchestrator:
    def __init__(self, repo: Repository, hub: EventHub, devices: DeviceProvider, stt: SttProvider | None,
                 on_session_saved: Callable[[str], None], notes_provider_name: str | None,
                 clock: Callable[[], float] = time.monotonic) -> None:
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

    def _device_name(self, source: Source, device_id: str) -> str:
        for d in self.devices.list_devices():
            if d.id == device_id and d.source == source:
                return d.name
        kind = "microphone" if source == "mic" else "playback device"
        raise ApiError(503, "DEVICE_UNAVAILABLE", f"The selected {kind} is not available. Refresh devices.", True)

    # ------------------------------------------------------------------ consent
    def create_consent(self, req: ConsentRequest) -> ConsentReceipt:
        if req.notice_version != NOTICE_VERSION:
            raise ApiError(409, "CONSENT_OUTDATED", "The consent notice changed. Review it again.")
        if req.mode != "online":
            raise ApiError(409, "MODE_UNAVAILABLE", "Offline mode is not available yet.")
        now = time.monotonic()
        self._receipts = {k: r for k, r in self._receipts.items() if r.expires > now}
        receipt = ConsentReceipt(id=str(uuid.uuid4()), mode=req.mode, mic_device_id=req.mic_device_id,
                                 system_device_id=req.system_device_id, notice_version=req.notice_version,
                                 accepted_at=utc_now(), expires=now + CONSENT_TTL_S)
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
            if self.stt is None:
                raise ApiError(503, "PROVIDER_NOT_CONFIGURED",
                               "Online transcription is not configured. Add GNANI_API_KEY to .env and restart.")
            mic_name = self._device_name("mic", req.mic_device_id)
            system_name = self._device_name("system", req.system_device_id)
            title = (req.title or "").strip() or f"Meeting {datetime.now().strftime('%d %b %Y, %H:%M')}"
            session_id = self.repo.create_session(
                title=title[:120], mode=req.mode, language=req.language, consent_version=receipt.notice_version,
                consent_at=receipt.accepted_at, mic_device_id=req.mic_device_id, mic_name=mic_name,
                system_device_id=req.system_device_id, system_name=system_name, stt_provider=self.stt.name,
                notes_provider=self.notes_provider_name)
            self._loop = asyncio.get_running_loop()
            self.active = ActiveSession(id=session_id, mic_device_id=req.mic_device_id,
                                        system_device_id=req.system_device_id, mic_name=mic_name,
                                        system_name=system_name, language=req.language, started_mono=self.clock())
            self.error = None
            self._set_state("starting")
            try:
                await self._open_epoch()
            except Exception as exc:
                self.active = None
                self.repo.delete_session(session_id)  # nothing was captured; leave no empty record
                self._set_state("idle")
                if isinstance(exc, ApiError):
                    raise
                log.exception("start failed")
                raise ApiError(500, "INTERNAL_ERROR", "Recording could not start.") from None
            self._set_state("recording")
            self._ticker = asyncio.create_task(self._tick())
            return session_id

    async def pause(self, session_id: str) -> None:
        async with self._lock:
            a = self._require_session(session_id)
            if self.state != "recording":
                raise invalid_state()
            self._set_state("pausing")
            await self._close_epoch(graceful=True)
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
            self._set_state("recording")

    async def stop(self, session_id: str) -> None:
        async with self._lock:
            self._require_session(session_id)
            if self.state not in ("recording", "paused"):
                raise invalid_state()
            self._set_state("stopping")
            await self._close_epoch(graceful=True)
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
            await self._close_epoch(graceful=True, timeout_s=3.0)
            self._finalize_session(partial_reason="The app closed while recording.")
            self.state = "idle"

    async def _fail(self, code: str, message: str) -> None:
        if self._failing:
            return
        self._failing = True
        try:
            async with self._lock:
                if self.active is None or self.state not in ("recording", "starting", "pausing"):
                    return
                log.warning("recording failed: %s", code)
                await self._close_epoch(graceful=False)
                self.error = ApiErrorDetail(code=code, message=message, retryable=True)
                has_text = self.active.final_count > 0
                session_id = self.active.id
                self._finalize_session(partial_reason=message if has_text else None, failed=not has_text)
                self.hub.emit("recording.error", session_id,
                              {"error": self.error.model_dump(), "partial": has_text})
                self._set_state("error")
        finally:
            self._failing = False

    # ------------------------------------------------------------------ epochs
    async def _open_epoch(self) -> None:
        a = self.active
        assert a is not None and self.stt is not None and self._loop is not None
        a.epoch += 1
        epoch = a.epoch
        runtimes: dict[str, SourceRuntime] = {}
        streams: list[SttStream] = []
        captures: list[CaptureSource] = []
        try:
            for source in SOURCES:
                stream = self.stt.create_stream(source, a.language, self._result_handler(source, epoch),
                                                self._failure_handler(epoch),
                                                on_activity=self._activity_handler(source, epoch),
                                                on_gap=self._gap_handler(source, epoch),
                                                request_id=f"{a.id}-{source}-{epoch}")
                await stream.connect()
                streams.append(stream)
            for source, stream in zip(SOURCES, streams):
                device_id = a.mic_device_id if source == "mic" else a.system_device_id
                capture = self.devices.create(source, device_id)
                runtimes[source] = SourceRuntime(source=source, capture=capture, stream=stream, epoch=epoch)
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
            self._apply_result(a, source, epoch, offset, result)
        return handler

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
        for index, (speaker_n, text, start_s, end_s, conf) in enumerate(_split_by_speaker(r, source)):
            segment = Segment(id=str(uuid.uuid4()), session_id=a.id, source=source,
                              speaker=self._speaker(source, speaker_n), stream_epoch=epoch,
                              start_ms=offset_ms + int(start_s * 1000),
                              end_ms=max(offset_ms + int(start_s * 1000), offset_ms + int(end_s * 1000)),
                              text=text, confidence=conf, language_detected=r.language)
            if self.repo.insert_segment(segment, f"{source}:{epoch}:{r.result_key}:{index}"):
                a.final_count += 1
                clears = cleared.utterance_id if (cleared is not None and index == 0) else None
                self.hub.emit("transcript.final", a.id, {"segment": segment.model_dump(), "clears_utterance_id": clears})

    # ------------------------------------------------------------------ ticker: levels, clock, watchdog
    async def _tick(self) -> None:
        last_watch = 0.0
        try:
            while True:
                await asyncio.sleep(LEVEL_INTERVAL_S)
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
                    if self.state == "recording":
                        for rt in list(a.runtimes.values()):
                            if not rt.capture.is_alive():
                                kind = "microphone" if rt.source == "mic" else "playback device"
                                asyncio.ensure_future(self._fail(
                                    "DEVICE_UNAVAILABLE",
                                    f"The {kind} stopped responding. Transcript up to this point was saved."))
                                break
        except asyncio.CancelledError:
            pass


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
