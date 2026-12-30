"""Session-scoped speaker separation for the remote (system) audio stream.

Threading: `feed()` and `request_label()` are called on the asyncio loop and only copy into a
bounded ring buffer or put a job on a bounded queue; all embedding work runs on one daemon worker
thread. Nothing blocks the loop, the capture callback or the STT sender.

Timeline: the ring buffer is indexed by the session clock (sample 0 = session start). Each captured
chunk is written at its arrival time, so gaps (silent loopback, pause, device restart) become
zeros, the same way the Gnani sender pads silence. Gnani phrase times (session ms) therefore index
the same audio.

Privacy: the ring buffer holds at most `buffer_s` (30 s) of 16 kHz audio and is overwritten
continuously. Window and phrase embeddings stay in RAM for this session only. `close()` releases the
buffer and every embedding. Nothing is written to disk, logs, the database or the network.
"""
from __future__ import annotations

import logging
import queue
import threading
import time
from concurrent.futures import Future
from dataclasses import dataclass, field, replace
from pathlib import Path
from typing import Callable

import numpy as np

from .engine import EngineUnavailable, SpeakerEngine, load_campplus_engine
from .labeler import LabelParams, OnlineTracker, refine, units_for

log = logging.getLogger("vinxa.speakers")

SR = 16000
BUFFER_S = 30.0
WINDOW_S = 1.5
HOP_S = 1.0
WINDOW_GATE_RMS = 10 ** (-55 / 20)   # windows quieter than -55 dBFS (silence) are not embedded
ALIGN_SLACK_S = 0.25                 # arrival-time jitter tolerated before zero-filling a gap
QUEUE_MAX = 64
MAX_WINDOWS = 120                    # about 2 minutes of speech windows kept for live labelling
MAX_UNITS = 20000                    # about 15 MB of 192-d units; far beyond a 15-hour meeting
UNKNOWN_KEY, UNKNOWN_LABEL = "unknown", "Unknown Speaker"
FALLBACK_KEY, FALLBACK_LABEL = "remote", "Remote"
PENDING_KEY = "pending"


def remote_key(n: int) -> str:
    return f"remote-{n}"


def remote_label(n: int) -> str:
    return f"Remote {n}"


SPLIT_MIN_WINDOWS = 2          # consistent windows required on each side of a change
SPLIT_MARGIN = 0.05            # a window only counts when it is clearly closer to one of the two voices


@dataclass(frozen=True)
class SplitPlan:
    """Reliable evidence that one phrase holds exactly one change of voice (experimental word-level attribution)."""
    switch_ms: int                 # estimated session time of the change (the caller snaps it to a word boundary)
    first_key: str
    first_label: str
    second_key: str
    second_label: str
    first_unit: int = 0            # which of the phrase's two units (largest first) is spoken first


@dataclass(frozen=True)
class LabelResult:
    key: str
    label: str
    speaker_change: bool = False   # the phrase's audio clearly holds two voices (text is not split)
    failed: bool = False           # speaker processing is unavailable: caller shows the plain label
    split: "SplitPlan | None" = None   # only when word-level split is enabled and the evidence is reliable


@dataclass
class _Unit:
    emb: np.ndarray
    dur: float
    segment_id: str
    first: bool                    # the larger unit of its phrase (decides the phrase label)
    cluster: int | None
    side: int | None = None        # word-level split only: 0 = first part of the phrase, 1 = second part


@dataclass
class _Stats:
    windows: int = 0
    windows_dropped: int = 0
    labels: int = 0
    labels_dropped: int = 0
    embed_ms: list = field(default_factory=list)
    label_ms: list = field(default_factory=list)


class SessionSpeakers:
    def __init__(self, engine: SpeakerEngine, params: LabelParams | None = None, buffer_s: float = BUFFER_S,
                 on_labelled: Callable[[str, LabelResult], None] | None = None) -> None:
        self.engine = engine
        self.p = params or LabelParams()
        self._cap = int(min(buffer_s, BUFFER_S) * SR)
        self._ring: np.ndarray | None = np.zeros(self._cap, dtype=np.int16)
        self._written = 0                  # absolute session sample index of the next write
        self._next_win = 0                 # absolute start of the next window to schedule
        self._lock = threading.Lock()
        self._jobs: queue.Queue = queue.Queue(maxsize=QUEUE_MAX)
        self._windows: list[tuple[int, int, np.ndarray]] = []   # worker thread only
        self._split_pairs: dict[str, str] = {}   # first-part segment id -> second-part segment id (applied word-level splits)
        self._units: list[_Unit] = []                           # worker thread only (until close)
        self._tracker = OnlineTracker(self.p)
        self._numbers: dict[int, int] = {}   # live cluster -> visible speaker number
        self._first_ms: dict[str, int] = {}  # speaker key -> first phrase start
        self.failed = False
        self.closed = False
        self.word_split = False            # experimental; set by the orchestrator for offline sessions that enabled it
        self.stats = _Stats()
        self.on_labelled = on_labelled
        self._worker = threading.Thread(target=self._run, name="vinxa-speakers", daemon=True)
        self._worker.start()

    # ------------------------------------------------------------------ loop-thread API (non-blocking)
    def feed(self, pcm: bytes, at_ms: int) -> None:
        """Append one captured chunk (16 kHz mono PCM16) that arrived at session time `at_ms`."""
        if self.closed or self.failed or not pcm:
            return
        x = np.frombuffer(pcm, dtype="<i2")
        start = int(at_ms * SR / 1000)
        with self._lock:
            ring = self._ring
            if ring is None:
                return
            if start > self._written + int(ALIGN_SLACK_S * SR):
                self._zero_to(start)
            self._write(x)
            written = self._written
        while written - self._next_win >= int(WINDOW_S * SR):
            a = self._next_win
            self._next_win += int(HOP_S * SR)
            self._put(("win", a, a + int(WINDOW_S * SR)), window=True)

    def register_split(self, first_id: str, second_id: str) -> None:
        """A phrase was actually cut in two: stop-time correction then labels each part from its own voice evidence."""
        self._split_pairs[first_id] = second_id

    def request_label(self, segment_id: str, start_ms: int, end_ms: int) -> Future:
        fut: Future = Future()
        if self.closed or self.failed:
            fut.set_result(LabelResult(FALLBACK_KEY, FALLBACK_LABEL, failed=True))
            return fut
        if not self._put(("label", segment_id, start_ms, end_ms, fut, time.perf_counter()), window=False):
            fut.set_result(LabelResult(UNKNOWN_KEY, UNKNOWN_LABEL))
        return fut

    # ------------------------------------------------------------------ ring buffer (lock held)
    def _write(self, x: np.ndarray) -> None:
        ring = self._ring
        assert ring is not None
        n = len(x)
        if n >= self._cap:  # keep only the newest buffer-length of a very long chunk
            skip = n - self._cap
            self._written += skip
            x = x[skip:]
        pos = self._written % self._cap
        first = min(len(x), self._cap - pos)
        ring[pos:pos + first] = x[:first]
        if first < len(x):
            ring[: len(x) - first] = x[first:]
        self._written += len(x)

    def _zero_to(self, target: int) -> None:
        gap = target - self._written
        if gap >= self._cap:
            self._ring[:] = 0  # type: ignore[index]
            self._written = target
            self._next_win = max(self._next_win, target)
            return
        self._write(np.zeros(gap, dtype=np.int16))
        self._next_win = max(self._next_win, target - int(HOP_S * SR))

    def clear_audio(self) -> None:
        """Zero the buffered audio (on pause). Positions and session embeddings are kept so speaker IDs
        stay stable after resume."""
        with self._lock:
            if self._ring is not None:
                self._ring[:] = 0

    def _read(self, a: int, b: int) -> np.ndarray | None:
        """Copy absolute samples [a, b) if still in the buffer (float32 in [-1, 1])."""
        with self._lock:
            ring = self._ring
            if ring is None or b > self._written or a < self._written - self._cap or b <= a:
                return None
            idx = np.arange(a, b) % self._cap
            return ring[idx].astype(np.float32) / 32768.0

    def _put(self, job: tuple, window: bool) -> bool:
        try:
            self._jobs.put_nowait(job)
            return True
        except queue.Full:
            if window:
                self.stats.windows_dropped += 1
            else:
                self.stats.labels_dropped += 1
            return False

    # ------------------------------------------------------------------ worker thread
    def _run(self) -> None:
        while True:
            job = self._jobs.get()
            if job is None:
                return
            try:
                if self.failed:
                    if job[0] == "label":
                        job[4].set_result(LabelResult(FALLBACK_KEY, FALLBACK_LABEL, failed=True))
                    continue
                if job[0] == "win":
                    self._do_window(job[1], job[2])
                else:
                    self._do_label(*job[1:])
            except EngineUnavailable as exc:
                self._fail(job, str(exc))
            except Exception:  # never let speaker processing break recording
                log.exception("speaker processing failed")
                self._fail(job, "Speaker separation stopped working.")

    def _fail(self, job: tuple, message: str) -> None:
        self.failed = True
        self.fail_message = message
        if job[0] == "label" and not job[4].done():
            job[4].set_result(LabelResult(FALLBACK_KEY, FALLBACK_LABEL, failed=True))

    def _embed(self, x: np.ndarray) -> np.ndarray:
        t = time.perf_counter()
        v = self.engine.embed(x)
        if len(self.stats.embed_ms) < 5000:
            self.stats.embed_ms.append((time.perf_counter() - t) * 1000)
        return v

    def _do_window(self, a: int, b: int) -> None:
        x = self._read(a, b)
        if x is None or float(np.sqrt(np.mean(x * x))) < WINDOW_GATE_RMS:
            return
        self._windows.append((a, b, self._embed(x)))
        self.stats.windows += 1
        if len(self._windows) > MAX_WINDOWS:
            del self._windows[: len(self._windows) - MAX_WINDOWS]

    def _do_label(self, segment_id: str, start_ms: int, end_ms: int, fut: Future, t_req: float) -> None:
        s, e = int(start_ms * SR / 1000), int(end_ms * SR / 1000)
        dur = (e - s) / SR
        tol = int(0.05 * SR)
        W = [v for a, b, v in self._windows if a >= s - tol and b <= e + tol]
        times = [(a, b) for a, b, v in self._windows if a >= s - tol and b <= e + tol]
        last_end = max((b for a, b, _ in self._windows if a >= s - tol and b <= e + tol), default=None)
        if dur >= self.p.min_embed_s and (last_end is None or e - last_end > int(0.25 * SR)):
            x = self._read(max(s, e - int(WINDOW_S * SR)), e)  # tail not covered by a window yet
            if x is not None and len(x) >= int(self.p.min_embed_s * SR):
                W.append(self._embed(x))
        units = units_for(np.stack(W), dur, self.p.split_tau) if (W and dur >= self.p.min_embed_s) else []
        label: int | None = None
        clusters: list[int | None] = []
        for k, (emb, d) in enumerate(units):
            c = self._tracker.assign(emb, d)
            clusters.append(c)
            if len(self._units) < MAX_UNITS:
                self._units.append(_Unit(emb, d, segment_id, first=(k == 0), cluster=c))
            if label is None:
                label = c
        res = self._result(label, len(units) > 1, start_ms)
        if self.word_split and len(units) == 2 and len(times) >= 2 * SPLIT_MIN_WINDOWS:   # a tail embedding (no time) is not used
            plan = self._split_plan(np.stack(W[:len(times)]), times, units, clusters, start_ms)
            if plan is not None:
                res = replace(res, split=plan)
                for u in self._units[-2:]:
                    if u.segment_id == segment_id:
                        u.side = 0 if u.first == (plan.first_unit == 0) else 1
        self.stats.labels += 1
        if len(self.stats.label_ms) < 5000:
            self.stats.label_ms.append((time.perf_counter() - t_req) * 1000)
        fut.set_result(res)

    def _split_plan(self, W: np.ndarray, times: list[tuple[int, int]], units: list, clusters: list[int | None],
                    start_ms: int) -> "SplitPlan | None":
        """One change of voice, or None. Only a clean A...A B...B window sequence counts (at most one stray window,
        at least SPLIT_MIN_WINDOWS on each side); anything else keeps the phrase-level "mixed" flag."""
        if clusters[0] is None or clusters[1] is None or clusters[0] == clusters[1]:
            return None
        s0 = W @ units[0][0]
        s1 = W @ units[1][0]
        lab = [(-1 if abs(a - b) < SPLIT_MARGIN else (0 if a > b else 1)) for a, b in zip(s0, s1)]
        n = len(lab)
        best: tuple[int, int, int] | None = None   # (mismatches, k, first_unit)
        for first in (0, 1):
            for k in range(SPLIT_MIN_WINDOWS, n - SPLIT_MIN_WINDOWS + 1):
                bad = sum(1 for j in range(n) if lab[j] != (first if j < k else 1 - first))
                if best is None or bad < best[0]:
                    best = (bad, k, first)
        if best is None or best[0] > 1:
            return None
        _, k, first = best
        left = [x for x in lab[:k] if x >= 0]
        right = [x for x in lab[k:] if x >= 0]
        if left.count(first) < SPLIT_MIN_WINDOWS or right.count(1 - first) < SPLIT_MIN_WINDOWS:
            return None
        a_prev, b_prev = times[k - 1]
        a_next, b_next = times[k]
        switch_ms = int(((a_prev + b_prev) / 2 + (a_next + b_next) / 2) / 2 * 1000 / SR)
        first_res = self._result(clusters[first], False, start_ms)
        second_res = self._result(clusters[1 - first], False, start_ms)
        if first_res.key == second_res.key:
            return None
        return SplitPlan(switch_ms, first_res.key, first_res.label, second_res.key, second_res.label, first)

    def _result(self, cluster: int | None, change: bool, start_ms: int) -> LabelResult:
        if cluster is None:
            return LabelResult(UNKNOWN_KEY, UNKNOWN_LABEL, speaker_change=change)
        n = self._numbers.get(cluster)
        if n is None:
            n = len(self._numbers) + 1
            self._numbers[cluster] = n
        key = remote_key(n)
        self._first_ms.setdefault(key, start_ms)
        return LabelResult(key, remote_label(n), speaker_change=change)

    # ------------------------------------------------------------------ stop
    def close(self, timeout_s: float = 3.0) -> None:
        """Finish queued work (bounded), stop the worker and release the audio buffer."""
        if self.closed:
            return
        self.closed = True
        try:
            self._jobs.put(None, timeout=timeout_s)
        except queue.Full:
            self.failed = True
        self._worker.join(timeout_s)
        if self._worker.is_alive():
            self.failed = True  # still busy: give up on correction; the thread exits on the sentinel
        while True:  # resolve anything left so no caller waits forever
            try:
                job = self._jobs.get_nowait()
            except queue.Empty:
                break
            if job and job[0] == "label" and not job[4].done():
                job[4].set_result(LabelResult(FALLBACK_KEY, FALLBACK_LABEL, failed=True))
        with self._lock:
            if self._ring is not None:
                self._ring[:] = 0
            self._ring = None
        self._windows = []

    def correct(self, locked_segment_ids: set[str] | None = None) -> dict[str, LabelResult]:
        """Stop-time correction (after close()). Returns new labels per segment id.

        Final speakers are mapped onto the live speaker keys by shared speech time, so speaker IDs
        (and any confirmed names attached to them) stay stable; only genuinely new speakers get new
        numbers. Segments in `locked_segment_ids` (user assignments) are never changed.
        """
        if not self.closed or self.failed or not self._units:
            return {}
        locked = locked_segment_ids or set()
        units = self._units
        live = [u.cluster for u in units]
        final = refine([(u.emb, u.dur) for u in units], live, self.p, [self._target(u) in locked for u in units])
        # map final clusters -> live visible numbers by shared duration (greedy one-to-one)
        share: dict[tuple[int, int], float] = {}
        for u, f in zip(units, final):
            if f is not None and u.cluster is not None and u.cluster in self._numbers:
                share[(f, self._numbers[u.cluster])] = share.get((f, self._numbers[u.cluster]), 0.0) + u.dur
        mapping: dict[int, int] = {}
        used: set[int] = set()
        for (f, n), _ in sorted(share.items(), key=lambda kv: -kv[1]):
            if f not in mapping and n not in used:
                mapping[f] = n; used.add(n)
        next_n = max(self._numbers.values(), default=0) + 1
        for f in sorted({f for f in final if f is not None}):
            if f not in mapping:
                mapping[f] = next_n; next_n += 1
        # Phrase label = the first unit (largest first) that has a final speaker, as benchmarked.
        out: dict[str, LabelResult] = {}
        change: dict[str, bool] = {}
        chosen: dict[str, int | None] = {}
        for u, f in zip(units, final):
            target = self._target(u)
            change[target] = False if u.side is not None and u.segment_id in self._split_pairs else change.get(target, False) or not u.first
            if chosen.get(target) is None:
                chosen[target] = f
        for seg_id, f in chosen.items():
            if seg_id in locked:
                continue
            if f is None:
                out[seg_id] = LabelResult(UNKNOWN_KEY, UNKNOWN_LABEL, speaker_change=change[seg_id])
            else:
                n = mapping[f]
                out[seg_id] = LabelResult(remote_key(n), remote_label(n), speaker_change=change[seg_id])
        return out

    def _target(self, u: _Unit) -> str:
        """The stored line a unit belongs to: the second part of an applied split has its own segment id."""
        if u.side == 1 and u.segment_id in self._split_pairs:
            return self._split_pairs[u.segment_id]
        return u.segment_id

    def release(self) -> None:
        """Drop every embedding (call after correct())."""
        self._units = []
        self._tracker.clear()
        self._numbers.clear()

    @property
    def unit_count(self) -> int:
        return len(self._units)


class SpeakerService:
    """Availability and engine lifecycle for experimental speaker separation.

    The feature is *available* only when (1) this build includes it (`experimental`), (2) the optional
    sherpa-onnx component is importable and (3) the approved model file is installed and verified.
    Being available never starts anything by itself: a session also needs the saved user setting and
    that session's own consent receipt (checked by the orchestrator).
    """

    def __init__(self, model_path: Path | None = None, experimental: bool = True,
                 engine_factory: Callable[[], SpeakerEngine] | None = None, manager=None,
                 dependency_check: Callable[[], bool] | None = None) -> None:
        self.manager = manager
        self.model_path = model_path if model_path is not None else (manager.path if manager else None)
        self.experimental = experimental
        self._injected = engine_factory is not None  # tests: fake engine, no component or model needed
        self._factory = engine_factory or (lambda: load_campplus_engine(self.model_path))
        self._dependency_check = dependency_check
        self._engine: SpeakerEngine | None = None
        self._lock = threading.Lock()
        self.last_error: str | None = None

    # ---- availability (cheap; safe to call from the event loop)
    @property
    def dependency_installed(self) -> bool:
        if self._dependency_check is not None:
            return bool(self._dependency_check())
        if self._injected:
            return True
        import importlib.util
        return importlib.util.find_spec("sherpa_onnx") is not None

    @property
    def model_installed(self) -> bool:
        if self.manager is not None:
            return self.manager.verified()  # size + SHA-256 of the file the user downloaded
        if self._injected:
            return True
        return self.model_path is not None and self.model_path.is_file()

    def unavailable(self) -> tuple[str, str] | None:
        """(error code, user-facing message) if the feature cannot be used right now, else None."""
        if not self.experimental:
            return "SPEAKERS_UNAVAILABLE", "Speaker identification is not available in this version."
        if not self.dependency_installed:
            return "SPEAKER_DEPENDENCY_MISSING", ("The speaker component (sherpa-onnx) is not installed in this copy of Vinxa. "
                                                  "Normal recording is not affected.")
        if not self.model_installed:
            return "SPEAKER_MODEL_MISSING", "Download the speaker model in Settings first."
        return None

    @property
    def available(self) -> bool:
        return self.unavailable() is None

    # ---- engine
    def engine(self) -> SpeakerEngine:
        """Blocking (first call loads and verifies the model): call off the event loop."""
        with self._lock:
            if self._engine is None:
                try:
                    self._engine = self._factory()
                    self.last_error = None
                except EngineUnavailable as exc:
                    self.last_error = str(exc)
                    raise
            return self._engine

    def reset_engine(self) -> None:
        """Drop the loaded engine (before the model file is removed)."""
        with self._lock:
            self._engine = None

    def create_session(self, on_labelled: Callable[[str, LabelResult], None] | None = None) -> SessionSpeakers:
        return SessionSpeakers(self.engine(), on_labelled=on_labelled)
