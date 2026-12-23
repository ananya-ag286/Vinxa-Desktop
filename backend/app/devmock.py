"""DEVELOPER-ONLY scripted speech provider for UI smoke tests that must not use Gnani credits.

Active only when the backend is started with ``--dev``, developer WAV replay sources are configured and
``VINXA_DEV_MOCK_STT=1`` (Electron passes none of these in a normal or packaged run). It detects speech
in the audio it receives with a simple energy gate and emits one placeholder phrase per spoken stretch,
with phrase times derived from the audio position exactly like the real adapter. It never makes a
network call and never transcribes real words; the text is a fixed placeholder.
"""
from __future__ import annotations

import asyncio
import struct

from .transcription.base import Capabilities, SttResult

SR = 16000
SPEECH_RMS = 0.008          # about -42 dBFS
MIN_PHRASE_S = 0.4
DEFAULT_SILENCE_MS = 600
MAX_PHRASE_S = 15.0         # same cap as the real stream's x-max-speech-s


class MockStream:
    def __init__(self, source, on_result, on_activity, min_silence_ms: int | None) -> None:
        self.source = source
        self._on_result = on_result
        self._on_activity = on_activity
        self._silence_s = (min_silence_ms or DEFAULT_SILENCE_MS) / 1000
        self._pos = 0               # samples fed so far
        self._start: int | None = None
        self._last_voice = 0
        self._n = 0
        self._tasks: set[asyncio.Task] = set()
        self.total_sent_bytes = 0

    async def connect(self) -> None:
        return None

    def feed(self, pcm: bytes) -> bool:
        n = len(pcm) // 2
        if n == 0:
            return True
        samples = struct.unpack(f"<{n}h", pcm[: n * 2])
        rms = (sum(s * s for s in samples) / n) ** 0.5 / 32768
        voiced = rms >= SPEECH_RMS
        if voiced:
            if self._start is None:
                self._start = self._pos
                self._spawn(self._on_activity("speaking") if self._on_activity else None)
            self._last_voice = self._pos + n
        self._pos += n
        self.total_sent_bytes += n * 2
        if self._start is not None and (self._pos - self._last_voice >= self._silence_s * SR
                                        or self._pos - self._start >= MAX_PHRASE_S * SR):
            self._emit()
        return True

    def _emit(self) -> None:
        start, end = self._start or 0, self._last_voice
        self._start = None
        if (end - start) / SR < MIN_PHRASE_S:
            self._spawn(self._on_activity("idle") if self._on_activity else None)
            return
        self._n += 1
        who = "microphone" if self.source == "mic" else "computer audio"
        result = SttResult(is_final=True, text=f"Developer replay phrase {self._n} ({who}).", start_s=start / SR,
                           end_s=end / SR, result_key=f"mock-{self.source}-{self._n}", language="en-IN")
        self._spawn(self._on_result(result))
        if self._on_activity:
            self._spawn(self._on_activity("idle"))

    def _spawn(self, coro) -> None:
        if coro is None:
            return
        t = asyncio.get_running_loop().create_task(coro)
        self._tasks.add(t)
        t.add_done_callback(self._tasks.discard)

    async def finish(self, timeout_s: float) -> None:
        if self._start is not None:
            self._emit()
        if self._tasks:
            await asyncio.gather(*list(self._tasks), return_exceptions=True)

    async def abort(self) -> None:
        for t in list(self._tasks):
            t.cancel()


class MockSttProvider:
    name = "Developer replay (mock)"
    model = "mock"
    capabilities = Capabilities(interim_results=False, diarization=False, word_timestamps=False)

    def create_stream(self, source, language, on_result, on_failure, on_activity=None, on_gap=None,
                      request_id=None, min_silence_ms=None) -> MockStream:
        return MockStream(source, on_result, on_activity, min_silence_ms)
