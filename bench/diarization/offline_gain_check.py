"""Offline (no credits): what the production system-source chain would have sent Gnani.

Applies Vinxa's production LevelNormalizer (imported read-only from backend/app/audio/dsp.py) to the
AMI clip in 100 ms chunks, exactly as WasapiCapture does, then for the utterances Gnani missed in
the 600 ms run reports the loudest 32 ms frame before and after gain against Gnani's documented
start gate (x-min-energy-threshold 0.012 = -38.4 dBFS). Also: clipping after gain, and a local
Silero VAD proxy at threshold 0.6 (current system setting) vs 0.5, on raw and normalised audio.
Writes bench/data/gnani_live/ami_TS3003a_1335_1438.prodgain.wav (git-ignored) for the live test.
"""
from __future__ import annotations

import json
import sys
from pathlib import Path

import numpy as np

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "backend"))
sys.path.insert(0, str(ROOT / "bench" / "diarization"))
from app.audio.dsp import LevelNormalizer  # noqa: E402
import segment  # noqa: E402
from audio import SR, load, save  # noqa: E402
from gnani_coverage import FILLERS, align, words  # noqa: E402

RES = ROOT / "bench" / "results" / "gnani"
DATA = ROOT / "bench" / "data" / "gnani_live"
GATE_DB = 20 * np.log10(0.012)


def prod_gain(x: np.ndarray) -> np.ndarray:
    norm = LevelNormalizer()
    pcm = np.clip(np.round(x * 32768), -32768, 32767).astype(np.float64)
    out = np.empty_like(pcm)
    for i in range(0, len(pcm), 1600):
        out[i:i + 1600] = norm.process(pcm[i:i + 1600])
    return np.clip(np.round(out), -32768, 32767) / 32768.0


def loudest(seg: np.ndarray) -> float:
    if len(seg) < 512:
        return -99.0
    n = len(seg) // 512
    return float(20 * np.log10(np.sqrt(np.mean(seg[: n * 512].reshape(n, 512) ** 2, axis=1)).max() + 1e-9))


def main() -> int:
    name = "ami_TS3003a_1335_1438"
    x = load(DATA / f"{name}.wav")
    y = prod_gain(x).astype(np.float32)
    save(DATA / f"{name}.prodgain.wav", y)
    run = json.loads((RES / "silence_600.json").read_text(encoding="utf-8"))
    clip = run["reference"]["clips"][0]
    a0, a1 = clip["start"], clip["end"]
    utts = sorted((s - a0, e - a0, spk, t) for s, e, spk, t in run["reference"]["words"] if s >= a0 and e <= a1 + 0.01)
    ref_w, owner = [], []
    for k, u in enumerate(utts):
        for w in words(u[3]):
            ref_w.append(w); owner.append(k)
    hyp = [w for r in run["results"] if r["end_s"] <= a1 + 0.5 for w in words(r["text"])]
    m = align(ref_w, hyp)
    rows = []
    for k, (s, e, spk, t) in enumerate(utts):
        content = [i for i, o in enumerate(owner) if o == k and ref_w[i] not in FILLERS]
        if not content:
            continue
        rows.append({"missed": not any(m[i] is not None for i in content), "raw": loudest(x[int(s * SR):int(e * SR)]),
                     "prod": loudest(y[int(s * SR):int(e * SR)]), "s": s, "e": e})
    missed = [r for r in rows if r["missed"]]
    clip_frac = float(np.mean(np.abs(y) >= 0.999))

    def vad_hits(audio, thr):
        ph = segment.vad(audio, threshold=thr, min_silence=0.6)
        return sum(any(min(b, r["e"]) - max(a, r["s"]) > 0.5 * (r["e"] - r["s"]) for a, b in ph) for r in missed)
    rep = {
        "missed_utterances": len(missed),
        "missed_below_gate_raw": sum(r["raw"] < GATE_DB for r in missed),
        "missed_below_gate_after_prod_gain": sum(r["prod"] < GATE_DB for r in missed),
        "missed_median_loudest_raw_dbfs": float(np.median([r["raw"] for r in missed])),
        "missed_median_loudest_prod_dbfs": float(np.median([r["prod"] for r in missed])),
        "found_median_loudest_raw_dbfs": float(np.median([r["raw"] for r in rows if not r["missed"]])),
        "found_median_loudest_prod_dbfs": float(np.median([r["prod"] for r in rows if not r["missed"]])),
        "clipped_sample_fraction_after_gain": clip_frac,
        "peak_after_gain_dbfs": float(20 * np.log10(np.max(np.abs(y)))),
        "local_vad_heard_missed": {f"raw_thr{t}": vad_hits(x, t) for t in (0.6, 0.5)} | {f"prod_thr{t}": vad_hits(y, t) for t in (0.6, 0.5)},
    }
    (RES / "offline_gain_check.json").write_text(json.dumps(rep, indent=1, default=float))
    print(json.dumps(rep, indent=1, default=float))
    return 0


if __name__ == "__main__":
    sys.exit(main())
