"""v3b: choose `keep_min_s` and `promote_s` for refine on DEV only, then evaluate on test.

Diagnosis being tested: on long real meetings the live tracker creates small speakers from
short/backchannel units, and refine kept all of them (2.25 false speakers per AMI meeting).
Writes bench/results/v3b.json (summary in the same format as v3.json).
"""
from __future__ import annotations

import itertools
import json
import sys
from dataclasses import asdict, replace

from labeler import ParamsV3
from run_accuracy import RESULTS, embed_all, phrases_for, test_sessions
from run_v3 import dev_sets, objective, run, score_rows, summarise
from metrics import evaluate


def short_windows(dev):
    """1- and 2-minute windows of the AMI DEV meetings and of dev conversations (tuning only)."""
    from scenarios import Session
    out = []
    for g, s, uem in dev:
        if g != "ami":
            continue
        for k, length in enumerate((60.0, 120.0, 120.0, 90.0)):
            a = 300.0 + 400.0 * k
            b = a + length
            ref = [(x - a, y - a, spk) for x, y, spk in s.ref if x >= a and y <= b]
            out.append(("ami_short", Session(f"{s.name}_win{k}", s.audio[int(a * 16000):int(b * 16000)], ref), None))
    return out


def main() -> int:
    p = ParamsV3(**json.loads((RESULTS / "v3_params.json").read_text()))
    dev = dev_sets()
    dph = {s.name: phrases_for(s, "vad") for _, s, _ in dev}
    de = embed_all("campplus_zh_en", "window", [(f"dev_vad_{s.name}", s.audio, dph[s.name]) for _, s, _ in dev], 4)
    de = {s.name: de[f"dev_vad_{s.name}"] for _, s, _ in dev}
    best = (-1e9, None)
    # Stage 2b: keep_frac added after keep_min_s=15 collapsed short live-Gnani clips to one speaker;
    # keep_frac is chosen on dev only (dev includes 1-2 minute AMI windows for short-session coverage).
    if "--frac" in sys.argv:
        grid = [(15.0, 8.0, f) for f in (0.05, 0.10, 0.15, 0.25, 1.0)]
    elif "--cached" in sys.argv:
        grid = [(15.0, 8.0, 1.0)]
    else:
        grid = [(k, pr, 1.0) for k, pr in itertools.product([0.0, 8.0, 15.0, 30.0], [8.0, 15.0, 30.0])]
    if "--frac" in sys.argv:
        dev = dev + short_windows(dev)
        dph = {s.name: phrases_for(s, "vad") for _, s, _ in dev}
        de2 = embed_all("campplus_zh_en", "window", [(f"dev_vad_{s.name}", s.audio, dph[s.name]) for _, s, _ in dev], 4)
        de = {s.name: de2[f"dev_vad_{s.name}"] for _, s, _ in dev}
    for keep, promote, frac in grid:
        q = replace(p, keep_min_s=keep, promote_s=promote, keep_frac=frac)
        o = objective(score_rows(dev, dph, de, "v3", q, "final"))
        print(f"dev keep_min_s {keep:4.0f} promote_s {promote:4.0f} keep_frac {frac:.2f}: objective {o:.4f}")
        if o > best[0]:
            best = (o, q)
    q = best[1]
    print(f"chosen on dev: keep_min_s {q.keep_min_s}, promote_s {q.promote_s}")
    tests = test_sessions()
    ph = {s.name: phrases_for(s, "vad") for _, s, _ in tests}
    te = embed_all("campplus_zh_en", "window", [(f"test_vad_{s.name}", s.audio, ph[s.name]) for _, s, _ in tests], 4)
    te = {s.name: te[f"test_vad_{s.name}"] for _, s, _ in tests}
    res = []
    for scen, s, uem in tests:
        live, final, _ = run("v3", q, ph[s.name], te[s.name][0])
        rl = evaluate(s.ref, [(a, b, l) for (a, b), l in zip(ph[s.name], live)], s.duration, uem)
        rf = evaluate(s.ref, [(a, b, l) for (a, b), l in zip(ph[s.name], final)], s.duration, uem)
        res.append({"scenario": scen, "session": s.name, "live": asdict(rl), "final": asdict(rf)})
    summ = summarise({"v3b refine": res})
    (RESULTS / "v3b.json").write_text(json.dumps({"params": asdict(q), "summary": summ, "results": res}, indent=1, default=str))
    (RESULTS / "v3b_params.json").write_text(json.dumps(asdict(q)))
    for g, v in summ["v3b refine"].items():
        print(f"  {g:48s} live {100 * v['live_attr']:5.1f} (prec {100 * v['live_precision']:5.1f}, cov {100 * v['live_coverage']:5.1f})"
              f" | final {100 * v['final_attr']:5.1f} (prec {100 * v['final_precision']:5.1f}, cov {100 * v['final_coverage']:5.1f})"
              f" | unk {100 * v['final_unknown']:4.1f} | false {v['false_spk_final']:.2f} merges {v['merges_final']:.2f}"
              f" | count {100 * v['count_right_final']:5.1f}% | corr +{v['correction_helped_runs']}/-{v['correction_hurt_runs']} | worst {100 * v['worst_final']:.1f}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
