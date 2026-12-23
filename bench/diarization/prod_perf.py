"""Real-time resource test of the PRODUCTION speaker code (backend/app/speakers) with the real CAM++ model.

    bench\\.venv\\Scripts\\python.exe bench\\diarization\\prod_perf.py prepare 10      (phrases via Silero VAD)
    backend\\.venv\\Scripts\\python.exe bench\\diarization\\prod_perf.py run 10        (real time, 10 min)

AMI meeting audio (public, CC-BY-4.0) after Vinxa's LevelNormalizer is fed in 100 ms chunks at real-time
cadence with the session clock, exactly like the capture path; each phrase is labelled 1.0 s after it
ends (Gnani's measured caption delay). Measures process CPU (as % of one logical core and of the whole
system), RSS, phrase-label wait, stop-time correction, and checks the process opened no files and made
no network connections. Results appended to bench/results/perf.jsonl.
"""
from __future__ import annotations

import json
import sys
import time
from pathlib import Path

import numpy as np

ROOT = Path(__file__).resolve().parents[2]
OUT = ROOT / "bench" / "results"
PH = OUT / "prod_perf_phrases.json"
AUDIO = ROOT / "bench" / "data" / "gnani_live" / "prod_perf_ami.wav"
MODEL = ROOT / "bench" / "models" / "3dspeaker_speech_campplus_sv_zh_en_16k-common_advanced.onnx"


def prepare(minutes: float) -> None:
    sys.path.insert(0, str(ROOT / "bench" / "diarization"))
    sys.path.insert(0, str(ROOT / "backend"))
    import segment
    from app.audio.dsp import LevelNormalizer
    from audio import save
    from scenarios import load_ami
    parts, phrases, off = [], [], 0.0
    while off < minutes * 60:
        for m in ("ES2004a", "TS3003a"):
            s, _ = load_ami(m)
            parts.append(s.audio); phrases += [(a + off, b + off) for a, b in segment.vad(s.audio, min_silence=0.4)]
            off += s.duration
    x = np.concatenate(parts)[: int(minutes * 60 * 16000)]
    norm = LevelNormalizer(); pcm = np.round(x * 32768); y = np.empty_like(pcm)
    for i in range(0, len(pcm), 1600):
        y[i:i + 1600] = norm.process(pcm[i:i + 1600])
    save(AUDIO, (np.clip(y, -32768, 32767) / 32768).astype(np.float32))
    PH.write_text(json.dumps([p for p in phrases if p[1] <= minutes * 60]))
    print(f"prepared {minutes} min, {len(json.loads(PH.read_text()))} phrases")


def run(minutes: float) -> None:
    import wave

    import psutil
    sys.path.insert(0, str(ROOT / "backend"))
    from app.speakers import SpeakerService
    proc = psutil.Process()
    rss0 = proc.memory_info().rss
    t = time.perf_counter()
    svc = SpeakerService(MODEL, True)
    svc.engine()  # verifies SHA-256 + loads
    load_s = time.perf_counter() - t
    rss_loaded = proc.memory_info().rss
    sp = svc.create_session()
    with wave.open(str(AUDIO), "rb") as w:
        pcm = w.readframes(w.getnframes())
    phrases = json.loads(PH.read_text())
    pending = sorted(phrases, key=lambda p: p[1])
    futs, pi = [], 0
    chunk = 3200
    cpu_samples, sys_samples, rss_peak = [], [], rss_loaded
    proc.cpu_percent(None); psutil.cpu_percent(None)
    c0 = proc.cpu_times(); t0 = time.perf_counter(); next_s = t0 + 1
    for i in range(0, len(pcm), chunk):
        now_ms = int((time.perf_counter() - t0) * 1000)
        sp.feed(pcm[i:i + chunk], now_ms)
        audio_s = (i + chunk) / 32000
        while pi < len(pending) and pending[pi][1] + 1.0 <= audio_s:
            s, e = pending[pi]
            futs.append((time.perf_counter(), sp.request_label(f"p{pi}", int(s * 1000), int(e * 1000))))
            pi += 1
        if time.perf_counter() >= next_s:
            cpu_samples.append(proc.cpu_percent(None)); sys_samples.append(psutil.cpu_percent(None))
            rss_peak = max(rss_peak, proc.memory_info().rss); next_s += 1
        d = t0 + (i + chunk) / 32000 - time.perf_counter()
        if d > 0:
            time.sleep(d)
    wall = time.perf_counter() - t0
    c1 = proc.cpu_times()
    waits = []
    for t_req, f in futs:
        f.result(timeout=10)
    waits = sp.stats.label_ms
    t = time.perf_counter(); sp.close(); close_s = time.perf_counter() - t
    t = time.perf_counter(); changes = sp.correct(set()); correct_s = time.perf_counter() - t
    units = sp.unit_count
    sp.release()
    cpu_s = (c1.user - c0.user) + (c1.system - c0.system)
    rec = {"mode": "prod_speakers_realtime", "minutes": minutes, "phrases": len(phrases), "wall_s": wall,
           "model_load_and_verify_s": load_s, "rss_before_mb": rss0 / 1e6, "rss_added_by_model_mb": (rss_loaded - rss0) / 1e6,
           "rss_peak_added_mb": (rss_peak - rss0) / 1e6,
           "cpu_one_core_pct_avg": 100 * cpu_s / wall, "cpu_system_pct_avg": 100 * cpu_s / wall / psutil.cpu_count(),
           "cpu_one_core_pct_p95_1s": float(np.percentile(cpu_samples, 95)), "cpu_one_core_pct_peak_1s": float(np.max(cpu_samples)),
           "label_wait_ms_p50": float(np.percentile(waits, 50)), "label_wait_ms_p95": float(np.percentile(waits, 95)),
           "label_wait_ms_max": float(np.max(waits)), "labels_within_250ms_pct": 100 * float(np.mean(np.array(waits) <= 250)),
           "window_embed_ms_p50": float(np.percentile(sp.stats.embed_ms, 50)), "windows": sp.stats.windows,
           "windows_dropped": sp.stats.windows_dropped, "labels_dropped": sp.stats.labels_dropped,
           "close_s": close_s, "stop_correction_s": correct_s, "units": units, "corrected_labels": len(changes),
           "speakers_live": len({f.result().key for _, f in futs}),
           "open_files": [f.path for f in proc.open_files() if "results" not in f.path and not f.path.lower().endswith((".mui", ".sdb"))],
           "net_connections": len(proc.net_connections()), "at": time.strftime("%Y-%m-%dT%H:%M:%S%z")}
    with (OUT / "perf.jsonl").open("a", encoding="utf-8") as fh:
        fh.write(json.dumps(rec) + "\n")
    print(json.dumps(rec, indent=1))


if __name__ == "__main__":
    (prepare if sys.argv[1] == "prepare" else run)(float(sys.argv[2]))
