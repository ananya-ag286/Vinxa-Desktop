"""Analyse the live coverage variants (bench venv, offline). Writes results/gnani/coverage/analysis.json.

AMI variants: content-word recall (text alignment, no timestamps) overall and per speaker,
WER, caption latency, empty-text segments, duplicate phrases, language tags.
Noise variant: any text produced = false transcription.
Hindi variant: CER vs Common Voice sentences, sentence coverage, compared with the P1.13b 600 ms
Hindi run (same clip, no gain, VAD 0.6).
"""
from __future__ import annotations

import json
import sys
from pathlib import Path

import numpy as np

from gnani_analyze import edit, norm_words
from gnani_coverage import FILLERS, align, words

ROOT = Path(__file__).resolve().parents[1]
COV = ROOT / "results" / "gnani" / "coverage"
DATA = ROOT / "data" / "gnani_live"


def empties(act, res):
    out = 0
    for k, (t0, a) in enumerate(act):
        if a == "speaking":
            t1 = next((t for t, b in act[k + 1:] if b == "idle"), None)
            if t1 is not None and not any(t0 - 0.05 <= r["received_s"] <= t1 + 0.05 for r in res):
                out += 1
    return out


def ami(run):
    meta = json.loads((DATA / "ami_TS3003a_1335_1438.json").read_text(encoding="utf-8"))
    utts = sorted(tuple(u) for u in meta["words"])
    ref_w, owner, spk_of = [], [], []
    for k, (s, e, spk, t) in enumerate(utts):
        for w in words(t):
            ref_w.append(w); owner.append(k); spk_of.append(spk)
    res = run["results"]
    hyp = [w for r in res for w in words(r["text"])]
    m = align(ref_w, hyp)
    content = np.array([w not in FILLERS for w in ref_w]); hit = np.array([x is not None for x in m])
    per = {}
    for spk in sorted(set(spk_of)):
        sel = np.array([s == spk for s in spk_of]) & content
        per[spk] = {"recall": float(hit[sel].mean()), "words": int(sel.sum())}
    short = [k for k, (s, e, *_) in enumerate(utts) if e - s < 1.0]
    long_ = [k for k, (s, e, *_) in enumerate(utts) if e - s >= 1.0]
    def rec_utts(ks):
        sel = np.array([o in ks for o in owner]) & content
        return float(hit[sel].mean()) if sel.any() else None
    # latency: receipt minus end of the last matched reference utterance in each phrase
    lat, pos = [], 0
    hyp_owner = [i for i, r in enumerate(res) for _ in words(r["text"])]
    for i, r in enumerate(res):
        ref_idx = [ri for ri, hj in enumerate(m) if hj is not None and hyp_owner[hj] == i]
        if ref_idx:
            end = max(utts[owner[ri]][1] for ri in ref_idx)
            lat.append(r["received_s"] - end)
    texts = [" ".join(words(r["text"])) for r in res]
    dup = sum(1 for i in range(1, len(texts)) if texts[i] and texts[i] == texts[i - 1])
    ref_c = [w for w, c in zip(ref_w, content) if c]
    hyp_c = [w for w in hyp if w not in FILLERS]
    return {"phrases": len(res), "content_recall": float(hit[content].mean()), "word_recall_all": float(hit.mean()),
            "recall_short_utts_lt1s": rec_utts(short), "recall_long_utts": rec_utts(long_), "per_speaker": per,
            "wer_content": edit(hyp_c, ref_c) / len(ref_c), "hyp_words": len(hyp), "ref_content_words": len(ref_c),
            "latency_median_s": float(np.median(lat)) if lat else None, "latency_p95_s": float(np.percentile(lat, 95)) if lat else None,
            "empty_segments": empties(run["activity"], res), "duplicate_phrases": dup,
            "languages": sorted({r["language"] or "-" for r in res})}


def hindi(run):
    meta = json.loads((DATA / "hi_cv_3spk.json").read_text(encoding="utf-8"))
    ref = " ".join(t for *_, t in sorted(tuple(u) for u in meta["words"]))
    hyp = " ".join(r["text"] for r in run["results"])
    rc = list("".join(norm_words(ref))); hc = list("".join(norm_words(hyp)))
    lat = []
    for r in run["results"]:
        ends = [e for s, e, *_ in meta["words"] if min(r["end_s"] + 0.3, e) - max(r["start_s"], s) > 0.3]
        if ends:
            lat.append(r["received_s"] - max(ends))
    cov = sum(any(min(r["end_s"], e) - max(r["start_s"], s) > 0.5 * (e - s) for r in run["results"]) for s, e, *_ in meta["words"])
    return {"phrases": len(run["results"]), "cer": edit(hc, rc) / len(rc), "sentences_covered": f"{cov}/{len(meta['words'])}",
            "latency_median_s": float(np.median(lat)) if lat else None, "empty_segments": empties(run["activity"], run["results"]),
            "languages": sorted({r["language"] or "-" for r in run["results"]})}


def main() -> int:
    out = {}
    for p in sorted(COV.glob("[A-F]*_*.json")):
        run = json.loads(p.read_text(encoding="utf-8"))
        if not isinstance(run, dict) or "clip" not in run:
            continue  # ledger / best_headers (Windows globbing is case-insensitive)
        if run["clip"].startswith("ami"):
            out[p.stem] = ami(run)
        elif run["clip"].startswith("noise"):
            out[p.stem] = {"phrases": len(run["results"]), "texts": [r["text"] for r in run["results"]],
                           "empty_segments": empties(run["activity"], run["results"])}
        else:
            out[p.stem] = hindi(run)
        out[p.stem]["headers"] = {k: v for k, v in run["headers"].items() if k.startswith("x-") or k in ("language_code", "format")}
    # Hindi reference point: P1.13b 600 ms run, Hindi part (no gain, VAD 0.6)
    old = json.loads((ROOT / "results" / "gnani" / "silence_600.json").read_text(encoding="utf-8"))
    c = old["reference"]["clips"][1]
    old_hi = {"results": [dict(r, start_s=r["start_s"] - c["start"], end_s=r["end_s"] - c["start"], received_s=r["received_s"] - c["start"])
                          for r in old["results"] if r["start_s"] >= c["start"] - 0.5],
              "activity": [(t - c["start"], a) for t, a in old["activity"] if t >= c["start"] - 0.5]}
    out["P1.13b_hindi_600ms_reference"] = hindi(old_hi)
    (COV / "analysis.json").write_text(json.dumps(out, ensure_ascii=False, indent=1), encoding="utf-8")
    for k, v in out.items():
        print(k, json.dumps({x: y for x, y in v.items() if x != "headers"}, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    sys.exit(main())
