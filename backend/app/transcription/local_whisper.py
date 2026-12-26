"""Offline speech-to-text (Phase 2): faster-whisper base, CPU INT8, English, behind the same SttProvider interface as Gnani.

Per source a Silero VAD (sherpa-onnx) ends a phrase after the configured silence (max 15 s); finished phrases go to ONE
shared Whisper model through a single decode worker (measured: two streams plus CAM++ keep real time on the owner's PC,
final captions about 1-2 s after the phrase ends). Captions are final-only, like Gnani. Nothing leaves this PC: the model is
loaded from the local pack with local_files_only, audio exists only in memory while a phrase is decoded, and a failure is
reported (never a silent switch to the online provider).
"""
from __future__ import annotations
import asyncio
import importlib.util
import logging
import os
import queue
import threading
from concurrent.futures import ThreadPoolExecutor
from typing import Callable

import numpy as np

from ..models import Source
from .base import ActivityHandler, Capabilities, FailureHandler, GapHandler, ResultHandler, SttFailure, SttResult
from .offline_models import OfflineModels

log = logging.getLogger("vinxa.offline")
os.environ.setdefault("HF_HUB_OFFLINE", "1")      # the model hub is never contacted by this provider
SR = 16000
MAX_PHRASE_S = 15.0
DEFAULT_SILENCE_MS = 600
IDLE_UNLOAD_S = 60.0
FEED_QUEUE = 80          # about 8 s of 100 ms chunks; feed() returns False when full (the orchestrator reports it)


class VadLike:
    """accept(float32 chunk) -> completed phrases [(start_sample, samples)]; speaking; flush() -> remaining phrases."""
    speaking: bool

    def accept(self, x: np.ndarray) -> list[tuple[int, np.ndarray]]: ...
    def flush(self) -> list[tuple[int, np.ndarray]]: ...


class SherpaVad:
    def __init__(self, model_path, silence_s: float) -> None:
        import sherpa_onnx
        cfg = sherpa_onnx.VadModelConfig()
        cfg.silero_vad.model = str(model_path)
        cfg.silero_vad.threshold, cfg.silero_vad.min_silence_duration = 0.6, silence_s
        cfg.silero_vad.min_speech_duration, cfg.silero_vad.max_speech_duration, cfg.silero_vad.window_size = 0.25, MAX_PHRASE_S, 512
        cfg.sample_rate = SR
        self._d = sherpa_onnx.VoiceActivityDetector(cfg, buffer_size_in_seconds=60)
        self.speaking = False

    def _drain(self) -> list[tuple[int, np.ndarray]]:
        out = []
        while not self._d.empty():
            seg = self._d.front
            out.append((seg.start, np.array(seg.samples, dtype=np.float32)))   # copy BEFORE pop(): pop frees the segment
            self._d.pop()
        return out

    def accept(self, x: np.ndarray) -> list[tuple[int, np.ndarray]]:
        self._d.accept_waveform(np.ascontiguousarray(x, dtype=np.float32))
        self.speaking = bool(self._d.is_speech_detected())
        return self._drain()

    def flush(self) -> list[tuple[int, np.ndarray]]:
        self._d.flush()
        return self._drain()


class WhisperEngine:
    def __init__(self, model_dir, threads: int) -> None:
        from faster_whisper import WhisperModel
        self._m = WhisperModel(str(model_dir), device="cpu", compute_type="int8", cpu_threads=threads, num_workers=1,
                               local_files_only=True)

    def transcribe(self, audio: np.ndarray) -> str:
        segs, _ = self._m.transcribe(audio, language="en", beam_size=1, best_of=1, temperature=0.0, condition_on_previous_text=False,
                                     without_timestamps=True, no_speech_threshold=0.6, vad_filter=False)
        return " ".join(s.text.strip() for s in segs).strip()


class LocalStream:
    def __init__(self, provider: "LocalWhisperProvider", source: Source, on_result: ResultHandler, on_failure: FailureHandler,
                 on_activity: ActivityHandler | None, request_id: str | None, silence_ms: int) -> None:
        self.p, self.source, self.on_result, self.on_failure, self.on_activity = provider, source, on_result, on_failure, on_activity
        self.request_id = request_id or source
        self.silence_s = silence_ms / 1000
        self._q: queue.Queue = queue.Queue(maxsize=FEED_QUEUE)
        self._loop: asyncio.AbstractEventLoop | None = None
        self._thread: threading.Thread | None = None
        self._aborted = False
        self._failed = False
        self._pending = 0
        self._cv = threading.Condition()
        self._n = 0
        self._held = False

    # ---- SttStream
    async def connect(self) -> None:
        self._loop = asyncio.get_running_loop()
        await asyncio.to_thread(self.p.acquire)          # loads the shared model once; raises if the pack/dependencies are missing
        self._held = True
        self._thread = threading.Thread(target=self._run, name=f"offline-vad-{self.source}", daemon=True)
        self._thread.start()

    def feed(self, pcm16_mono_16k: bytes) -> bool:
        try:
            self._q.put_nowait(pcm16_mono_16k)
            return True
        except queue.Full:
            return False

    async def finish(self, timeout_s: float) -> None:
        try:
            self._q.put(None, timeout=1)
        except queue.Full:
            pass
        await asyncio.to_thread(self._wait_done, timeout_s)
        self._release()

    async def abort(self) -> None:
        self._aborted = True
        try:
            while True:
                self._q.get_nowait()
        except queue.Empty:
            pass
        try:
            self._q.put_nowait(None)
        except queue.Full:
            pass
        self._release()

    # ---- internals
    def _release(self) -> None:
        if self._held:
            self._held = False
            self.p.release()

    def _wait_done(self, timeout_s: float) -> None:
        if self._thread:
            self._thread.join(timeout_s)
        with self._cv:
            self._cv.wait_for(lambda: self._pending == 0, timeout=max(0.0, timeout_s))

    def _post(self, coro) -> None:
        if self._loop is not None and not self._loop.is_closed():
            asyncio.run_coroutine_threadsafe(coro, self._loop)

    def _activity(self, a) -> None:
        if self.on_activity is not None and not self._aborted:
            self._post(self.on_activity(a))

    def _run(self) -> None:
        try:
            vad = self.p.vad_factory(self.silence_s)
            was = False
            while True:
                chunk = self._q.get()
                if chunk is None:
                    break
                x = np.frombuffer(chunk, dtype="<i2").astype(np.float32) / 32768.0
                for start, samples in vad.accept(x):
                    self._submit(start, samples)
                if vad.speaking != was:
                    was = vad.speaking
                    if was:
                        self._activity("speaking")
            if not self._aborted:
                for start, samples in vad.flush():
                    self._submit(start, samples)
        except Exception as exc:  # noqa: BLE001
            log.exception("offline VAD failed")
            self._fail("OFFLINE_ENGINE_ERROR", f"Offline speech detection failed ({type(exc).__name__}).")

    def _submit(self, start: int, samples: np.ndarray) -> None:
        if len(samples) < int(0.3 * SR) or self._aborted:
            return
        with self._cv:
            self._pending += 1
        self._activity("transcribing")
        self.p.executor.submit(self._decode, start, samples)

    def _decode(self, start: int, samples: np.ndarray) -> None:
        try:
            if self._aborted:
                return
            text = self.p.engine_transcribe(samples)
            if text and not self._aborted:
                self._n += 1
                res = SttResult(is_final=True, text=text, start_s=start / SR, end_s=(start + len(samples)) / SR,
                                result_key=f"{self.request_id}-{self._n}", language="en")
                self._post(self.on_result(res))
        except Exception as exc:  # noqa: BLE001
            log.exception("offline transcription failed")
            self._fail("OFFLINE_ENGINE_ERROR", f"Offline transcription failed ({type(exc).__name__}).")
        finally:
            self._activity("idle")
            with self._cv:
                self._pending -= 1
                self._cv.notify_all()

    def _fail(self, code: str, message: str) -> None:
        if not self._failed and not self._aborted:
            self._failed = True
            self._post(self.on_failure(SttFailure(code, message)))


class LocalWhisperProvider:
    name = "Local Whisper (offline)"
    model = "base"
    capabilities = Capabilities(interim_results=False, diarization=False, word_timestamps=False)
    languages = ("en",)

    def __init__(self, models: OfflineModels, threads: int = 4, engine_factory: Callable[[], object] | None = None,
                 vad_factory: Callable[[float], VadLike] | None = None, dependency_check: Callable[[], bool] | None = None) -> None:
        self.models = models
        self.threads = threads
        self._engine_factory = engine_factory
        self.vad_factory = vad_factory or (lambda silence_s: SherpaVad(models.vad_path, silence_s))
        self._dependency_check = dependency_check
        self.executor = ThreadPoolExecutor(max_workers=1, thread_name_prefix="offline-decode")   # ONE shared model, serial decode
        self._engine = None
        self._refs = 0
        self._lock = threading.Lock()
        self._timer: threading.Timer | None = None

    # ---- availability
    def dependency_installed(self) -> bool:
        if self._dependency_check is not None:
            return self._dependency_check()
        return all(importlib.util.find_spec(m) is not None for m in ("faster_whisper", "ctranslate2", "sherpa_onnx"))

    def unavailable(self) -> tuple[str, str] | None:
        if not self.dependency_installed():
            return ("OFFLINE_DEPENDENCY_MISSING", "The optional offline component is not installed. See the README (requirements-offline.txt).")
        if not self.models.verified():
            return ("OFFLINE_MODEL_MISSING", "Download or import the offline model in Settings first.")
        return None

    @property
    def available(self) -> bool:
        return self.unavailable() is None

    def in_use(self) -> bool:
        return self._refs > 0

    # ---- shared engine
    def acquire(self) -> None:
        problem = self.unavailable()
        if problem:
            from ..errors import ApiError
            raise ApiError(409, problem[0], problem[1])
        with self._lock:
            if self._timer:
                self._timer.cancel()
                self._timer = None
            if self._engine is None:
                self._engine = (self._engine_factory() if self._engine_factory else WhisperEngine(self.models.whisper_dir, self.threads))
            self._refs += 1

    def release(self) -> None:
        with self._lock:
            self._refs = max(0, self._refs - 1)
            if self._refs == 0:
                self._timer = threading.Timer(IDLE_UNLOAD_S, self._unload)
                self._timer.daemon = True
                self._timer.start()

    def _unload(self) -> None:
        with self._lock:
            if self._refs == 0:
                self._engine = None

    def engine_transcribe(self, audio: np.ndarray) -> str:
        eng = self._engine
        if eng is None:
            raise RuntimeError("offline engine is not loaded")
        return eng.transcribe(audio)

    def create_stream(self, source: Source, language: str, on_result: ResultHandler, on_failure: FailureHandler,
                      on_activity: ActivityHandler | None = None, on_gap: GapHandler | None = None, request_id: str | None = None,
                      min_silence_ms: int | None = None) -> LocalStream:
        return LocalStream(self, source, on_result, on_failure, on_activity, request_id, min_silence_ms or DEFAULT_SILENCE_MS)
