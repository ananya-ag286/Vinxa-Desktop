"""Diagnostic: which AMI reference speech did Gnani cover, by speaker and level (600 ms run)."""
import json
import sys
from pathlib import Path

import numpy as np

from audio import SR, load, rms_db

ROOT = Path(__file__).resolve().parents[1]
ms = int(sys.argv[1]) if len(sys.argv) > 1 else 600
run = json.loads((ROOT / "results" / "gnani" / f"silence_{ms}.json").read_text(encoding="utf-8"))
clip = run["reference"]["clips"][0]
x = load(ROOT / "data" / "gnani_live" / f"{clip['name']}.wav")
turns = [t for t in run["reference"]["turns"] if t[1] <= clip["end"]]
ph = [(r["start_s"], r["end_s"]) for r in run["results"] if r["end_s"] <= clip["end"] + 1]
by = {}
for s, e, spk in turns:
    seg = x[int(s * SR):int(e * SR)]
    cov = sum(max(0, min(b, e) - max(a, s)) for a, b in ph) / (e - s)
    d = by.setdefault(spk, {"dur": 0, "cov": 0, "lvl": []})
    d["dur"] += e - s; d["cov"] += min(cov, 1) * (e - s); d["lvl"].append(rms_db(seg))
for spk, d in by.items():
    print(f"{spk}: {d['dur']:.1f} s speech, covered {100 * d['cov'] / d['dur']:.0f}%, median turn RMS {np.median(d['lvl']):.1f} dBFS")
print("phrase spans:", [(round(a, 1), round(b, 1)) for a, b in ph])
