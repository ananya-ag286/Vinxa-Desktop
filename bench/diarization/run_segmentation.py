"""Evaluate pyannote segmentation-3.0 (via sherpa-onnx OfflineSpeakerDiarization) per phrase.

For every VAD phrase (<= 15 s, inside the approved 30 s buffer), the sherpa pipeline
(segmentation-3.0 + CAM++ + clustering) runs on the phrase audio alone. From its output:
- mixed-speaker detection: >= 2 local speakers with >= 0.4 s each,
- overlap detection: frames where two local speakers are active,
- cleaner units: one embedding per local speaker, from its non-overlapped region only,
  fed into the v3 labeller instead of the window split.
Compared against the window-split detector (labeler.units_for). Measures per-phrase CPU time.
Writes bench/results/segmentation.json.
"""
from __future__ import annotations

import json
import sys
import time
from dataclasses import asdict, replace
from pathlib import Path

import numpy as np
import psutil
import sherpa_onnx as so

from audio import SR
from labeler import Embedder, ParamsV3, label_session_v3, units_for
from metrics import evaluate
from run_accuracy import RESULTS, embed_all, phrases_for, test_sessions

M = Path(__file__).resolve().parents[1] / "models"
SCEN = {"en_3spk", "en_4spk", "en_short_turns_3spk", "en_rapid_switch_3spk", "en_overlap30_3spk", "en_noise10dB_3spk",
        "hi_3spk", "hi_4spk", "mixed_hi_en_3spk", "en_single_speaker", "hi_single_speaker",
        "ami_real_meeting_4spk", "ami_real_meeting_4spk_voip"}


def make_diar(threshold: float) -> so.OfflineSpeakerDiarization:
    cfg = so.OfflineSpeakerDiarizationConfig(
        segmentation=so.OfflineSpeakerSegmentationModelConfig(
            pyannote=so.OfflineSpeakerSegmentationPyannoteModelConfig(model=str(M / "sherpa-onnx-pyannote-segmentation-3-0" / "model.onnx")),
            num_threads=1),
        embedding=so.SpeakerEmbeddingExtractorConfig(model=str(M / "3dspeaker_speech_campplus_sv_zh_en_16k-common_advanced.onnx"), num_threads=1),
        clustering=so.FastClusteringConfig(num_clusters=-1, threshold=threshold),
        min_duration_on=0.2, min_duration_off=0.3)
    assert cfg.validate()
    return so.OfflineSpeakerDiarization(cfg)


def local_segments(diar, x: np.ndarray) -> list[tuple[float, float, int]]:
    if len(x) < int(0.5 * SR):
        return []
    r = diar.process(np.ascontiguousarray(x, dtype=np.float32)).sort_by_start_time()
    return [(s.start, s.end, s.speaker) for s in r]


def frames(segs, n, off=0.0):
    act = {}
    for s, e, k in segs:
        a = act.setdefault(k, np.zeros(n, bool))
        a[max(0, int((s + off) * 100)):max(0, int((e + off) * 100))] = True
    return act


def main() -> int:
    acc = json.loads((RESULTS / "v3.json").read_text())
    p3 = ParamsV3(**acc["params_v3"])
    emb = Embedder(str(M / "3dspeaker_speech_campplus_sv_zh_en_16k-common_advanced.onnx"))
    tests = [t for t in test_sessions() if t[0] in SCEN]
    ph = {s.name: phrases_for(s, "vad") for _, s, _ in tests}
    te = embed_all("campplus_zh_en", "window", [(f"test_vad_{s.name}", s.audio, ph[s.name]) for _, s, _ in tests], 4)
    proc = psutil.Process()
    out = {"threshold": {}, "per_scenario": {}, "cpu": {}}
    for thr in (0.5, 0.7):
        diar = make_diar(thr)
        det = {"seg": [0, 0, 0, 0], "win": [0, 0, 0, 0]}  # tp fp fn tn for mixed phrases
        ov_tp = ov_fp = ov_fn = 0
        cpu_ms, rss0 = [], proc.memory_info().rss
        res = {"v3 window units": [], "v3 segmentation units": []}
        for scen, s, uem in tests:
            n = int(s.duration * 100) + 1
            R = np.zeros((len({r[2] for r in s.ref}), n), bool)
            rid = {k: i for i, k in enumerate(sorted({r[2] for r in s.ref}))}
            for a, b, k in s.ref:
                R[rid[k], int(a * 100):int(b * 100)] = True
            ref_ov = R.sum(0) > 1
            units_seg = []
            for (a, b), W in zip(ph[s.name], te[f"test_vad_{s.name}"][0]):
                x = s.audio[int(a * SR):int(b * SR)]
                t = time.process_time()
                segs = local_segments(diar, x)
                cpu_ms.append((time.process_time() - t) * 1000)
                act = frames(segs, n, a)
                spk_dur = {k: v.sum() / 100 for k, v in act.items()}
                seg_mixed = sum(d >= 0.4 for d in spk_dur.values()) >= 2
                win_mixed = len(units_for(W, b - a, p3.split_tau)) > 1
                truth = sum(R[i, int(a * 100):int(b * 100)].sum() >= 30 for i in range(len(R))) >= 2
                for key, flag in (("seg", seg_mixed), ("win", win_mixed)):
                    d = det[key]
                    d[0 if flag and truth else 1 if flag else 2 if truth else 3] += 1
                hyp_ov = np.zeros(n, bool)
                if act:
                    hyp_ov = np.sum(np.stack(list(act.values())), 0) > 1
                win = np.zeros(n, bool); win[int(a * 100):int(b * 100)] = True
                ov_tp += int((hyp_ov & ref_ov & win).sum()); ov_fp += int((hyp_ov & ~ref_ov & win).sum())
                ov_fn += int((~hyp_ov & ref_ov & win).sum())
                # cleaner units: one embedding per local speaker from its exclusive region
                us = []
                if act:
                    stack = np.stack(list(act.values()))
                    excl = stack & (stack.sum(0) == 1)
                    for k, row in enumerate(excl):
                        idx = np.where(row)[0]
                        if len(idx) >= 50:
                            xs = np.concatenate([s.audio[int(i * SR / 100):int((i + 1) * SR / 100)] for i in idx])
                            us.append((emb(xs), len(idx) / 100))
                if not us and W is not None:
                    us = units_for(W, b - a, p3.split_tau)
                units_seg.append(sorted(us, key=lambda u: -u[1]))
            for name, units in (("v3 window units", None), ("v3 segmentation units", units_seg)):
                live, final, _ = label_session_v3(ph[s.name], te[f"test_vad_{s.name}"][0], p3, units)
                rl = evaluate(s.ref, [(a, b, l) for (a, b), l in zip(ph[s.name], live)], s.duration, uem)
                rf = evaluate(s.ref, [(a, b, l) for (a, b), l in zip(ph[s.name], final)], s.duration, uem)
                res[name].append({"scenario": scen, "live": asdict(rl), "final": asdict(rf)})
        def prf(d):
            tp, fp, fn, tn = d
            return {"precision": tp / max(tp + fp, 1), "recall": tp / max(tp + fn, 1), "tp": tp, "fp": fp, "fn": fn, "tn": tn}
        summ = {}
        for name, rs in res.items():
            for scen in sorted({r["scenario"] for r in rs}):
                rr = [r for r in rs if r["scenario"] == scen]
                summ.setdefault(scen, {})[name] = {
                    "live_attr": float(np.mean([r["live"]["attribution"] for r in rr])),
                    "final_attr": float(np.mean([r["final"]["attribution"] for r in rr])),
                    "final_precision": float(np.mean([r["final"]["labelled_precision"] for r in rr])),
                    "false_spk_final": float(np.mean([r["final"]["false_speakers"] for r in rr]))}
        out["threshold"][str(thr)] = {
            "mixed_detection": {"segmentation": prf(det["seg"]), "window_split": prf(det["win"])},
            "overlap_detection": {"precision": ov_tp / max(ov_tp + ov_fp, 1), "recall": ov_tp / max(ov_tp + ov_fn, 1)},
            "cpu_ms_per_phrase_p50": float(np.percentile(cpu_ms, 50)), "cpu_ms_per_phrase_p95": float(np.percentile(cpu_ms, 95)),
            "cpu_ms_per_phrase_max": float(np.max(cpu_ms)), "rss_delta_mb": (proc.memory_info().rss - rss0) / 1e6,
            "per_scenario": summ}
        print(json.dumps({k: v for k, v in out["threshold"][str(thr)].items() if k != "per_scenario"}, indent=1))
        for scen, v in summ.items():
            print(f"  {scen:28s} " + " | ".join(f"{n}: live {100 * x['live_attr']:.1f} final {100 * x['final_attr']:.1f}" for n, x in v.items()))
    (RESULTS / "segmentation.json").write_text(json.dumps(out, indent=1))
    return 0


if __name__ == "__main__":
    sys.exit(main())
