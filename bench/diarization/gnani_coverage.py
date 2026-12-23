"""Coverage forensics for the live Gnani runs (bench venv, no network, no credits).

1. Text-based word recall: align Gnani's words to the AMI reference words (IHM transcripts)
   with an edit-distance alignment. This needs no timestamps, so it separates "speech never
   transcribed" from "transcribed but timed wrongly". Reported for all words and for content
   words (fillers such as UM/UH/MM removed from the reference).
2. Timestamp check: for matched words, is the reference word inside the phrase span Vinxa
   derived for it (+-0.5 s)?
3. Loudness: per reference utterance, the loudest 32 ms frame RMS of the audio actually sent,
   compared with Gnani's documented start gate x-min-energy-threshold = 0.012 (about -38 dBFS);
   recall split by that level and by speaker.
4. Local VAD (Silero, same audio): does a local detector hear the missed utterances?
Writes bench/results/gnani/coverage.json.
"""
from __future__ import annotations

import json
import re
import sys
from pathlib import Path

import numpy as np

import segment
from audio import SR, load

ROOT = Path(__file__).resolve().parents[1]
RES = ROOT / "results" / "gnani"
DATA = ROOT / "data" / "gnani_live"
FILLERS = {"um", "uh", "mm", "hmm", "mm-hmm", "uh-huh", "um-hum", "mm-hm", "ah", "eh", "er", "erm", "hm"}
NUM = {"0": "zero", "1": "one", "2": "two", "3": "three", "4": "four", "5": "five", "6": "six", "7": "seven",
       "8": "eight", "9": "nine", "10": "ten", "12": "twelve", "20": "twenty", "25": "twenty five"}
GATE = 0.012


def words(t: str) -> list[str]:
    t = t.lower().replace("’", "'")
    t = re.sub(r"[^\w\s'-]", " ", t)
    out = []
    for w in t.split():
        w = w.strip("'-")
        if not w:
            continue
        out.extend(NUM.get(w, w).split())
    return out


def align(ref: list[str], hyp: list[str]) -> list[int | None]:
    """For each ref index, the matched hyp index (exact word match on the alignment path) or None."""
    n, m = len(ref), len(hyp)
    D = np.zeros((n + 1, m + 1), dtype=np.int32)
    D[:, 0] = np.arange(n + 1); D[0, :] = np.arange(m + 1)
    for i in range(1, n + 1):
        for j in range(1, m + 1):
            D[i, j] = min(D[i - 1, j] + 1, D[i, j - 1] + 1, D[i - 1, j - 1] + (ref[i - 1] != hyp[j - 1]))
    out: list[int | None] = [None] * n
    i, j = n, m
    while i > 0 and j > 0:
        if D[i, j] == D[i - 1, j - 1] + (ref[i - 1] != hyp[j - 1]):
            if ref[i - 1] == hyp[j - 1]:
                out[i - 1] = j - 1
            i, j = i - 1, j - 1
        elif D[i, j] == D[i - 1, j] + 1:
            i -= 1
        else:
            j -= 1
    return out


def main() -> int:
    report = {}
    for path in sorted(RES.glob("silence_*.json")):
        run = json.loads(path.read_text(encoding="utf-8"))
        clip = run["reference"]["clips"][0]
        assert clip["language"] == "en"
        a0, a1 = clip["start"], clip["end"]
        x = load(DATA / f"{clip['name']}.wav")
        utts = sorted((s - a0, e - a0, spk, t) for s, e, spk, t in run["reference"]["words"] if s >= a0 and e <= a1 + 0.01)
        ref_w, ref_meta = [], []
        for k, (s, e, spk, t) in enumerate(utts):
            ws = words(t)
            for q, w in enumerate(ws):
                tw = s + (e - s) * (q + 0.5) / len(ws)  # word time interpolated inside the utterance
                ref_w.append(w); ref_meta.append((k, spk, tw, w in FILLERS))
        res = [r for r in run["results"] if r["end_s"] <= a1 + 0.5]
        hyp_w, hyp_span = [], []
        for r in res:
            for w in words(r["text"]):
                hyp_w.append(w); hyp_span.append((r["start_s"] - a0, r["end_s"] - a0))
        m = align(ref_w, hyp_w)
        hit = np.array([x_ is not None for x_ in m])
        content = np.array([not f for *_, f in ref_meta])
        in_span = [hyp_span[j][0] - 0.5 <= ref_meta[i][2] <= hyp_span[j][1] + 0.5 for i, j in enumerate(m) if j is not None]
        # per utterance: recall, loudest frame RMS, local VAD
        vad = segment.vad(x, min_silence=0.6)
        frame = 512
        rows = []
        for k, (s, e, spk, t) in enumerate(utts):
            idx = [i for i, meta in enumerate(ref_meta) if meta[0] == k and not meta[3]]
            if not idx:
                continue
            seg = x[int(s * SR):int(e * SR)]
            nf = max(1, len(seg) // frame)
            rms = np.sqrt(np.mean(seg[: nf * frame].reshape(nf, frame) ** 2, axis=1)) if len(seg) >= frame else np.array([np.sqrt(np.mean(seg ** 2))])
            heard = any(min(b, e) - max(a, s) > 0.5 * (e - s) for a, b in vad)
            rows.append({"spk": spk, "dur": e - s, "n": len(idx), "hits": int(hit[idx].sum()),
                         "max_rms": float(rms.max()), "local_vad": heard})
        rows_a = rows

        def rec(sel):
            n = sum(r["n"] for r in sel)
            return (sum(r["hits"] for r in sel) / n if n else None), n
        by_spk = {}
        for spk in sorted({r["spk"] for r in rows_a}):
            sel = [r for r in rows_a if r["spk"] == spk]
            rr, n = rec(sel)
            by_spk[spk] = {"content_recall": rr, "words": n, "median_max_rms_dbfs": float(20 * np.log10(np.median([r["max_rms"] for r in sel])))}
        below = [r for r in rows_a if r["max_rms"] < GATE]
        above = [r for r in rows_a if r["max_rms"] >= GATE]
        missed = [r for r in rows_a if r["hits"] == 0]
        report[path.stem] = {
            "ref_words": len(ref_w), "ref_content_words": int(content.sum()), "hyp_words": len(hyp_w),
            "word_recall_all": float(hit.mean()), "word_recall_content": float(hit[content].mean()),
            "filler_share_of_ref": float(1 - content.mean()),
            "matched_words_inside_derived_span": float(np.mean(in_span)) if in_span else None,
            "utterances": len(rows_a), "utterances_fully_missed": len(missed),
            "recall_utt_max_rms_below_gate": rec(below), "recall_utt_max_rms_above_gate": rec(above),
            "missed_utts_heard_by_local_vad": sum(r["local_vad"] for r in missed),
            "missed_utts_below_gate": sum(r["max_rms"] < GATE for r in missed),
            "by_speaker": by_spk,
        }
        v = report[path.stem]
        print(f"{path.stem}: content recall {100 * v['word_recall_content']:.1f}% (all words {100 * v['word_recall_all']:.1f}%, fillers {100 * v['filler_share_of_ref']:.0f}% of ref); "
              f"matched words inside derived span {100 * v['matched_words_inside_derived_span']:.0f}%; "
              f"utterances {v['utterances']}, fully missed {v['utterances_fully_missed']} "
              f"(local VAD heard {v['missed_utts_heard_by_local_vad']}, below gate {v['missed_utts_below_gate']}); "
              f"recall below gate {v['recall_utt_max_rms_below_gate']}, above {v['recall_utt_max_rms_above_gate']}")
        for spk, d in by_spk.items():
            print(f"    {spk}: recall {100 * d['content_recall']:.0f}% of {d['words']} words, median loudest frame {d['median_max_rms_dbfs']:.1f} dBFS")
    (RES / "coverage.json").write_text(json.dumps(report, indent=1, default=str))
    return 0


if __name__ == "__main__":
    sys.exit(main())
