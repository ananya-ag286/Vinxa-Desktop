"""Candidate speaker-labelling algorithm for Vinxa Phase 1.2 (benchmark version).

Live: each finished phrase gets one embedding and is assigned online to a running speaker
centroid, a new speaker, or Unknown. Stop: all phrase embeddings of the session are re-clustered
(average-linkage agglomerative, cosine distance) and every phrase is relabelled.
Only numeric embeddings are kept between phrases; audio is never stored by this module.
"""
from __future__ import annotations

import time
from dataclasses import dataclass

import numpy as np
import sherpa_onnx

from audio import SR


class Embedder:
    def __init__(self, model: str, threads: int = 1):
        cfg = sherpa_onnx.SpeakerEmbeddingExtractorConfig(model=model, num_threads=threads, provider="cpu")
        if not cfg.validate():
            raise ValueError(f"invalid embedding model {model}")
        self.ex = sherpa_onnx.SpeakerEmbeddingExtractor(cfg)
        self.dim = self.ex.dim

    def __call__(self, x: np.ndarray, max_s: float = 10.0) -> np.ndarray:
        """L2-normalised embedding; long phrases are split into <= max_s chunks and averaged."""
        n = int(max_s * SR)
        chunks = [x[i:i + n] for i in range(0, len(x), n)] if len(x) > n else [x]
        chunks = [c for c in chunks if len(c) >= int(0.5 * SR)] or [x]
        acc = np.zeros(self.dim, dtype=np.float64)
        for c in chunks:
            st = self.ex.create_stream()
            st.accept_waveform(SR, np.ascontiguousarray(c, dtype=np.float32))
            st.input_finished()
            v = np.asarray(self.ex.compute(st), dtype=np.float64)
            acc += v / (np.linalg.norm(v) + 1e-9) * len(c)
        return (acc / (np.linalg.norm(acc) + 1e-9)).astype(np.float32)


@dataclass
class Params:
    min_embed_s: float = 0.5     # shorter phrases are never embedded -> Unknown
    tau_assign: float = 0.55     # cosine >= tau_assign: join the best existing speaker
    tau_new: float = 0.40        # cosine < tau_new (and long enough): create a new speaker
    new_min_s: float = 1.5       # a new speaker needs at least this much speech in one phrase
    max_speakers: int = 8
    final_theta: float = 0.55    # stop-time clustering: merge while average cosine distance < theta
    final_min_s: float = 1.0     # phrases used to build stop-time clusters
    final_tau_short: float = 0.45  # shorter phrases join the nearest final cluster only if cosine >= this
    min_cluster_s: float = 4.0   # final clusters with less speech are dissolved into others or Unknown


class OnlineTracker:
    def __init__(self, p: Params):
        self.p = p
        self.sums: list[np.ndarray] = []
        self.durs: list[float] = []

    def assign(self, emb: np.ndarray | None, dur: float) -> int | None:
        p = self.p
        if emb is None:
            return None
        if self.sums:
            cents = np.stack([s / np.linalg.norm(s) for s in self.sums])
            sims = cents @ emb
            best = int(np.argmax(sims))
            if sims[best] >= p.tau_assign:
                w = min(dur, 10.0)
                self.sums[best] = self.sums[best] + emb * w
                self.durs[best] += dur
                return best
            if sims[best] >= p.tau_new or dur < p.new_min_s or len(self.sums) >= p.max_speakers:
                return None
        elif dur < p.new_min_s:
            return None
        self.sums.append(emb * min(dur, 10.0))
        self.durs.append(dur)
        return len(self.sums) - 1


def average_linkage(E: np.ndarray, theta: float, max_clusters: int) -> np.ndarray:
    """Agglomerative clustering with cosine distance and average linkage. Returns labels."""
    n = len(E)
    if n == 0:
        return np.zeros(0, dtype=int)
    if n == 1:
        return np.zeros(1, dtype=int)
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
        # merge j into i (Lance-Williams update for average linkage)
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


def final_relabel(embs: list[np.ndarray | None], durs: list[float], p: Params) -> list[int | None]:
    idx = [i for i, (e, d) in enumerate(zip(embs, durs)) if e is not None and d >= p.final_min_s]
    out: list[int | None] = [None] * len(embs)
    if not idx:
        return out
    E = np.stack([embs[i] for i in idx])
    lab = average_linkage(E, p.final_theta, p.max_speakers)
    # cluster speech totals; dissolve tiny clusters
    tot: dict[int, float] = {}
    for i, l in zip(idx, lab):
        tot[l] = tot.get(l, 0.0) + durs[i]
    big = [l for l, t in tot.items() if t >= p.min_cluster_s] or [max(tot, key=tot.get)]
    cents = {}
    for l in big:
        v = sum(embs[i] * min(durs[i], 10.0) for i, ll in zip(idx, lab) if ll == l)
        cents[l] = v / np.linalg.norm(v)
    keys = list(cents)
    C = np.stack([cents[k] for k in keys])
    for i, l in zip(idx, lab):
        if l in cents:
            out[i] = keys.index(l)
        else:
            sims = C @ embs[i]
            b = int(np.argmax(sims))
            out[i] = b if sims[b] >= p.final_tau_short else None
    in_idx = set(idx)
    for i, (e, d) in enumerate(zip(embs, durs)):
        if out[i] is None and e is not None and i not in in_idx:
            sims = C @ e
            b = int(np.argmax(sims))
            out[i] = b if sims[b] >= p.final_tau_short else None
    return out


def label_session(phrases: list[tuple[float, float]], embs: list[np.ndarray | None], p: Params):
    """Return (live labels, final labels) for precomputed phrase embeddings."""
    tr = OnlineTracker(p)
    durs = [e - s for s, e in phrases]
    live = [tr.assign(emb, d) for emb, d in zip(embs, durs)]
    final = final_relabel(embs, durs, p)
    return live, final


# ---------------------------------------------------------------- v2: window embeddings + split units
#
# In the product the window embeddings would be computed continuously on incoming remote audio
# (1.5 s windows every 1.0 s while speech is present), so labelling a finished phrase only needs
# to aggregate windows that are already computed. A phrase whose windows form two clearly different
# groups is treated as two units; the phrase (whose text cannot be split, Gnani has no word
# timestamps) takes the label of its larger unit and is flagged as mixed.

WIN_S, HOP_S = 1.5, 1.0


def window_spans(s: float, e: float) -> list[tuple[float, float]]:
    if e - s < WIN_S:
        return [(s, e)]
    starts = list(np.arange(s, e - WIN_S + 1e-6, HOP_S))
    if e - (starts[-1] + WIN_S) > 0.25:
        starts.append(e - WIN_S)
    return [(a, a + WIN_S) for a in starts]


def embed_windows(embedder: Embedder, audio: np.ndarray, phrases: list[tuple[float, float]],
                  min_embed_s: float = 0.5) -> tuple[list[np.ndarray | None], list[float]]:
    """Per phrase: array of window embeddings (n, dim) or None; plus per-phrase compute time."""
    out, times = [], []
    for s, e in phrases:
        if e - s < min_embed_s:
            out.append(None); times.append(0.0); continue
        t0 = time.perf_counter()
        W = [embedder(audio[int(a * SR):int(b * SR)]) for a, b in window_spans(s, e)]
        times.append(time.perf_counter() - t0)
        out.append(np.stack(W))
    return out, times


def _norm(v: np.ndarray) -> np.ndarray:
    return v / (np.linalg.norm(v) + 1e-9)


def units_for(W: np.ndarray | None, dur: float, split_tau: float) -> list[tuple[np.ndarray, float]]:
    """1 or 2 (embedding, duration) units for a phrase, largest first."""
    if W is None:
        return []
    if len(W) < 4:
        return [(_norm(W.mean(axis=0)), dur)]
    sims = W @ W.T
    i, j = np.unravel_index(int(np.argmin(sims)), sims.shape)
    c = [W[i], W[j]]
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


def label_session_v2(phrases: list[tuple[float, float]], wins: list[np.ndarray | None], p: Params,
                     split_tau: float = 0.45):
    """Return (live labels, final labels, mixed flags) for one session."""
    tr = OnlineTracker(p)
    durs = [e - s for s, e in phrases]
    phrase_units = [units_for(W, d, split_tau) for W, d in zip(wins, durs)]
    live = []
    for us in phrase_units:
        labs = [tr.assign(emb, d) for emb, d in us]
        live.append(next((l for l in labs if l is not None), None))
    flat_e = [emb for us in phrase_units for emb, _ in us]
    flat_d = [d for us in phrase_units for _, d in us]
    owner = [k for k, us in enumerate(phrase_units) for _ in us]
    flat_final = final_relabel(flat_e, flat_d, p)
    final: list[int | None] = [None] * len(phrases)
    for k, lab in zip(owner, flat_final):
        if final[k] is None:
            final[k] = lab  # units are largest first, so the first labelled unit wins
    mixed = [len(us) > 1 for us in phrase_units]
    return live, final, mixed


# ---------------------------------------------------------------- v3: calibrated confidence + guarded correction
#
# Live: a unit joins a speaker only when it is clearly closer to that speaker than to any other
# (similarity >= tau_assign AND margin over the runner-up >= margin; short units need more).
# A new speaker is provisional until it has `confirm_s` of speech; provisional speech is shown as
# Unknown Speaker. Stop: "refine" keeps the live speakers as the starting point, merges speakers
# whose centroids are near-identical, re-assigns every unit with the same confidence rule, and
# promotes clusters of unknown units only when they hold enough speech. Tests compare it with
# v2's from-scratch re-clustering ("ahc").


@dataclass
class ParamsV3:
    tau_assign: float = 0.45
    margin: float = 0.05
    short_s: float = 1.0          # units shorter than this need tau_short
    tau_short: float = 0.55
    tau_new: float = 0.35
    new_min_s: float = 1.5
    confirm_s: float = 3.0        # provisional speaker becomes visible after this much speech
    max_speakers: int = 8
    split_tau: float = 0.45
    final_mode: str = "refine"    # refine | ahc
    merge_tau: float = 0.70       # refine: merge speakers whose centroids are this similar
    final_tau: float = 0.40       # refine: assignment threshold at stop
    final_margin: float = 0.03
    promote_s: float = 6.0        # refine: unknown-unit cluster needs this much speech to become a speaker
    keep_min_s: float = 0.0       # refine: live speakers with less speech are dissolved and re-assigned
    keep_frac: float = 1.0        # ... capped at this fraction of the session's labelled speech
    final_theta: float = 0.45     # ahc mode
    min_cluster_s: float = 8.0    # ahc mode


class TrackerV3:
    def __init__(self, p: ParamsV3):
        self.p = p
        self.sums: list[np.ndarray] = []
        self.durs: list[float] = []

    def _cents(self) -> np.ndarray:
        return np.stack([s / np.linalg.norm(s) for s in self.sums])

    def assign(self, emb: np.ndarray, dur: float) -> tuple[int | None, int | None]:
        """Returns (cluster index or None, visible label or None)."""
        p = self.p
        if self.sums:
            sims = self._cents() @ emb
            order = np.argsort(-sims)
            best = int(order[0])
            second = float(sims[order[1]]) if len(order) > 1 else -1.0
            need = p.tau_short if dur < p.short_s else p.tau_assign
            if sims[best] >= need and sims[best] - second >= p.margin:
                self.sums[best] = self.sums[best] + emb * min(dur, 10.0)
                self.durs[best] += dur
                return best, (best if self.durs[best] >= p.confirm_s else None)
            if sims[best] >= p.tau_new or dur < p.new_min_s or len(self.sums) >= p.max_speakers:
                return None, None
        elif dur < p.new_min_s:
            return None, None
        self.sums.append(emb * min(dur, 10.0))
        self.durs.append(dur)
        k = len(self.sums) - 1
        return k, (k if dur >= p.confirm_s else None)


def _assign_conf(C: np.ndarray, e: np.ndarray, tau: float, margin: float) -> int | None:
    sims = C @ e
    order = np.argsort(-sims)
    best = int(order[0])
    second = float(sims[order[1]]) if len(order) > 1 else -1.0
    return best if sims[best] >= tau and sims[best] - second >= margin else None


def refine(units: list[tuple[np.ndarray, float]], live_cluster: list[int | None], p: ParamsV3) -> list[int | None]:
    if not units:
        return []
    E = np.stack([u for u, _ in units]); D = np.array([d for _, d in units])
    groups: dict[int, list[int]] = {}
    for i, c in enumerate(live_cluster):
        if c is not None:
            groups.setdefault(c, []).append(i)
    # keep threshold scales with session length so short sessions keep their speakers
    keep = max(p.confirm_s, min(p.keep_min_s, p.keep_frac * float(D.sum())))
    cents = [_norm(sum(E[i] * min(D[i], 10.0) for i in idx)) for c, idx in groups.items() if D[idx].sum() >= keep]
    if not cents and groups:  # never drop every speaker: keep the largest
        idx = max(groups.values(), key=lambda v: D[v].sum())
        cents = [_norm(sum(E[i] * min(D[i], 10.0) for i in idx))]
    # promote clusters of unassigned units
    un = [i for i, c in enumerate(live_cluster) if c is None and D[i] >= 1.0]
    if len(un) >= 2:
        lab = average_linkage(E[un], 1 - p.tau_assign, p.max_speakers)
        for k in set(lab):
            idx = [un[j] for j in range(len(un)) if lab[j] == k]
            if D[idx].sum() >= p.promote_s:
                c = _norm(sum(E[i] * min(D[i], 10.0) for i in idx))
                if not cents or float(np.max(np.stack(cents) @ c)) < p.merge_tau:
                    cents.append(c)
    if not cents:
        return [None] * len(units)
    # merge near-identical speakers
    merged = True
    while merged and len(cents) > 1:
        merged = False
        C = np.stack(cents); S = C @ C.T; np.fill_diagonal(S, -1)
        i, j = np.unravel_index(int(np.argmax(S)), S.shape)
        if S[i, j] >= p.merge_tau:
            cents[i] = _norm(cents[i] + cents[j]); cents.pop(j); merged = True
    out: list[int | None] = [None] * len(units)
    for _ in range(3):  # k-means style refinement with the confidence rule
        C = np.stack(cents)
        out = [_assign_conf(C, E[i], p.final_tau if D[i] >= p.short_s else max(p.final_tau, p.tau_short), p.final_margin)
               for i in range(len(units))]
        new = []
        for k in range(len(cents)):
            idx = [i for i, o in enumerate(out) if o == k]
            new.append(_norm(sum(E[i] * min(D[i], 10.0) for i in idx)) if idx else cents[k])
        cents = new
    return out


def label_session_v3(phrases: list[tuple[float, float]], wins: list[np.ndarray | None], p: ParamsV3,
                     units: list[list[tuple[np.ndarray, float]]] | None = None):
    """Return (live labels, final labels, mixed flags). `units` overrides the window split."""
    tr = TrackerV3(p)
    durs = [e - s for s, e in phrases]
    phrase_units = units if units is not None else [units_for(W, d, p.split_tau) for W, d in zip(wins, durs)]
    live, flat_units, flat_live, owner = [], [], [], []
    for k, us in enumerate(phrase_units):
        vis = None
        for emb, d in us:
            c, v = tr.assign(emb, d)
            flat_units.append((emb, d)); flat_live.append(c); owner.append(k)
            if vis is None:
                vis = v
        live.append(vis)
    if p.final_mode == "ahc":
        pp = Params(final_theta=p.final_theta, min_cluster_s=p.min_cluster_s, max_speakers=p.max_speakers,
                    final_tau_short=p.tau_short)
        flat_final = final_relabel([u for u, _ in flat_units], [d for _, d in flat_units], pp)
    else:
        flat_final = refine(flat_units, flat_live, p)
    final: list[int | None] = [None] * len(phrases)
    for k, lab in zip(owner, flat_final):
        if final[k] is None:
            final[k] = lab
    return live, final, [len(us) > 1 for us in phrase_units]


def embed_phrases(embedder: Embedder, audio: np.ndarray, phrases: list[tuple[float, float]],
                  p: Params) -> tuple[list[np.ndarray | None], list[float]]:
    embs, times = [], []
    for s, e in phrases:
        if e - s < p.min_embed_s:
            embs.append(None); times.append(0.0); continue
        x = audio[int(s * SR):int(e * SR)]
        t0 = time.perf_counter()
        embs.append(embedder(x))
        times.append(time.perf_counter() - t0)
    return embs, times
