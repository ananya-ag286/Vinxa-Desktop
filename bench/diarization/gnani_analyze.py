"""Analyse the live Gnani runs (bench venv). Writes bench/results/gnani/analysis.json.

For each x-min-silence-ms setting and each clip (AMI English meeting, Hindi conversation):
phrase counts and lengths, mixed-speaker phrases, phrase-level ceiling, live and corrected
attribution with CAM++ on the real Gnani phrases, caption latency, transcription accuracy
(English WER vs AMI reference words, Hindi CER vs Common Voice sentences), completeness,
fragmentation and readability. The same Silero-VAD proxy is computed on the same audio for comparison.
"""
from __future__ import annotations

import json
import re
import sys
import unicodedata
from pathlib import Path

import numpy as np

import segment
from audio import SR, load
from labeler import Embedder, Params, ParamsV3, embed_windows, label_session_v2, label_session_v3
from metrics import evaluate

ROOT = Path(__file__).resolve().parents[1]
RES = ROOT / "results" / "gnani"
DATA = ROOT / "data" / "gnani_live"
SETTINGS = [600, 400, 300]


def stream_audio(ref) -> np.ndarray:
    parts, pos = [], 0.0
    for c in ref["clips"]:
        if c["start"] > pos:
            parts.append(np.zeros(int(round((c["start"] - pos) * SR)), dtype=np.float32))
        x = load(DATA / f"{c['name']}.wav")
        parts.append(x); pos = c["start"] + len(x) / SR
    return np.concatenate(parts)


def norm_words(t: str) -> list[str]:
    t = unicodedata.normalize("NFC", t.lower())
    t = re.sub(r"[^\w\s']", " ", t)
    return [w for w in t.split() if w]


def edit(a: list, b: list) -> int:
    d = list(range(len(b) + 1))
    for i in range(1, len(a) + 1):
        prev, d[0] = d[0], i
        for j in range(1, len(b) + 1):
            cur = d[j]
            d[j] = min(d[j] + 1, d[j - 1] + 1, prev + (a[i - 1] != b[j - 1]))
            prev = cur
    return d[-1]


def mixed(ph, turns, min_ov=0.3):
    out = []
    for a, b in ph:
        who = {spk for s, e, spk in turns if min(b, e) - max(a, s) >= min_ov}
        out.append(len(who) > 1)
    return out


def ceiling_full(turns, ph, dur):
    hyp = []
    for a, b in ph:
        ov = {}
        for s, e, spk in turns:
            o = min(b, e) - max(a, s)
            if o > 0:
                ov[spk] = ov.get(spk, 0) + o
        hyp.append((a, b, max(ov, key=ov.get) if ov else None))
    return evaluate(turns, hyp, dur)


def ceiling(turns, ph, dur):
    return ceiling_full(turns, ph, dur).attribution


def main() -> int:
    acc = json.loads((ROOT / "results" / "accuracy.json").read_text())
    p = Params(**acc["params"]["campplus_zh_en/window"]); split_tau = acc["split_tau"]["campplus_zh_en/window"]
    emb = Embedder(str(ROOT / "models" / "3dspeaker_speech_campplus_sv_zh_en_16k-common_advanced.onnx"))
    p3 = ParamsV3(**json.loads((ROOT / "results" / "v3b_params.json").read_text()))
    report = {}
    audio = None
    for ms in SETTINGS:
        run = json.loads((RES / f"silence_{ms}.json").read_text(encoding="utf-8"))
        ref = run["reference"]
        if audio is None:
            audio = stream_audio(ref)
        for clip in ref["clips"]:
            a0, a1 = clip["start"], clip["end"]
            turns = [(s - a0, e - a0, spk) for s, e, spk in ref["turns"] if s >= a0 and e <= a1 + 0.01]
            words = [(s - a0, e - a0, spk, t) for s, e, spk, t in ref["words"] if s >= a0 and e <= a1 + 0.01]
            res = [r for r in run["results"] if a0 - 0.5 <= (r["start_s"] + r["end_s"]) / 2 <= a1 + 0.5]
            ph = [(max(0.0, r["start_s"] - a0), min(a1 - a0, r["end_s"] - a0)) for r in res]
            x = audio[int(a0 * SR):int(a1 * SR)]
            dur = len(x) / SR
            # caption latency: receipt time minus true end of the last reference speech inside the phrase
            lat = []
            for r, (a, b) in zip(res, ph):
                # end of the reference speech that lies inside the phrase (a turn cut mid-way by
                # the phrase end counts up to the phrase end)
                ends = [min(e, b + 0.3) for s, e, _ in turns if min(b, e) - max(a, s) > 0.1]
                if ends:
                    lat.append(r["received_s"] - (max(ends) + a0))
            W, _ = embed_windows(emb, x, ph, p.min_embed_s)
            live, final, mix_flag = label_session_v2(ph, W, p, split_tau)
            rl = evaluate(turns, [(a, b, l) for (a, b), l in zip(ph, live)], dur)
            rf = evaluate(turns, [(a, b, l) for (a, b), l in zip(ph, final)], dur)
            l3, f3, _ = label_session_v3(ph, W, p3)
            rl3 = evaluate(turns, [(a, b, l) for (a, b), l in zip(ph, l3)], dur)
            rf3 = evaluate(turns, [(a, b, l) for (a, b), l in zip(ph, f3)], dur)
            m = mixed(ph, turns)
            # transcription
            hyp_text = " ".join(r["text"] for r in res)
            ref_text = " ".join(t for *_, t in sorted(words))
            if clip["language"] == "en":
                hw, rw = norm_words(hyp_text), norm_words(ref_text)
                err = edit(hw, rw) / max(len(rw), 1)
                metric = "WER"
            else:
                hw = list("".join(norm_words(hyp_text))); rw = list("".join(norm_words(ref_text)))
                err = edit(hw, rw) / max(len(rw), 1)
                metric = "CER (Latin-script English words in output count as errors)"
            covered = 0.0
            for s, e, *_ in words:
                if any(min(b, e) - max(a, s) > 0.5 * (e - s) for a, b in ph):
                    covered += 1
            lens = [b - a for a, b in ph]
            n_words = [len(r["text"].split()) for r in res]
            end_punct = [bool(re.search(r"[.?!।]\s*$", r["text"])) for r in res]
            vad_ph = segment.vad(x, min_silence=ms / 1000)
            key = f"{ms}/{clip['name']}"
            report[key] = {
                "silence_ms": ms, "clip": clip["name"], "language": clip["language"], "duration_s": dur,
                "ref_turns": len(turns), "ref_speakers": len({t[2] for t in turns}),
                "phrases": len(ph), "phrase_len_median_s": float(np.median(lens)), "phrase_len_max_s": float(np.max(lens)),
                "phrases_under_1s_pct": 100 * float(np.mean(np.array(lens) < 1.0)),
                "phrases_per_ref_turn": len(ph) / max(len(turns), 1),
                "mixed_phrases_pct": 100 * float(np.mean(m)), "mixed_flagged_pct": 100 * float(np.mean(mix_flag)),
                "ceiling_attr": ceiling(turns, ph, dur),
                "ref_speech_in_phrases_pct": 100 * ceiling_full(turns, ph, dur).coverage,
                "ceiling_within_phrases": ceiling_full(turns, ph, dur).labelled_precision,
                "live_attr": rl.attribution, "final_attr": rf.attribution,
                "live_precision": rl.labelled_precision, "final_precision": rf.labelled_precision,
                "v3b_live_attr": rl3.attribution, "v3b_final_attr": rf3.attribution,
                "v3b_live_precision": rl3.labelled_precision, "v3b_final_precision": rf3.labelled_precision,
                "v3b_final_speakers": rf3.hyp_speakers, "v3b_false_speakers": rf3.false_speakers,
                "final_hyp_speakers": rf.hyp_speakers, "false_speakers_final": rf.false_speakers, "merges_final": rf.merges,
                "missed_pct": 100 * rf.missed_pct,
                "latency_s_median": float(np.median(lat)) if lat else None,
                "latency_s_p95": float(np.percentile(lat, 95)) if lat else None,
                "transcription_metric": metric, "transcription_error": err,
                "ref_units_covered_pct": 100 * covered / max(len(words), 1),
                "words_per_phrase_median": float(np.median(n_words)), "phrases_le2_words_pct": 100 * float(np.mean(np.array(n_words) <= 2)),
                "phrases_ending_punct_pct": 100 * float(np.mean(end_punct)),
                "vad_proxy_phrases": len(vad_ph), "vad_proxy_mixed_pct": 100 * float(np.mean(mixed(vad_ph, turns))),
                "vad_proxy_ceiling": ceiling(turns, vad_ph, dur),
                "texts": [r["text"] for r in res],
            }
    (RES / "analysis.json").write_text(json.dumps(report, ensure_ascii=False, indent=1), encoding="utf-8")
    cols = ["phrases", "phrase_len_median_s", "phrases_under_1s_pct", "mixed_phrases_pct", "ref_speech_in_phrases_pct",
            "ceiling_within_phrases", "ceiling_attr", "live_attr", "final_attr", "v3b_live_attr", "v3b_final_attr",
            "v3b_final_precision", "v3b_final_speakers", "latency_s_median", "latency_s_p95", "transcription_error", "ref_units_covered_pct",
            "phrases_le2_words_pct", "phrases_ending_punct_pct", "vad_proxy_mixed_pct", "vad_proxy_ceiling"]
    for k, v in report.items():
        print(k, {c: (round(v[c], 3) if isinstance(v[c], float) else v[c]) for c in cols})
    return 0


if __name__ == "__main__":
    sys.exit(main())
