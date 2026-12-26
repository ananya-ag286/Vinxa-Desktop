"""Real-engine check of the offline path (real faster-whisper + Silero VAD through the real pipeline, replayed synthetic speech).
Skipped unless the optional component and a model pack are present (set VINXA_OFFLINE_PACK to a folder containing the pack files,
or keep the benchmark copy in bench/models). Uses no network and no provider credits."""
from __future__ import annotations
import shutil
from pathlib import Path

import pytest

from app.audio.capture import WavReplayDeviceProvider
from app.transcription.local_whisper import LocalWhisperProvider
from app.transcription.offline_models import OfflineModels
from tests.conftest import wait_for
from tests.fakes import FakeNotesProvider, ScriptedSttProvider

ROOT = Path(__file__).resolve().parents[2]
AUDIO = Path(__file__).parent / "fixtures" / "audio"


def pack_folder(tmp_path):
    base = ROOT / "bench" / "models"
    if not (base / "whisper" / "base" / "model.bin").exists() or not (base / "silero_vad.onnx").exists():
        pytest.skip("no offline model pack on this machine")
    flat = tmp_path / "flat"
    flat.mkdir()
    for f in (base / "whisper" / "base").iterdir():
        if f.is_file() and f.name in ("config.json", "model.bin", "tokenizer.json", "vocabulary.txt"):
            shutil.copyfile(f, flat / f.name)
    shutil.copyfile(base / "silero_vad.onnx", flat / "silero_vad.onnx")
    return flat


def test_real_offline_session_end_to_end(harness, tmp_path):
    pytest.importorskip("faster_whisper")
    pytest.importorskip("sherpa_onnx")
    models = OfflineModels(tmp_path / "pack")
    models.import_from(str(pack_folder(tmp_path)))
    provider = LocalWhisperProvider(models)
    assert provider.available
    devices = WavReplayDeviceProvider(AUDIO / "meeting_mic.wav", AUDIO / "meeting_system.wav")
    stt, notes = ScriptedSttProvider(), FakeNotesProvider()
    client, _, stt, notes, repo = harness(stt=stt, notes=notes, devices=devices, offline=provider)
    c = client.post("/api/v1/consent", json={"accepted": True, "notice_version": "1", "mode": "offline", "mic_device_id": "mic:replay",
                                              "system_device_id": "system:replay"})
    assert c.status_code == 201, c.text
    r = client.post("/api/v1/recording/start", json={"receipt_id": c.json()["receipt_id"], "mode": "offline", "mic_device_id": "mic:replay",
                                                      "system_device_id": "system:replay", "language": "auto"})
    assert r.status_code == 200, r.text
    sid = r.json()["session_id"]
    assert wait_for(lambda: len(repo.list_segments(sid)[0]) >= 4, timeout=90, interval=0.5)
    assert client.post("/api/v1/recording/stop", json={"session_id": sid}).status_code == 200
    segs = repo.list_segments(sid)[0]
    text = " ".join(s.text for s in segs).lower()
    print("\n".join(f"{s.speaker}: {s.text}" for s in segs[:8]))
    assert len(text.split()) > 15 and {"You"} & {s.speaker for s in segs}
    assert wait_for(lambda: client.get(f"/api/v1/sessions/{sid}").json()["session"]["notes_status"] == "ready", timeout=20)
    assert stt.streams == [] and notes.calls == []
