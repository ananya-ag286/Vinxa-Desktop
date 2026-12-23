"""DEVELOPER-ONLY scripted speech provider for UI smoke tests that must not use Gnani credits.

Active only when the backend is started with ``--dev``, developer WAV replay sources are configured and
``VINXA_DEV_MOCK_STT=1`` (Electron passes none of these in a normal or packaged run). It detects speech
in the audio it receives with a simple energy gate and emits one placeholder phrase per spoken stretch,
with phrase times derived from the audio position exactly like the real adapter. It never makes a
network call and never transcribes real words; the text is a fixed placeholder.
"""
from __future__ import annotations

import asyncio
import json
import re
import struct

from .transcription.base import Capabilities, SttResult

SR = 16000
SPEECH_RMS = 0.008          # about -42 dBFS
MIN_PHRASE_S = 0.4
DEFAULT_SILENCE_MS = 600
MAX_PHRASE_S = 15.0         # same cap as the real stream's x-max-speech-s


class MockStream:
    def __init__(self, source, on_result, on_activity, min_silence_ms: int | None, next_text=None) -> None:
        self.source = source
        self._next_text = next_text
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
        text = self._next_text(self.source) if self._next_text else None
        result = SttResult(is_final=True, text=text or f"Developer replay phrase {self._n} ({who}).", start_s=start / SR,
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

    def __init__(self, script: dict[str, list[str]] | None = None) -> None:
        # Optional fixed phrases per source. They are used in order within one recording session, also across pauses and
        # stream restarts, and start again for the next session (developer smoke only).
        self._script = {k: list(v) for k, v in (script or {}).items()}
        self._used: dict[tuple[str, str], int] = {}
    def next_text(self, source: str, session: str = "") -> str | None:
        i = self._used.get((session, source), 0)
        self._used[(session, source)] = i + 1
        phrases = self._script.get(source, [])
        return phrases[i] if i < len(phrases) else None
    def create_stream(self, source, language, on_result, on_failure, on_activity=None, on_gap=None,
                      request_id=None, min_silence_ms=None) -> MockStream:
        session = (request_id or "").rsplit(f"-{source}-", 1)[0]
        nxt = (lambda src: self.next_text(src, session)) if self._script else None
        return MockStream(source, on_result, on_activity, min_silence_ms, nxt)


class MockNotesProvider:
    """DEVELOPER-ONLY stand-in for the notes provider in credit-free smoke runs. It reads the prompt lines and builds a
    small, rule-based answer in the real response format, so the app's grounding and ownership checks run on it. It is
    not a language model and never makes a network call."""
    name = "Developer notes (mock)"
    model = "mock"
    _LINE = re.compile(r"^\[(S\d+)\] \(\d\d:\d\d\) ([A-Z0-9]+): (.*)$")

    async def complete(self, system: str, user: str, *, speakers: bool = False) -> str:
        lines = [m.groups() for raw in user.splitlines() if (m := self._LINE.match(raw))]
        if not lines:
            return json.dumps({"summary": [], "decisions": [], "action_items": []})
        first = [sid for sid, _, _ in lines[:2]]
        summary = [{"text": "The participants discussed the plan.", "evidence_segment_ids": first}]
        if not speakers:
            return json.dumps({"summary": summary, "decisions": [], "action_items": []})
        contributions, decisions, actions = [], [], []
        seen: dict[str, int] = {}
        for sid, who, text in lines:
            if who not in ("UNKNOWN", "REMOTE") and seen.get(who, 0) < 1:
                seen[who] = 1
                contributions.append({"speaker_id": who, "text": f"{{{{{who}}}}} said: {text[:80]}", "evidence_segment_ids": [sid]})
            low = text.lower()
            if "decided" in low or "agreed" in low:
                decisions.append({"text": text[:120], "speaker_ids": [who], "evidence_segment_ids": [sid]})
            due = re.search(r"\bby (\w+)", text)
            if re.search(r"\bI will\b", text):
                actions.append({"task": re.sub(r"^I will ", "", text)[:120], "owner_speaker_id": who, "owner_name": None,
                                "owner_confidence": "high", "due_date_text": due.group(1) if due else None, "evidence_segment_ids": [sid]})
            elif (named := re.match(r"^([A-Z][a-z]+) will (.*)$", text)):
                actions.append({"task": named.group(2)[:120], "owner_speaker_id": None, "owner_name": named.group(1),
                                "owner_confidence": "high", "due_date_text": due.group(1) if due else None, "evidence_segment_ids": [sid]})
            elif re.match(r"^(Someone|Somebody) should\b", text):
                actions.append({"task": text[:120], "owner_speaker_id": None, "owner_name": None, "owner_confidence": None,
                                "due_date_text": None, "evidence_segment_ids": [sid]})
        return json.dumps({"summary": summary, "speaker_contributions": contributions, "decisions": decisions, "action_items": actions})