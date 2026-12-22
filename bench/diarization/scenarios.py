"""Build multi-speaker test conversations from per-speaker human speech clips.

Every turn uses audio that has not been used before in the same session (no clip reuse), so a
speaker is never matched to a copy of the same recording. Reference turns are the trimmed speech
region of each turn. All randomness is seeded.
"""
from __future__ import annotations

import json
from dataclasses import dataclass, field
from pathlib import Path

import numpy as np

from audio import SR, _lowpass, load, median_f0, resample

DATA = Path(__file__).resolve().parents[1] / "data"


def trim(x: np.ndarray, rel_db: float = -35.0) -> np.ndarray:
    """Trim leading/trailing silence (20 ms frames below peak frame energy + rel_db)."""
    hop = int(0.02 * SR)
    n = len(x) // hop
    if n < 3:
        return x
    e = np.sqrt(np.mean(x[: n * hop].reshape(n, hop) ** 2, axis=1) + 1e-12)
    on = np.where(20 * np.log10(e / e.max()) > rel_db)[0]
    if len(on) == 0:
        return x[:0]
    return x[max(on[0] - 1, 0) * hop: min(on[-1] + 2, n) * hop]


class Pool:
    """Clips per speaker, loaded lazily and trimmed."""

    def __init__(self, folder: str, prefix: str):
        root = DATA / folder
        self.root = root
        self.prefix = prefix
        self.manifest: dict[str, list[dict]] = json.loads((root / "manifest.json").read_text())
        self._cache: dict[str, np.ndarray] = {}

    def speakers(self, min_s: float = 0.0) -> list[str]:
        return sorted(s for s, clips in self.manifest.items() if sum(c["dur"] for c in clips) >= min_s)

    def clips(self, spk: str) -> list[np.ndarray]:
        out = []
        for c in self.manifest[spk]:
            key = c["path"]
            if key not in self._cache:
                self._cache[key] = trim(load(self.root / key))
            if len(self._cache[key]) >= int(0.6 * SR):
                out.append(self._cache[key])
        return out

    def label(self, spk: str) -> str:
        return f"{self.prefix}{spk}"

    def f0(self, spk: str) -> float:
        return median_f0(np.concatenate(self.clips(spk)[:6]))


@dataclass
class Session:
    name: str
    audio: np.ndarray
    ref: list[tuple[float, float, str]]
    meta: dict = field(default_factory=dict)

    @property
    def duration(self) -> float:
        return len(self.audio) / SR


@dataclass
class Spec:
    turns: str = "mixed"       # mixed | long | short
    gaps: str = "normal"       # normal | rapid | long
    overlap: float = 0.0       # probability that a turn overlaps the previous one
    degrade: str = "clean"     # clean | voip | phone | noise10 | babble15
    max_turns: int = 400
    return_gap_s: float = 0.0  # >0: first speaker leaves for this long, then returns


def _pieces(clip: np.ndarray, rng: np.random.Generator) -> list[np.ndarray]:
    out, i = [], 0
    while len(clip) - i >= int(0.6 * SR):
        n = int(rng.uniform(0.6, 1.5) * SR)
        out.append(clip[i:i + n]); i += n + int(0.1 * SR)
    return out


def _gap(spec: Spec, rng: np.random.Generator) -> float:
    if spec.gaps == "rapid":
        return float(rng.uniform(0.0, 0.15))
    if spec.gaps == "long":
        return float(rng.uniform(3.0, 8.0))
    return float(rng.uniform(0.3, 1.2))


def build(name: str, pools: list[tuple[Pool, str]], spec: Spec, seed: int,
          babble: list[np.ndarray] | None = None) -> Session:
    """pools: (pool, speaker) per participant."""
    rng = np.random.default_rng(seed)
    queues: dict[str, list[np.ndarray]] = {}
    labels = []
    for pool, spk in pools:
        lab = pool.label(spk)
        labels.append(lab)
        clips = list(pool.clips(spk))
        rng.shuffle(clips)
        items: list[np.ndarray] = []
        for c in clips:
            if spec.turns == "short":
                items.extend(_pieces(c, rng))
            elif spec.turns == "mixed" and rng.random() < 0.3:
                ps = _pieces(c, rng)
                items.extend(ps[:3])
                rest = c[sum(len(p) for p in ps[:3]) + int(0.3 * SR):]
                if len(rest) >= 2 * SR:
                    items.append(rest)
            else:
                items.append(c)
        queues[lab] = items
    turns: list[tuple[str, np.ndarray]] = []
    prev = None
    away = labels[0] if spec.return_gap_s > 0 else None
    t_est, away_since, away_done = 0.0, None, False
    for _ in range(spec.max_turns):
        avail = [l for l in labels if queues[l] and (l != prev or len(labels) == 1)]
        if away is not None and not away_done:
            if away_since is None and t_est > 30 and len(queues[away]) > 3:
                away_since = t_est
            if away_since is not None:
                if t_est - away_since < spec.return_gap_s:
                    avail = [l for l in avail if l != away]
                else:
                    away_done = True
                    avail = [away] if queues[away] else avail
        if not avail:
            break
        lab = avail[int(rng.integers(len(avail)))]
        x = queues[lab].pop()
        turns.append((lab, x)); prev = lab
        t_est += len(x) / SR + 0.7
    # Lay out turns on the timeline.
    pos, ref, segs = 0.0, [], []
    for i, (lab, x) in enumerate(turns):
        if i > 0:
            prev_end = ref[-1][1]
            if spec.overlap and rng.random() < spec.overlap:
                start = max(prev_end - min(rng.uniform(0.3, 1.2), (ref[-1][1] - ref[-1][0]) / 2), ref[-1][0] + 0.2)
            else:
                start = prev_end + _gap(spec, rng)
        else:
            start = 0.5
        gain = 10 ** ((-26 + rng.uniform(-3, 3)) / 20) / max(np.sqrt(np.mean(x ** 2)), 1e-6)
        segs.append((start, x * gain))
        ref.append((start, start + len(x) / SR, lab))
    total = int((max(e for _, e, _ in ref) + 0.5) * SR)
    y = np.zeros(total, dtype=np.float32)
    for start, x in segs:
        a = int(start * SR)
        y[a:a + len(x)] += x[: total - a]
    y = degrade(y, spec.degrade, rng, babble)
    meta = {"speakers": labels, "turns": len(turns), "spec": spec.__dict__, "seed": seed}
    return Session(name, y, ref, meta)


def _bandpass(x: np.ndarray, lo: float, hi: float) -> np.ndarray:
    h_hi = _lowpass(hi / (SR / 2))
    h_lo = _lowpass(lo / (SR / 2))
    h = h_hi - h_lo
    return np.convolve(x, h, mode="same").astype(np.float32)


def _mulaw(x: np.ndarray, mu: float = 255.0) -> np.ndarray:
    y = np.sign(x) * np.log1p(mu * np.abs(np.clip(x, -1, 1))) / np.log1p(mu)
    y = np.round(y * 127) / 127
    return (np.sign(y) * (np.expm1(np.abs(y) * np.log1p(mu)) / mu)).astype(np.float32)


def pink(n: int, rng: np.random.Generator) -> np.ndarray:
    spec = np.fft.rfft(rng.standard_normal(n))
    f = np.arange(len(spec)); f[0] = 1
    y = np.fft.irfft(spec / np.sqrt(f), n)
    return (y / np.std(y)).astype(np.float32)


def degrade(y: np.ndarray, kind: str, rng: np.random.Generator, babble: list[np.ndarray] | None) -> np.ndarray:
    speech_rms = np.sqrt(np.mean(y[np.abs(y) > 1e-4] ** 2)) if np.any(np.abs(y) > 1e-4) else 1e-3
    if kind == "clean":
        return y
    if kind == "voip":  # wideband VoIP-like: 80 Hz-7 kHz, 3% lost 20 ms packets, limiter
        z = _bandpass(y, 80, 7000)
        frame = int(0.02 * SR)
        for i in range(0, len(z), frame):
            if rng.random() < 0.03:
                z[i:i + frame] = 0
        return np.tanh(z * 2.0) / 2.0
    if kind == "phone":  # narrowband G.711-like: 8 kHz, 300-3400 Hz, mu-law
        z = _bandpass(y, 300, 3400)
        z = resample(z, SR, 8000)
        z = _mulaw(z)
        return resample(z, 8000, SR)[: len(y)]
    if kind == "noise10":
        return (y + pink(len(y), rng) * speech_rms * 10 ** (-10 / 20)).astype(np.float32)
    if kind == "babble15":
        assert babble, "babble clips required"
        b = np.zeros_like(y)
        for clip in babble:
            reps = np.tile(clip, int(np.ceil(len(y) / len(clip))))[: len(y)]
            b += np.roll(reps, int(rng.integers(len(y))))
        b = b / max(np.sqrt(np.mean(b ** 2)), 1e-6)
        return (y + b * speech_rms * 10 ** (-15 / 20)).astype(np.float32)
    raise ValueError(kind)


def similar_groups(pool: Pool, speakers: list[str], size: int) -> list[list[str]]:
    """Groups of speakers with the closest median pitch (model-independent similarity)."""
    f0 = sorted(((pool.f0(s), s) for s in speakers))
    groups = []
    for i in range(0, len(f0) - size + 1):
        window = f0[i:i + size]
        groups.append((window[-1][0] - window[0][0], [s for _, s in window]))
    groups.sort()
    chosen, used = [], set()
    for spread, g in groups:
        if used.isdisjoint(g):
            chosen.append(g); used.update(g)
    return chosen


def load_ami(meeting: str) -> tuple[Session, tuple[float, float]]:
    root = DATA / "ami"
    x = load(root / f"{meeting}.wav")
    ref = []
    for line in (root / f"{meeting}.rttm").read_text().splitlines():
        p = line.split()
        if p and p[0] == "SPEAKER":
            s, d = float(p[3]), float(p[4])
            ref.append((s, s + d, p[7]))
    u = (root / f"{meeting}.uem").read_text().split()
    uem = (float(u[2]), float(u[3]))
    return Session(f"ami_{meeting}", x, ref, {"speakers": sorted({r[2] for r in ref})}), uem
