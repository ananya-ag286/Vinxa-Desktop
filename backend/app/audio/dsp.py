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


class LevelNormalizer:
    """Bounded, gated automatic gain for quiet but real computer audio.

    Measured on the dev machine: WASAPI loopback is captured after the Windows volume slider, so speech at
    18% volume peaked at -22 dBFS and Gnani dropped the first sentence; the same capture normalized to
    -6 dBFS was transcribed completely. This raises a quiet signal towards a target level.

    It never creates sound: chunks whose peak is below the gate (-70 dBFS, i.e. silence or noise floor)
    pass through unchanged, gain is capped at +24 dB, rises slowly and falls fast (no pumping or
    clipping). Gain is reported in diagnostics.
    """

    TARGET_PEAK = 0.4      # about -8 dBFS
    GATE_PEAK = 10 ** (-70 / 20)
    MAX_GAIN = 10 ** (24 / 20)
    ATTACK = 0.5           # fraction moved towards a lower gain per chunk (fast)
    RELEASE = 0.3          # fraction moved towards a higher gain per 100 ms chunk (~0.6 s to 90%)

    def __init__(self, initial_gain: float = 1.0) -> None:
        self.gain = min(self.MAX_GAIN, max(1.0, initial_gain))
        self.env = 0.0  # slowly decaying peak envelope (0..1)

    @property
    def gain_db(self) -> float:
        return round(20 * np.log10(self.gain), 1)

    def process(self, x: np.ndarray) -> np.ndarray:
        if x.size == 0:
            return x
        peak = float(np.max(np.abs(x))) / 32768.0
        if peak < self.GATE_PEAK:
            return x  # silence: leave untouched
        self.env = max(peak, self.env * 0.97)
        desired = min(self.MAX_GAIN, max(1.0, self.TARGET_PEAK / max(self.env, 1e-9)))
        rate = self.ATTACK if desired < self.gain else self.RELEASE
        self.gain += (desired - self.gain) * rate
        gain = min(self.gain, 0.98 / peak)  # never clip this chunk
        return x * gain


class Normalizer:
    """Native PCM16 interleaved bytes -> 16 kHz mono PCM16 bytes, plus level of the chunk.

    Levels are measured before any gain, so meters and diagnostics show the real captured level.
    """

    def __init__(self, in_rate: int, channels: int, normalize_level: bool = False, initial_gain: float = 1.0) -> None:
        self.channels = channels
        self.resampler = StreamResampler(in_rate)
        self.agc = LevelNormalizer(initial_gain) if normalize_level else None

    @property
    def gain_db(self) -> float:
        return self.agc.gain_db if self.agc else 0.0

    def process(self, data: bytes) -> tuple[bytes, float, float]:
        mono = downmix_int16(data, self.channels)
        rms, peak = levels(mono)
        if self.agc is not None:
            mono = self.agc.process(mono)
        return to_pcm16(self.resampler.process(mono)), rms, peak
