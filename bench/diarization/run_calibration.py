"""Confidence calibration: precision vs coverage when low-confidence phrases become Unknown Speaker.

Confidence of a labelled phrase = cosine to its assigned speaker centroid minus cosine to the
runner-up centroid (centroids rebuilt from the labels being scored). Phrases below a threshold c
are turned into Unknown. The threshold is chosen on DEV data only (target: labelled precision
>= 90% on the dev groups combined) and then applied unchanged to the test sessions.
Reports for c = 0 (no gate), the dev-chosen c, and a sweep, for live and final labels of
"v3 refine" and "v3 + ahc". Writes bench/results/calibration.json.
"""
from __future__ import annotations

import json
import sys
from dataclasses import replace
from pathlib import Path

import numpy as np

from labeler import ParamsV3, _norm, label_session_v3, units_for
from metrics import evaluate
from run_accuracy import RESULTS, embed_all, phrases_for, test_sessions
from run_v3 import dev_sets

GROUPS = {
    "clean English": ["en_2spk", "en_3spk", "en_4spk", "en_similar_voices_2spk", "en_similar_voices_3spk",
                      "en_long_pauses_3spk", "en_return_after_gap_4spk"],
    "Hindi": ["hi_2spk", "hi_3spk", "hi_4spk", "hi_voip_3spk"],
    "mixed language": ["mixed_hi_en_3spk"],
    "hard turns": ["en_short_turns_3spk", "en_rapid_switch_3spk", "en_overlap30_3spk"],
    "noisy": ["en_voip_3spk", "en_phone_3spk", "en_noise10dB_3spk", "en_babble15dB_3spk"],
    "real meetings": ["ami_real_meeting_4spk", "ami_real_meeting_4spk_voip"],
    "single speaker": ["en_single_speaker", "en_single_speaker_voip", "hi_single_speaker"],
}
SWEEP = [0.0, 0.02, 0.05, 0.08, 0.12, 0.16, 0.20, 0.25, 0.30]


def phrase_conf(ph, wins, labels, split_tau):
    """Margin confidence per phrase for the given labels (None for unlabelled phrases)."""
    embs = []
    for (a, b), W in zip(ph, wins):
        us = units_for(W, b - a, split_tau)
        embs.append(us[0][0] if us else None)
    keys = sorted({l for l in labels if l is not None})
    if not keys:
        return [None] * len(ph)
    cents = {}
    for k in keys:
        v = [embs[i] * min(ph[i][1] - ph[i][0], 10.0) for i, l in enumerate(labels) if l == k and embs[i] is not None]
        cents[k] = _norm(np.sum(v, axis=0)) if v else None
    keys = [k for k in keys if cents[k] is not None]
    C = np.stack([cents[k] for k in keys])
    out = []
    for e, l in zip(embs, labels):
        if l is None or e is None or l not in keys:
            out.append(None); continue
        sims = C @ e
        own = sims[keys.index(l)]
        other = np.max(np.delete(sims, keys.index(l))) if len(keys) > 1 else -1.0
        out.append(float(own - other) if len(keys) > 1 else float(own))
    return out


def gated(labels, conf, c):
    return [l if (l is not None and cf is not None and cf >= c) else None for l, cf in zip(labels, conf)]


def collect(rows, ph, emb, p, mode):
    out = []
    for item in rows:
        scen, s, uem = item
        live, final, _ = label_session_v3(ph[s.name], emb[s.name][0], replace(p, final_mode=mode))
        out.append((scen, s, uem, live, final,
                    phrase_conf(ph[s.name], emb[s.name][0], live, p.split_tau),
                    phrase_conf(ph[s.name], emb[s.name][0], final, p.split_tau)))
    return out


def score(coll, ph, stage, c):
    res = []
    for scen, s, uem, live, final, cl, cf in coll:
        lab = gated(live, cl, c) if stage == "live" else gated(final, cf, c)
        res.append((scen, evaluate(s.ref, [(a, b, l) for (a, b), l in zip(ph[s.name], lab)], s.duration, uem)))
    return res


def agg(res, scen=None):
    rr = [r for sc, r in res if scen is None or sc in scen]
    return {"attribution": float(np.mean([r.attribution for r in rr])),
            "precision": float(np.mean([r.labelled_precision for r in rr])),
            "coverage": float(np.mean([r.coverage for r in rr])),
            "unknown": float(np.mean([r.unknown_pct for r in rr])),
            "missed": float(np.mean([r.missed_pct for r in rr])),
            "false_speakers": float(np.mean([r.false_speakers for r in rr])),
            "merges": float(np.mean([r.merges for r in rr])), "runs": len(rr)}


def main() -> int:
    p = ParamsV3(**json.loads((RESULTS / "v3_params.json").read_text()))
    dev = dev_sets()
    dev_ph = {s.name: phrases_for(s, "vad") for _, s, _ in dev}
    de = embed_all("campplus_zh_en", "window", [(f"dev_vad_{s.name}", s.audio, dev_ph[s.name]) for _, s, _ in dev], 4)
    de = {s.name: de[f"dev_vad_{s.name}"] for _, s, _ in dev}
    tests = test_sessions()
    ph = {s.name: phrases_for(s, "vad") for _, s, _ in tests}
    te = embed_all("campplus_zh_en", "window", [(f"test_vad_{s.name}", s.audio, ph[s.name]) for _, s, _ in tests], 4)
    te = {s.name: te[f"test_vad_{s.name}"] for _, s, _ in tests}
    out = {}
    for mode in ("refine", "ahc"):
        dcoll = collect(dev, dev_ph, de, p, mode)
        tcoll = collect(tests, ph, te, p, mode)
        for stage in ("live", "final"):
            chosen = 0.0
            for c in SWEEP:
                d = agg(score(dcoll, dev_ph, stage, c))
                if d["precision"] >= 0.90:
                    chosen = c; break
            else:
                chosen = SWEEP[-1]
            key = f"{mode}/{stage}"
            sweep = {}
            for c in SWEEP:
                r = score(tcoll, ph, stage, c)
                sweep[str(c)] = {g: agg(r, sc) for g, sc in GROUPS.items()} | {"all": agg(r)}
            out[key] = {"dev_chosen_threshold": chosen, "sweep": sweep}
            print(f"\n== v3 {mode} / {stage}: dev-chosen margin threshold {chosen}")
            for c in ("0.0", str(chosen)):
                print(f"  threshold {c}")
                for g, v in sweep[c].items():
                    print(f"    {g:15s} attr {100 * v['attribution']:5.1f}  precision {100 * v['precision']:5.1f}  coverage {100 * v['coverage']:5.1f}"
                          f"  unknown {100 * v['unknown']:4.1f}  missed {100 * v['missed']:4.1f}  false {v['false_speakers']:.2f}")
    (RESULTS / "calibration.json").write_text(json.dumps(out, indent=1))
    return 0


if __name__ == "__main__":
    sys.exit(main())
