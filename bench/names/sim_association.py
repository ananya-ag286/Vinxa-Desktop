"""Synthetic simulation of the proposed speaker-to-name association rule (research only; no audio, no screen content).

It generates meetings with known truth, simulates (a) CAM++-style turn labels with errors and (b) a noisy visual
active-speaker signal, applies the evidence rule from docs/BACKEND.md section 10.15 and reports how often a suggestion
is correct, wrong, or withheld. All parameters are assumptions, not measurements of any meeting application.
Run: python sim_association.py   (numpy only)"""
from __future__ import annotations
import numpy as np

SAMPLE_S = 0.5            # visual samples per second = 2
CHECK_S = 30
MIN_EVIDENCE_S, MIN_TURNS, PURITY, REV_PURITY = 15.0, 4, 0.80, 0.80


def make_meeting(rng, n_spk=4, dur=1800.0, mean_turn=6.0):
    turns, t = [], 3.0
    w = rng.dirichlet(np.ones(n_spk) * 2)
    while t < dur:
        s = int(rng.choice(n_spk, p=w))
        d = max(1.2, float(rng.gamma(2.0, mean_turn / 2)))
        turns.append((t, t + d, s))
        t += d + float(rng.uniform(0.3, 2.0))
    return turns


def simulate(rng, scen):
    n = scen.get("n", 4)
    turns = make_meeting(rng, n)
    names = list(range(n))
    if scen.get("dup"):                       # speakers 0 and 1 display the same name
        names[1] = names[0]
    lag = rng.uniform(0.3, 1.0)
    ts = np.arange(0, turns[-1][1] + 5, SAMPLE_S)
    true_at = np.full(len(ts), -1)
    for a, b, s in turns:
        true_at[(ts >= a) & (ts < b)] = s
    # visual signal: the name shown as "active" at each sample (-1 = nothing detected)
    vis = np.full(len(ts), -1)
    for i, t in enumerate(ts):
        j = int(np.searchsorted(ts, t - lag - rng.uniform(0, scen.get("jitter", 0.2))))
        s = true_at[max(j, 0)]
        if s < 0:
            continue
        if s in scen.get("hidden", ()):        # camera-off / no visible indicator
            continue
        if rng.random() < scen.get("miss", 0.2):
            continue
        vis[i] = names[s]
        if rng.random() < scen.get("false", 0.08):
            vis[i] = names[int(rng.integers(n))]
        if scen.get("pin") and rng.random() < scen["pin"]:
            vis[i] = names[0]                  # a pinned or spotlighted tile is highlighted regardless of who talks
    # CAM++ labels: cluster id = permuted speaker id; None = Unknown/mixed
    perm = rng.permutation(n)
    lab = []
    for a, b, s in turns:
        r = rng.random()
        c = None if r < scen.get("unk", 0.07) else (int(perm[s]) if r < 1 - scen.get("wrong", 0.05) else int(rng.integers(n)))
        if scen.get("split") and c == int(perm[0]) and rng.random() < 0.5:
            c = n                               # speaker 0 appears as two clusters
        lab.append((a, b, c))
    return turns, lab, ts, vis, names, perm


def evidence(lab, ts, vis, delta, until, n_names, n_clusters):
    """Vectorised with prefix sums: per turn, the number of visual samples naming each person inside the (lag-shifted) turn window."""
    csum = np.zeros((n_names, len(ts) + 1), dtype=np.int32)
    for nm in range(n_names):
        csum[nm, 1:] = np.cumsum(vis == nm)
    E = np.zeros((n_clusters, n_names))
    T = np.zeros((n_clusters, n_names), dtype=int)
    for a, b, c in lab:
        if c is None or b > until:
            continue
        lo, hi = int(np.searchsorted(ts, a + delta)), int(np.searchsorted(ts, b + delta))
        k = csum[:, hi] - csum[:, lo]
        if k.sum() < 2:
            continue
        E[c] += k * SAMPLE_S
        T[c] += (k * SAMPLE_S >= 0.6 * (b - a))
    return E, T


def decide(E, T):
    out = {}
    cand = []
    for c in range(E.shape[0]):
        for nm in range(E.shape[1]):
            e = E[c, nm]
            if e < MIN_EVIDENCE_S or T[c, nm] < MIN_TURNS:
                continue
            if e / max(E[c].sum(), 1e-9) >= PURITY and e / max(E[:, nm].sum(), 1e-9) >= REV_PURITY:
                cand.append((e, c, nm))
    used_c, used_n = set(), set()
    for e, c, nm in sorted(cand, reverse=True):
        if c not in used_c and nm not in used_n:
            out[c] = nm
            used_c.add(c)
            used_n.add(nm)
    return out


def run(scen, runs=40, seed=1):
    rng = np.random.default_rng(seed)
    right = wrong = withheld = 0
    times = []
    for _ in range(runs):
        turns, lab, ts, vis, names, perm = simulate(rng, scen)
        n = scen.get("n", 4)
        n_clusters = n + 1
        truth = {int(perm[s]): names[s] for s in range(n)}
        if scen.get("split"):
            truth[n] = names[int(np.where(perm == perm[0])[0][0])]
        prev, stable, final = {}, {}, {}
        dup_names = {nm for nm in names if names.count(nm) > 1}
        for until in np.arange(CHECK_S, turns[-1][1], CHECK_S):
            best_delta = max((np.arange(0.0, 1.6, 0.4)), key=lambda d: evidence(lab, ts, vis, d, until, n, n_clusters)[0].max(axis=1).sum())
            cur = decide(*evidence(lab, ts, vis, best_delta, until, n, n_clusters))
            cur = {c: nm for c, nm in cur.items() if nm not in dup_names}   # a name shown by two tiles is never used
            for c, nm in cur.items():                 # a suggestion needs the same pair at two consecutive checks
                if prev.get(c) == nm and c not in final:
                    final[c] = (nm, until)
            prev = cur
        dup_names = {nm for nm in names if names.count(nm) > 1}
        for s in range(n):
            c = int(perm[s])
            if c in final:
                if final[c][0] == names[s] and names[s] not in dup_names:
                    right += 1
                    times.append(final[c][1])
                else:
                    wrong += 1
            else:
                withheld += 1
        if scen.get("split"):
            for c in (n,):
                if c in final:
                    wrong += final[c][0] != truth[c]
    tot = right + wrong + withheld
    return {"correct": right / tot, "wrong": wrong / tot, "withheld": withheld / tot,
            "median_s_to_suggestion": float(np.median(times)) if times else None, "p90_s": float(np.percentile(times, 90)) if times else None}


SCENARIOS = {
    "baseline (miss 20%, false 8%)": {},
    "noisy indicator (miss 40%, false 20%, jitter 0.5 s)": {"miss": 0.4, "false": 0.2, "jitter": 0.5},
    "weak voice clusters (unknown 20%, wrong 15%)": {"unk": 0.2, "wrong": 0.15},
    "one participant camera-off (indicator never shown)": {"hidden": (3,)},
    "pinned tile highlighted 30% of the time": {"pin": 0.3},
    "two participants share one display name": {"dup": True},
    "one speaker split into two voice clusters": {"split": True},
    "six participants": {"n": 6},
}

if __name__ == "__main__":
    for name, s in SCENARIOS.items():
        r = run(s)
        print(f"{name:55s} correct {r['correct']:.0%}  wrong {r['wrong']:.1%}  withheld {r['withheld']:.0%}  "
              f"median {r['median_s_to_suggestion']}  p90 {r['p90_s']}")