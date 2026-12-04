"""Developer replay adapter: real WAV fixtures through the real capture->normalize->STT pipeline.

Uses a byte-counting STT fake (routine test). The live variant in test_live_providers.py sends the
same audio to real Gnani.
"""
import numpy as np

from app.audio.capture import WavReplayDeviceProvider
from tests.conftest import AUDIO, wait_for
from tests.fakes import ScriptedSttProvider


class EnergyStt(ScriptedSttProvider):
    def __init__(self):
        super().__init__()
        self.energy = {"mic": [], "system": []}

    def create_stream(self, source, language, on_result, on_failure, **kwargs):
        stream = super().create_stream(source, language, on_result, on_failure, **kwargs)
        original = stream.feed
        energy = self.energy

        def feed(pcm):
            x = np.frombuffer(pcm, dtype="<i2").astype(float)
            energy[source].append(float(np.sqrt(np.mean(x * x))) if len(x) else 0.0)
            return original(pcm)

        stream.feed = feed
        return stream


def test_replay_devices_listed_and_fed_into_pipeline(harness):
    devices = WavReplayDeviceProvider(AUDIO / "simultaneous_mic.wav", AUDIO / "system_48k_stereo.wav", realtime=False)
    stt = EnergyStt()
    client, _, stt, notes, repo = harness(stt=stt, devices=devices)
    listed = client.get("/api/v1/devices").json()["devices"]
    assert {d["id"] for d in listed} == {"mic:replay", "system:replay"}
    assert client.get("/api/v1/recording").json()["replay_mode"] is True

    rid = client.post("/api/v1/consent", json={"accepted": True, "notice_version": "1", "mode": "online",
                                               "mic_device_id": "mic:replay", "system_device_id": "system:replay"}
                      ).json()["receipt_id"]
    sid = client.post("/api/v1/recording/start", json={"receipt_id": rid, "mode": "online",
                                                       "mic_device_id": "mic:replay",
                                                       "system_device_id": "system:replay"}).json()["session_id"]
    wait_for(lambda: stt.bytes_by_source.get("mic", 0) > 32000 * 3 and stt.bytes_by_source.get("system", 0) > 32000 * 3)
    client.post("/api/v1/recording/stop", json={"session_id": sid})
    # Both sources delivered speech energy, normalized to 16 kHz mono PCM16 (system was 48 kHz stereo).
    assert max(stt.energy["mic"]) > 300 and max(stt.energy["system"]) > 300
    assert stt.streams[0].source == "mic" and stt.streams[1].source == "system"
