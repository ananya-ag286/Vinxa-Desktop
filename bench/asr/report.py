"""Print the Phase 2 benchmark tables from bench/results/asr/*.json (UTF-8 markdown to stdout)."""
from __future__ import annotations
import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from common import RESULTS, SETS  # noqa: E402

MODELS = ["tiny", "base", "small"]


def load(name):
    p = RESULTS / f"{name}.json"
    return json.loads(p.read_text(encoding="utf-8")) if p.exists() else None


def accuracy_table(tag, title, metric="wer"):
    r = load(tag)
    if not r:
        return
    sets = list(next(iter(r["models"].values()))["sets"])
    print(f"\n### {title}\n")
    print("| set | n | " + " | ".join(f"{m} {metric.upper()}" for m in MODELS if m in r["models"]) + " | " + " | ".join(f"{m} RTF" for m in MODELS if m in r["models"]) + " |")
    print("|---|---|" + "---|" * (2 * len(r["models"])))
    for s in sets:
        ms = [r["models"][m]["sets"][s]["metrics"] for m in MODELS if m in r["models"]]
        print(f"| {s} | {ms[0].get('n')} | " + " | ".join(f"{x.get(metric, float('nan')) * 100:.1f}%" for x in ms) + " | " + " | ".join(f"{x['rtf']:.2f}" for x in ms) + " |")
    print("\nresources:", {m: {k: round(v, 1) if isinstance(v, float) else v for k, v in r["models"][m]["resources"].items() if k in ("proc_cpu_pct_of_system_avg", "rss_added_peak_mb", "sys_avail_min_mb")} for m in r["models"]})
    print("load_s:", {m: round(r["models"][m]["load_s"], 2) for m in r["models"]}, "network attempts:", {m: r["models"][m]["network_attempts"] for m in r["models"]})


def script_share(text: str) -> float:
    letters = [c for c in text if c.isalpha() or "\u0900" <= c <= "\u097f"]
    dev = [c for c in letters if "\u0900" <= c <= "\u097f"]
    return len(dev) / len(letters) if letters else 0.0


def hindi_script(tag):
    r = load(tag)
    if not r:
        return
    print(f"\n### Output script on Hindi sets ({tag}): share of letters in Devanagari\n")
    for m in MODELS:
        if m not in r["models"]:
            continue
        row = {}
        for s, v in r["models"][m]["sets"].items():
            if s.startswith("hi_"):
                hyp = " ".join(i["hyp"] for i in v["items"])
                row[s] = round(script_share(hyp), 2)
        print(m, row)


def main() -> None:
    accuracy_table("acc_b1", "Primary run: beam 1, language fixed, INT8, 6 threads (WER)")
    accuracy_table("acc_b1", "Primary run (CER)", "cer")
    hindi_script("acc_b1")
    accuracy_table("acc_b1_hiprompt", "Hindi with a Devanagari initial prompt (WER)")
    accuracy_table("acc_b1_hiprompt", "Hindi with a Devanagari initial prompt (CER)", "cer")
    accuracy_table("acc_b1_auto", "Language auto-detect (WER)")
    accuracy_table("acc_b5", "Beam 5 (WER)")
    ld = load("langid")
    if ld:
        print("\n### Language identification accuracy (phrase-sized audio)\n")
        for m in MODELS:
            s = ld["models"].get(m, {}).get("summary")
            if s:
                print(m, {k: (round(v["accuracy"], 3) if v.get("accuracy") is not None else None) for k, v in s.items()}, "wrong:", ld["models"][m]["wrong_languages"])
    th = load("threads")
    if th:
        print("\n### Threads (15 English clips, fixed language, beam 1)\n")
        for m, d in th["models"].items():
            for t, v in d.items():
                print(f"{m} threads={t}: RTF {v['rtf']:.2f}, p50 call {v['per_call_ms_p50']:.0f} ms, p95 {v['per_call_ms_p95']:.0f} ms, cpu {v['proc_cpu_pct_of_system_avg']:.0f}% of system, rss+ {v['rss_added_peak_mb']:.0f} MB, load {v['load_s']:.1f} s")
    hl = load("halluc")
    if hl:
        print("\n### Non-speech audio: words invented per minute\n")
        for m, d in hl["models"].items():
            for k, v in d.items():
                print(f"{m} {k}: {v['words']} words ({v['words_per_min']:.1f}/min), {v['segments']} segments, repeated {v['repeated_segments']}, e.g. {v['examples'][:2]}")


if __name__ == "__main__":
    main()
