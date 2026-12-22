"""Accuracy benchmark: tune on LibriSpeech dev-clean, then evaluate frozen settings on test sets.

Usage:  python run_accuracy.py [--quick]
Writes bench/results/accuracy.json and bench/results/accuracy.md.
"""
from __future__ import annotations

import argparse
import itertools
import json
import os
import sys
import time
from concurrent.futures import ProcessPoolExecutor
from dataclasses import asdict, replace
from pathlib import Path

import numpy as np

import segment
from labeler import Embedder, Params, embed_phrases, embed_windows, label_session, label_session_v2
from metrics import eer, evaluate
from scenarios import Pool, Session, Spec, build, load_ami, similar_groups

ROOT = Path(__file__).resolve().parents[1]
MODELS = ROOT / "models"
RESULTS = ROOT / "results"
CACHE = RESULTS / "cache"
MODEL_FILES = {
    "titanet_small": "nemo_en_titanet_small.onnx",
    "campplus_zh_en": "3dspeaker_speech_campplus_sv_zh_en_16k-common_advanced.onnx",
}


# ---------------------------------------------------------------- session sets

def dev_sessions() -> list[tuple[Session, tuple | None]]:
    dev = Pool("librispeech_dev", "ls")
    spk = dev.speakers(min_s=25)
    out = []
    for seed in range(6):
        rng = np.random.default_rng(1000 + seed)
        for n in (2, 3, 4):
            group = list(rng.choice(spk, n, replace=False))
            out.append(build(f"dev_{n}spk_s{seed}", [(dev, s) for s in group], Spec(), 1000 + seed))
    for seed in range(8):
        out.append(build(f"dev_single_s{seed}", [(dev, spk[(seed * 5) % len(spk)])], Spec(), 2000 + seed))
    rows = [(s, None) for s in out]
    for m in ("IS1008a", "ES2011a"):  # AMI dev meetings: tuning only, never scored
        sess, uem = load_ami(m)
        rows.append((sess, uem))
    return rows


def test_sessions(quick: bool = False) -> list[tuple[str, Session, tuple | None]]:
    en = Pool("librispeech_test", "ls")
    hi = Pool("cv_hi", "")
    en_spk = en.speakers(min_s=60)
    hi_spk = hi.speakers(min_s=40)
    seeds = range(2 if quick else 4)
    rows: list[tuple[str, Session, tuple | None]] = []

    def groups(pool_spk, n, seed):
        return list(np.random.default_rng(seed).choice(pool_spk, n, replace=False))

    babble_pool = [en.clips(s)[0] for s in en_spk[-6:]]
    scen = [
        ("en_2spk", 2, Spec()), ("en_3spk", 3, Spec()), ("en_4spk", 4, Spec()),
        ("en_short_turns_3spk", 3, Spec(turns="short")),
        ("en_rapid_switch_3spk", 3, Spec(gaps="rapid")),
        ("en_long_pauses_3spk", 3, Spec(gaps="long")),
        ("en_return_after_gap_4spk", 4, Spec(return_gap_s=240)),
        ("en_overlap30_3spk", 3, Spec(overlap=0.3)),
        ("en_voip_3spk", 3, Spec(degrade="voip")),
        ("en_phone_3spk", 3, Spec(degrade="phone")),
        ("en_noise10dB_3spk", 3, Spec(degrade="noise10")),
        ("en_babble15dB_3spk", 3, Spec(degrade="babble15")),
    ]
    talkers = en_spk[:-6]  # babble speakers never take part
    for name, n, spec in scen:
        for seed in seeds:
            g = groups(talkers, n, 100 * seed + n)
            rows.append((name, build(f"{name}_s{seed}", [(en, s) for s in g], spec, 100 * seed + n,
                                     babble=babble_pool), None))
    for size in (2, 3):
        for k, g in enumerate(similar_groups(en, talkers, size)[: len(seeds)]):
            name = f"en_similar_voices_{size}spk"
            rows.append((name, build(f"{name}_s{k}", [(en, s) for s in g], Spec(), 500 + k), None))
    for seed in range(4 if quick else 8):
        s = talkers[(seed * 7) % len(talkers)]
        rows.append(("en_single_speaker", build(f"en_single_s{seed}", [(en, s)], Spec(), 700 + seed), None))
    for seed in seeds:
        s = talkers[(seed * 11 + 3) % len(talkers)]
        rows.append(("en_single_speaker_voip", build(f"en_single_voip_s{seed}", [(en, s)], Spec(degrade="voip"), 800 + seed), None))
    for name, n, spec in [("hi_2spk", 2, Spec()), ("hi_3spk", 3, Spec()), ("hi_4spk", 4, Spec()),
                          ("hi_voip_3spk", 3, Spec(degrade="voip"))]:
        for seed in seeds:
            g = groups(hi_spk, n, 300 * seed + n)
            rows.append((name, build(f"{name}_s{seed}", [(hi, s) for s in g], spec, 300 * seed + n), None))
    for seed in range(4 if quick else 8):
        rows.append(("hi_single_speaker", build(f"hi_single_s{seed}", [(hi, hi_spk[seed % len(hi_spk)])], Spec(), 900 + seed), None))
    for seed in seeds:
        g_hi = groups(hi_spk, 2, 400 + seed)
        g_en = groups(talkers, 1, 450 + seed)
        rows.append(("mixed_hi_en_3spk", build(f"mixed_s{seed}", [(hi, s) for s in g_hi] + [(en, s) for s in g_en],
                                               Spec(), 400 + seed), None))
    for m in ("ES2004a", "TS3003a"):
        sess, uem = load_ami(m)
        rows.append(("ami_real_meeting_4spk", sess, uem))
        z = Session(f"ami_{m}_voip", segment_degrade(sess.audio, "voip"), sess.ref, sess.meta)
        rows.append(("ami_real_meeting_4spk_voip", z, uem))
    return rows


def segment_degrade(x, kind):
    from scenarios import degrade
    return degrade(x.copy(), kind, np.random.default_rng(42), None)


# ---------------------------------------------------------------- embeddings with cache

def phrases_for(sess: Session, seg: str) -> list[tuple[float, float]]:
    return segment.oracle(sess.ref) if seg == "oracle" else segment.vad(sess.audio)


def _embed_job(args):
    model, method, name, audio, phrases, min_embed = args
    path = CACHE / model / (f"{name}.npz" if method == "phrase" else f"win_{name}.npz")
    if path.exists():
        z = np.load(path, allow_pickle=True)
        return name, list(z["embs"]), list(z["times"])
    emb = Embedder(str(MODELS / MODEL_FILES[model]), threads=1)
    if method == "phrase":
        embs, times = embed_phrases(emb, audio, phrases, Params(min_embed_s=min_embed))
    else:
        embs, times = embed_windows(emb, audio, phrases, min_embed)
    path.parent.mkdir(parents=True, exist_ok=True)
    arr = np.empty(len(embs), dtype=object); arr[:] = embs
    np.savez(path, embs=arr, times=np.array(times))
    return name, embs, times


def embed_all(model: str, method: str, items: list[tuple[str, np.ndarray, list]], workers: int):
    jobs = [(model, method, n, a, ph, 0.5) for n, a, ph in items]
    out = {}
    with ProcessPoolExecutor(workers) as ex:
        for name, embs, times in ex.map(_embed_job, jobs, chunksize=1):
            out[name] = (embs, times)
    return out


# ---------------------------------------------------------------- scoring

def score(sess: Session, phrases, live, final, uem=None):
    hyp_live = [(s, e, l) for (s, e), l in zip(phrases, live)]
    hyp_final = [(s, e, l) for (s, e), l in zip(phrases, final)]
    return (evaluate(sess.ref, hyp_live, sess.duration, uem), evaluate(sess.ref, hyp_final, sess.duration, uem))


LIVE_GRID = {"tau_assign": [0.35, 0.4, 0.45, 0.5, 0.55, 0.6], "tau_new": [0.25, 0.3, 0.35, 0.4, 0.45, 0.5]}
FINAL_GRID = {"final_theta": [0.45, 0.5, 0.55, 0.6, 0.65, 0.7, 0.75], "final_tau_short": [0.3, 0.4],
              "min_cluster_s": [4.0, 8.0, 15.0]}
SPLIT_GRID = [0.35, 0.45, 0.55]


def run_method(method: str, phrases, embs, p: Params, split_tau: float):
    if method == "phrase":
        live, final = label_session(phrases, embs, p)
        return live, final, [False] * len(phrases)
    return label_session_v2(phrases, embs, p, split_tau)


def _objective(results: list[tuple[Session, object]]) -> float:
    """Mean attribution over two equally weighted groups (LibriSpeech dev, AMI dev meetings),
    minus penalties for false speakers (incl. single-speaker sessions) and merges."""
    groups = {"ls": [], "ami": []}
    penalty = []
    for s, r in results:
        g = "ami" if s.name.startswith("ami") else "ls"
        if "single" not in s.name:
            groups[g].append(r.attribution)
        penalty.append(r.false_speakers + r.merges)
    means = [np.mean(v) for v in groups.values() if v]
    return float(np.mean(means) - 0.03 * np.mean(penalty))


def tune(model: str, method: str, dev, dev_ph: dict, dev_emb: dict) -> tuple[Params, float]:
    """Coordinate search: live thresholds score live labels, final thresholds score final labels
    (stop-time clustering does not depend on the live thresholds)."""
    best_all = (-1e9, None, None)
    for split_tau in (SPLIT_GRID if method == "window" else [0.0]):
        best_live, best_lp = -1e9, None
        for ta, tn in itertools.product(*LIVE_GRID.values()):
            if tn >= ta:
                continue
            p = Params(tau_assign=ta, tau_new=tn)
            res = []
            for s, uem in dev:
                live, _, _ = run_method(method, dev_ph[s.name], dev_emb[s.name][0], p, split_tau)
                res.append((s, evaluate(s.ref, [(a, b, l) for (a, b), l in zip(dev_ph[s.name], live)], s.duration, uem)))
            o = _objective(res)
            if o > best_live:
                best_live, best_lp = o, (ta, tn)
        best_fin, best_fp = -1e9, None
        for th, ts, mc in itertools.product(*FINAL_GRID.values()):
            p = Params(tau_assign=best_lp[0], tau_new=best_lp[1], final_theta=th, final_tau_short=ts, min_cluster_s=mc)
            res = []
            for s, uem in dev:
                _, final, _ = run_method(method, dev_ph[s.name], dev_emb[s.name][0], p, split_tau)
                res.append((s, evaluate(s.ref, [(a, b, l) for (a, b), l in zip(dev_ph[s.name], final)], s.duration, uem)))
            o = _objective(res)
            if o > best_fin:
                best_fin, best_fp = o, (th, ts, mc)
        total = 0.4 * best_live + 0.6 * best_fin
        if total > best_all[0]:
            p = Params(tau_assign=best_lp[0], tau_new=best_lp[1], final_theta=best_fp[0],
                       final_tau_short=best_fp[1], min_cluster_s=best_fp[2])
            best_all = (total, p, split_tau)
    print(f"[{model}/{method}] tuned {asdict(best_all[1])} split_tau {best_all[2]} objective {best_all[0]:.3f}")
    return best_all[1], best_all[2]


def ceiling(sess: Session, phrases, uem):
    """Best possible phrase-level result: every phrase gets its majority reference speaker."""
    hyp = []
    for a, b in phrases:
        ov = {}
        for ra, rb, spk in sess.ref:
            o = min(b, rb) - max(a, ra)
            if o > 0:
                ov[spk] = ov.get(spk, 0) + o
        hyp.append((a, b, max(ov, key=ov.get) if ov else None))
    return evaluate(sess.ref, hyp, sess.duration, uem)


def summarise(results: list[dict]) -> dict:
    out: dict[str, dict] = {}
    for r in results:
        key = (r["model"], r["segmenter"], r["scenario"])
        out.setdefault(str(key), []).append(r)
    agg = {}
    for key, rs in out.items():
        def m(stage, f):
            vals = [x[stage][f] for x in rs if x[stage][f] is not None]
            return float(np.mean(vals)) if vals else None
        def mn(stage, f):
            vals = [x[stage][f] for x in rs if x[stage][f] is not None]
            return float(np.min(vals)) if vals else None
        agg[key] = {
            "runs": len(rs), "ref_speakers": rs[0]["final"]["ref_speakers"],
            "live_attr": m("live", "attribution"), "final_attr": m("final", "attribution"),
            "final_attr_min": mn("final", "attribution"),
            "final_attr_excl_overlap": m("final", "attribution_excl_overlap"),
            "final_der": m("final", "der"), "live_der": m("live", "der"),
            "final_hyp_speakers": m("final", "hyp_speakers"), "live_hyp_speakers": m("live", "hyp_speakers"),
            "count_correct_final": float(np.mean([x["final"]["hyp_speakers"] == x["final"]["ref_speakers"] for x in rs])),
            "false_speakers_live": m("live", "false_speakers"), "false_speakers_final": m("final", "false_speakers"),
            "merges_final": m("final", "merges"),
            "unknown_live": m("live", "unknown_pct"), "unknown_final": m("final", "unknown_pct"),
            "missed": m("final", "missed_pct"),
            "short_live": m("live", "short_turn_attribution"), "short_final": m("final", "short_turn_attribution"),
            "minutes": float(np.sum([x["minutes"] for x in rs])),
        }
    return agg


def embedding_eer(model: str) -> dict:
    """Model-level accuracy: EER on same/different speaker trials of single clips."""
    from scenarios import degrade
    emb = Embedder(str(MODELS / MODEL_FILES[model]), threads=2)
    res = {}
    for pool_name, prefix, per in (("librispeech_test", "ls", 6), ("cv_hi", "", 6)):
        pool = Pool(pool_name, prefix)
        rng = np.random.default_rng(7)
        for cond in ("clean", "voip", "phone"):
            E, S = [], []
            for spk in pool.speakers():
                for c in pool.clips(spk)[:per]:
                    x = c if cond == "clean" else degrade(c.copy(), cond, rng, None)
                    E.append(emb(x)); S.append(spk)
            E = np.stack(E); S = np.array(S)
            sims = E @ E.T
            iu = np.triu_indices(len(E), 1)
            res[f"{pool_name}/{cond}"] = {"eer": eer(sims[iu], (S[:, None] == S[None, :])[iu]),
                                          "clips": int(len(E)), "speakers": int(len(set(S)))}
    return res


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--quick", action="store_true")
    ap.add_argument("--workers", type=int, default=4)
    args = ap.parse_args()
    RESULTS.mkdir(exist_ok=True)
    t0 = time.time()
    dev = dev_sessions()
    tests = test_sessions(args.quick)
    print(f"{len(dev)} dev sessions, {len(tests)} test sessions built in {time.time() - t0:.0f} s; "
          f"test audio {sum(s.duration for _, s, _ in tests) / 60:.1f} min")
    report = {"params": {}, "split_tau": {}, "results": [], "eer": {}, "ceiling": {}}
    dev_ph = {s.name: phrases_for(s, "vad") for s, _ in dev}
    test_ph = {seg: {s.name: phrases_for(s, seg) for _, s, _ in tests} for seg in ("oracle", "vad")}
    for scen, s, uem in tests:  # segmentation ceiling: perfect labels on VAD phrases
        report["ceiling"].setdefault(scen, []).append(ceiling(s, test_ph["vad"][s.name], uem).attribution)
    # (method, segmenter) combinations evaluated. "phrase" = v1, "window" = v2.
    combos = [("phrase", "oracle"), ("phrase", "vad"), ("window", "vad")]
    for model in MODEL_FILES:
        for method in ("phrase", "window"):
            de = embed_all(model, method, [(f"dev_vad_{s.name}", s.audio, dev_ph[s.name]) for s, _ in dev], args.workers)
            de = {s.name: de[f"dev_vad_{s.name}"] for s, _ in dev}
            p, split_tau = tune(model, method, dev, dev_ph, de)
            key = f"{model}/{method}"
            report["params"][key] = asdict(p); report["split_tau"][key] = split_tau
            for m2, seg in combos:
                if m2 != method:
                    continue
                ph = test_ph[seg]
                emb = embed_all(model, method, [(f"test_{seg}_{s.name}", s.audio, ph[s.name]) for _, s, _ in tests], args.workers)
                for scen, s, uem in tests:
                    embs, times = emb[f"test_{seg}_{s.name}"]
                    live, final, mixed = run_method(method, ph[s.name], embs, p, split_tau)
                    rl, rf = score(s, ph[s.name], live, final, uem)
                    report["results"].append({"model": model, "segmenter": f"{seg}/{method}", "scenario": scen, "session": s.name,
                                              "minutes": s.duration / 60, "phrases": len(ph[s.name]),
                                              "mixed_flagged": int(sum(mixed)),
                                              "live": asdict(rl), "final": asdict(rf),
                                              "embed_ms_median": float(np.median([t for t in times if t] or [0]) * 1000)})
                print(f"[{model}/{seg}/{method}] evaluated {len(tests)} sessions ({time.time() - t0:.0f} s)")
        report["eer"][model] = embedding_eer(model)
        print(f"[{model}] EER {report['eer'][model]}")
    report["summary"] = summarise(report["results"])
    (RESULTS / "accuracy.json").write_text(json.dumps(report, indent=1, default=str))
    print(f"done in {time.time() - t0:.0f} s")
    return 0


if __name__ == "__main__":
    os.environ.setdefault("OMP_NUM_THREADS", "1")
    sys.exit(main())
