"""Compare models/methods across scenario groups from accuracy.json."""
import ast
import json
from pathlib import Path

import numpy as np

acc = json.loads((Path(__file__).resolve().parents[1] / "results" / "accuracy.json").read_text())
summ = {ast.literal_eval(k): v for k, v in acc["summary"].items()}
groups = {
    "clean English 2-4 spk": ["en_2spk", "en_3spk", "en_4spk"],
    "clean multi-speaker (en+hi+similar+pauses+return)": ["en_2spk", "en_3spk", "en_4spk", "en_similar_voices_2spk",
        "en_similar_voices_3spk", "en_long_pauses_3spk", "en_return_after_gap_4spk", "hi_2spk", "hi_3spk", "hi_4spk", "mixed_hi_en_3spk"],
    "Hindi": ["hi_2spk", "hi_3spk", "hi_4spk", "hi_voip_3spk"],
    "hard (short, rapid, overlap)": ["en_short_turns_3spk", "en_rapid_switch_3spk", "en_overlap30_3spk"],
    "degraded (voip, phone, noise, babble)": ["en_voip_3spk", "en_phone_3spk", "en_noise10dB_3spk", "en_babble15dB_3spk", "hi_voip_3spk"],
    "real meeting AMI": ["ami_real_meeting_4spk", "ami_real_meeting_4spk_voip"],
    "single speaker": ["en_single_speaker", "en_single_speaker_voip", "hi_single_speaker"],
    "all": sorted({k[2] for k in summ}),
}
ceil = {k: float(np.mean(v)) for k, v in acc["ceiling"].items()}
combos = sorted({(k[0], k[1]) for k in summ})
for g, scen in groups.items():
    print(f"\n== {g}  (ceiling {100 * np.mean([ceil[s] for s in scen]):.1f})")
    for m, seg in combos:
        rows = [summ[(m, seg, s)] for s in scen if (m, seg, s) in summ]
        print(f"  {m:15s} {seg:14s} live {100 * np.mean([r['live_attr'] for r in rows]):5.1f}  final {100 * np.mean([r['final_attr'] for r in rows]):5.1f}"
              f"  worst-run {100 * np.min([r['final_attr_min'] for r in rows]):5.1f}  false spk final {np.mean([r['false_speakers_final'] for r in rows]):.2f}"
              f"  count right {100 * np.mean([r['count_correct_final'] for r in rows]):5.1f}%  merges {np.mean([r['merges_final'] for r in rows]):.2f}")
mixed = {}
for r in acc["results"]:
    if r["segmenter"] == "vad/window":
        mixed.setdefault(r["model"], []).append(r["mixed_flagged"] / max(r["phrases"], 1))
print("\nmixed-flagged phrases (v2):", {m: f"{100 * np.mean(v):.1f}%" for m, v in mixed.items()})
emb_ms = {}
for r in acc["results"]:
    emb_ms.setdefault((r["model"], r["segmenter"]), []).append(r["embed_ms_median"])
print("median per-phrase embed ms during batch run (4 parallel workers):", {f"{k[0]}/{k[1]}": round(float(np.median(v)), 1) for k, v in emb_ms.items()})
