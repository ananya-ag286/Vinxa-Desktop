"""TEST-ONLY fakes. Never imported by application code."""
from __future__ import annotations

import asyncio
import json
import threading
from dataclasses import dataclass, field

from app.audio.capture import FrameCallback
from app.errors import ApiError
from app.models import Device, Source
from app.transcription.base import Capabilities, SttFailure, SttResult, Word

BYTES_PER_SECOND = 32000  # 16 kHz mono PCM16


class FakeCapture:
    def __init__(self, provider: "FakeDeviceProvider", source: Source) -> None:
        self.provider = provider
        self.source = source
        self.name = f"Fake {source}"
        self.on_frame: FrameCallback | None = None
        self.alive = False

    def open(self, on_frame: FrameCallback) -> None:
        if self.provider.fail_open.get(self.source):
            raise ApiError(503, "DEVICE_UNAVAILABLE", "fake open failure", True)
        self.on_frame = on_frame
        self.alive = True
        self.provider.dead[self.source] = False
        self.provider.opened.append(self.source)
        self.provider.open_count += 1

    def push(self, seconds: float = 0.1, rms: float = 0.2, value: int = 1) -> None:
        """Push constant-valued PCM. `value` doubles as a synthetic 'voice' for FakeSpeakerEngine."""
        if self.alive and self.on_frame:
            self.on_frame(int(value).to_bytes(2, "little", signed=True) * int(16000 * seconds), rms, rms)

    def is_alive(self) -> bool:
        return self.alive and not self.provider.dead.get(self.source, False)

    def close(self) -> None:
        self.alive = False
        self.provider.closed.append(self.source)


class FakeDeviceProvider:
    is_replay = False

    def __init__(self) -> None:
        self.captures: dict[str, FakeCapture] = {}
        self.opened: list[str] = []
        self.closed: list[str] = []
        self.fail_open: dict[str, bool] = {}
        self.dead: dict[str, bool] = {}
        self.volume: dict | None = {"volume_percent": 50, "muted": False}
        self.device_list: list[Device] | None = None  # override to simulate plug/unplug
        self.open_count = 0

    def output_volume(self) -> dict | None:
        return self.volume

    def list_devices(self) -> list[Device]:
        if self.device_list is not None:
            return list(self.device_list)
        return [Device(id="mic:Fake Mic", name="Fake Mic", source="mic", is_default=True, sample_rate=48000, channels=2),
                Device(id="system:Fake Speakers", name="Fake Speakers", source="system", is_default=True,
                       sample_rate=48000, channels=2)]

    def create(self, source: Source, device_id: str) -> FakeCapture:
        known = {d.id for d in self.list_devices()} | {"mic:Other Mic", "system:Other Speakers"} \
            if self.device_list is None else {d.id for d in self.device_list}
        if device_id not in known:
            raise ApiError(503, "DEVICE_UNAVAILABLE", "unknown fake device", True)
        cap = FakeCapture(self, source)
        cap.name = device_id.split(":", 1)[1]  # like WasapiCapture: the endpoint actually captured
        self.captures[source] = cap
        return cap

    def push_all(self, seconds: float = 0.1) -> None:
        for cap in list(self.captures.values()):
            cap.push(seconds)


@dataclass
class FakeStream:
    provider: "ScriptedSttProvider"
    source: Source
    on_result: object
    on_failure: object
    on_activity: object = None
    on_gap: object = None
    received: int = 0
    closed: bool = False
    _emitted: int = 0

    async def connect(self) -> None:
        if self.provider.connect_error is not None:
            raise self.provider.connect_error
        self.provider.streams.append(self)

    def feed(self, pcm: bytes) -> bool:
        if self.closed:
            return True
        if len(pcm) > self.provider.overflow_bytes:
            return False
        self.received += len(pcm)
        self.provider.bytes_by_source[self.source] = self.provider.bytes_by_source.get(self.source, 0) + len(pcm)
        # Emit one interim + one final per scripted line once enough audio has arrived. The script
        # position is per provider and source, so a new stream after resume continues the script.
        lines = self.provider.script.get(self.source, [])
        while self._emitted * self.provider.bytes_per_line < self.received - self.provider.bytes_per_line + 1:
            position = self.provider.positions.get(self.source, 0)
            if position >= len(lines):
                break
            text, speaker, *rest = lines[position]
            start = self._emitted * self.provider.bytes_per_line / BYTES_PER_SECOND
            end = start + (rest[0] if rest else self.provider.line_seconds)
            words = tuple(Word(w, start, end, speaker) for w in text.split()) if self.provider.word_speakers else ()
            asyncio.get_running_loop().create_task(self._emit(text, start, end, words))
            self._emitted += 1
            self.provider.positions[self.source] = position + 1
        return True

    async def _emit(self, text, start, end, words) -> None:
        await self.on_result(SttResult(False, text[: max(1, len(text) // 2)], start, end, f"{start}:i", None, words))
        await self.on_result(SttResult(True, text, start, end, f"{start:.3f}:1.000", 0.9, words))
        if self.provider.duplicate_finals:
            await self.on_result(SttResult(True, text, start, end, f"{start:.3f}:1.000", 0.9, words))

    async def finish(self, timeout_s: float) -> None:
        self.closed = True

    async def abort(self) -> None:
        self.closed = True

    async def fail(self, code: str = "NETWORK_UNAVAILABLE") -> None:
        await self.on_failure(SttFailure(code, "Connection to fake provider was lost."))


@dataclass
class ScriptedSttProvider:
    """Deterministic STT: emits scripted lines per source after N bytes of audio."""
    script: dict[str, list[tuple[str, int | None]]] = field(default_factory=dict)
    bytes_per_line: int = BYTES_PER_SECOND // 2
    line_seconds: float = 1.0          # phrase length (a script line may override it as a 3rd item)
    word_speakers: bool = True         # emit per-word speaker ids (fake diarization)
    duplicate_finals: bool = False
    connect_error: Exception | None = None
    overflow_bytes: int = 10**9
    name: str = "FakeSTT"
    model: str = "fake-stt-1"
    capabilities: Capabilities = field(default_factory=lambda: Capabilities(True, True, True))
    streams: list[FakeStream] = field(default_factory=list)
    bytes_by_source: dict[str, int] = field(default_factory=dict)
    languages: list[str] = field(default_factory=list)
    positions: dict[str, int] = field(default_factory=dict)
    silences: list[tuple[str, int | None]] = field(default_factory=list)  # (source, min_silence_ms) per stream

    def create_stream(self, source, language, on_result, on_failure, on_activity=None, on_gap=None,
                      request_id=None, min_silence_ms=None) -> FakeStream:
        self.languages.append(language)
        self.silences.append((source, min_silence_ms))
        return FakeStream(self, source, on_result, on_failure, on_activity, on_gap)


class FakeSpeakerEngine:
    """Deterministic 'voice' embedding: each int16 sample value is a voice; a window's embedding is the
    sample-share-weighted sum of fixed random unit vectors (so mixed windows sit between two voices)."""
    dim = 16

    def __init__(self, delay_s: float = 0.0, fail_after: int | None = None) -> None:
        import numpy as np
        self._np = np
        self._basis: dict[int, object] = {}
        self._rng = np.random.default_rng(7)
        self.delay_s = delay_s
        self.fail_after = fail_after
        self.calls = 0

    def _vec(self, v: int):
        if v not in self._basis:
            b = self._rng.standard_normal(self.dim)
            self._basis[v] = b / self._np.linalg.norm(b)
        return self._basis[v]

    def embed(self, audio):
        import time as _t
        from app.speakers import EngineUnavailable
        np = self._np
        self.calls += 1
        if self.fail_after is not None and self.calls > self.fail_after:
            raise EngineUnavailable("fake engine failure")
        if self.delay_s:
            _t.sleep(self.delay_s)
        vals, counts = np.unique(np.round(np.asarray(audio) * 32768).astype(int), return_counts=True)
        e = sum(c * self._vec(int(v)) for v, c in zip(vals, counts) if v != 0)
        if isinstance(e, int):
            e = self._vec(0)
        return (e / np.linalg.norm(e)).astype(np.float32)


class FakeNotesProvider:
    name = "FakeNotes"
    model = "fake-model-1"

    def __init__(self, responses: list[str] | None = None, error: Exception | None = None, responder=None) -> None:
        self.responses = responses or []
        self.responder = responder  # optional callable(user_prompt) -> raw JSON string
        self.error = error
        self.calls: list[tuple[str, str]] = []
        self.speaker_flags: list[bool] = []
        self.gate: threading.Event | None = None

    async def complete(self, system: str, user: str, *, speakers: bool = False) -> str:
        self.calls.append((system, user))
        self.speaker_flags.append(speakers)
        if self.gate is not None:
            while not self.gate.is_set():
                await asyncio.sleep(0.01)
        if self.error is not None:
            raise self.error
        if self.responder is not None:
            return self.responder(user)
        if self.responses:
            return self.responses.pop(0) if len(self.responses) > 1 else self.responses[0]
        return json.dumps({"summary": [{"text": "The team reviewed the launch plan.", "evidence_segment_ids": ["S1"]}],
                           "decisions": [], "action_items": []})
