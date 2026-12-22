"""Diagnostic: how well the VAD proxy covers reference speech and how often a phrase mixes speakers."""
import numpy as np

import segment
from scenarios import Pool, Spec, build

dev = Pool("librispeech_dev", "ls")
spk = dev.speakers(min_s=25)
sessions = [build(f"c{i}", [(dev, spk[i]), (dev, spk[i + 5]), (dev, spk[i + 9])], Spec(), i) for i in range(3)]
for thr in (0.5, 0.6):
    for pad in (0.0, 0.2):
        cov, mixed, n = [], 0, 0
        for s in sessions:
            ph = [(max(0, a - pad), b + pad) for a, b in segment.vad(s.audio, threshold=thr)]
            fr = np.zeros(int(s.duration * 100) + 1, bool)
            for a, b in ph:
                fr[int(a * 100):int(b * 100)] = True
            ref = np.zeros_like(fr)
            for a, b, _ in s.ref:
                ref[int(a * 100):int(b * 100)] = True
            cov.append((fr & ref).sum() / ref.sum())
            for a, b in ph:
                who = {l for ra, rb, l in s.ref if min(b, rb) - max(a, ra) > 0.3}
                mixed += len(who) > 1; n += 1
        print(f"threshold {thr} pad {pad}: coverage {np.mean(cov):.3f}, phrases {n}, mixed-speaker phrases {mixed / n:.2%}")
