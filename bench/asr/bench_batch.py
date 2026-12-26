"""Batch accuracy and speed benchmark for faster-whisper (CPU, INT8) on the Phase 2 test sets.

    bench_batch.py accuracy --models tiny base small --beam 1 --tag acc_b1
    bench_batch.py langid   --models tiny base small
    bench_batch.py threads  --models base small --threads 2 4 6 8 12
    bench_batch.py halluc   --models tiny base small

Network access is blocked for the whole run. One model is loaded at a time and released before the next.
Results: bench/results/asr/<tag>.json (git-ignored).
"""
from __future__ import annotations
import argparse
import json
import sys
import time
from pathlib import Path

import numpy as np

sys.path.insert(0, str(Path(__file__).resolve().parent))
from common import SETS, SR, Monitor, StopExperiment, block_network, load_model, load_wav, network_attempts, release, wer_cer, write_json  # noqa: E402

LANG_OF = {"en": "en", "hi": "hi", "ami": "en"}
ALL_SETS = ["en_clean", "en_short", "en_quiet", "en_noise10", "en_voip", "en_phone",
            "hi_clean", "hi_short", "hi_quiet", "hi_noise10", "hi_phone", "hi_mixed", "ami_gnani_excerpt", "ami_10min"]


def set_lang(name: str) -> str:
    return LANG_OF[name.split("_")[0]]


def load_set(name: str) -> dict:
    return json.loads((SETS / f"{name}.json").read_text(encoding="utf-8"))


HI_PROMPT = "नमस्ते, यह एक हिंदी बातचीत है।"   # Devanagari prompt: biases the output script of Hindi speech
FALLBACK = (0.0, 0.2, 0.4, 0.6, 0.8, 1.0)


def transcribe(model, x, lang, beam, vad=False, words=False, multilingual=False, temp=0.0, prompt=None):
    t = time.perf_counter()
    segs, info = model.transcribe(x, language=lang, beam_size=beam, best_of=1, temperature=temp, condition_on_previous_text=False,
                                  vad_filter=vad, word_timestamps=words, without_timestamps=not words, multilingual=multilingual,
                                  no_speech_threshold=0.6, initial_prompt=prompt)
    out, ws = [], []
    for s in segs:
        out.append(s.text.strip())
        if words and s.words:
            ws += [(w.start, w.end, w.word.strip(), w.probability) for w in s.words]
    return " ".join(out).strip(), info, time.perf_counter() - t, ws


def accuracy(args) -> None:
    result = {"args": vars(args), "models": {}}
    for size in args.models:
        with Monitor() as mon:
            t = time.perf_counter()
            model = load_model(size, args.threads)
            load_s = time.perf_counter() - t
            sets = {}
            for name in args.sets:
                mon.check()
                s = load_set(name)
                lang = set_lang(name)
                refs, hyps, dec, audio, details = [], [], 0.0, 0.0, []
                long = name.startswith("ami")
                for it in s["items"]:
                    x = load_wav(it["wav"])
                    hyp, info, dt, ws = transcribe(model, x, None if args.lang == "auto" else lang, args.beam, vad=long or args.vad,
                                                   words=long, multilingual=args.multilingual,
                                                   temp=FALLBACK if args.fallback else 0.0, prompt=HI_PROMPT if (args.prompt and lang == "hi") else None)
                    refs.append(it["ref"]); hyps.append(hyp); dec += dt; audio += len(x) / SR
                    d = {"id": it["id"], "hyp": hyp, "detected": info.language, "p": round(info.language_probability, 3), "dec_s": round(dt, 3)}
                    if long:
                        d["words"] = ws
                    details.append(d)
                m = wer_cer(refs, hyps, lang)
                m.update({"audio_s": audio, "decode_s": dec, "rtf": dec / audio,
                          "lang_detect_acc": float(np.mean([d["detected"] == lang for d in details])) if args.lang == "auto" else None})
                sets[name] = {"metrics": m, "items": details}
                print(f"{size} {name}: WER {m.get('wer', float('nan')):.3f} CER {m.get('cer', float('nan')):.3f} RTF {m['rtf']:.2f}", flush=True)
            result["models"][size] = {"load_s": load_s, "sets": sets, "resources": mon.summary(), "network_attempts": network_attempts()}
        release(model)
    write_json(f"{args.tag}.json", result)


def langid(args) -> None:
    """Language identification on single clips (phrase-sized audio, as the streaming engine would see it)."""
    result = {"models": {}}
    clips = {"en": load_set("en_clean")["items"] + load_set("en_short")["items"],
             "hi": load_set("hi_clean")["items"] + load_set("hi_short")["items"] + load_set("hi_mixed")["items"]}
    sw = load_set("langswitch")["items"][0]
    sx = load_wav(sw["wav"])
    for size in args.models:
        model = load_model(size, args.threads)
        rows = {"en": [], "hi": [], "hi_mixed": [], "en_noise10": [], "hi_noise10": []}
        for lang, items in clips.items():
            for it in items:
                x = load_wav(it["wav"])
                _, info, _, _ = transcribe(model, x, None, 1)
                key = "hi_mixed" if it["id"] in {i["id"] for i in load_set("hi_mixed")["items"]} else lang
                rows[key].append((info.language, info.language_probability, it["dur"]))
        for nm, lang in (("en_noise10", "en"), ("hi_noise10", "hi")):
            for it in load_set(nm)["items"]:
                _, info, _, _ = transcribe(model, load_wav(it["wav"]), None, 1)
                rows[nm].append((info.language, info.language_probability, it["dur"]))
        # utterance-level switching stream: detect per reference utterance (phrase-level detection)
        sw_rows = []
        for r in sw["refs"]:
            seg = sx[int(r["start"] * SR):int(r["end"] * SR)]
            _, info, _, _ = transcribe(model, seg, None, 1)
            sw_rows.append((r["lang"], info.language, info.language_probability))
        want = {"en": "en", "hi": "hi", "hi_mixed": "hi", "en_noise10": "en", "hi_noise10": "hi"}
        summ = {k: {"n": len(v), "accuracy": float(np.mean([a == want[k] for a, _, _ in v])) if v else None,
                    "mean_confidence": float(np.mean([p for _, p, _ in v])) if v else None,
                    "accuracy_under_3s": (float(np.mean([a == want[k] for a, _, d in v if d < 3])) if any(d < 3 for _, _, d in v) else None)}
                for k, v in rows.items()}
        confusions = {k: sorted({a for a, _, _ in v if a != want[k]}) for k, v in rows.items()}
        summ["switch_stream_phrase_level"] = {"n": len(sw_rows), "accuracy": float(np.mean([w == g for w, g, _ in sw_rows]))}
        result["models"][size] = {"summary": summ, "wrong_languages": confusions, "network_attempts": network_attempts()}
        print(size, json.dumps({k: (round(v["accuracy"], 3) if v["accuracy"] is not None else None) for k, v in summ.items()}), flush=True)
        release(model)
    write_json(f"{args.tag}.json", result)


def threads(args) -> None:
    """Decode speed, process CPU and RSS against thread count (same audio, identical output)."""
    items = load_set("en_clean")["items"][:15]
    audio = [load_wav(i["wav"]) for i in items]
    total = sum(len(a) for a in audio) / SR
    result = {"audio_s": total, "models": {}}
    for size in args.models:
        result["models"][size] = {}
        for th in args.threads:
            with Monitor() as mon:
                t = time.perf_counter()
                model = load_model(size, th)
                load_s = time.perf_counter() - t
                transcribe(model, audio[0], "en", 1)            # warm-up (first call allocates)
                t = time.perf_counter()
                lat = []
                for x in audio:
                    s = time.perf_counter()
                    transcribe(model, x, "en", 1)
                    lat.append((time.perf_counter() - s, len(x) / SR))
                dt = time.perf_counter() - t
                mon.check()
            r = mon.summary()
            result["models"][size][str(th)] = {"load_s": load_s, "rtf": dt / total, "per_call_ms_p50": 1000 * float(np.median([a for a, _ in lat])),
                                               "per_call_ms_p95": 1000 * float(np.percentile([a for a, _ in lat], 95)), **r}
            print(f"{size} threads={th}: RTF {dt / total:.2f} cpu {r['proc_cpu_pct_of_system_avg']:.0f}% rss+ {r['rss_added_peak_mb']:.0f} MB", flush=True)
            release(model)
    write_json(f"{args.tag}.json", result)


def halluc(args) -> None:
    """Non-speech audio: how many words does each configuration invent? (default decoding vs Vinxa-style decoding, VAD on/off)"""
    files = {"silence_10min": SETS / "nonspeech" / "silence_10min.wav", "pink_-50dB_10min": SETS / "nonspeech" / "pink_minus50dB_10min.wav",
             "ami_roomtone": SETS / "nonspeech" / "ami_roomtone.wav"}
    result = {"models": {}}
    for size in args.models:
        model = load_model(size, args.threads)
        result["models"][size] = {}
        for fname, path in files.items():
            x = load_wav(path)
            for vad in (False, True):
                for style in ("vinxa", "default"):
                    t = time.perf_counter()
                    kw = dict(language="en", beam_size=1 if style == "vinxa" else 5, vad_filter=vad, word_timestamps=False)
                    if style == "vinxa":
                        kw |= dict(temperature=0.0, condition_on_previous_text=False, no_speech_threshold=0.6)
                    segs, _ = model.transcribe(x, **kw)
                    texts = [s.text.strip() for s in segs if s.text.strip()]
                    words = " ".join(texts).split()
                    uniq = len(set(texts))
                    result["models"][size][f"{fname}|vad={int(vad)}|{style}"] = {
                        "minutes": len(x) / SR / 60, "segments": len(texts), "words": len(words), "words_per_min": len(words) / (len(x) / SR / 60),
                        "repeated_segments": len(texts) - uniq, "decode_s": time.perf_counter() - t, "examples": texts[:3]}
                    print(size, fname, f"vad={vad}", style, len(words), "words", flush=True)
        release(model)
    write_json(f"{args.tag}.json", result)


def main() -> None:
    block_network()
    ap = argparse.ArgumentParser()
    ap.add_argument("mode", choices=["accuracy", "langid", "threads", "halluc"])
    ap.add_argument("--models", nargs="+", default=["tiny", "base", "small"])
    ap.add_argument("--sets", nargs="+", default=ALL_SETS)
    ap.add_argument("--threads", nargs="+", type=int, default=[6])
    ap.add_argument("--beam", type=int, default=1)
    ap.add_argument("--lang", choices=["fixed", "auto"], default="fixed")
    ap.add_argument("--vad", action="store_true")
    ap.add_argument("--multilingual", action="store_true")
    ap.add_argument("--prompt", action="store_true", help="Devanagari initial prompt for Hindi sets")
    ap.add_argument("--fallback", action="store_true", help="faster-whisper default temperature fallback (compression ratio / log-prob retries)")
    ap.add_argument("--tag", default=None)
    a = ap.parse_args()
    a.tag = a.tag or a.mode
    try:
        if a.mode == "threads":
            threads(a)
        else:
            a.threads = a.threads[0]
            {"accuracy": accuracy, "langid": langid, "halluc": halluc}[a.mode](a)
    except StopExperiment as e:
        print("STOPPED by the memory guard:", e)
        sys.exit(3)


if __name__ == "__main__":
    main()
