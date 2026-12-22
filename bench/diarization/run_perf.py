"""Performance benchmark on this PC.

Modes (each runs in a fresh process so memory numbers are clean):
  load <model>                 model load time and memory
  latency <model>              per-phrase embedding latency by phrase length
  paced <model> <minutes> [--baseline]
                               real-time simulation of the product flow on AMI audio:
                               32 ms frames into a 30 s RAM ring buffer, each phrase labelled
                               1.0 s after it ends (Gnani's measured caption lag), worker thread
                               with a bounded queue; CPU, memory and labelling latency sampled
  cluster60 <model>            stop-time re-clustering time for a 60-minute meeting
Writes JSON lines to bench/results/perf.jsonl.
"""
from __future__ import annotations

import json
import os
import queue
import sys
import threading
import time
from pathlib import Path

import numpy as np
import psutil

ROOT = Path(__file__).resolve().parents[1]
RESULTS = ROOT / "results"
PROC = psutil.Process()
NCPU = psutil.cpu_count(logical=True)


def rss_mb() -> float:
    return PROC.memory_info().rss / 1e6


def emit(rec: dict) -> None:
    RESULTS.mkdir(exist_ok=True)
    rec["at"] = time.strftime("%Y-%m-%dT%H:%M:%S%z")
    with (RESULTS / "perf.jsonl").open("a", encoding="utf-8") as f:
        f.write(json.dumps(rec) + "\n")
    print(json.dumps(rec))


def model_path(model: str) -> str:
    from run_accuracy import MODEL_FILES, MODELS
    return str(MODELS / MODEL_FILES[model])


def mode_load(model: str) -> None:
    import numpy  # noqa: F401  (baseline includes numpy, like the Vinxa backend)
    base = rss_mb()
    t0 = time.perf_counter()
    import sherpa_onnx  # noqa: F401
    t_imp = time.perf_counter() - t0
    after_import = rss_mb()
    from labeler import Embedder
    t1 = time.perf_counter()
    emb = Embedder(model_path(model), threads=1)
    t_load = time.perf_counter() - t1
    after_load = rss_mb()
    x = (np.random.default_rng(0).standard_normal(16000 * 3) * 0.05).astype(np.float32)
    t2 = time.perf_counter(); emb(x); t_first = time.perf_counter() - t2
    emit({"mode": "load", "model": model, "import_s": t_imp, "load_s": t_load, "first_embed_s": t_first,
          "rss_base_mb": base, "rss_after_import_mb": after_import, "rss_after_load_mb": after_load,
          "rss_after_first_mb": rss_mb(), "file_mb": os.path.getsize(model_path(model)) / 1e6})


def mode_latency(model: str) -> None:
    from labeler import Embedder
    from scenarios import Pool
    emb = Embedder(model_path(model), threads=1)
    pool = Pool("librispeech_test", "ls")
    clips = [c for s in pool.speakers()[:20] for c in pool.clips(s)[:5]]
    out = {}
    peak = rss_mb()
    for length in (1.0, 2.0, 4.0, 8.0, 15.0):
        n = int(length * 16000)
        times = []
        for c in clips:
            x = np.tile(c, int(np.ceil(n / len(c))))[:n]
            t = time.perf_counter(); emb(x); times.append(time.perf_counter() - t)
            peak = max(peak, rss_mb())
        out[f"{length:g}s"] = {"p50_ms": float(np.percentile(times, 50) * 1000), "p95_ms": float(np.percentile(times, 95) * 1000),
                               "max_ms": float(np.max(times) * 1000), "n": len(times)}
    emit({"mode": "latency", "model": model, "threads": 1, "by_phrase_length": out, "rss_peak_mb": peak})


def _ami_long(minutes: float) -> tuple[np.ndarray, list[tuple[float, float]]]:
    import segment
    from scenarios import load_ami
    parts, phrases, offset = [], [], 0.0
    while offset < minutes * 60:
        for m in ("ES2004a", "TS3003a"):
            sess, _ = load_ami(m)
            ph = segment.vad(sess.audio)
            parts.append(sess.audio)
            phrases += [(s + offset, e + offset) for s, e in ph]
            offset += sess.duration
            if offset >= minutes * 60:
                break
    audio = np.concatenate(parts)[: int(minutes * 60 * 16000)]
    phrases = [(s, e) for s, e in phrases if e <= minutes * 60]
    return audio, phrases


def mode_paced(model: str, minutes: float, baseline: bool) -> None:
    audio, phrases = _ami_long(minutes)
    from labeler import Params
    p = Params(**json.loads((RESULTS / "accuracy.json").read_text())["params"][f"{model}/phrase"]) if not baseline else Params()
    rss_start = rss_mb()
    if not baseline:
        from labeler import Embedder, OnlineTracker
        emb = Embedder(model_path(model), threads=1)
        tracker = OnlineTracker(p)
    rss_loaded = rss_mb()
    SR, FRAME = 16000, 512
    ring = np.zeros((30 * SR // FRAME) * FRAME, dtype=np.float32)  # the approved <= 30 s RAM buffer
    written = 0  # total samples written
    lock = threading.Lock()
    q: queue.Queue = queue.Queue(maxsize=8)
    lat, embed_ms, dropped, labels = [], [], 0, []
    embs_kept: list[tuple[np.ndarray, float]] = []

    def worker():
        while True:
            item = q.get()
            if item is None:
                return
            s, e, t_req = item
            a, b = int(s * SR), int(e * SR)
            with lock:
                if written - a > len(ring):
                    labels.append(None); continue  # start already overwritten (phrase > ~29 s)
                idx = np.arange(a, b) % len(ring)
                x = ring[idx].copy()
            if baseline or (e - s) < p.min_embed_s:
                lab = None
            else:
                t0 = time.perf_counter()
                v = emb(x)
                embed_ms.append((time.perf_counter() - t0) * 1000)
                lab = tracker.assign(v, e - s)
                embs_kept.append((v, e - s))
            labels.append(lab)
            lat.append((time.perf_counter() - t_req) * 1000)

    th = threading.Thread(target=worker, daemon=True); th.start()
    pending = sorted(phrases, key=lambda x: x[1])
    pi = 0
    samples_cpu, samples_sys, rss_peak = [], [], rss_loaded
    PROC.cpu_percent(None); psutil.cpu_percent(None)
    cpu0 = PROC.cpu_times(); wall0 = time.perf_counter()
    next_sample = wall0 + 1.0
    t_start = time.perf_counter()
    n_frames = len(audio) // FRAME
    for i in range(n_frames):
        target = t_start + (i + 1) * FRAME / SR
        frame = audio[i * FRAME:(i + 1) * FRAME]
        with lock:
            pos = written % len(ring)
            ring[pos:pos + FRAME] = frame  # 30 s ring is a multiple of 512 samples
            written += FRAME
        now_audio = written / SR
        while pi < len(pending) and pending[pi][1] + 1.0 <= now_audio:
            try:
                q.put_nowait((pending[pi][0], pending[pi][1], time.perf_counter()))
            except queue.Full:
                dropped += 1
            pi += 1
        now = time.perf_counter()
        if now >= next_sample:
            samples_cpu.append(PROC.cpu_percent(None))
            samples_sys.append(psutil.cpu_percent(None))
            rss_peak = max(rss_peak, rss_mb())
            next_sample += 1.0
        delay = target - time.perf_counter()
        if delay > 0:
            time.sleep(delay)
    q.put(None); th.join()
    wall = time.perf_counter() - wall0
    cpu1 = PROC.cpu_times()
    cpu_s = (cpu1.user - cpu0.user) + (cpu1.system - cpu0.system)
    rec = {"mode": "paced", "model": "baseline" if baseline else model, "minutes": minutes, "phrases": len(phrases),
           "wall_s": wall, "realtime_drift_s": wall - len(audio) / SR,
           "cpu_single_core_pct_avg": 100 * cpu_s / wall, "cpu_total_system_pct_avg_process": 100 * cpu_s / wall / NCPU,
           "cpu_single_core_pct_peak_1s": float(np.max(samples_cpu)) if samples_cpu else None,
           "cpu_single_core_pct_p95_1s": float(np.percentile(samples_cpu, 95)) if samples_cpu else None,
           "system_total_pct_avg": float(np.mean(samples_sys)), "system_total_pct_peak": float(np.max(samples_sys)),
           "rss_start_mb": rss_start, "rss_loaded_mb": rss_loaded, "rss_peak_mb": rss_peak, "rss_end_mb": rss_mb(),
           "queue_dropped": dropped, "logical_cpus": NCPU}
    if not baseline:
        from labeler import final_relabel
        # stop-time correction on the embeddings kept during the run
        t0 = time.perf_counter()
        E = [v for v, _ in embs_kept]
        final_relabel(E, [d for _, d in embs_kept], p)
        rec.update({"label_latency_ms_p50": float(np.percentile(lat, 50)), "label_latency_ms_p95": float(np.percentile(lat, 95)),
                    "label_latency_ms_max": float(np.max(lat)), "within_250ms_pct": float(np.mean(np.array(lat) <= 250) * 100),
                    "embed_ms_p50": float(np.percentile(embed_ms, 50)), "embed_ms_p95": float(np.percentile(embed_ms, 95)),
                    "stop_correction_s": time.perf_counter() - t0, "embeddings_kept": len(E),
                    "embeddings_mb": len(E) * (E[0].nbytes if E else 0) / 1e6,
                    "unknown_live_pct": 100 * float(np.mean([l is None for l in labels])) if labels else None,
                    "speakers_live": len(tracker.sums)})
        # Privacy check: nothing written by this process except the results file.
        rec["open_files"] = [f.path for f in PROC.open_files() if "results" not in f.path]
        rec["net_connections"] = len(PROC.net_connections())
    emit(rec)


def mode_paced_v2(model: str, minutes: float) -> None:
    """Product flow v2: a worker embeds 1.5 s windows every 1.0 s while speech is present
    (here: inside VAD phrases, standing in for Gnani's speaking state), and a finished phrase
    (1.0 s after its end) is labelled by aggregating its windows."""
    audio, phrases = _ami_long(minutes)
    from labeler import WIN_S, HOP_S, Embedder, OnlineTracker, Params, final_relabel, units_for
    acc = json.loads((RESULTS / "accuracy.json").read_text())
    key = f"{model}/window"
    p = Params(**acc["params"][key]); split_tau = acc["split_tau"][key]
    rss_start = rss_mb()
    emb = Embedder(model_path(model), threads=1)
    tracker = OnlineTracker(p)
    rss_loaded = rss_mb()
    SR, FRAME = 16000, 512
    ring = np.zeros((30 * SR // FRAME) * FRAME, dtype=np.float32)  # <= 30 s, RAM only
    written = 0
    lock = threading.Lock()
    q: queue.Queue = queue.Queue(maxsize=32)
    windows: list[tuple[float, float, np.ndarray]] = []  # (start, end, embedding), RAM only
    lat, win_ms, dropped, units_kept = [], [], 0, []

    def take(a_s: float, b_s: float) -> np.ndarray | None:
        a, b = int(a_s * SR), int(b_s * SR)
        with lock:
            if written - a > len(ring) or b > written:
                return None
            return ring[np.arange(a, b) % len(ring)].copy()

    def worker():
        while True:
            item = q.get()
            if item is None:
                return
            kind = item[0]
            if kind == "win":
                _, a, b = item
                x = take(a, b)
                if x is not None:
                    t0 = time.perf_counter(); v = emb(x); win_ms.append((time.perf_counter() - t0) * 1000)
                    windows.append((a, b, v))
            else:
                _, s, e, t_req = item
                inside = [(b, v) for a, b, v in windows if a >= s - 0.05 and b <= e + 0.05]
                W = [v for _, v in inside]
                last_end = max((b for b, _ in inside), default=None)
                if e - s >= p.min_embed_s and (last_end is None or e - last_end > 0.25):
                    x = take(max(s, e - WIN_S), e)  # tail window not yet computed
                    if x is not None:
                        W.append(emb(x))
                us = units_for(np.stack(W), e - s, split_tau) if W else []
                for u, d in us:
                    tracker.assign(u, d); units_kept.append((u, d))
                lat.append((time.perf_counter() - t_req) * 1000)
                # windows older than the ring buffer are no longer needed for live labelling
                cutoff = written / SR - 30
                while windows and windows[0][1] < cutoff:
                    windows.pop(0)

    th = threading.Thread(target=worker, daemon=True); th.start()
    ends = sorted(phrases, key=lambda x: x[1])
    pi = 0
    next_win = 0.0
    samples_cpu, samples_sys, rss_peak = [], [], rss_loaded
    PROC.cpu_percent(None); psutil.cpu_percent(None)
    cpu0 = PROC.cpu_times(); wall0 = time.perf_counter(); next_sample = wall0 + 1.0
    in_speech = lambda a, b: any(s <= a + 0.75 and e >= b - 0.75 for s, e in phrases if s < b and e > a)
    for i in range(len(audio) // FRAME):
        target = wall0 + (i + 1) * FRAME / SR
        with lock:
            pos = written % len(ring)
            ring[pos:pos + FRAME] = audio[i * FRAME:(i + 1) * FRAME]
            written += FRAME
        now_a = written / SR
        while now_a >= next_win + WIN_S:
            if in_speech(next_win, next_win + WIN_S):
                try: q.put_nowait(("win", next_win, next_win + WIN_S))
                except queue.Full: dropped += 1
            next_win += HOP_S
        while pi < len(ends) and ends[pi][1] + 1.0 <= now_a:
            try: q.put_nowait(("phrase", ends[pi][0], ends[pi][1], time.perf_counter()))
            except queue.Full: dropped += 1
            pi += 1
        if time.perf_counter() >= next_sample:
            samples_cpu.append(PROC.cpu_percent(None)); samples_sys.append(psutil.cpu_percent(None))
            rss_peak = max(rss_peak, rss_mb()); next_sample += 1.0
        d = target - time.perf_counter()
        if d > 0:
            time.sleep(d)
    q.put(None); th.join()
    wall = time.perf_counter() - wall0
    cpu1 = PROC.cpu_times(); cpu_s = (cpu1.user - cpu0.user) + (cpu1.system - cpu0.system)
    t0 = time.perf_counter()
    final_relabel([u for u, _ in units_kept], [d for _, d in units_kept], p)
    rec = {"mode": "paced_v2", "model": model, "minutes": minutes, "phrases": len(phrases), "wall_s": wall,
           "realtime_drift_s": wall - len(audio) / SR,
           "cpu_single_core_pct_avg": 100 * cpu_s / wall, "cpu_total_system_pct_avg_process": 100 * cpu_s / wall / NCPU,
           "cpu_single_core_pct_peak_1s": float(np.max(samples_cpu)), "cpu_single_core_pct_p95_1s": float(np.percentile(samples_cpu, 95)),
           "system_total_pct_avg": float(np.mean(samples_sys)), "system_total_pct_peak": float(np.max(samples_sys)),
           "rss_start_mb": rss_start, "rss_loaded_mb": rss_loaded, "rss_peak_mb": rss_peak, "rss_end_mb": rss_mb(),
           "queue_dropped": dropped, "logical_cpus": NCPU,
           "label_latency_ms_p50": float(np.percentile(lat, 50)), "label_latency_ms_p95": float(np.percentile(lat, 95)),
           "label_latency_ms_max": float(np.max(lat)), "within_250ms_pct": float(np.mean(np.array(lat) <= 250) * 100),
           "window_embed_ms_p50": float(np.percentile(win_ms, 50)), "window_embed_ms_p95": float(np.percentile(win_ms, 95)),
           "windows_embedded": len(win_ms), "units_kept": len(units_kept),
           "unit_embeddings_mb": len(units_kept) * 192 * 4 / 1e6,
           "stop_correction_s": time.perf_counter() - t0, "speakers_live": len(tracker.sums),
           "open_files": [f.path for f in PROC.open_files() if "results" not in f.path],
           "net_connections": len(PROC.net_connections())}
    emit(rec)


def mode_cluster60(model: str) -> None:
    import segment
    from labeler import Embedder, Params, final_relabel
    from scenarios import load_ami
    emb = Embedder(model_path(model), threads=2)
    E, D = [], []
    total_s = 0.0
    for m in ("ES2004a", "TS3003a"):
        sess, _ = load_ami(m)
        for s, e in segment.vad(sess.audio):
            if e - s >= 0.5:
                E.append(emb(sess.audio[int(s * 16000):int(e * 16000)])); D.append(e - s)
        total_s += sess.duration
    rate = len(E) / total_s
    n60 = int(rate * 3600)
    rng = np.random.default_rng(0)
    idx = rng.integers(len(E), size=n60)
    E60 = [E[i] + rng.normal(0, 0.01, E[i].shape).astype(np.float32) for i in idx]
    E60 = [v / np.linalg.norm(v) for v in E60]
    D60 = [D[i] for i in idx]
    p = Params(**json.loads((RESULTS / "accuracy.json").read_text())["params"][f"{model}/window"])
    t0 = time.perf_counter(); rss0 = rss_mb()
    final_relabel(E60, D60, p)
    emit({"mode": "cluster60", "model": model, "phrases_per_hour": n60, "measured_on_minutes": total_s / 60,
          "stop_correction_s": time.perf_counter() - t0, "rss_delta_mb": rss_mb() - rss0,
          "embeddings_mb_per_hour": n60 * E60[0].nbytes / 1e6})


if __name__ == "__main__":
    mode = sys.argv[1]
    if mode == "load":
        mode_load(sys.argv[2])
    elif mode == "latency":
        mode_latency(sys.argv[2])
    elif mode == "paced":
        mode_paced(sys.argv[2], float(sys.argv[3]), "--baseline" in sys.argv)
    elif mode == "paced_v2":
        mode_paced_v2(sys.argv[2], float(sys.argv[3]))
    elif mode == "cluster60":
        mode_cluster60(sys.argv[2])
    else:
        raise SystemExit(__doc__)
