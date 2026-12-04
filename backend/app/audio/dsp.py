"""PCM normalization: native multi-channel int16 -> 16 kHz mono int16 LE, continuous across chunks."""
from __future__ import annotations

import numpy as np

TARGET_RATE = 16000


def _lowpass_taps(cutoff: float, num_taps: int = 63) -> np.ndarray:
    """Windowed-sinc low-pass FIR. `cutoff` is normalized to the input Nyquist (0..1)."""
    n = np.arange(num_taps) - (num_taps - 1) / 2
    taps = cutoff * np.sinc(cutoff * n) * np.hamming(num_taps)
    return (taps / taps.sum()).astype(np.float64)


class StreamResampler:
    """Stateful resampler: anti-alias FIR (when downsampling) + linear interpolation.

    State (FIR history and fractional read position) is carried between calls so chunk
    boundaries do not create clicks or drift. Adequate for speech recognition input.
    """

    def __init__(self, in_rate: int, out_rate: int = TARGET_RATE) -> None:
        if in_rate <= 0 or out_rate <= 0:
            raise ValueError("sample rates must be positive")
        self.in_rate = in_rate
        self.out_rate = out_rate
        self.step = in_rate / out_rate
        self.taps = _lowpass_taps(0.9 * out_rate / in_rate) if in_rate > out_rate else None
        self._fir_hist = np.zeros(0 if self.taps is None else len(self.taps) - 1)
        self._buf = np.zeros(0)  # filtered samples not yet fully consumed
        self._pos = 0.0  # fractional read position into _buf

    def process(self, mono: np.ndarray) -> np.ndarray:
        x = mono.astype(np.float64, copy=False)
        if self.in_rate == self.out_rate:
            return x
        if self.taps is not None:
            ext = np.concatenate([self._fir_hist, x])
            filtered = np.convolve(ext, self.taps, mode="valid")
            self._fir_hist = ext[-(len(self.taps) - 1):]
        else:
            filtered = x
        buf = np.concatenate([self._buf, filtered])
        if len(buf) < 2:
            self._buf = buf
            return np.zeros(0)
        count = int(np.floor((len(buf) - 1 - self._pos) / self.step)) + 1
        if count <= 0:
            self._buf = buf
            return np.zeros(0)
        idx = self._pos + np.arange(count) * self.step
        lo = np.floor(idx).astype(np.int64)
        frac = idx - lo
        hi = np.minimum(lo + 1, len(buf) - 1)
        out = buf[lo] * (1 - frac) + buf[hi] * frac
        next_pos = self._pos + count * self.step
        keep_from = int(np.floor(next_pos))
        self._buf = buf[keep_from:]
        self._pos = next_pos - keep_from
        return out


def downmix_int16(data: bytes, channels: int) -> np.ndarray:
    samples = np.frombuffer(data, dtype="<i2")
    if channels > 1:
        usable = len(samples) - len(samples) % channels
        return samples[:usable].reshape(-1, channels).astype(np.float64).mean(axis=1)
    return samples.astype(np.float64)


def to_pcm16(x: np.ndarray) -> bytes:
    return np.clip(np.round(x), -32768, 32767).astype("<i2").tobytes()


def levels(x: np.ndarray) -> tuple[float, float]:
    """RMS and peak normalized 0..1 from float samples on the int16 scale."""
    if x.size == 0:
        return 0.0, 0.0
    scaled = x / 32768.0
    return float(np.sqrt(np.mean(scaled * scaled))), float(np.max(np.abs(scaled)))


class Normalizer:
    """Native PCM16 interleaved bytes -> 16 kHz mono PCM16 bytes, plus level of the chunk."""

    def __init__(self, in_rate: int, channels: int) -> None:
        self.channels = channels
        self.resampler = StreamResampler(in_rate)

    def process(self, data: bytes) -> tuple[bytes, float, float]:
        mono = downmix_int16(data, self.channels)
        rms, peak = levels(mono)
        return to_pcm16(self.resampler.process(mono)), rms, peak
