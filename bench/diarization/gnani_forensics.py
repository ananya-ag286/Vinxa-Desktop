"""Further offline forensics on the live Gnani runs (no network, no credits).

- Empty transcripts: speech_start ("speaking") followed by "idle" with no transcript between them.
  The adapter drops empty-text transcripts, so these are utterances Gnani detected but returned
  no text for.
- Missed AMI utterances (no content word recovered): duration, overlap with other speakers,
  loudest-frame level, filler-only.
- Product preprocessing check: runs the clip through Vinxa's LevelNormalizer (the system-source
  gain used in production) in 100 ms chunks, to see whether production would have changed the
  level Gnani received in the experiment (which fed audio straight into the adapter).
- Delivery check: bytes sent vs audio length, connection count (request ids), failures.
"""
from __future__ import annotations

import json
import sys
from pathlib import Path

import numpy as np

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "bench" / "diarization"))
from audio import SR, load  # noqa: E402
from gnani_coverage import FILLERS, align, words  # noqa: E402

RES = ROOT / "bench" / "results" / "gnani"
DATA = ROOT / "bench" / "data" / "gnani_live"


def level_normalizer_gains(x: np.ndarray) -> list[float]:
    """Re-implementation check: import the production class from the backend source tree."""
    sys.path.insert(0, str(ROOT / "backend"))
    from app.audio.dsp import LevelNormalizer  # pure numpy, no I/O
    norm = LevelNormalizer()
    pcm = np.clip(x * 32768, -32768, 32767).astype(np.int16).astype(np.float64)
    gains = []
    for i in range(0, len(pcm), 1600):
        norm.process(pcm[i:i + 1600])
        gains.append(norm.gain_db)
    return gains


def main() -> int:
    out = {}
    for path in sorted(RES.glob("silence_*.json")):
        run = json.loads(path.read_text(encoding="utf-8"))
        clip_en, clip_hi = run["reference"]["clips"]
        act = run["activity"]
        res = run["results"]
        empties = []
        for k in range(len(act) - 1):
            t0, a = act[k]
            if a == "speaking":
                t1 = next((t for t, b in act[k + 1:] if b == "idle"), None)
                if t1 is not None and not any(t0 - 0.05 <= r["received_s"] <= t1 + 0.05 for r in res):
                    empties.append(round(t0, 2))
        # missed utterances in the AMI part
        a0, a1 = clip_en["start"], clip_en["end"]
        utts = sorted((s - a0, e - a0, spk, t) for s, e, spk, t in run["reference"]["words"] if s >= a0 and e <= a1 + 0.01)
        turns = [(s - a0, e - a0, spk) for s, e, spk in run["reference"]["turns"] if s >= a0 and e <= a1 + 0.01]
        x = load(DATA / f"{clip_en['name']}.wav")
        ref_w, owner = [], []
        for k, (s, e, spk, t) in enumerate(utts):
            for w in words(t):
                ref_w.append(w); owner.append(k)
        hyp = [w for r in res if r["end_s"] <= a1 + 0.5 for w in words(r["text"])]
        m = align(ref_w, hyp)
        missed, found = [], []
        for k, (s, e, spk, t) in enumerate(utts):
            idx = [i for i, o in enumerate(owner) if o == k]
            content = [i for i in idx if ref_w[i] not in FILLERS]
            if not content:
                continue
            hit = any(m[i] is not None for i in content)
            seg = x[int(s * SR):int(e * SR)]
            n = max(1, len(seg) // 512)
            loud = float(20 * np.log10(np.sqrt(np.mean(seg[: n * 512].reshape(n, 512) ** 2, axis=1)).max() + 1e-9)) if len(seg) >= 512 else -99.0
            ov = sum(max(0.0, min(e, e2) - max(s, s2)) for s2, e2, spk2 in turns if spk2 != spk) / max(e - s, 1e-6)
            row = {"dur": e - s, "words": len(content), "loudest_dbfs": loud, "overlap_frac": min(ov, 1.0), "text": t[:60]}
            (found if hit else missed).append(row)

        def stats(rows):
            if not rows:
                return {}
            return {"n": len(rows), "median_dur_s": float(np.median([r["dur"] for r in rows])),
                    "short_lt_1s": sum(r["dur"] < 1.0 for r in rows), "median_words": float(np.median([r["words"] for r in rows])),
                    "median_loudest_dbfs": float(np.median([r["loudest_dbfs"] for r in rows])),
                    "below_minus38": sum(r["loudest_dbfs"] < -38.4 for r in rows),
                    "mostly_overlapped": sum(r["overlap_frac"] > 0.5 for r in rows)}
        out[path.stem] = {"sent_s": run["sent_s"], "audio_s": run["audio_s"], "failures": run["failures"],
                          "speech_starts": sum(a == "speaking" for _, a in act), "transcripts": len(res),
                          "empty_transcripts_at_s": empties, "missed": stats(missed), "found": stats(found),
                          "missed_examples": [r for r in sorted(missed, key=lambda r: -r["words"])[:8]]}
        v = out[path.stem]
        print(f"{path.stem}: sent {v['sent_s']:.2f} s of {v['audio_s']:.2f} s audio, failures {len(v['failures'])}, "
              f"speech_start {v['speech_starts']}, transcripts {v['transcripts']}, empty {len(empties)} at {empties}")
        print(f"   missed utterances {v['missed']}")
        print(f"   found  utterances {v['found']}")
    x = load(DATA / "ami_TS3003a_1335_1438.wav")
    g = level_normalizer_gains(x)
    peak = float(20 * np.log10(np.max(np.abs(x))))
    out["level_normalizer"] = {"clip_peak_dbfs": peak, "gain_db_median": float(np.median(g)), "gain_db_max": float(np.max(g))}
    print(f"production LevelNormalizer on the AMI clip: peak {peak:.1f} dBFS, gain median {np.median(g):.2f} dB, max {np.max(g):.2f} dB")
    (RES / "forensics.json").write_text(json.dumps(out, indent=1))
    return 0


if __name__ == "__main__":
    sys.exit(main())
