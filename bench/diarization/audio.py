"""Audio helpers for the speaker benchmark (numpy only, 16 kHz mono float32)."""
from __future__ import annotations

from math import gcd

import numpy as np
import soundfile as sf

SR = 16000


def _lowpass(cutoff: float, taps: int = 161) -> np.ndarray:
    """Windowed-sinc low-pass; cutoff as a fraction of the Nyquist frequency."""
    n = np.arange(taps) - (taps - 1) / 2
    h = cutoff * np.sinc(cutoff * n) * np.kaiser(taps, 8.0)
    return (h / h.sum()).astype(np.float64)


def resample(x: np.ndarray, sr_in: int, sr_out: int = SR) -> np.ndarray:
    if sr_in == sr_out:
        return x.astype(np.float32)
    g = gcd(sr_in, sr_out)
    up, down = sr_out // g, sr_in // g
    if up > 8 or down > 8:  # odd ratios: FFT resampling of the whole clip
        n_out = int(round(len(x) * sr_out / sr_in))
        spec = np.fft.rfft(x)
        keep = n_out // 2 + 1
        spec = spec[:keep] if len(spec) >= keep else np.pad(spec, (0, keep - len(spec)))
        return (np.fft.irfft(spec, n_out) * (n_out / len(x))).astype(np.float32)
    y = np.zeros(len(x) * up, dtype=np.float64)
    y[::up] = x
    h = _lowpass(0.9 / max(up, down)) * up
    y = np.convolve(y, h, mode="same")
    return y[::down].astype(np.float32)


def load(path, sr: int = SR) -> np.ndarray:
    src = path if hasattr(path, "read") else str(path)
    data, rate = sf.read(src, dtype="float32", always_2d=True)
    mono = data.mean(axis=1)
    return resample(mono, rate, sr)


def save(path, x: np.ndarray, sr: int = SR) -> None:
    sf.write(str(path), np.clip(x, -1, 1), sr, subtype="PCM_16")


def peak_normalize(x: np.ndarray, peak_db: float = -3.0) -> np.ndarray:
    p = float(np.max(np.abs(x))) if len(x) else 0.0
    return x if p == 0 else (x * (10 ** (peak_db / 20) / p)).astype(np.float32)


def rms_db(x: np.ndarray) -> float:
    r = float(np.sqrt(np.mean(np.square(x, dtype=np.float64)))) if len(x) else 0.0
    return 20 * np.log10(max(r, 1e-9))


def median_f0(x: np.ndarray, sr: int = SR) -> float:
    """Rough median pitch (autocorrelation over voiced 40 ms frames), used only to pick similar voices."""
    frame, hop = int(0.04 * sr), int(0.02 * sr)
    lo, hi = int(sr / 400), int(sr / 60)
    f0s = []
    thresh = np.percentile(np.abs(x), 90) * 0.3
    for i in range(0, len(x) - frame, hop):
        seg = x[i:i + frame]
        if np.max(np.abs(seg)) < thresh:
            continue
        seg = seg - seg.mean()
        ac = np.correlate(seg, seg, mode="full")[frame - 1:]
        if ac[0] <= 0:
            continue
        lag = lo + int(np.argmax(ac[lo:hi]))
        if ac[lag] / ac[0] > 0.45:
            f0s.append(sr / lag)
    return float(np.median(f0s)) if f0s else 0.0
