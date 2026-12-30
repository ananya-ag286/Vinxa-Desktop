"""Limited evaluation of the BetterFlow Hindi/Hinglish streaming zipformer CTC model (sherpa-onnx, CPU) on the existing
fixtures (Common Voice Hindi CC0, LibriSpeech CC-BY-4.0). Offline: the network is blocked. Run with bench/asr/.venv.
Usage: python bench_indic.py accuracy|latency|streams|silence|langswitch"""
from __future__ import annotations
import json
import re
import sys
import threading
import time
from pathlib import Path

import numpy as np
import psutil

sys.path.insert(0, str(Path(__file__).parent))
from common import SETS, block_network, load_wav, norm, wer_cer, write_json  # noqa: E402

SR = 16000
MODEL = Path(__file__).resolve().parents[1] / "models" / "betterflow-hindi-ctc"
THREADS = 2


def recognizer():
    import sherpa_onnx
    return sherpa_onnx.OnlineRecognizer.from_zipformer2_ctc(tokens=str(MODEL / "tokens.txt"), model=str(MODEL / "encoder.int8.onnx"),
                                                            num_threads=THREADS, sample_rate=SR, feature_dim=80, decoding_method="greedy_search")


def decode_clip(rec, x: np.ndarray, chunk_s=0.1, pace=False):
    """Returns (text, first_partial_audio_s, final_lag_wall_s)."""
    s = rec.create_stream()
    n, first, t_end = int(chunk_s * SR), None, None
    t0 = time.perf_counter()
    for i in range(0, len(x), n):
        s.accept_waveform(SR, x[i:i + n])
        if pace:
            wait = (i + n) / SR - (time.perf_counter() - t0)
            if wait > 0:
                time.sleep(wait)
        while rec.is_ready(s):
            rec.decode_stream(s)
        if first is None and rec.get_result(s).strip():
            first = (i + n) / SR
    t_end = time.perf_counter()
    s.accept_waveform(SR, np.zeros(int(0.6 * SR), dtype=np.float32))
    s.input_finished()
    while rec.is_ready(s):
        rec.decode_stream(s)
    return rec.get_result(s).strip(), first, time.perf_counter() - t_end


def load_set(name, limit=None):
    d = json.loads((SETS / f"{name}.json").read_text(encoding="utf-8"))
    items = d["items"][:limit] if limit else d["items"]
    return d["lang"], items


def accuracy():
    rec = recognizer()
    out = {}
    for name, limit in [("hi_clean", None), ("hi_short", None), ("hi_quiet", None), ("hi_noise10", None), ("hi_phone", None), ("hi_mixed", None), ("en_clean", 25)]:
        lang, items = load_set(name, limit)
        hyps = [decode_clip(rec, load_wav(i["wav"]))[0] for i in items]
        r = wer_cer([i["ref"] for i in items], hyps, "hi" if lang == "hi" else "en")
        if name == "hi_mixed":                      # English words inside Hindi sentences: Latin-script recall
            tot = hit = deva = 0
            for i, h in zip(items, hyps):
                ref_lat = [w.lower() for w in re.findall(r"[A-Za-z]+", i["ref"])]
                hyp_lat = set(w.lower() for w in re.findall(r"[A-Za-z]+", h))
                tot += len(ref_lat)
                hit += sum(1 for w in ref_lat if w in hyp_lat)
            r["latin_words_ref"], r["latin_words_hit"] = tot, hit
        r["examples"] = [(i["ref"], h) for i, h in list(zip(items, hyps))[:3]]
        out[name] = r
        print(name, {k: (round(v, 3) if isinstance(v, float) else v) for k, v in r.items() if k != "examples"}, flush=True)
    write_json("indic_accuracy", out)


def latency():
    rec = recognizer()
    lang, items = load_set("hi_clean", 12)
    firsts, lags = [], []
    for i in items:
        _, first, lag = decode_clip(rec, load_wav(i["wav"]), pace=True)
        if first is not None:
            firsts.append(first)
        lags.append(lag)
    res = {"first_partial_audio_s_p50": float(np.median(firsts)), "final_lag_wall_s_p50": float(np.median(lags)), "final_lag_wall_s_max": float(max(lags)), "n": len(items)}
    print(res)
    write_json("indic_latency", res)


def streams(seconds=60):
    """Two simultaneous real-time streams (microphone and remote), two recognizers, 60 s each."""
    proc = psutil.Process()
    base = proc.memory_info().rss
    recs = [recognizer(), recognizer()]
    loaded = proc.memory_info().rss
    mic, rem = load_wav(SETS / "stream_mic.wav")[:seconds * SR], load_wav(SETS / "stream_remote.wav")[:seconds * SR]
    cpu, rss, stop = [], [], threading.Event()

    def sample():
        proc.cpu_percent(None)
        while not stop.is_set():
            time.sleep(1.0)
            cpu.append(proc.cpu_percent(None))
            rss.append(proc.memory_info().rss)
    threading.Thread(target=sample, daemon=True).start()
    results, lags = [None, None], [[], []]

    def run(k, x):
        s = recs[k].create_stream()
        t0 = time.perf_counter()
        n = int(0.1 * SR)
        for i in range(0, len(x), n):
            s.accept_waveform(SR, x[i:i + n])
            while recs[k].is_ready(s):
                recs[k].decode_stream(s)
            behind = (time.perf_counter() - t0) - (i + n) / SR     # >0 means this stream has fallen behind real time
            lags[k].append(behind)
            wait = -behind
            if wait > 0:
                time.sleep(wait)
        s.input_finished()
        while recs[k].is_ready(s):
            recs[k].decode_stream(s)
        results[k] = recs[k].get_result(s)
    ts = [threading.Thread(target=run, args=(k, x)) for k, x in enumerate((mic, rem))]
    [t.start() for t in ts]
    [t.join() for t in ts]
    stop.set()
    cores = psutil.cpu_count()
    res = {"seconds": seconds, "model_rss_mb_per_recognizer": (loaded - base) / 2 / 1e6, "rss_peak_mb": max(rss) / 1e6,
           "cpu_mean_pct_of_one_core": float(np.mean(cpu)), "cpu_mean_pct_of_machine": float(np.mean(cpu)) / cores, "logical_cores": cores,
           "max_behind_realtime_s": [float(max(l)) for l in lags], "chars": [len(r) for r in results]}
    print(res)
    write_json("indic_streams", res)


def silence():
    rec = recognizer()
    rng = np.random.default_rng(1)
    t = np.arange(60 * SR) / SR
    cases = {"digital_silence_60s": np.zeros(60 * SR, np.float32), "white_noise_-50dB_60s": (rng.standard_normal(60 * SR) * 0.003).astype(np.float32),
             "white_noise_-30dB_60s": (rng.standard_normal(60 * SR) * 0.03).astype(np.float32), "hum_50Hz_60s": (0.05 * np.sin(2 * np.pi * 50 * t)).astype(np.float32)}
    out = {}
    for k, x in cases.items():
        text = decode_clip(rec, x)[0]
        out[k] = {"chars": len(text), "text": text[:80]}
        print(k, out[k], flush=True)
    write_json("indic_silence", out)


def langswitch():
    rec = recognizer()
    d = json.loads((SETS / "langswitch.json").read_text(encoding="utf-8"))["items"][0]
    x = load_wav(d["wav"])
    by = {"en": ([], []), "hi": ([], [])}
    for r in d["refs"]:
        seg = x[int(r["start"] * SR):int(r["end"] * SR)]
        by[r["lang"]][0].append(r["text"])
        by[r["lang"]][1].append(decode_clip(rec, seg)[0])
    out = {lg: wer_cer(refs, hyps, lg) for lg, (refs, hyps) in by.items() if refs}
    for lg, v in out.items():
        print(lg, {k: round(val, 3) for k, val in v.items() if isinstance(val, float)}, v.get("n"))
    write_json("indic_langswitch", out)


if __name__ == "__main__":
    block_network()
    {"accuracy": accuracy, "latency": latency, "streams": streams, "silence": silence, "langswitch": langswitch}[sys.argv[1]]()
