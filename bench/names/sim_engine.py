"""Reproducible synthetic comparison of speaker-name evidence policies, using the REAL engine (backend/app/names/engine.py).

Policies: timing_only (the Phase 3 research rule: speaking heartbeats only), text_fixed (caption text allowed, one fixed slow
threshold), adaptive (tiers A/B/C, see the engine docstring). Synthetic meetings only (backend/tests/name_fixtures.py): all
noise levels are assumptions, none is a measurement of Google Meet, Zoom or Teams.

Run (backend venv):  python bench/names/sim_engine.py [runs]
Reports accuracy among suggestions, coverage (speakers correctly named) and wrong-suggestion rate over speakers, plus median
and p90 time of the correct suggestion, from the start of the meeting and from the speaker's first words."""
from __future__ import annotations
import sys
from pathlib import Path

import numpy as np

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "backend"))
from app.names.engine import Policy  # noqa: E402
from tests.name_fixtures import Scenario, build, score, simulate  # noqa: E402

SCENARIOS = [
    Scenario("captions, clean names"),
    Scenario("captions, noisy (caption WER 40%, misses 30%)", caption_wer=0.4, caption_miss=0.3),
    Scenario("captions + OCR-misspelt names (10%)", ocr_name_err=0.10),
    Scenario("Devanagari captions and names", lang="hi", names="devanagari"),
    Scenario("mixed Hindi-English captions", lang="mixed"),
    Scenario("indicator only (miss 20%, false 8%)", captions=False, indicator=True),
    Scenario("indicator only, pinned tile 30%", captions=False, indicator=True, pin=0.3),
    Scenario("captions, one identity hidden (Guest)", hidden=(3,)),
    Scenario("captions, two people share a name (flagged)", dup=True),
    Scenario("captions, two people share a name (reader cannot tell)", dup=True, dup_flagged=False),
    Scenario("captions, look-alike names (Sandeep/Sandip)", similar=True),
    Scenario("captions, heavy overlap (30%)", overlap=0.30),
    Scenario("captions, weak voice clusters (unknown 20%, wrong 15%)", unk=0.2, wrong=0.15),
    Scenario("captions, one voice split into two clusters", split=True),
    Scenario("captions, 6 participants", n=6),
]
# (label, preset, evaluation cadence in seconds). 5 s is the production cadence (names/session.py EVAL_EVERY_MS).
POLICIES = [("timing_only", "timing_only", 5.0), ("text_fixed", "text_fixed", 5.0), ("adaptive", "adaptive", 5.0), ("adaptive@10s", "adaptive", 10.0)]


def run(runs: int) -> None:
    print(f"{runs} synthetic 20-minute meetings per row; cadence as labelled (5 s unless @10s); start-of-meeting latency in seconds")
    print(f"{'scenario':58s} {'policy':12s} {'correct':>8s} {'wrong':>7s} {'withheld':>9s} {'wrong@end':>9s} {'acc|sugg':>9s} {'med':>6s} {'p90':>6s} {'med-first':>9s}")
    for scn in SCENARIOS:
        for label, pol, step in POLICIES:
            c = w = h = wf = 0
            lat, latf = [], []
            for seed in range(runs):
                m = build(scn, 1000 + seed)
                got, fin = simulate(m, Policy.preset(pol), step_s=step, with_final=True)
                cc, ww, hh, a, b = score(m, got)
                wf += score(m, fin)[1]
                c, w, h = c + cc, w + ww, h + hh
                lat += a
                latf += b
            tot = c + w + h
            acc = c / (c + w) if c + w else float("nan")
            med = f"{np.median(lat):.0f}" if lat else "-"
            p90 = f"{np.percentile(lat, 90):.0f}" if lat else "-"
            medf = f"{np.median(latf):.0f}" if latf else "-"
            print(f"{scn.name:58s} {label:12s} {c / tot:8.1%} {w / tot:7.1%} {h / tot:9.1%} {wf / tot:9.1%} {acc:9.1%} {med:>6s} {p90:>6s} {medf:>9s}", flush=True)


if __name__ == "__main__":
    run(int(sys.argv[1]) if len(sys.argv) > 1 else 20)
