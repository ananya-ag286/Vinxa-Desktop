"""Stage 2 accuracy work (CAM++ only): calibrated v3 labeller vs v2, tuned on dev data only.

Dev (tuning) = LibriSpeech dev-clean sessions (clean, short turns, overlap, VoIP), Common Voice
Hindi *dev* split sessions (speakers disjoint from the Hindi test speakers) and AMI dev meetings.
Test = the same frozen 100 sessions as stage 1 (run_accuracy.test_sessions), same VAD phrases and
the same cached window embeddings.

Tuning objective ("calibrated"): correct speaker-time minus 0.5 x wrongly labelled speaker-time,
averaged over the dev groups, minus penalties for false speakers and merges. A wrong label costs
more than an Unknown, but Unknown still earns nothing. Reported metrics always include plain
attribution (Unknown counts as wrong), precision among labelled speech and coverage.
Writes bench/results/v3.json.
"""
from __future__ import annotations

import itertools
import json
import sys
import time
from dataclasses import asdict, replace
from pathlib import Path

import numpy as np

from labeler import Params, ParamsV3, label_session_v2, label_session_v3
from metrics import evaluate
from run_accuracy import MODEL_FILES, RESULTS, embed_all, load_ami, phrases_for, test_sessions
from scenarios import Pool, Spec, build

MODEL = "campplus_zh_en"


def dev_sets():
    dev = Pool("librispeech_dev", "ls")
    hi = Pool("cv_hi_dev", "")
    ls_spk = dev.speakers(min_s=25)
    hi_spk = hi.speakers(min_s=20)
    rows = []
    for seed in range(6):
        rng = np.random.default_rng(1000 + seed)
        for n in (2, 3, 4):
            g = list(rng.choice(ls_spk, n, replace=False))
            rows.append(("ls", build(f"dev_{n}spk_s{seed}", [(dev, s) for s in g], Spec(), 1000 + seed), None))
    for seed in range(8):
        rows.append(("ls", build(f"dev_single_s{seed}", [(dev, ls_spk[(seed * 5) % len(ls_spk)])], Spec(), 2000 + seed), None))
    for k, spec in enumerate([Spec(turns="short"), Spec(overlap=0.3), Spec(degrade="voip"), Spec(gaps="rapid")]):
        for seed in range(2):
            g = list(np.random.default_rng(3000 + 10 * k + seed).choice(ls_spk, 3, replace=False))
            rows.append(("ls_hard", build(f"dev_hard{k}_s{seed}", [(dev, s) for s in g], spec, 3000 + 10 * k + seed), None))
    for seed in range(4):
        for n in (2, 3):
            g = list(np.random.default_rng(4000 + 10 * n + seed).choice(hi_spk, n, replace=False))
            rows.append(("hi", build(f"devhi_{n}spk_s{seed}", [(hi, s) for s in g], Spec(), 4000 + 10 * n + seed), None))
    for seed in range(4):
        rows.append(("hi", build(f"devhi_single_s{seed}", [(hi, hi_spk[seed % len(hi_spk)])], Spec(), 4100 + seed), None))
    for m in ("IS1008a", "ES2011a"):
        sess, uem = load_ami(m)
        rows.append(("ami", sess, uem))
    return rows


def run(method, params, phrases, wins):
    if method == "v2":
        p, split_tau = params
        return label_session_v2(phrases, wins, p, split_tau)
    return label_session_v3(phrases, wins, params)


def score_rows(rows, ph, emb, method, params, stage):
    out = []
    for g, s, uem in rows:
        live, final, _ = run(method, params, ph[s.name], emb[s.name][0])
        lab = live if stage == "live" else final
        out.append((g, s, evaluate(s.ref, [(a, b, l) for (a, b), l in zip(ph[s.name], lab)], s.duration, uem)))
    return out


def objective(res) -> float:
    groups: dict[str, list[float]] = {}
    pen = []
    for g, s, r in res:
        wrong = r.coverage - r.attribution  # labelled but wrong (as a share of reference time)
        if "single" not in s.name:
            groups.setdefault(g, []).append(r.attribution - 0.5 * wrong)
        else:
            groups.setdefault(g, []).append(r.attribution - 0.5 * wrong)
        pen.append(r.false_speakers + r.merges)
    return float(np.mean([np.mean(v) for v in groups.values()]) - 0.03 * np.mean(pen))


LIVE_GRID = {"tau_assign": [0.40, 0.45, 0.50, 0.55], "margin": [0.0, 0.05, 0.10], "tau_short": [0.50, 0.60],
             "tau_new": [0.30, 0.35, 0.40], "confirm_s": [0.0, 3.0, 6.0]}
FINAL_GRID = {"merge_tau": [0.60, 0.70, 0.80], "final_tau": [0.30, 0.40, 0.50], "final_margin": [0.0, 0.03, 0.06],
              "promote_s": [4.0, 8.0]}


def tune(rows, ph, emb) -> ParamsV3:
    best = (-1e9, None)
    for vals in itertools.product(*LIVE_GRID.values()):
        kw = dict(zip(LIVE_GRID, vals))
        if kw["tau_new"] >= kw["tau_assign"]:
            continue
        p = ParamsV3(**kw)
        o = objective(score_rows(rows, ph, emb, "v3", p, "live"))
        if o > best[0]:
            best = (o, p)
    p_live = best[1]
    best_f = (-1e9, None)
    for vals in itertools.product(*FINAL_GRID.values()):
        p = replace(p_live, **dict(zip(FINAL_GRID, vals)))
        o = objective(score_rows(rows, ph, emb, "v3", p, "final"))
        if o > best_f[0]:
            best_f = (o, p)
    print(f"tuned v3 live objective {best[0]:.3f}, final {best_f[0]:.3f}: {asdict(best_f[1])}")
    return best_f[1]


def summarise(res_by_method):
    groups = {
        "clean English (2-4 spk)": ["en_2spk", "en_3spk", "en_4spk"],
        "clean English, similar voices": ["en_similar_voices_2spk", "en_similar_voices_3spk"],
        "long pauses / return after gap": ["en_long_pauses_3spk", "en_return_after_gap_4spk"],
        "Hindi (2-4 spk, VoIP)": ["hi_2spk", "hi_3spk", "hi_4spk", "hi_voip_3spk"],
        "mixed Hindi + English speakers": ["mixed_hi_en_3spk"],
        "short turns / rapid switching / overlap": ["en_short_turns_3spk", "en_rapid_switch_3spk", "en_overlap30_3spk"],
        "noisy / degraded (VoIP, phone, noise, babble)": ["en_voip_3spk", "en_phone_3spk", "en_noise10dB_3spk", "en_babble15dB_3spk"],
        "real meetings (AMI, AMI VoIP)": ["ami_real_meeting_4spk", "ami_real_meeting_4spk_voip"],
        "single speaker (EN, EN VoIP, HI)": ["en_single_speaker", "en_single_speaker_voip", "hi_single_speaker"],
    }
    out = {}
    for name, res in res_by_method.items():
        out[name] = {}
        for g, scen in list(groups.items()) + [("all", sorted({r["scenario"] for r in res}))]:
            rows = [r for r in res if r["scenario"] in scen]
            def m(stage, f):
                return float(np.mean([r[stage][f] for r in rows]))
            out[name][g] = {
                "runs": len(rows),
                "live_attr": m("live", "attribution"), "final_attr": m("final", "attribution"),
                "live_precision": m("live", "labelled_precision"), "final_precision": m("final", "labelled_precision"),
                "live_coverage": m("live", "coverage"), "final_coverage": m("final", "coverage"),
                "live_unknown": m("live", "unknown_pct"), "final_unknown": m("final", "unknown_pct"),
                "missed": m("final", "missed_pct"),
                "false_spk_live": m("live", "false_speakers"), "false_spk_final": m("final", "false_speakers"),
                "merges_live": m("live", "merges"), "merges_final": m("final", "merges"),
                "count_right_final": float(np.mean([r["final"]["hyp_speakers"] == r["final"]["ref_speakers"] for r in rows])),
                "correction_helped_runs": int(sum(r["final"]["attribution"] > r["live"]["attribution"] + 0.005 for r in rows)),
                "correction_hurt_runs": int(sum(r["final"]["attribution"] < r["live"]["attribution"] - 0.005 for r in rows)),
                "worst_final": float(np.min([r["final"]["attribution"] for r in rows])),
            }
    return out


def main() -> int:
    t0 = time.time()
    dev = dev_sets()
    tests = test_sessions()
    dev_ph = {s.name: phrases_for(s, "vad") for _, s, _ in dev}
    de = embed_all(MODEL, "window", [(f"dev_vad_{s.name}", s.audio, dev_ph[s.name]) for _, s, _ in dev], 4)
    dev_emb = {s.name: de[f"dev_vad_{s.name}"] for _, s, _ in dev}
    print(f"dev ready ({time.time() - t0:.0f} s): {len(dev)} sessions")
    cache = RESULTS / "v3_params.json"
    if cache.exists():
        p3 = ParamsV3(**json.loads(cache.read_text()))
        print(f"using cached tuned v3 params {asdict(p3)}")
    else:
        p3 = tune(dev, dev_ph, dev_emb)
        cache.write_text(json.dumps(asdict(p3)))
    acc = json.loads((RESULTS / "accuracy.json").read_text())
    v2 = (Params(**acc["params"][f"{MODEL}/window"]), acc["split_tau"][f"{MODEL}/window"])
    ph = {s.name: phrases_for(s, "vad") for _, s, _ in tests}
    te = embed_all(MODEL, "window", [(f"test_vad_{s.name}", s.audio, ph[s.name]) for _, s, _ in tests], 4)
    te = {s.name: te[f"test_vad_{s.name}"] for _, s, _ in tests}
    methods = {"v2 (stage 1)": ("v2", v2), "v3 refine": ("v3", p3), "v3 + ahc correction": ("v3", replace(p3, final_mode="ahc"))}
    res_by = {}
    for name, (meth, params) in methods.items():
        res = []
        for scen, s, uem in tests:
            live, final, mixed = run(meth, params, ph[s.name], te[s.name][0])
            rl = evaluate(s.ref, [(a, b, l) for (a, b), l in zip(ph[s.name], live)], s.duration, uem)
            rf = evaluate(s.ref, [(a, b, l) for (a, b), l in zip(ph[s.name], final)], s.duration, uem)
            res.append({"scenario": scen, "session": s.name, "live": asdict(rl), "final": asdict(rf)})
        res_by[name] = res
        print(f"{name}: evaluated ({time.time() - t0:.0f} s)")
    out = {"params_v3": asdict(p3), "summary": summarise(res_by), "results": res_by}
    (RESULTS / "v3.json").write_text(json.dumps(out, indent=1, default=str))
    for name, groups in out["summary"].items():
        print(f"\n== {name}")
        for g, v in groups.items():
            print(f"  {g:48s} live {100 * v['live_attr']:5.1f} (prec {100 * v['live_precision']:5.1f}, cov {100 * v['live_coverage']:5.1f})"
                  f" | final {100 * v['final_attr']:5.1f} (prec {100 * v['final_precision']:5.1f}, cov {100 * v['final_coverage']:5.1f})"
                  f" | unk {100 * v['final_unknown']:4.1f} | false {v['false_spk_final']:.2f} merges {v['merges_final']:.2f}"
                  f" | count {100 * v['count_right_final']:5.1f}% | corr +{v['correction_helped_runs']}/-{v['correction_hurt_runs']}")
    print(f"done in {time.time() - t0:.0f} s")
    return 0


if __name__ == "__main__":
    sys.exit(main())
