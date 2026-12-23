"""Engine-agnostic speech-to-text interface.

The orchestrator depends only on these types. Gnani AI (online) implements them in Phase 1; a local
Whisper engine (faster-whisper) can implement the same interface in Phase 2 without touching the
pipeline. Engines declare capabilities so callers never assume one engine's behavior.
"""
from __future__ import annotations

from dataclasses import dataclass, field
from typing import Awaitable, Callable, Literal, Protocol

from ..models import Source

Activity = Literal["speaking", "transcribing", "reconnecting", "idle"]


@dataclass(frozen=True)
class Capabilities:
    interim_results: bool
    diarization: bool
    word_timestamps: bool


@dataclass(frozen=True)
class Word:
    text: str
    start_s: float
    end_s: float
    speaker: int | None = None
    confidence: float | None = None


@dataclass(frozen=True)
class SttResult:
    """One engine result. Times are seconds relative to the first audio of this stream."""
    is_final: bool
    text: str
    start_s: float
    end_s: float
    result_key: str  # stable per stream; used to drop repeated finals
    confidence: float | None = None
    words: tuple[Word, ...] = field(default_factory=tuple)
    language: str | None = None


@dataclass(frozen=True)
class SttFailure:
    code: str
    message: str


ResultHandler = Callable[[SttResult], Awaitable[None]]
FailureHandler = Callable[[SttFailure], Awaitable[None]]
ActivityHandler = Callable[[Activity], Awaitable[None]]
GapHandler = Callable[[float, float, str], Awaitable[None]]  # start_s, end_s, reason (stream-relative)


class SttStream(Protocol):
    async def connect(self) -> None:
        """Open the stream before any audio is captured. Raises ApiError on auth/quota/network failure."""

    def feed(self, pcm16_mono_16k: bytes) -> bool:
        """Queue audio without blocking. Returns False if the bounded buffer overflowed."""

    async def finish(self, timeout_s: float) -> None:
        """Flush queued audio, ask the engine for remaining finals and close, bounded by timeout."""

    async def abort(self) -> None:
        """Close immediately without waiting for results."""


class SttProvider(Protocol):
    name: str
    model: str
    capabilities: Capabilities

    def create_stream(self, source: Source, language: str, on_result: ResultHandler,
                      on_failure: FailureHandler, on_activity: ActivityHandler | None = None,
                      on_gap: GapHandler | None = None, request_id: str | None = None,
                      min_silence_ms: int | None = None) -> SttStream: ...
