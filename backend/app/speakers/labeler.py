"""The v3b speaker labeller (benchmarked in bench/diarization, P1.13b; parameters tuned on dev data only).

Live: each phrase gives 1-2 units (its window embeddings, split in two when they clearly form two
voices). A unit joins the closest speaker when similar enough (stricter for short units), starts a
new speaker when it is long and clearly different, and otherwise stays Unknown.
Stop: "refine" starts from the live speakers, dissolves tiny ones, promotes clusters of Unknown units
that hold enough speech, merges near-identical speakers and reassigns every unlocked unit.
Pure numpy; no I/O.
"""
from __future__ import annotations

from dataclasses import dataclass

import numpy as np


@dataclass(frozen=True)
class LabelParams:
    tau_assign: float = 0.55
    short_s: float = 1.0
    tau_short: float = 0.50
    tau_new: float = 0.40
    new_min_s: float = 1.5
    min_embed_s: float = 0.5
    max_speakers: int = 8
    split_tau: float = 0.45
    merge_tau: float = 0.70
    final_tau: float = 0.30
    promote_s: float = 8.0
    keep_min_s: float = 15.0
    keep_frac: float = 0.05


def _norm(v: np.ndarray) -> np.ndarray:
    return v / (float(np.linalg.norm(v)) + 1e-9)


def units_for(windows: np.ndarray | None, dur: float, split_tau: float) -> list[tuple[np.ndarray, float]]:
    """1 or 2 (embedding, duration) units for a phrase, largest first."""
    if windows is None or len(windows) == 0:
        return []
    W = np.asarray(windows, dtype=np.float32)
    if len(W) < 4:
        return [(_norm(W.mean(axis=0)), dur)]
    sims = W @ W.T
    i, j = np.unravel_index(int(np.argmin(sims)), sims.shape)
    c = [W[i], W[j]]
    a = np.ones(len(W), dtype=bool)
    for _ in range(5):
        a = (W @ _norm(c[0])) >= (W @ _norm(c[1]))
        if a.all() or (~a).all():
            return [(_norm(W.mean(axis=0)), dur)]
        c = [W[a].mean(axis=0), W[~a].mean(axis=0)]
    n0, n1 = int(a.sum()), int((~a).sum())
    if float(_norm(c[0]) @ _norm(c[1])) >= split_tau or min(n0, n1) < 2:
        return [(_norm(W.mean(axis=0)), dur)]
    units = [(_norm(c[0]), dur * n0 / len(W)), (_norm(c[1]), dur * n1 / len(W))]
    return sorted(units, key=lambda u: -u[1])


class OnlineTracker:
    """Session-scoped running speaker centroids (sum of duration-weighted embeddings)."""

    def __init__(self, p: LabelParams) -> None:
        self.p = p
        self.sums: list[np.ndarray] = []
        self.durs: list[float] = []

    def assign(self, emb: np.ndarray, dur: float) -> int | None:
        p = self.p
        if self.sums:
            C = np.stack([_norm(s) for s in self.sums])
            sims = C @ emb
            best = int(np.argmax(sims))
            need = p.tau_short if dur < p.short_s else p.tau_assign
            if sims[best] >= need:
                self.sums[best] = self.sums[best] + emb * min(dur, 10.0)
                self.durs[best] += dur
                return best
            if sims[best] >= p.tau_new or dur < p.new_min_s or len(self.sums) >= p.max_speakers:
                return None
        elif dur < p.new_min_s:
            return None
        self.sums.append(emb * min(dur, 10.0))
        self.durs.append(dur)
        return len(self.sums) - 1

    def clear(self) -> None:
        self.sums.clear()
        self.durs.clear()


def average_linkage(E: np.ndarray, theta: float, max_clusters: int) -> np.ndarray:
    """Agglomerative clustering, cosine distance, average linkage. Returns labels."""
    n = len(E)
    if n <= 1:
        return np.zeros(n, dtype=int)
    D = 1.0 - np.clip(E @ E.T, -1, 1)
    np.fill_diagonal(D, np.inf)
    size = np.ones(n)
    alive = np.ones(n, dtype=bool)
    members = [[i] for i in range(n)]
    clusters = n
    while clusters > 1:
        idx = int(np.argmin(D))
        i, j = divmod(idx, n)
        if D[i, j] >= theta and clusters <= max_clusters:
            break
        new = (size[i] * D[i] + size[j] * D[j]) / (size[i] + size[j])
        D[i] = new; D[:, i] = new
        D[i, i] = np.inf
        D[j] = np.inf; D[:, j] = np.inf
        size[i] += size[j]; alive[j] = False
        members[i].extend(members[j]); members[j] = []
        clusters -= 1
    labels = np.empty(n, dtype=int)
    for k, i in enumerate(np.where(alive)[0]):
        labels[members[i]] = k
    return labels


def _assign(C: np.ndarray, e: np.ndarray, tau: float) -> int | None:
    sims = C @ e
    best = int(np.argmax(sims))
    return best if sims[best] >= tau else None


def refine(units: list[tuple[np.ndarray, float]], live: list[int | None], p: LabelParams,
           locked: list[bool] | None = None) -> list[int | None]:
    """Stop-time correction. Returns a cluster index (or None = Unknown) per unit.
    Locked units (user assignments) keep their live cluster and are never reassigned."""
    if not units:
        return []
    locked = locked or [False] * len(units)
    E = np.stack([u for u, _ in units]); D = np.array([d for _, d in units])
    groups: dict[int, list[int]] = {}
    for i, c in enumerate(live):
        if c is not None:
            groups.setdefault(c, []).append(i)
    keep = max(0.0, min(p.keep_min_s, p.keep_frac * float(D.sum())))
    cents = [_norm(sum(E[i] * min(D[i], 10.0) for i in idx)) for idx in groups.values() if D[idx].sum() >= keep]
    if not cents and groups:
        idx = max(groups.values(), key=lambda v: D[v].sum())
        cents = [_norm(sum(E[i] * min(D[i], 10.0) for i in idx))]
    un = [i for i, c in enumerate(live) if c is None and D[i] >= 1.0]
    if len(un) >= 2:
        lab = average_linkage(E[un], 1 - p.tau_assign, p.max_speakers)
        for k in set(lab.tolist()):
            idx = [un[j] for j in range(len(un)) if lab[j] == k]
            if D[idx].sum() >= p.promote_s:
                c = _norm(sum(E[i] * min(D[i], 10.0) for i in idx))
                if not cents or float(np.max(np.stack(cents) @ c)) < p.merge_tau:
                    cents.append(c)
    if not cents:
        return [None] * len(units)
    merged = True
    while merged and len(cents) > 1:
        merged = False
        C = np.stack(cents); S = C @ C.T; np.fill_diagonal(S, -1)
        i, j = np.unravel_index(int(np.argmax(S)), S.shape)
        if S[i, j] >= p.merge_tau:
            cents[i] = _norm(cents[i] + cents[j]); cents.pop(j); merged = True
    out: list[int | None] = [None] * len(units)
    for _ in range(3):
        C = np.stack(cents)
        out = [_assign(C, E[i], p.final_tau if D[i] >= p.short_s else max(p.final_tau, p.tau_short))
               for i in range(len(units))]
        new = []
        for k in range(len(cents)):
            idx = [i for i, o in enumerate(out) if o == k]
            new.append(_norm(sum(E[i] * min(D[i], 10.0) for i in idx)) if idx else cents[k])
        cents = new
    return [None if lk else o for o, lk in zip(out, locked)]  # locked units are mapped by the caller
