"""Gnani AI Prisma v3.0 Realtime streaming adapter (one WebSocket per audio source).

Protocol (https://docs.gnani.ai/api/STT/stt-websocket.md, read 2026-12-04):
- connect to wss://api.vachana.ai/stt/v3/stream; every setting is an upgrade header
- send exactly 1,024-byte frames of 16 kHz mono PCM16 at real-time cadence (one per 32 ms)
- server -> connected, speech_start, processing, transcript (always final), error
- client -> {"type": "commit"} closes the open utterance immediately
- sessions end after 15 minutes (error + close 1001); idle timeout 5-900 s

Gnani sends no interim text, no speaker labels and no word/offset timestamps. Utterance times are
derived from the audio bytes sent on the connection when `processing` arrives (BACKEND §4, D19).
"""
from __future__ import annotations

import asyncio
import json
import logging
import time
from dataclasses import dataclass, field

import websockets
from websockets.exceptions import ConnectionClosed, InvalidStatus

from ..errors import ApiError
from ..models import Source
from .base import (ActivityHandler, Capabilities, FailureHandler, GapHandler, ResultHandler, SttFailure,
                   SttResult)

log = logging.getLogger("vinxa.stt.gnani")

GNANI_WS_URL = "wss://api.vachana.ai/stt/v3/stream"
FRAME_BYTES = 1024                    # 512 samples x 2 bytes, required by Gnani
BYTES_PER_SECOND = 32000              # 16 kHz mono PCM16
FRAME_S = FRAME_BYTES / BYTES_PER_SECOND  # 0.032 s
MAX_BUFFER_BYTES = 5 * BYTES_PER_SECOND   # 5 s of audio per source
CATCHUP_BYTES = BYTES_PER_SECOND // 4     # backlog above 0.25 s is sent at up to 2x real time
MAX_CREDIT = 4                        # frames; absorbs 100 ms capture chunks without inserting silence
IDLE_PAD_S = 0.25                     # no captured audio for this long -> device is silent, send silence
MIN_SILENCE_MS = 600
ROTATE_AFTER_S = 14 * 60              # Gnani closes sessions at 15 minutes
CONNECT_TIMEOUT_S = 10.0
RECONNECT_DELAYS = (0.5, 1.0, 2.0)
RECONNECT_KEEP_BYTES = BYTES_PER_SECOND  # after an outage, older buffered audio is dropped (reported as a gap)

# Live-verified 2026-12-04: Realtime rejects a language list ("exactly one locale is required"), although the
# docs and REST accept one. Hinglish therefore uses hi-IN + codemix (Hindi in Devanagari, English in Latin).
# "auto": Prisma v3.0 detects the language per utterance (live-verified 2026-12-12: English, Hindi and a
# Hindi-English mix in one stream came back as [en-IN], [hi-IN], [hi-IN] with codemix keeping English Latin).
LANGUAGES: dict[str, tuple[str, str]] = {
    "auto": ("indic-auto", "codemix"),
    "en": ("en-IN", "transcribe"),
    "hi": ("hi-IN", "transcribe"),
    "hinglish": ("hi-IN", "codemix"),
}
MIN_SPEECH_S = 0.1   # Gnani default x-min-speech-ms: speech_start is emitted this long after voice onset
VAD_THRESHOLD = {"mic": "0.5", "system": "0.6"}
FATAL_CODES = {"PROVIDER_AUTH_FAILED", "PROVIDER_FORBIDDEN", "PROVIDER_REJECTED"}


def status_error(status: int) -> ApiError:
    if status == 401:
        return ApiError(503, "PROVIDER_AUTH_FAILED", "Gnani rejected the API key. Check GNANI_API_KEY in .env.")
    if status == 403:
        return ApiError(503, "PROVIDER_FORBIDDEN",
                        "The Gnani key has no Speech-to-Text access or no credits left.")
    if status in (402, 429):
        return ApiError(503, "PROVIDER_QUOTA", "Gnani rate, concurrency or credit limit reached. Try again shortly.",
                        True)
    if status in (400, 422):
        return ApiError(503, "PROVIDER_REJECTED", "Gnani rejected the stream settings.")
    return ApiError(503, "NETWORK_UNAVAILABLE", "Could not reach Gnani. Check your connection.", True)


def _error_message_to_api(message: str, close_code: int | None) -> ApiError:
    text = message.lower()
    if "limit" in text or "concurren" in text:
        return ApiError(503, "PROVIDER_QUOTA", "Gnani concurrency limit reached. Try again shortly.", True)
    if close_code == 1008:
        return ApiError(503, "PROVIDER_REJECTED", "Gnani rejected the stream settings.")
    return ApiError(503, "NETWORK_UNAVAILABLE", "Gnani could not start the stream. Try again.", True)


class GnaniProvider:
    name = "Gnani AI"
    capabilities = Capabilities(interim_results=False, diarization=False, word_timestamps=False)

    def __init__(self, api_key: str, model: str = "prisma-v3.0", url: str = GNANI_WS_URL,
                 rotate_after_s: float = ROTATE_AFTER_S) -> None:
        self._api_key = api_key
        self.model = model
        self.url = url
        self.rotate_after_s = rotate_after_s

    def headers(self, source: Source, language: str, request_id: str,
                min_silence_ms: int | None = None) -> dict[str, str]:
        code, fmt = LANGUAGES.get(language, LANGUAGES["en"])
        return {
            "x-api-key-id": self._api_key,
            "model": self.model,
            "language_code": code,
            "format": fmt,
            "x-sample-rate": "16000",
            "x-api-request-id": request_id,
            "x-idle-timeout-sec": "900",
            "x-vad-threshold": VAD_THRESHOLD[source],
            "x-min-silence-ms": str(min_silence_ms or MIN_SILENCE_MS),
            "x-max-speech-s": "15",
        }

    def create_stream(self, source: Source, language: str, on_result: ResultHandler, on_failure: FailureHandler,
                      on_activity: ActivityHandler | None = None, on_gap: GapHandler | None = None,
                      request_id: str | None = None, min_silence_ms: int | None = None) -> "GnaniStream":
        return GnaniStream(self, source, language, on_result, on_failure, on_activity, on_gap,
                           request_id or f"vinxa-{source}-{int(time.time())}", min_silence_ms)


@dataclass
class _Conn:
    ws: object
    request_id: str
    base_bytes: int                   # stream position (sent + dropped) when this connection became active
    opened_at: float
    sent_bytes: int = 0
    end_mark: int | None = None       # sent_bytes when `processing` arrived (or commit was sent)
    end_by_commit: bool = False       # commit has no trailing VAD silence to subtract
    start_marks: dict = field(default_factory=dict)  # utterance_id -> sent_bytes at speech_start
    start_fifo: list = field(default_factory=list)   # fallback when utterance ids are absent
    open_utterance: bool = False
    last_start_s: float = 0.0
    closing: bool = False
    receiver: asyncio.Task | None = None
    utterance_done: asyncio.Event = field(default_factory=asyncio.Event)


class GnaniStream:
    def __init__(self, provider: GnaniProvider, source: Source, language: str, on_result: ResultHandler,
                 on_failure: FailureHandler, on_activity: ActivityHandler | None, on_gap: GapHandler | None,
                 request_id: str, min_silence_ms: int | None = None) -> None:
        self.provider = provider
        # End-of-phrase silence for this stream: 600 ms normally, 400 ms only for the remote stream of
        # experimental speaker-separation sessions. Also used to derive phrase end times.
        self.min_silence_ms = min_silence_ms or MIN_SILENCE_MS
        self.source = source
        self.language = language
        self._on_result = on_result
        self._on_failure = on_failure
        self._on_activity = on_activity
        self._on_gap = on_gap
        self._request_base = request_id
        self._conn_n = 0
        self._buf = bytearray()
        self._started = asyncio.Event()
        self._last_feed = 0.0
        self._active: _Conn | None = None
        self._sender: asyncio.Task | None = None
        self._side_tasks: set[asyncio.Task] = set()
        self._stopping = False
        self._reconnecting = False
        self._rotating = False
        self._failed = False
        self._dropped_bytes = 0
        self._outage_dropped = 0
        self._gap_start_bytes: int | None = None
        self._seen_segments: set[str] = set()
        self.total_sent_bytes = 0

    # ------------------------------------------------------------------ public interface
    async def connect(self) -> None:
        self._active = await self._open_conn(base_bytes=0, retry_rate_limit=True)
        self._sender = asyncio.create_task(self._send_loop())

    def feed(self, pcm: bytes) -> bool:
        if self._stopping:
            return True
        overflow = len(self._buf) + len(pcm) - MAX_BUFFER_BYTES
        if overflow > 0:
            if not self._reconnecting:
                return False
            # Reconnecting: drop the oldest audio and remember the gap (never replay a burst later).
            overflow -= overflow % 2
            if self._gap_start_bytes is None:
                self._gap_start_bytes = self._stream_bytes()
            del self._buf[:overflow]
            self._dropped_bytes += overflow
            self._outage_dropped += overflow
        self._buf += pcm
        self._last_feed = time.monotonic()
        self._started.set()
        return True

    async def finish(self, timeout_s: float) -> None:
        self._stopping = True
        if self._sender is not None:
            self._sender.cancel()
            await asyncio.gather(self._sender, return_exceptions=True)
        conn = self._active
        if conn is not None:
            # Send what is left (at most a few frames, padded), then flush the open utterance.
            try:
                while self._buf:
                    await self._send_frame(conn, self._take_frame(pad=True))
            except ConnectionClosed:
                pass
            await self._drain(conn, timeout_s)
        await self._cancel_side_tasks()

    async def abort(self) -> None:
        self._stopping = True
        if self._sender is not None:
            self._sender.cancel()
        await self._cancel_side_tasks()
        if self._active is not None:
            await self._close_conn(self._active)

    # ------------------------------------------------------------------ connections
    def _next_request_id(self) -> str:
        self._conn_n += 1
        return f"{self._request_base}-{self._conn_n}"

    def _stream_bytes(self) -> int:
        return self.total_sent_bytes + self._dropped_bytes

    async def _open_conn(self, base_bytes: int, retry_rate_limit: bool = False) -> _Conn:
        attempts = 2 if retry_rate_limit else 1
        for attempt in range(attempts):
            request_id = self._next_request_id()
            try:
                return await self._handshake(request_id, base_bytes)
            except ApiError as exc:
                if exc.code == "PROVIDER_QUOTA" and attempt + 1 < attempts:
                    await asyncio.sleep(1.1)  # 1 request/s plan limit; two sources connect back to back
                    continue
                raise
        raise AssertionError("unreachable")

    async def _handshake(self, request_id: str, base_bytes: int) -> _Conn:
        headers = self.provider.headers(self.source, self.language, request_id, self.min_silence_ms)
        try:
            ws = await websockets.connect(self.provider.url, additional_headers=headers, open_timeout=CONNECT_TIMEOUT_S,
                                          ping_interval=20, ping_timeout=20, max_size=1 << 20)
        except InvalidStatus as exc:
            raise status_error(exc.response.status_code) from None
        except (OSError, asyncio.TimeoutError, websockets.exceptions.WebSocketException):
            raise ApiError(503, "NETWORK_UNAVAILABLE", "Could not reach Gnani. Check your connection.", True) from None
        # The server sends `connected` first, or `error` followed by a close.
        try:
            first = json.loads(await asyncio.wait_for(ws.recv(), timeout=CONNECT_TIMEOUT_S))
        except ConnectionClosed:
            raise _error_message_to_api("", ws.close_code) from None
        except (asyncio.TimeoutError, ValueError, TypeError):
            await ws.close()
            raise ApiError(503, "NETWORK_UNAVAILABLE", "Gnani did not confirm the stream.", True) from None
        if first.get("type") != "connected":
            message = str(first.get("message") or "")
            try:
                await asyncio.wait_for(ws.wait_closed(), timeout=2)
            except asyncio.TimeoutError:
                await ws.close()
            raise _error_message_to_api(message, ws.close_code)
        config = first.get("config") or {}
        if "language_code" not in config:
            log.warning("gnani connected without language_code echo; model may not be %s", self.provider.model)
        conn = _Conn(ws=ws, request_id=request_id, base_bytes=base_bytes, opened_at=time.monotonic())
        conn.receiver = asyncio.create_task(self._recv_loop(conn))
        return conn

    async def _close_conn(self, conn: _Conn) -> None:
        conn.closing = True
        if conn.receiver is not None and conn.receiver is not asyncio.current_task():
            conn.receiver.cancel()
        try:
            await asyncio.wait_for(conn.ws.close(), timeout=2)  # type: ignore[attr-defined]
        except Exception:
            pass

    async def _drain(self, conn: _Conn, timeout_s: float) -> None:
        """Commit the open utterance and wait for its transcript (bounded), then close."""
        conn.closing = True
        try:
            if conn.end_mark is None:
                conn.end_mark, conn.end_by_commit = conn.sent_bytes, True
            await conn.ws.send(json.dumps({"type": "commit"}))  # type: ignore[attr-defined]
            if conn.open_utterance or not conn.end_by_commit:
                conn.utterance_done.clear()
                await asyncio.wait_for(conn.utterance_done.wait(), timeout=timeout_s)
            else:
                await asyncio.sleep(min(0.3, timeout_s))  # a commit with nothing open returns nothing
        except (ConnectionClosed, asyncio.TimeoutError):
            pass
        await self._close_conn(conn)

    def _spawn(self, coro) -> None:
        task = asyncio.create_task(coro)
        self._side_tasks.add(task)
        task.add_done_callback(self._side_tasks.discard)

    async def _cancel_side_tasks(self) -> None:
        for t in list(self._side_tasks):
            t.cancel()
        if self._side_tasks:
            await asyncio.gather(*self._side_tasks, return_exceptions=True)

    async def _rotate(self) -> None:
        old = self._active
        try:
            new = await self._open_conn(base_bytes=0)
        except ApiError:
            log.warning("gnani rotation connect failed; keeping current session")
            self._rotating = False
            return
        if self._stopping or self._active is not old:
            await self._close_conn(new)
            return
        new.base_bytes = self._stream_bytes()
        self._active = new  # sender switches at the next frame boundary
        self._rotating = False
        if old is not None:
            try:
                await self._drain(old, 6.0)
            except asyncio.CancelledError:
                await self._close_conn(old)
                raise

    def _start_reconnect(self, conn: _Conn) -> None:
        """Called from sender and receiver; only the first caller for the active connection proceeds."""
        if self._reconnecting or self._stopping or conn is not self._active or conn.closing:
            return
        self._reconnecting = True
        self._active = None
        conn.closing = True
        self._spawn(self._reconnect())

    def _trim_backlog(self) -> None:
        """After an outage keep at most ~1 s of audio so captions stay current and the buffer has room."""
        keep = min(RECONNECT_KEEP_BYTES, MAX_BUFFER_BYTES // 4)
        drop = len(self._buf) - keep
        drop -= drop % 2
        if drop > 0:
            if self._gap_start_bytes is None:
                self._gap_start_bytes = self._stream_bytes()
            del self._buf[:drop]
            self._dropped_bytes += drop
            self._outage_dropped += drop

    async def _reconnect(self) -> None:
        await self._activity("reconnecting")
        for delay in RECONNECT_DELAYS:
            await asyncio.sleep(delay)
            if self._stopping:
                return
            try:
                conn = await self._open_conn(base_bytes=0)
            except ApiError as exc:
                if exc.code in FATAL_CODES:
                    break
                continue
            # Audio dropped while disconnected (buffer overflow or backlog trim) is reported as a gap.
            self._trim_backlog()
            if self._gap_start_bytes is not None and self._on_gap is not None:
                start = self._gap_start_bytes / BYTES_PER_SECOND
                await self._on_gap(start, start + self._outage_dropped / BYTES_PER_SECOND, "STT_RECONNECT")
            self._gap_start_bytes = None
            self._outage_dropped = 0
            conn.base_bytes = self._stream_bytes()
            self._active = conn
            self._reconnecting = False
            log.info("gnani reconnected (%s)", self.source)
            await self._activity("idle")
            return
        self._reconnecting = False
        await self._fail("NETWORK_UNAVAILABLE", "Connection to Gnani was lost.")

    async def _fail(self, code: str, message: str) -> None:
        if self._failed or self._stopping:
            return
        self._failed = True
        await self._on_failure(SttFailure(code, message))

    # ------------------------------------------------------------------ sending
    def _take_frame(self, pad: bool) -> bytes:
        frame = bytes(self._buf[:FRAME_BYTES])
        del self._buf[:FRAME_BYTES]
        return frame.ljust(FRAME_BYTES, b"\x00") if pad else frame

    async def _send_frame(self, conn: _Conn, frame: bytes) -> None:
        await conn.ws.send(frame)  # type: ignore[attr-defined]
        conn.sent_bytes += FRAME_BYTES
        self.total_sent_bytes += FRAME_BYTES

    async def _send_loop(self) -> None:
        """Real-time pacer. Credits accrue from elapsed time (not loop ticks), because timer sleeps on
        Windows overshoot by up to ~15 ms and a tick-counted sender would fall behind real time."""
        await self._started.wait()
        last = time.monotonic()
        credit = 0.0
        while not self._stopping:
            await asyncio.sleep(FRAME_S)
            now = time.monotonic()
            elapsed_frames = min((now - last) / FRAME_S, MAX_CREDIT)  # a stalled loop never causes a burst
            last = now
            conn = self._active
            if conn is None:
                credit = 0.0
                continue  # reconnecting; captured audio keeps accumulating in the bounded buffer
            rate = 2.0 if len(self._buf) > CATCHUP_BYTES else 1.0  # drain backlog at up to 2x real time
            credit = min(MAX_CREDIT * rate, credit + elapsed_frames * rate)
            try:
                while credit >= 1:
                    if len(self._buf) >= FRAME_BYTES:
                        frame = self._take_frame(pad=False)
                    elif time.monotonic() - self._last_feed > IDLE_PAD_S:
                        frame = self._take_frame(pad=True)  # silent device: keep real-time cadence
                    else:
                        break  # more captured audio is due within a capture period
                    await self._send_frame(conn, frame)
                    credit -= 1
            except ConnectionClosed:
                self._start_reconnect(conn)
                continue
            if (not self._rotating and not self._reconnecting
                    and time.monotonic() - conn.opened_at >= self.provider.rotate_after_s):
                self._rotating = True
                self._spawn(self._rotate())

    # ------------------------------------------------------------------ receiving
    async def _activity(self, value) -> None:
        if self._on_activity is not None:
            await self._on_activity(value)

    async def _recv_loop(self, conn: _Conn) -> None:
        last_error = ""
        try:
            async for raw in conn.ws:  # type: ignore[attr-defined]
                if isinstance(raw, bytes):
                    continue
                try:
                    msg = json.loads(raw)
                except ValueError:
                    continue
                kind = msg.get("type")
                if kind == "speech_start":
                    conn.open_utterance = True
                    uid = msg.get("utterance_id")
                    if uid:
                        conn.start_marks[str(uid)] = conn.sent_bytes
                    else:
                        conn.start_fifo.append(conn.sent_bytes)
                    await self._activity("speaking")
                elif kind == "processing":
                    conn.end_mark = conn.sent_bytes
                    await self._activity("transcribing")
                elif kind == "transcript":
                    await self._handle_transcript(conn, msg)
                elif kind == "error":
                    last_error = str(msg.get("message") or "")
                    log.warning("gnani error message on %s stream", self.source)
        except ConnectionClosed:
            pass
        except asyncio.CancelledError:
            raise
        except Exception:
            log.exception("gnani receiver failed")
        conn.utterance_done.set()
        if conn.closing or self._stopping or conn is not self._active:
            return
        code = getattr(conn.ws, "close_code", None)
        if code == 1008:
            await self._fail("PROVIDER_REJECTED", "Gnani rejected the stream settings.")
        elif "limit" in last_error.lower() or "credit" in last_error.lower():
            await self._fail("PROVIDER_QUOTA", "Gnani usage limit reached.")
        else:
            self._start_reconnect(conn)  # includes an early 1001 if rotation did not happen in time

    async def _handle_transcript(self, conn: _Conn, msg: dict) -> None:
        def num(key: str) -> float:
            try:
                return max(0.0, float(msg.get(key) or 0) / 1000)
            except (TypeError, ValueError):
                return 0.0

        # End: Prisma v3.0 Realtime sends no `processing` (live-verified), so work back from receipt time:
        # bytes sent now - provider transcription `latency` - trailing VAD silence. A commit has no silence.
        if conn.end_mark is not None:
            end_bytes, latency_s = conn.end_mark, 0.0
        else:
            end_bytes, latency_s = conn.sent_bytes, num("latency")
        silence_s = 0.0 if conn.end_by_commit else self.min_silence_ms / 1000
        uid = msg.get("utterance_id")
        start_bytes = conn.start_marks.pop(str(uid), None) if uid else None
        if start_bytes is None and conn.start_fifo:
            start_bytes = conn.start_fifo.pop(0)
        conn.end_mark, conn.end_by_commit = None, False
        conn.open_utterance = bool(conn.start_marks or conn.start_fifo)
        conn.utterance_done.set()
        text = " ".join(str(msg.get("text") or "").split())
        segment_id = str(msg.get("segment_id") or f"{conn.request_id}-seg-{msg.get('segment_index')}")
        if not text or segment_id in self._seen_segments:
            await self._activity("idle")
            return
        self._seen_segments.add(segment_id)
        end_s = max(0.0, (conn.base_bytes + end_bytes) / BYTES_PER_SECOND - latency_s - silence_s)
        if start_bytes is not None:
            # Start: speech_start arrives about x-min-speech-ms after voice onset.
            start_s = max(0.0, (conn.base_bytes + start_bytes) / BYTES_PER_SECOND - MIN_SPEECH_S)
        else:
            start_s = end_s - num("audio_duration_ms")  # fallback; observed ~0.8 s early (includes padding)
        start_s = min(max(conn.last_start_s, start_s), end_s)
        conn.last_start_s = start_s
        lang = msg.get("detected_language_code")
        await self._on_result(SttResult(is_final=True, text=text, start_s=start_s, end_s=end_s,
                                        result_key=segment_id, language=lang if isinstance(lang, str) else None))
        await self._activity("idle")
