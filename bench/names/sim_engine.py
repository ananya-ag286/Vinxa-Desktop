"""Reproducible synthetic comparison of the speaker-name engine, using the REAL engine (backend/app/names/engine.py).

Policies compared (Phase 3.2 part 1, duplicate-name safety):
  previous  = Phase 3.1 behaviour: a name whose uniqueness the reader never confirmed is treated as unique ("trust");
  current   = unknown duplicate visibility is uncertainty: such a name is withheld ("withhold", the default).
Synthetic meetings only (backend/tests/name_fixtures.py). All noise levels are assumptions, none is a measurement of Google Meet,
Zoom or Teams, and the results do not establish accuracy on real meetings.

Run (backend venv):  python bench/names/sim_engine.py [runs]
Columns: correct = speakers correctly named (coverage); shown-wrong = speakers who were offered a wrong or ambiguous name AT ANY
TIME; end-wrong = still wrong when the meeting ends; withheld = no suggestion; wrong-min = minutes per meeting during which at least
one wrong suggestion was visible; med/p90 = seconds from the start of the meeting to the correct suggestion."""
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
    Scenario("indicator only (miss 20%, false 8%)", captions=False, indicator=True),
    Scenario("indicator only, pinned tile 30%", captions=False, indicator=True, pin=0.3),
    Scenario("captions, one identity hidden (Guest)", hidden=(3,)),
    Scenario("captions, look-alike names (Sandeep/Sandip)", similar=True),
    Scenario("captions, heavy overlap (30%)", overlap=0.30),
    Scenario("captions, weak voice clusters (unknown 20%, wrong 15%)", unk=0.2, wrong=0.15),
    Scenario("captions, one voice split into two clusters", split=True),
    Scenario("captions, 6 participants", n=6),
    # --- duplicate names ---
    Scenario("DUP captions, reader reports the duplicate", dup=True),
    Scenario("DUP captions, reader cannot tell", dup=True, dup_flagged=False),
    Scenario("DUP captions, reader cannot tell, quiet 2nd person (4%)", dup=True, dup_flagged=False, quiet_dup=True),
    Scenario("DUP indicator only, reader cannot tell", captions=False, indicator=True, dup=True, dup_flagged=False),
    Scenario("DUP indicator only, reader reports it", captions=False, indicator=True, dup=True),
    Scenario("no duplicates, reader cannot tell (captions)", reports_duplicates=False),
    Scenario("no duplicates, reader cannot tell (indicator)", captions=False, indicator=True, reports_duplicates=False),
]
POLICIES = [("previous", "adaptive_trust"), ("current", "adaptive")]


def run(runs: int) -> None:
    print(f"{runs} synthetic 20-minute meetings per row, 4 speakers unless stated, evaluation every 5 s")
    print(f"{'scenario':58s} {'policy':9s} {'correct':>8s} {'shown-wrong':>11s} {'end-wrong':>9s} {'withheld':>9s} {'wrong-min':>9s} {'withdrawn':>9s} {'med':>5s} {'p90':>5s}")
    for scn in SCENARIOS:
        for label, preset in POLICIES:
            c = w = h = wf = 0
            exposure = wd = 0.0
            lat: list[float] = []
            for seed in range(runs):
                m = build(scn, 1000 + seed)
                got, fin, exp_s, nwd = simulate(m, Policy.preset(preset), step_s=5.0, with_exposure=True)
                cc, ww, hh, a, _ = score(m, got)
                c, w, h = c + cc, w + ww, h + hh
                wf += score(m, fin)[1]
                exposure += exp_s
                wd += nwd
                lat += a
            tot = c + w + h
            med = f"{np.median(lat):.0f}" if lat else "-"
            p90 = f"{np.percentile(lat, 90):.0f}" if lat else "-"
            print(f"{scn.name:58s} {label:9s} {c / tot:8.1%} {w / tot:11.1%} {wf / tot:9.1%} {h / tot:9.1%} {exposure / runs / 60:9.2f} {wd / runs:9.1f} {med:>5s} {p90:>5s}", flush=True)


if __name__ == "__main__":
    run(int(sys.argv[1]) if len(sys.argv) > 1 else 20)
