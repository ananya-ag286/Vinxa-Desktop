import wave

import numpy as np

from app.audio.dsp import Normalizer, StreamResampler, downmix_int16, levels
from tests.conftest import AUDIO


def test_downmix_stereo_mean():
    stereo = np.array([1000, 3000, -2000, 0], dtype="<i2").tobytes()
    assert list(downmix_int16(stereo, 2)) == [2000.0, -1000.0]


def test_resample_48k_to_16k_length_and_continuity():
    rate = 48000
    t = np.arange(rate * 2) / rate
    x = 10000 * np.sin(2 * np.pi * 440 * t)
    whole = StreamResampler(rate).process(x)
    chunked_rs = StreamResampler(rate)
    chunks = [chunked_rs.process(x[i:i + 4410]) for i in range(0, len(x), 4410)]  # odd chunk size
    chunked = np.concatenate(chunks)
    assert abs(len(whole) - 32000) <= 2
    assert abs(len(chunked) - len(whole)) <= 1
    n = min(len(whole), len(chunked))
    assert np.max(np.abs(whole[:n] - chunked[:n])) < 1e-6  # chunk boundaries are seamless


def test_resample_preserves_frequency():
    rate = 44100
    t = np.arange(rate) / rate
    y = StreamResampler(rate).process(8000 * np.sin(2 * np.pi * 1000 * t))
    spectrum = np.abs(np.fft.rfft(y[1000:15000]))
    peak_hz = np.argmax(spectrum) * 16000 / len(y[1000:15000])
    assert abs(peak_hz - 1000) < 10


def test_resample_attenuates_aliasing():
    rate = 48000
    t = np.arange(rate) / rate
    y = StreamResampler(rate).process(8000 * np.sin(2 * np.pi * 12000 * t))  # above 8 kHz Nyquist
    assert levels(y[200:])[0] < 0.02


def test_normalizer_on_48k_stereo_fixture():
    with wave.open(str(AUDIO / "system_48k_stereo.wav"), "rb") as w:
        rate, ch, frames = w.getframerate(), w.getnchannels(), w.getnframes()
        norm = Normalizer(rate, ch)
        out = bytearray()
        peak_seen = 0.0
        while True:
            data = w.readframes(4800)
            if not data:
                break
            pcm, rms, peak = norm.process(data)
            out += pcm
            peak_seen = max(peak_seen, peak)
    expected_samples = frames * 16000 // rate
    assert abs(len(out) // 2 - expected_samples) <= 2
    assert peak_seen > 0.05


def test_levels_silence_is_zero():
    assert levels(np.zeros(1600)) == (0.0, 0.0)
