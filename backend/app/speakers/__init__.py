"""Experimental, opt-in remote speaker separation (Phase 1.2, Step A).

Local CPU speaker embeddings (sherpa-onnx, 3D-Speaker CAM++ zh/en) and the benchmarked v3b labeller.
Remote audio is held only in a bounded RAM ring buffer (<= 30 s); embeddings live only in RAM for the
session and are released on stop, failure and shutdown. Nothing here writes audio or embeddings to
disk, logs, the database or any network service.
"""
from .engine import EngineUnavailable, SpeakerEngine, load_campplus_engine
from .model_manager import ModelError, ModelManager
from .separator import LabelResult, SessionSpeakers, SpeakerService

__all__ = ["EngineUnavailable", "LabelResult", "ModelError", "ModelManager", "SessionSpeakers", "SpeakerEngine",
           "SpeakerService", "load_campplus_engine"]
