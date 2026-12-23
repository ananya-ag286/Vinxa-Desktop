"""Speaker embedding engines.

The production engine is 3D-Speaker CAM++ zh/en (Apache-2.0, original ModelScope model
iic/speech_campplus_sv_zh_en_16k-common_advanced; ONNX export from the sherpa-onnx project, Apache-2.0)
run on the CPU through sherpa-onnx. The model file is verified by SHA-256 before it is loaded, and a
missing, corrupted or unloadable model raises EngineUnavailable so callers fall back to plain labels.
sherpa-onnx is imported lazily: the backend runs without it when speaker separation is off.
"""
from __future__ import annotations

import hashlib
from pathlib import Path
from typing import Protocol

import numpy as np

SAMPLE_RATE = 16000
CAMPPLUS_FILE = "3dspeaker_speech_campplus_sv_zh_en_16k-common_advanced.onnx"
CAMPPLUS_SHA256 = "53cab20ba8f2eb2f6e2d89ecc18e88ef3222169b61b4419cbc13666744a4574b"
CAMPPLUS_SIZE = 28281165


class EngineUnavailable(Exception):
    """The speaker engine cannot be used (missing dependency, missing or corrupted model)."""


class SpeakerEngine(Protocol):
    dim: int

    def embed(self, audio: np.ndarray) -> np.ndarray:
        """float32 mono 16 kHz in [-1, 1] -> L2-normalised embedding (float32, shape (dim,))."""


def _sha256(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as f:
        for chunk in iter(lambda: f.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


class CampPlusEngine:
    def __init__(self, model_path: Path, threads: int = 1) -> None:
        try:
            import sherpa_onnx  # noqa: PLC0415 - optional dependency
        except ImportError:
            raise EngineUnavailable("The speaker separation component (sherpa-onnx) is not installed.") from None
        cfg = sherpa_onnx.SpeakerEmbeddingExtractorConfig(model=str(model_path), num_threads=threads, provider="cpu")
        if not cfg.validate():
            raise EngineUnavailable("The speaker model could not be loaded.")
        try:
            self._ex = sherpa_onnx.SpeakerEmbeddingExtractor(cfg)
        except Exception:
            raise EngineUnavailable("The speaker model could not be loaded.") from None
        self.dim = int(self._ex.dim)

    def embed(self, audio: np.ndarray) -> np.ndarray:
        st = self._ex.create_stream()
        st.accept_waveform(SAMPLE_RATE, np.ascontiguousarray(audio, dtype=np.float32))
        st.input_finished()
        v = np.asarray(self._ex.compute(st), dtype=np.float32)
        n = float(np.linalg.norm(v))
        if not np.isfinite(n) or n == 0.0:
            raise EngineUnavailable("The speaker model returned an invalid result.")
        return v / n


def load_campplus_engine(model_path: Path | None, verify: bool = True) -> CampPlusEngine:
    if model_path is None or not model_path.is_file():
        raise EngineUnavailable("The speaker model is not installed.")
    if verify:
        if model_path.stat().st_size != CAMPPLUS_SIZE or _sha256(model_path) != CAMPPLUS_SHA256:
            raise EngineUnavailable("The speaker model file is damaged or not the expected version.")
    return CampPlusEngine(model_path)
