"""Parity: production labeller (backend/app/speakers/labeler.py) vs the benchmarked v3b (bench labeler.py),
on the cached CAM++ window embeddings of all 100 frozen test sessions. Reports identical live/final labels
and attribution of both. No model, no audio processing, no network."""
from __future__ import annotations

import json
import sys
from pathlib import Path

import numpy as np

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "backend"))
from app.speakers.labeler import LabelParams, OnlineTracker, refine, units_for as p_units  # noqa: E402

from labeler import ParamsV3, label_session_v3  # noqa: E402
from metrics import evaluate  # noqa: E402
from run_accuracy import RESULTS, embed_all, phrases_for, test_sessions  # noqa: E402


def prod_labels(phrases, wins, p: LabelParams):
    tr = OnlineTracker(p)
    units, live_units, owner, live = [], [], [], []
    for k, ((a, b), W) in enumerate(zip(phrases, wins)):
        us = p_units(W, b - a, p.split_tau) if (W is not None and b - a >= p.min_embed_s) else []
        lab = None
        for e, d in us:
            c = tr.assign(e, d)
            units.append((e, d)); live_units.append(c); owner.append(k)
            if lab is None:
                lab = c
        live.append(lab)
    final = refine(units, live_units, p)
    out = [None] * len(phrases)
    for k, f in zip(owner, final):
        if out[k] is None:
            out[k] = f
    return live, out


def main() -> int:
    b = ParamsV3(**json.loads((RESULTS / "v3b_params.json").read_text()))
    p = LabelParams(tau_assign=b.tau_assign, short_s=b.short_s, tau_short=b.tau_short, tau_new=b.tau_new,
                    new_min_s=b.new_min_s, max_speakers=b.max_speakers, split_tau=b.split_tau, merge_tau=b.merge_tau,
                    final_tau=b.final_tau, promote_s=b.promote_s, keep_min_s=b.keep_min_s, keep_frac=b.keep_frac)
    assert p == LabelParams(), "production defaults differ from the tuned v3b values"
    tests = test_sessions()
    ph = {s.name: phrases_for(s, "vad") for _, s, _ in tests}
    te = embed_all("campplus_zh_en", "window", [(f"test_vad_{s.name}", s.audio, ph[s.name]) for _, s, _ in tests], 4)
    same_live = same_final = total = 0
    att = {"bench_final": [], "prod_final": []}
    for scen, s, uem in tests:
        W = te[f"test_vad_{s.name}"][0]
        bl, bf, _ = label_session_v3(ph[s.name], W, b)
        pl, pf = prod_labels(ph[s.name], W, p)
        total += len(bl)
        same_live += sum(x == y for x, y in zip(bl, pl))
        same_final += sum(x == y for x, y in zip(bf, pf))
        for key, lab in (("bench_final", bf), ("prod_final", pf)):
            att[key].append(evaluate(s.ref, [(a, b2, l) for (a, b2), l in zip(ph[s.name], lab)], s.duration, uem).attribution)
    print(f"phrases {total}: identical live labels {same_live}/{total}, identical final labels {same_final}/{total}")
    print(f"mean final attribution: bench {100 * np.mean(att['bench_final']):.2f}%, production {100 * np.mean(att['prod_final']):.2f}%")
    return 0 if same_live == total and same_final == total else 1


if __name__ == "__main__":
    sys.exit(main())
