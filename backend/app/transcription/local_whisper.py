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
import time
from typing import Callable

import numpy as np

from ..models import Source
from .base import ActivityHandler, Capabilities, FailureHandler, GapHandler, ResultHandler, SttFailure, SttResult, Word
from .offline_models import OfflineModels

log = logging.getLogger("vinxa.offline")
os.environ.setdefault("HF_HUB_OFFLINE", "1")      # the model hub is never contacted by this provider
SR = 16000
MAX_PHRASE_S = 15.0
DEFAULT_SILENCE_MS = 600
IDLE_UNLOAD_S = 60.0
INTERIM_STEP_S = 2.0       # a provisional caption is attempted after this much new speech in the current phrase
INTERIM_STALE_S = 3.0      # a provisional job that waited longer than this is skipped
INTERIM_SUSPEND_BACKLOG = 1   # finals waiting for the decoder: provisional captions pause until they are done
INTERIM_MAX_COST_S = 2.5   # a provisional decode slower than this pauses the next attempt (the CPU is too busy for it)
MAX_BACKLOG = 20        # phrases waiting for the single decoder (about 25 s of work); beyond this a phrase is reported as a gap, never lost silently
FEED_QUEUE = 80          # about 8 s of 100 ms chunks; feed() returns False when full (the orchestrator reports it)


class PriorityDecoder:
    """ONE worker thread running decode jobs. Final-caption jobs (priority 0) always run before provisional ones (priority 1);
    a final is never dropped or reordered behind a provisional job."""

    def __init__(self) -> None:
        self._q: queue.PriorityQueue = queue.PriorityQueue()
        self._n = 0
        self._lock = threading.Lock()
        self._t = threading.Thread(target=self._run, name="offline-decode", daemon=True)
        self._t.start()

    def submit(self, fn, *args, priority: int = 0) -> None:
        with self._lock:
            self._n += 1
            n = self._n
        self._q.put((priority, n, fn, args))

    def _run(self) -> None:
        while True:
            _, _, fn, args = self._q.get()
            try:
                fn(*args)
            except Exception:  # noqa: BLE001  (jobs handle their own errors)
                log.exception("offline decode job crashed")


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

    def transcribe_words(self, audio: np.ndarray) -> tuple[str, list[tuple[str, float, float]]]:
        """Text plus Whisper word times (seconds from the start of `audio`). Used only by the experimental word-level attribution."""
        segs, _ = self._m.transcribe(audio, language="en", beam_size=1, best_of=1, temperature=0.0, condition_on_previous_text=False,
                                     word_timestamps=True, no_speech_threshold=0.6, vad_filter=False)
        text, words = [], []
        for sg in segs:
            text.append(sg.text.strip())
            for w in sg.words or []:
                words.append((w.word, float(w.start), float(w.end)))
        return " ".join(text).strip(), words


class LocalStream:
    def __init__(self, provider: "LocalWhisperProvider", source: Source, on_result: ResultHandler, on_failure: FailureHandler,
                 on_activity: ActivityHandler | None, request_id: str | None, silence_ms: int, on_gap=None) -> None:
        self.p, self.source, self.on_result, self.on_failure, self.on_activity = provider, source, on_result, on_failure, on_activity
        self.request_id = request_id or source
        self.on_gap = on_gap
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
        self._phrase_idx = 0               # increments when a phrase completes; provisional results of older phrases are discarded
        self._interim_busy = False
        self._interim_n = 0
        self._interim_cost = 0.0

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
            keep: list[np.ndarray] = []       # audio since the last completed phrase (only used for provisional captions)
            keep_start, keep_n, last_try, spoke = 0, 0, 0, False
            pos = 0
            while True:
                chunk = self._q.get()
                if chunk is None:
                    break
                x = np.frombuffer(chunk, dtype="<i2").astype(np.float32) / 32768.0
                if self.p.interim:
                    if not keep:
                        keep_start = pos
                    keep.append(x)
                    keep_n += len(x)
                pos += len(x)
                done = vad.accept(x)
                for start, samples in done:
                    self._phrase_idx += 1
                    self._submit(start, samples)
                if self.p.interim:
                    spoke = spoke or vad.speaking
                    if done or (not spoke and keep_n > int(1.0 * SR)):
                        keep, keep_n, last_try, spoke = [], 0, 0, False   # phrase finished (or only silence so far)
                    elif spoke and keep_n - last_try >= int(INTERIM_STEP_S * SR):
                        last_try = keep_n
                        self._submit_interim(keep_start, np.concatenate(keep)[-int(MAX_PHRASE_S * SR):])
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
        if not self.p.reserve_decode():
            # The decoder cannot keep up. The phrase is not decoded, and the transcript says so (recording.gap) instead of hiding it.
            if self.on_gap is not None and not self._aborted:
                self._post(self.on_gap(start / SR, (start + len(samples)) / SR, "OFFLINE_BACKLOG"))
            return
        with self._cv:
            self._pending += 1
        self._activity("transcribing")
        self.p.executor.submit(self._decode, start, samples)

    def _submit_interim(self, start: int, samples: np.ndarray) -> None:
        """Optional provisional caption of the phrase in progress. Never competes with finals: it is skipped while a previous
        one is outstanding, while finals are waiting for the decoder, or after a slow one."""
        if (self._aborted or self._interim_busy or self.p.backlog() >= INTERIM_SUSPEND_BACKLOG
                or self._interim_cost > INTERIM_MAX_COST_S):
            if self._interim_cost > INTERIM_MAX_COST_S and not self._interim_busy:
                self._interim_cost *= 0.5                          # recover gradually when the CPU frees up
            return
        self._interim_busy = True
        self.p.executor.submit(self._decode_interim, start, samples, self._phrase_idx, time.monotonic(), priority=1)

    def _decode_interim(self, start: int, samples: np.ndarray, idx: int, queued: float) -> None:
        try:
            t0 = time.monotonic()
            if self._aborted or t0 - queued > INTERIM_STALE_S or idx != self._phrase_idx or self.p.backlog() >= INTERIM_SUSPEND_BACKLOG:
                return                                              # stale: the phrase moved on, or finals need the decoder
            text, _ = self.p.engine_transcribe(samples, False)
            self._interim_cost = time.monotonic() - t0
            if text and not self._aborted and idx == self._phrase_idx:
                self._interim_n += 1
                t_s = start / SR
                self._post(self.on_result(SttResult(is_final=False, text=text, start_s=t_s, end_s=t_s + len(samples) / SR,
                                                    result_key=f"{self.request_id}-i{self._interim_n}", language="en")))
        except Exception:  # noqa: BLE001
            log.exception("provisional caption failed")             # provisional only: never ends the recording
        finally:
            self._interim_busy = False

    def _decode(self, start: int, samples: np.ndarray) -> None:
        try:
            if self._aborted:
                return
            text, words = self.p.engine_transcribe(samples, self.p.word_timestamps and self.source == "system")
            if text and not self._aborted:
                self._n += 1
                t0 = start / SR
                res = SttResult(is_final=True, text=text, start_s=t0, end_s=(start + len(samples)) / SR,
                                result_key=f"{self.request_id}-{self._n}", language="en",
                                words=tuple(Word(t, t0 + a, t0 + b) for t, a, b in words))
                self._post(self.on_result(res))
        except Exception as exc:  # noqa: BLE001
            log.exception("offline transcription failed")
            self._fail("OFFLINE_ENGINE_ERROR", f"Offline transcription failed ({type(exc).__name__}).")
        finally:
            self.p.release_decode()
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
        self.executor = PriorityDecoder()   # ONE shared model, serial decode; finals before provisional captions
        self._engine = None
        self._refs = 0
        self._lock = threading.Lock()
        self._timer: threading.Timer | None = None
        self.max_backlog = MAX_BACKLOG
        self.interim = False               # experimental provisional captions; set per session, off by default
        self.word_timestamps = False       # experimental word-level attribution (remote stream only); set per session
        self._backlog = 0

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

    def backlog(self) -> int:
        with self._lock:
            return self._backlog

    def reserve_decode(self) -> bool:
        with self._lock:
            if self._backlog >= self.max_backlog:
                return False
            self._backlog += 1
            return True

    def release_decode(self) -> None:
        with self._lock:
            self._backlog = max(0, self._backlog - 1)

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

    def engine_transcribe(self, audio: np.ndarray, words: bool = False) -> tuple[str, list[tuple[str, float, float]]]:
        eng = self._engine
        if eng is None:
            raise RuntimeError("offline engine is not loaded")
        if words and hasattr(eng, "transcribe_words"):
            return eng.transcribe_words(audio)
        return eng.transcribe(audio), []

    def create_stream(self, source: Source, language: str, on_result: ResultHandler, on_failure: FailureHandler,
                      on_activity: ActivityHandler | None = None, on_gap: GapHandler | None = None, request_id: str | None = None,
                      min_silence_ms: int | None = None) -> LocalStream:
        return LocalStream(self, source, on_result, on_failure, on_activity, request_id, min_silence_ms or DEFAULT_SILENCE_MS, on_gap)
