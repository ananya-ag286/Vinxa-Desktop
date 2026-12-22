"""Quick sanity check of the pipeline on one dev session (not a benchmark result)."""
import time

import numpy as np

import segment
from labeler import Embedder, Params, embed_phrases, label_session
from metrics import evaluate
from run_accuracy import MODEL_FILES, MODELS
from scenarios import Pool, Spec, build

dev = Pool("librispeech_dev", "ls")
spk = dev.speakers(min_s=25)
print(len(spk), "dev speakers")
s = build("check", [(dev, spk[0]), (dev, spk[5]), (dev, spk[9])], Spec(), 1)
print(f"session {s.duration:.1f} s, {len(s.ref)} turns")
t = time.time(); ph = segment.vad(s.audio); print(f"vad {len(ph)} phrases in {time.time() - t:.2f} s")
for name, f in MODEL_FILES.items():
    t = time.time(); emb = Embedder(str(MODELS / f)); print(f"{name}: load {time.time() - t:.2f} s, dim {emb.dim}")
    for seg, phr in (("oracle", segment.oracle(s.ref)), ("vad", ph)):
        embs, times = embed_phrases(emb, s.audio, phr, Params())
        live, final = label_session(phr, embs, Params())
        rl = evaluate(s.ref, [(a, b, l) for (a, b), l in zip(phr, live)], s.duration)
        rf = evaluate(s.ref, [(a, b, l) for (a, b), l in zip(phr, final)], s.duration)
        print(f"  {seg}: embed median {np.median([x for x in times if x]) * 1000:.0f} ms; live attr {rl.attribution:.3f} "
              f"spk {rl.hyp_speakers}; final attr {rf.attribution:.3f} spk {rf.hyp_speakers} der {rf.der:.3f} unk {rf.unknown_pct:.3f} miss {rf.missed_pct:.3f}")
