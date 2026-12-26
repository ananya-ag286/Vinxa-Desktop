"""Offline speaker attribution: do Whisper word timestamps improve on phrase-level labels for phrases that hold two speakers?

Test conversations are built from LibriSpeech turns (public, CC-BY-4.0) with known reference turns, back-to-back speaking and some
overlap. Phrases are VAD phrases (as Gnani's would be). Three attributions are compared on the same words:
  A  phrase level   every word gets the label the PRODUCTION speaker service gives the phrase (what Vinxa does with Gnani today)
  B  word level     every word gets the label of the CAM++ window around it, matched to centroids that the production labels built
  C  hybrid         B only inside phrases where B itself sees two speakers, otherwise A
Truth for a word = the reference speaker whose turn contains the word's midpoint (words in overlaps or outside turns are excluded).
Nothing here is stored or sent anywhere; embeddings live in memory for the run.

    bench_attrib.py --model base --tag attrib_base
"""
from __future__ import annotations
import argparse
import sys
import time
from collections import Counter, defaultdict
from pathlib import Path

import numpy as np

sys.path.insert(0, str(Path(__file__).resolve().parent))
from common import MODELS, ROOT, SR, block_network, load_model, release, write_json  # noqa: E402

sys.path.insert(0, str(ROOT / "backend"))
from build_sets import production_gain  # noqa: E402
import scenarios  # noqa: E402
import segment  # noqa: E402
from app.speakers import SpeakerService  # noqa: E402

CAMPP = MODELS / "3dspeaker_speech_campplus_sv_zh_en_16k-common_advanced.onnx"


def conversation(kind: str, seed: int):
    man = scenarios.Pool("librispeech_test", "ls")
    spk = [s for s in man.speakers(min_s=60)][:12]
    rng = np.random.default_rng(seed)
    pick = list(rng.choice(spk, 4, replace=False))
    spec = {"rapid": scenarios.Spec(turns="short", gaps="rapid", overlap=0.0, degrade="clean", max_turns=170),
            "rapid_overlap": scenarios.Spec(turns="short", gaps="rapid", overlap=0.12, degrade="voip", max_turns=170),
            "rapid_long": scenarios.Spec(turns="long", gaps="rapid", overlap=0.0, degrade="clean", max_turns=60),
            "normal": scenarios.Spec(turns="mixed", gaps="normal", overlap=0.0, degrade="clean", max_turns=90)}[kind]
    s = scenarios.build(f"attrib_{kind}", [(man, p) for p in pick], spec, seed)
    return s.audio.astype(np.float32), s.ref


def truth_at(ref, t):
    hit = {s for a, b, s in ref if a <= t <= b}
    return next(iter(hit)) if len(hit) == 1 else None


def label_phrases(audio, phrases):
    """Production phrase-level labelling (real CAM++ model through backend/app/speakers) on a simulated clock."""
    svc = SpeakerService(CAMPP, True)
    svc.engine()
    sp = svc.create_session()
    pcm = np.round(audio * 32768).astype("<i2")
    out, pi, step = [], 0, SR // 10
    for i in range(0, len(pcm), step):
        sp.feed(pcm[i:i + step].tobytes(), int(i / SR * 1000))
        t = (i + step) / SR
        while pi < len(phrases) and phrases[pi][1] + 0.6 <= t:
            s, e = phrases[pi]
            out.append(sp.request_label(f"p{pi}", int(s * 1000), int(e * 1000)).result(timeout=30))
            pi += 1
    while pi < len(phrases):
        s, e = phrases[pi]
        out.append(sp.request_label(f"p{pi}", int(s * 1000), int(e * 1000)).result(timeout=30))
        pi += 1
    engine = svc.engine()
    return out, engine, sp, svc


def window_labels(engine, audio, s, e, centroids, keys, win, hop, floor):
    """Label sliding windows over [s, e]; returns [(centre_s, key or None)]."""
    rows = []
    t = s
    while t + 0.5 <= e + 1e-6:
        a, b = t, min(e, t + win)
        x = audio[int(a * SR):int(b * SR)]
        if len(x) >= int(0.6 * SR):
            v = engine.embed(x)
            sims = centroids @ v
            k = int(np.argmax(sims))
            rows.append(((a + b) / 2, keys[k] if sims[k] >= floor else None, float(sims[k])))
        t += hop
    return rows


def smooth(rows):
    labs = [k for _, k, _ in rows]
    out = []
    for i in range(len(labs)):
        w = [x for x in labs[max(0, i - 1):i + 2] if x is not None]
        out.append(Counter(w).most_common(1)[0][0] if w else None)
    return [(rows[i][0], out[i]) for i in range(len(rows))]


def word_label(rows, mid):
    if not rows:
        return None
    return min(rows, key=lambda r: abs(r[0] - mid))[1]


def run_kind(kind, seed, model, win, hop, floor):
    audio, ref = conversation(kind, seed)
    audio = production_gain(audio)
    phrases = segment.vad(audio, threshold=0.6, min_silence=0.4, max_speech=15.0, pad=0.0)
    labels, engine, sp, svc = label_phrases(audio, phrases)
    # session centroids from the production labels of phrases it did not flag as mixed (no reference information used)
    by_key = defaultdict(list)
    for (s, e), lab in zip(phrases, labels):
        if lab.key.startswith("remote-") and not lab.speaker_change and e - s >= 1.5:
            by_key[lab.key].append(engine.embed(audio[int(s * SR):int(e * SR)]))
    keys = sorted(by_key)
    centroids = np.array([np.mean(by_key[k], axis=0) / np.linalg.norm(np.mean(by_key[k], axis=0)) for k in keys]) if keys else np.zeros((1, 1))
    rows_out = []
    for (s, e), lab in zip(phrases, labels):
        x = audio[int(s * SR):int(e * SR)]
        segs, _ = model.transcribe(x, language="en", beam_size=1, temperature=0.0, condition_on_previous_text=False, word_timestamps=True,
                                   without_timestamps=False, no_speech_threshold=0.6)
        words = [(s + w.start, s + w.end, w.word.strip()) for sg in segs for w in (sg.words or []) if w.word.strip()]
        wl = smooth(window_labels(engine, audio, s, e, centroids, keys, win, hop, floor)) if keys else []
        for ws, we, txt in words:
            mid = (ws + we) / 2
            rows_out.append({"phrase": (s, e), "mid": mid, "ws": ws, "we": we, "truth": truth_at(ref, mid), "A": lab.key if lab.key != "unknown" else None,
                             "B": word_label(wl, mid), "flag": bool(lab.speaker_change), "B_sees_two": len({k for _, k in wl if k}) > 1})
    sp.close(); sp.release()
    # map each cluster key to the reference speaker that most of its words belong to
    votes = defaultdict(Counter)
    for r in rows_out:
        if r["truth"] and r["A"]:
            votes[r["A"]][r["truth"]] += 1
    mapping = {k: c.most_common(1)[0][0] for k, c in votes.items()}
    by_phrase = defaultdict(list)
    for r in rows_out:
        by_phrase[r["phrase"]].append(r)
    mixed = {p for p, rs in by_phrase.items() if len({r["truth"] for r in rs if r["truth"]}) >= 2}
    for r in rows_out:
        a, b = mapping.get(r["A"]), mapping.get(r["B"])
        r["Am"], r["Bm"] = a, b
        phrase_b_two = any(x["B_sees_two"] for x in by_phrase[r["phrase"]])
        r["Cm"] = b if phrase_b_two else a
    # boundary errors: first word of each new true speaker inside one phrase
    bound = []
    for (p, rs) in by_phrase.items():
        rs = sorted(rs, key=lambda r: r["mid"])
        for i in range(1, len(rs)):
            if rs[i]["truth"] and rs[i - 1]["truth"] and rs[i]["truth"] != rs[i - 1]["truth"]:
                turn_start = min((a for a, b, s_ in ref if s_ == rs[i]["truth"] and a <= rs[i]["mid"] <= b), default=None)
                if turn_start is not None:
                    pred = next((r["ws"] for r in rs[i:] if r["Bm"] == rs[i]["truth"]), None)
                    bound.append({"timestamp_err": abs(rs[i]["ws"] - turn_start), "B_switch_err": abs(pred - turn_start) if pred is not None else None})
    return rows_out, mixed, bound, {"phrases": len(phrases), "production_speakers": len(keys), "duration_min": len(audio) / SR / 60,
                                   "phrases_flagged_mixed_by_production": sum(l.speaker_change for l in labels)}


def acc(rows, key):
    use = [r for r in rows if r["truth"]]
    if not use:
        return {"words": 0}
    return {"words": len(use), "correct": float(np.mean([r[key] == r["truth"] for r in use])),
            "labelled": float(np.mean([r[key] is not None for r in use]))}


def main() -> None:
    block_network()
    ap = argparse.ArgumentParser()
    ap.add_argument("--model", default="base")
    ap.add_argument("--threads", type=int, default=6)
    ap.add_argument("--win", type=float, default=1.2)
    ap.add_argument("--hop", type=float, default=0.3)
    ap.add_argument("--floor", type=float, default=0.30)
    ap.add_argument("--tag", default="attrib")
    a = ap.parse_args()
    model = load_model(a.model, a.threads)
    result = {"args": vars(a), "kinds": {}}
    for kind, seed in (("rapid_long", 24), ("rapid", 21), ("rapid_overlap", 22), ("normal", 23)):
        t = time.perf_counter()
        rows, mixed, bound, meta = run_kind(kind, seed, model, a.win, a.hop, a.floor)
        in_mixed = [r for r in rows if r["phrase"] in mixed]
        in_plain = [r for r in rows if r["phrase"] not in mixed]
        ts = [b["timestamp_err"] for b in bound]
        bs = [b["B_switch_err"] for b in bound if b["B_switch_err"] is not None]
        result["kinds"][kind] = {"meta": meta, "words_total": len(rows), "phrases_with_two_speakers": len(mixed),
                                 "mixed_phrase_words": {m: acc(in_mixed, m) for m in ("Am", "Bm", "Cm")},
                                 "single_speaker_phrase_words": {m: acc(in_plain, m) for m in ("Am", "Bm", "Cm")},
                                 "all_words": {m: acc(rows, m) for m in ("Am", "Bm", "Cm")},
                                 "speaker_changes_inside_phrases": len(bound),
                                 "whisper_word_start_error_at_change_s": {"median": float(np.median(ts)) if ts else None, "p90": float(np.percentile(ts, 90)) if ts else None},
                                 "B_switch_point_error_s": {"median": float(np.median(bs)) if bs else None, "p90": float(np.percentile(bs, 90)) if bs else None,
                                                             "found": len(bs)},
                                 "production_flagged_mixed_recall": (float(np.mean([any(x["flag"] for x in rows if x["phrase"] == p) for p in mixed])) if mixed else None),
                                 "seconds": time.perf_counter() - t}
        print(kind, result["kinds"][kind]["mixed_phrase_words"], flush=True)
    write_json(f"{a.tag}.json", result)
    release(model)


if __name__ == "__main__":
    main()
