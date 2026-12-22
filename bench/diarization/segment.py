"""Phrase boundaries for the benchmark.

- oracle: the reference turns themselves (isolates embedding + clustering quality).
- vad: Silero VAD with Vinxa's Gnani settings for the system source (threshold 0.6, 600 ms
  minimum silence). This approximates the phrases Gnani returns in the product; Gnani's own VAD
  is not public, so real phrase boundaries will differ somewhat. Phrases are padded by 0.2 s;
  measured coverage of reference speech on dev sessions: 97.7% padded, 95.3% unpadded. About 14%
  of VAD phrases contain two speakers when turns are separated by less than 600 ms.
"""
from __future__ import annotations

from pathlib import Path

import numpy as np
import sherpa_onnx

from audio import SR

MODELS = Path(__file__).resolve().parents[1] / "models"


def oracle(ref: list[tuple[float, float, str]]) -> list[tuple[float, float]]:
    return sorted((s, e) for s, e, _ in ref)


def vad(audio: np.ndarray, threshold: float = 0.6, min_silence: float = 0.6,
        max_speech: float = 20.0, pad: float = 0.2) -> list[tuple[float, float]]:
    cfg = sherpa_onnx.VadModelConfig()
    cfg.silero_vad.model = str(MODELS / "silero_vad.onnx")
    cfg.silero_vad.threshold = threshold
    cfg.silero_vad.min_silence_duration = min_silence
    cfg.silero_vad.min_speech_duration = 0.25
    cfg.silero_vad.max_speech_duration = max_speech
    cfg.silero_vad.window_size = 512
    cfg.sample_rate = SR
    det = sherpa_onnx.VoiceActivityDetector(cfg, buffer_size_in_seconds=60)
    out = []
    win = 512
    x = np.ascontiguousarray(audio, dtype=np.float32)
    for i in range(0, len(x), win):
        det.accept_waveform(x[i:i + win])
        while not det.empty():
            seg = det.front
            out.append((seg.start / SR, (seg.start + len(seg.samples)) / SR))
            det.pop()
    det.flush()
    while not det.empty():
        seg = det.front
        out.append((seg.start / SR, (seg.start + len(seg.samples)) / SR))
        det.pop()
    # Pad like Gnani's utterance times, which include VAD hangover (phrases are >= 0.6 s apart).
    return [(max(0.0, s - pad), min(len(audio) / SR, e + pad)) for s, e in out]
