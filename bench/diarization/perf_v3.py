"""Extra CPU of the v3b labelling logic over v2 (embedding cost is identical: same windows/model).
Times live assignment per phrase and the stop-time refine on cached AMI window embeddings
(42.6 min, 2 meetings) and on a synthetic 60-minute equivalent. Appends to results/perf.jsonl."""
import json
import time
from pathlib import Path

import numpy as np
import psutil

from labeler import ParamsV3, TrackerV3, refine, units_for
from run_accuracy import RESULTS, embed_all, phrases_for, test_sessions
from run_perf import emit


def main():
    p = ParamsV3(**json.loads((RESULTS / "v3b_params.json").read_text()))
    tests = [t for t in test_sessions() if t[0] == "ami_real_meeting_4spk"]
    ph = {s.name: phrases_for(s, "vad") for _, s, _ in tests}
    te = embed_all("campplus_zh_en", "window", [(f"test_vad_{s.name}", s.audio, ph[s.name]) for _, s, _ in tests], 2)
    units = []
    for _, s, _ in tests:
        for (a, b), W in zip(ph[s.name], te[f"test_vad_{s.name}"][0]):
            units += units_for(W, b - a, p.split_tau)
    minutes = sum(s.duration for _, s, _ in tests) / 60
    rng = np.random.default_rng(0)
    for label, U in (("ami_42.6min", units), ("synthetic_60min", [units[i] for i in rng.integers(len(units), size=int(len(units) * 60 / minutes))])):
        tr = TrackerV3(p)
        t = time.process_time(); live = []
        per = []
        for e, d in U:
            t1 = time.perf_counter(); c, _ = tr.assign(e, d); per.append((time.perf_counter() - t1) * 1000); live.append(c)
        live_cpu = time.process_time() - t
        rss0 = psutil.Process().memory_info().rss
        t = time.perf_counter(); refine(U, live, p); stop = time.perf_counter() - t
        emit({"mode": "v3b_logic", "data": label, "units": len(U), "assign_ms_p50": float(np.percentile(per, 50)),
              "assign_ms_p95": float(np.percentile(per, 95)), "assign_ms_max": float(np.max(per)),
              "live_logic_cpu_s_total": live_cpu, "stop_refine_s": stop,
              "rss_delta_mb": (psutil.Process().memory_info().rss - rss0) / 1e6})


if __name__ == '__main__':
    main()
