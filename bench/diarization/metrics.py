"""Frame-based speaker metrics (10 ms frames, no collar, overlap included).

Reference: list of (start_s, end_s, speaker). Hypothesis: list of phrases (start_s, end_s, label)
where label is a speaker id or None ("Unknown Speaker"). Speech the segmenter missed has no phrase.

Product metric ("attribution accuracy"): share of reference speaker-time whose phrase carries
the label mapped to that speaker. Each speaker's time counts separately, so overlapped speech
counts once per speaker and a single phrase label can only be right for one of them.
Unknown and missed speech count as not correctly attributed.
"""
from __future__ import annotations

from dataclasses import dataclass, field
from itertools import permutations

import numpy as np

FRAME = 0.01


def _frames(t: float) -> int:
    return int(round(t / FRAME))


def hungarian(cost: np.ndarray) -> list[tuple[int, int]]:
    """Minimum-cost assignment for a small rectangular matrix (rows <= 8 or brute force fallback)."""
    n_r, n_c = cost.shape
    if n_r == 0 or n_c == 0:
        return []
    if n_r > n_c:
        return [(r, c) for c, r in hungarian(cost.T)]
    best, best_perm = None, None
    if n_c <= 9:
        for perm in permutations(range(n_c), n_r):
            s = sum(cost[r, perm[r]] for r in range(n_r))
            if best is None or s < best:
                best, best_perm = s, perm
        return [(r, best_perm[r]) for r in range(n_r)]
    # Greedy fallback for many clusters (rare: max 8 speakers in the product).
    pairs, used_r, used_c = [], set(), set()
    for idx in np.argsort(cost, axis=None):
        r, c = divmod(int(idx), n_c)
        if r not in used_r and c not in used_c:
            pairs.append((r, c)); used_r.add(r); used_c.add(c)
    return pairs


@dataclass
class Result:
    ref_speakers: int
    hyp_speakers: int            # clusters holding >= 2% of labelled time
    hyp_speakers_raw: int        # every cluster label used
    attribution: float           # product metric (unknown + missed count as wrong)
    attribution_excl_overlap: float
    der: float
    miss: float
    false_alarm: float
    confusion: float
    unknown_pct: float           # reference speaker-time labelled Unknown
    missed_pct: float            # reference speaker-time with no phrase at all
    false_speakers: int          # clusters (>= 2% or >= 3 s) not mapped to any reference speaker
    merges: int                  # reference speakers whose majority cluster belongs to another speaker
    short_turn_attribution: float | None  # reference turns < 1.5 s
    short_turn_count: int
    mapping: dict = field(default_factory=dict)
    labelled_precision: float = 0.0  # correct / reference speaker-time inside labelled phrases
    coverage: float = 0.0            # reference speaker-time inside labelled phrases / all


def evaluate(ref: list[tuple[float, float, str]], hyp: list[tuple[float, float, object]],
             total_s: float, uem: tuple[float, float] | None = None) -> Result:
    n = _frames(total_s) + 1
    refs = sorted({s for _, _, s in ref})
    rid = {s: i for i, s in enumerate(refs)}
    R = np.zeros((len(refs), n), dtype=bool)
    for s, e, spk in ref:
        R[rid[spk], _frames(s):_frames(e)] = True
    labels = sorted({l for _, _, l in hyp if l is not None}, key=str)
    hid = {l: i for i, l in enumerate(labels)}
    H = np.zeros((len(labels), n), dtype=bool)
    U = np.zeros(n, dtype=bool)   # Unknown phrases
    covered = np.zeros(n, dtype=bool)
    for s, e, l in hyp:
        a, b = _frames(s), _frames(e)
        covered[a:b] = True
        if l is None:
            U[a:b] = True
        else:
            H[hid[l], a:b] = True
    if uem:
        mask = np.zeros(n, dtype=bool); mask[_frames(uem[0]):_frames(uem[1])] = True
        R &= mask; H &= mask; U &= mask; covered &= mask
    ref_time = R.sum(axis=1).astype(float)
    total_ref = ref_time.sum()
    overlap = R.sum(axis=0) > 1

    co = (R[:, None, :] & H[None, :, :]).sum(axis=2).astype(float) if len(labels) else np.zeros((len(refs), 0))
    mapping = dict(hungarian(-co)) if len(labels) else {}
    m_ref_to_hyp = {r: h for r, h in mapping.items() if co[r, h] > 0}

    correct = sum(co[r, h] for r, h in m_ref_to_hyp.items())
    correct_no = 0.0
    total_no = 0.0
    for r in range(len(refs)):
        rr = R[r] & ~overlap
        total_no += rr.sum()
        if r in m_ref_to_hyp:
            correct_no += (rr & H[m_ref_to_hyp[r]]).sum()

    # DER (multi-label frames)
    n_ref = R.sum(axis=0); n_hyp = H.sum(axis=0)
    miss = np.maximum(n_ref - n_hyp, 0).sum()
    fa = np.maximum(n_hyp - n_ref, 0).sum()
    mapped_correct = np.zeros(n, dtype=int)
    for r, h in m_ref_to_hyp.items():
        mapped_correct += (R[r] & H[h])
    conf = (np.minimum(n_ref, n_hyp) - mapped_correct).sum()

    labelled = H.sum(axis=1).astype(float)
    tot_lab = labelled.sum()
    sig = [h for h in range(len(labels)) if tot_lab and (labelled[h] / tot_lab >= 0.02 or labelled[h] * FRAME >= 3)]
    mapped_h = set(m_ref_to_hyp.values())
    false_spk = sum(1 for h in sig if h not in mapped_h)
    owner = {h: r for r, h in m_ref_to_hyp.items()}
    merges = 0
    for r in range(len(refs)):
        if co.shape[1] == 0:
            continue
        maj = int(np.argmax(co[r]))
        if co[r, maj] > 0 and owner.get(maj, r) != r:
            merges += 1  # this speaker's speech mostly carries another speaker's label

    any_ref = R.any(axis=0)
    labelled_any = H.any(axis=0) if len(labels) else np.zeros(n, dtype=bool)
    labelled_ref_time = float(sum((R[r] & labelled_any).sum() for r in range(len(refs))))
    spk_time_unknown = sum((R[r] & U).sum() for r in range(len(refs)))
    spk_time_missed = sum((R[r] & ~covered).sum() for r in range(len(refs)))

    st_c = st_t = 0.0; st_n = 0
    for s, e, spk in ref:
        if e - s < 1.5:
            a, b = _frames(s), _frames(e)
            r = rid[spk]
            st_n += 1
            st_t += R[r, a:b].sum()
            if r in m_ref_to_hyp:
                st_c += (R[r, a:b] & H[m_ref_to_hyp[r], a:b]).sum()
    _ = any_ref
    return Result(
        ref_speakers=len(refs), hyp_speakers=len(sig), hyp_speakers_raw=len(labels),
        attribution=correct / total_ref if total_ref else 0.0,
        attribution_excl_overlap=correct_no / total_no if total_no else 0.0,
        der=(miss + fa + conf) / total_ref if total_ref else 0.0,
        miss=miss / total_ref, false_alarm=fa / total_ref, confusion=conf / total_ref,
        unknown_pct=spk_time_unknown / total_ref, missed_pct=spk_time_missed / total_ref,
        false_speakers=false_spk, merges=merges,
        short_turn_attribution=(st_c / st_t) if st_t else None, short_turn_count=st_n,
        mapping={refs[r]: str(labels[h]) for r, h in m_ref_to_hyp.items()},
        labelled_precision=correct / labelled_ref_time if labelled_ref_time else 0.0,
        coverage=labelled_ref_time / total_ref if total_ref else 0.0,
    )


def eer(scores: np.ndarray, same: np.ndarray) -> float:
    """Equal error rate of cosine scores for same/different-speaker trials."""
    order = np.argsort(-scores)
    s = same[order].astype(float)
    tp = np.cumsum(s); fp = np.cumsum(1 - s)
    P, N = s.sum(), (1 - s).sum()
    frr = 1 - tp / P; far = fp / N
    i = int(np.argmin(np.abs(frr - far)))
    return float((frr[i] + far[i]) / 2)
