"""Shared helpers for the Phase 2 offline-transcription benchmarks (isolated; never imported by the app).

- Network guard: any socket connection attempt raises, so a run proves inference needs no network.
- Resource monitor: process and system-wide CPU / memory / paging, sampled once a second, with a memory-pressure guard
  that stops an experiment before it can make the desktop unusable. It never touches other processes.
- Text normalisation and WER/CER for English and Hindi.
"""
from __future__ import annotations
import json
import os
import re
import socket
import sys
import threading
import time
import unicodedata
from pathlib import Path

import numpy as np
import psutil

ROOT = Path(__file__).resolve().parents[2]
BENCH = ROOT / "bench"
DATA = BENCH / "data"
MODELS = BENCH / "models"
WHISPER = MODELS / "whisper"
SETS = DATA / "asr_sets"
RESULTS = BENCH / "results" / "asr"
SR = 16000
sys.path.insert(0, str(BENCH / "diarization"))   # reuse the Phase 1.2 benchmark audio helpers (read only)
os.environ.setdefault("HF_HUB_OFFLINE", "1")
if os.environ.get("VINXA_BENCH_NORMAL_PRIORITY") != "1":
    psutil.Process().nice(psutil.BELOW_NORMAL_PRIORITY_CLASS)   # batch runs yield to the desktop; streaming runs set the variable to run like the app


class StopExperiment(RuntimeError):
    """Raised by the resource guard when the machine is under severe memory pressure."""


# ------------------------------------------------------------------ network guard
_net_attempts: list[str] = []


def block_network() -> None:
    """After this call any attempt to open a network connection raises and is counted."""
    def refuse(*a, **k):
        _net_attempts.append(str(a[:2]))
        raise OSError("network blocked by the benchmark guard")
    socket.socket.connect = refuse          # type: ignore[assignment]
    socket.socket.connect_ex = refuse       # type: ignore[assignment]
    socket.getaddrinfo = refuse             # type: ignore[assignment]


def network_attempts() -> int:
    return len(_net_attempts)


# ------------------------------------------------------------------ resources
class Monitor:
    """Samples this process and the whole system every `interval` seconds on a background thread."""

    def __init__(self, interval: float = 1.0, min_available_mb: float = 700.0, strikes: int = 3) -> None:
        self.interval, self.min_available, self.strikes = interval, min_available_mb * 1e6, strikes
        self.proc = psutil.Process()
        self.rows: list[dict] = []
        self.stop_flag = threading.Event()
        self.tripped: str | None = None
        self._t: threading.Thread | None = None
        self.ncpu = psutil.cpu_count(logical=True)

    def __enter__(self) -> "Monitor":
        self.proc.cpu_percent(None)
        psutil.cpu_percent(None)
        self.t0 = time.perf_counter()
        self.rss0 = self.proc.memory_info().rss
        self.avail0 = psutil.virtual_memory().available
        self.swap0 = psutil.swap_memory().used
        self._t = threading.Thread(target=self._run, daemon=True)
        self._t.start()
        return self

    def __exit__(self, *exc) -> None:
        self.stop_flag.set()
        if self._t:
            self._t.join(timeout=3)

    def check(self) -> None:
        if self.tripped:
            raise StopExperiment(self.tripped)

    def _run(self) -> None:
        low = 0
        while not self.stop_flag.wait(self.interval):
            vm, sw = psutil.virtual_memory(), psutil.swap_memory()
            mi = self.proc.memory_info()
            row = {"t": time.perf_counter() - self.t0, "proc_cpu_pct_of_system": self.proc.cpu_percent(None) / self.ncpu,
                   "sys_cpu_pct": psutil.cpu_percent(None), "rss_mb": mi.rss / 1e6, "peak_wset_mb": getattr(mi, "peak_wset", mi.rss) / 1e6,
                   "sys_avail_mb": vm.available / 1e6, "swap_used_mb": sw.used / 1e6, "swap_pct": sw.percent}
            self.rows.append(row)
            low = low + 1 if vm.available < self.min_available else 0
            if low >= self.strikes:
                self.tripped = f"system available memory below {self.min_available / 1e6:.0f} MB for {low} samples"
            if sw.percent > 90 and sw.used - self.swap0 > 2e9:
                self.tripped = f"swap use grew by {(sw.used - self.swap0) / 1e9:.1f} GB"

    def summary(self) -> dict:
        r = self.rows or [{"proc_cpu_pct_of_system": 0, "sys_cpu_pct": 0, "rss_mb": 0, "peak_wset_mb": 0, "sys_avail_mb": 0, "swap_used_mb": 0}]
        col = lambda k: np.array([x[k] for x in r], dtype=float)  # noqa: E731
        return {"samples": len(self.rows), "proc_cpu_pct_of_system_avg": float(col("proc_cpu_pct_of_system").mean()),
                "proc_cpu_pct_of_system_peak": float(col("proc_cpu_pct_of_system").max()),
                "sys_cpu_pct_avg": float(col("sys_cpu_pct").mean()), "sys_cpu_pct_peak": float(col("sys_cpu_pct").max()),
                "rss_start_mb": self.rss0 / 1e6, "rss_peak_mb": float(col("peak_wset_mb").max()),
                "rss_added_peak_mb": float(col("peak_wset_mb").max()) - self.rss0 / 1e6,
                "sys_avail_start_mb": self.avail0 / 1e6, "sys_avail_min_mb": float(col("sys_avail_mb").min()),
                "swap_growth_mb": float(col("swap_used_mb").max()) - self.swap0 / 1e6, "tripped": self.tripped}


# ------------------------------------------------------------------ text and metrics
_PUNCT_EN = re.compile(r"[^\w\s']", re.UNICODE)
_DEV_PUNCT = re.compile(r"[\u0964\u0965.,;:!?\"“”‘’'()\[\]{}<>\-\u2013\u2014/\\|*_~`@#$%^&+=…]")
_ZW = re.compile(r"[\u200b\u200c\u200d\ufeff]")
_DEV_DIGITS = str.maketrans("०१२३४५६७८९", "0123456789")


def norm_en(s: str) -> str:
    s = unicodedata.normalize("NFKC", s).lower().replace("-", " ").replace("’", "'")
    return " ".join(_PUNCT_EN.sub(" ", s).split())


def norm_hi(s: str) -> str:
    s = unicodedata.normalize("NFD", s)          # nukta forms compared as base letter + nukta on both sides
    s = _ZW.sub("", s).translate(_DEV_DIGITS)
    return " ".join(_DEV_PUNCT.sub(" ", s).lower().split())


def norm(s: str, lang: str) -> str:
    return norm_hi(s) if lang.startswith("hi") else norm_en(s)


def wer_cer(refs: list[str], hyps: list[str], lang: str) -> dict:
    import jiwer
    r = [norm(x, lang) for x in refs]
    h = [norm(x, lang) for x in hyps]
    pairs = [(a, b) for a, b in zip(r, h) if a]
    if not pairs:
        return {"n": 0}
    rr, hh = [a for a, _ in pairs], [b for _, b in pairs]
    out = jiwer.process_words(rr, hh)
    cer = jiwer.cer(rr, hh)
    nref = sum(len(a.split()) for a in rr)
    return {"n": len(pairs), "ref_words": nref, "wer": out.wer, "sub": out.substitutions / nref, "del": out.deletions / nref,
            "ins": out.insertions / nref, "cer": cer, "empty_hyp": sum(1 for b in hh if not b)}


def load_wav(path: Path | str) -> np.ndarray:
    import soundfile as sf
    x, sr = sf.read(str(path), dtype="float32", always_2d=False)
    if x.ndim > 1:
        x = x.mean(axis=1)
    if sr != SR:
        from audio import resample
        x = resample(x, sr, SR)
    return x.astype(np.float32)


def save_wav(path: Path | str, x: np.ndarray) -> None:
    import soundfile as sf
    Path(path).parent.mkdir(parents=True, exist_ok=True)
    sf.write(str(path), np.clip(x, -1, 1), SR, subtype="PCM_16")


def write_json(name: str, obj) -> Path:
    RESULTS.mkdir(parents=True, exist_ok=True)
    p = RESULTS / name
    p.write_text(json.dumps(obj, indent=1, ensure_ascii=False), encoding="utf-8")
    return p


# ------------------------------------------------------------------ model
def load_model(size: str, threads: int = 4, workers: int = 1):
    """CPU INT8 model from the pinned local copy; never touches the network."""
    from faster_whisper import WhisperModel
    return WhisperModel(str(WHISPER / size), device="cpu", compute_type="int8", cpu_threads=threads, num_workers=workers,
                        local_files_only=True)


def release(model) -> None:
    import gc
    del model
    gc.collect()
