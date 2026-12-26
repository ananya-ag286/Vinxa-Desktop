"""Offline notes feasibility probe: rule-based decision / action-item extraction and extractive summary, no models, no network.

Runs on the AMI TS3003a excerpt (real 4-person meeting): once on the human reference text and once on the Whisper small transcript,
so the effect of ASR errors is visible. It prints what was extracted so a person can judge it; there is no labelled notes data on
this machine, so the output is a qualitative feasibility check, not a measured accuracy. Short hand-written English/Hindi/Hinglish
lines check that the cue lists fire at all (they are NOT a benchmark).
"""
from __future__ import annotations
import json
import re
import sys
import time
from collections import Counter
from pathlib import Path

import numpy as np

sys.path.insert(0, str(Path(__file__).resolve().parent))
from common import RESULTS, SETS, Monitor  # noqa: E402

DAYS = r"(monday|tuesday|wednesday|thursday|friday|saturday|sunday|tomorrow|tonight|today|next week|next month|end of (?:the )?(?:day|week|month)|by \w+day|कल|परसों|आज|सोमवार|मंगलवार|बुधवार|गुरुवार|शुक्रवार|शनिवार|रविवार|अगले हफ्ते|अगले सप्ताह|kal|parson|agle hafte|somvar|mangalvar|budhvar|guruvar|shukravar)"
DECISION = re.compile(r"\b(we (?:have )?decided|we(?:'ll| will) go with|let'?s go with|we agreed|we(?:'re| are) going (?:to|with)|the decision is|final(?:ly)? decision|it'?s settled|that'?s agreed|sounds good,? let'?s|तय (?:किया|हुआ)|फैसला|निर्णय|तय है|हम .{0,25}(?:करेंगे|चुनेंगे)|decide (?:kiya|kar liya|hua)|tay (?:kiya|hua)|final hai|faisla)\b|तय (?:किया|हुआ)|फैसला|निर्णय", re.I)
ACTION = re.compile(r"\b(i(?:'ll| will| can take| am going to)|i'?m going to|we need to|you need to|needs? to be|someone (?:should|needs to|has to)|can you|could you|please (?:send|check|make|update|prepare|share)|let me|action item|main .{0,30}(?:karunga|karungi|kar dunga|kar dungi|bhej dunga|bhej dungi)|(?:aap|tum) .{0,25}(?:kar dena|bhej dena|kar dijiye|bhej dijiye)|मैं .{0,30}(?:करूँगा|करूंगी|करूंगा|करूँगी|भेज दूँगा|भेज दूंगी)|आप .{0,25}(?:कर दीजिए|भेज दीजिए|कर दें))\b|करूँगा|करूंगी|करूंगा|करूँगी|कर दीजिए|भेज दीजिए|भेज दूँगा|भेज दूंगा|भेज दूँगी|भेज दूंगी", re.I)
DUE = re.compile(DAYS, re.I)
FILLER = re.compile(r"^(um+|uh+|yeah|okay|ok|right|mm+|so|and|but|yes|no)\b[\s,.]*$", re.I)


def tokens(s: str) -> list[str]:
    return re.findall(r"[\w\u0900-\u097f']+", s.lower())


def extract(utts: list[tuple[float, str, str]]):
    dec, act = [], []
    for t, spk, text in utts:
        if len(tokens(text)) < 4:
            continue
        if DECISION.search(text):
            dec.append({"t": round(t), "speaker": spk, "text": text})
        if ACTION.search(text):
            m = DUE.search(text)
            act.append({"t": round(t), "speaker": spk, "text": text, "due": m.group(0) if m else None})
    return dec, act


def textrank(utts, k=6, damping=0.85, iters=30):
    """Extractive summary: PageRank over a TF-IDF cosine graph of utterances (numpy only)."""
    docs = [tokens(u[2]) for u in utts]
    keep = [i for i, d in enumerate(docs) if len(d) >= 6 and not FILLER.match(utts[i][2])]
    if len(keep) < 2:
        return []
    vocab = {w: j for j, w in enumerate(sorted({w for i in keep for w in docs[i]}))}
    df = Counter(w for i in keep for w in set(docs[i]))
    X = np.zeros((len(keep), len(vocab)), dtype=np.float32)
    for r, i in enumerate(keep):
        for w, c in Counter(docs[i]).items():
            X[r, vocab[w]] = (1 + np.log(c)) * np.log(len(keep) / df[w] + 1)
    X /= np.linalg.norm(X, axis=1, keepdims=True) + 1e-9
    S = X @ X.T
    np.fill_diagonal(S, 0)
    S[S < 0.1] = 0
    P = S / (S.sum(1, keepdims=True) + 1e-9)
    r = np.ones(len(keep)) / len(keep)
    for _ in range(iters):
        r = (1 - damping) / len(keep) + damping * P.T @ r
    top = sorted(np.argsort(-r)[:k])
    return [{"t": round(utts[keep[i]][0]), "speaker": utts[keep[i]][1], "text": utts[keep[i]][2]} for i in top]


def main() -> None:
    ami = json.loads((SETS / "ami_10min.json").read_text(encoding="utf-8"))["items"][0]
    ref_utts = [(s, spk, t.lower().capitalize()) for s, e, spk, t in ami["utterances"]]
    acc = json.loads((RESULTS / "acc_b1.json").read_text(encoding="utf-8"))
    words = acc["models"]["small"]["sets"]["ami_10min"]["items"][0]["words"]
    # Whisper small transcript regrouped into utterances at pauses > 0.8 s (no speaker information offline without the labeller)
    hyp_utts, cur, last = [], [], None
    for ws, we, w, _p in words:
        if last is not None and ws - last > 0.8 and cur:
            hyp_utts.append((cur[0][0], "?", " ".join(x[2] for x in cur)))
            cur = []
        cur.append((ws, we, w))
        last = we
    if cur:
        hyp_utts.append((cur[0][0], "?", " ".join(x[2] for x in cur)))
    out = {}
    for name, utts in (("reference_text", ref_utts), ("whisper_small", hyp_utts)):
        with Monitor(interval=0.2) as mon:
            t = time.perf_counter()
            dec, act = extract(utts)
            summ = textrank(utts)
            dt = time.perf_counter() - t
        out[name] = {"utterances": len(utts), "seconds": dt, "decisions": dec[:12], "actions": act[:25], "n_decisions": len(dec), "n_actions": len(act),
                     "actions_with_due": sum(1 for a in act if a["due"]), "summary": summ, "rss_added_mb": mon.summary()["rss_added_peak_mb"]}
        print(f"{name}: {len(utts)} utterances, {len(dec)} decision candidates, {len(act)} action candidates ({out[name]['actions_with_due']} with a due word), {dt * 1000:.0f} ms")
    probes = ["We decided to use the blue dashboard design.", "I will send the report by Friday.", "Someone should check the audio devices.",
              "हमने तय किया कि हम नीला डिज़ाइन चुनेंगे।", "मैं कल तक रिपोर्ट भेज दूँगा।", "हम final design ke saath jayenge, ye tay hua.",
              "Main kal tak report bhej dunga.", "Aap ye file bhej dena parson tak.", "Maybe we could try a different colour.", "How is everyone doing today?"]
    d, a = extract([(i, "?", p) for i, p in enumerate(probes)])
    out["cue_check_handwritten"] = {"decisions": [x["text"] for x in d], "actions": [(x["text"], x["due"]) for x in a], "missed": [p for p in probes if p not in {x["text"] for x in d + a}]}
    (RESULTS / "notes_probe.json").write_text(json.dumps(out, indent=1, ensure_ascii=False), encoding="utf-8")


if __name__ == "__main__":
    main()
