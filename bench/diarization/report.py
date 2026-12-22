"""Turn bench/results/accuracy.json (+ perf.jsonl) into bench/results/report.md."""
from __future__ import annotations

import ast
import json
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1] / "results"


def pct(v):
    return "–" if v is None else f"{100 * v:.1f}"


def num(v, d=1):
    return "–" if v is None else f"{v:.{d}f}"


def main() -> None:
    acc = json.loads((ROOT / "accuracy.json").read_text())
    summ = {ast.literal_eval(k): v for k, v in acc["summary"].items()}
    models = sorted({k[0] for k in summ})
    scen = []
    for k in summ:
        if k[2] not in scen:
            scen.append(k[2])
    lines = ["# Speaker benchmark results", ""]
    lines.append("Tuned parameters (LibriSpeech dev-clean + AMI dev meetings IS1008a/ES2011a, VAD phrases):")
    for m, p in acc["params"].items():
        lines.append(f"- {m}: `{json.dumps(p)}` split_tau={acc.get('split_tau', {}).get(m)}")
    if acc.get("ceiling"):
        lines += ["", "## Phrase-level ceiling (perfect labels on VAD phrases; text of a phrase cannot be split)", "",
                  "| Scenario | Ceiling attribution |", "|---|---|"]
        for s, v in acc["ceiling"].items():
            lines.append(f"| {s} | {100 * sum(v) / len(v):.1f} |")
    lines += ["", "## Embedding model accuracy (EER, same/different speaker trials; lower is better)", "",
              "| Model | " + " | ".join(next(iter(acc["eer"].values())).keys()) + " |",
              "|---|" + "---|" * len(next(iter(acc["eer"].values())))]
    for m, r in acc["eer"].items():
        lines.append(f"| {m} | " + " | ".join(f"{100 * v['eer']:.2f}% ({v['speakers']} spk)" for v in r.values()) + " |")
    for seg, title in (("vad/window", "End-to-end v2: VAD phrases + window embeddings with split units (product-like)"),
                       ("vad/phrase", "End-to-end v1: VAD phrases, one embedding per phrase"),
                       ("oracle/phrase", "Oracle phrases (reference turns: embedding + clustering only)")):
        lines += ["", f"## {title}", "",
                  "Attribution = % of reference speaker-time with the correct label (Unknown and missed count as wrong). "
                  "Values are means over runs; `min` is the worst run.", "",
                  "| Scenario | Model | Runs | Min | Live attr | Final attr | Final min | Final DER | Ref/hyp spk (final) | Count right | False spk live/final | Merges | Unknown live/final | Missed | Short turns live/final |",
                  "|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|"]
        for s in scen:
            for m in models:
                v = summ.get((m, seg, s))
                if not v:
                    continue
                lines.append(
                    f"| {s} | {m} | {v['runs']} | {num(v['minutes'], 0)} | {pct(v['live_attr'])} | {pct(v['final_attr'])} | {pct(v['final_attr_min'])} | "
                    f"{pct(v['final_der'])} | {v['ref_speakers']}/{num(v['final_hyp_speakers'])} | {pct(v['count_correct_final'])} | "
                    f"{num(v['false_speakers_live'], 2)}/{num(v['false_speakers_final'], 2)} | {num(v['merges_final'], 2)} | "
                    f"{pct(v['unknown_live'])}/{pct(v['unknown_final'])} | {pct(v['missed'])} | {pct(v['short_live'])}/{pct(v['short_final'])} |")
    perf = ROOT / "perf.jsonl"
    if perf.exists():
        lines += ["", "## Performance records", "", "```"]
        lines += perf.read_text().splitlines()
        lines += ["```"]
    (ROOT / "report.md").write_text("\n".join(lines) + "\n", encoding="utf-8")
    print("\n".join(lines))


if __name__ == "__main__":
    main()
