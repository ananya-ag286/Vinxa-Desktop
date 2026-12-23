"""Phase 1.2 Step C: feature-specific consent. The saved preference never activates speaker processing by
itself: each session needs its own consent receipt that carries the speaker consent."""
from __future__ import annotations

from app.speakers import SpeakerService
from tests.conftest import wait_for
from tests.fakes import FakeSpeakerEngine, ScriptedSttProvider
from tests.test_api import MIC, SYS

BODY = {"accepted": True, "notice_version": "1", "mode": "online", "mic_device_id": MIC, "system_device_id": SYS}


class Counting:
    """Engine factory that records when (and how often) the model is loaded."""
    def __init__(self) -> None:
        self.loads, self.engine = 0, FakeSpeakerEngine()

    def __call__(self):
        self.loads += 1
        return self.engine


def setup(harness, enabled=True, **kw):
    count = Counting()
    svc = SpeakerService(engine_factory=count, dependency_check=lambda: True)
    stt = ScriptedSttProvider(script={"mic": [], "system": []})
    client, devices, stt, _, repo = harness(speakers=svc, stt=stt, **kw)
    if enabled:
        assert client.patch("/api/v1/settings", json={"speaker_separation": True}).status_code == 200
    return client, devices, stt, repo, count


def begin(client, **consent_extra):
    r = client.post("/api/v1/consent", json=BODY | consent_extra)
    assert r.status_code == 201, r.text
    s = client.post("/api/v1/recording/start", json={"receipt_id": r.json()["receipt_id"], "mode": "online",
                                                      "mic_device_id": MIC, "system_device_id": SYS, "language": "auto"})
    assert s.status_code == 200, s.text
    return s.json()["session_id"]


SPEAKER = {"speaker_separation": True, "speaker_notice_version": "1"}


def test_saved_preference_alone_never_activates_speaker_processing(harness):
    client, devices, stt, repo, count = setup(harness)            # preference ON
    sid = begin(client)                                           # ordinary consent only
    s = repo.get_session(sid)
    assert s.speaker_separation is False and s.speaker_consent_version is None
    assert count.loads == 0 and count.engine.calls == 0           # the model was never even loaded
    assert dict(stt.silences)["system"] is None                   # normal 600 ms behaviour
    assert client.app.state.orch.active.speakers is None
    client.post("/api/v1/recording/stop", json={"session_id": sid})


def test_speaker_consent_activates_for_that_session_and_persists_metadata(harness):
    client, devices, stt, repo, count = setup(harness)
    sid = begin(client, **SPEAKER)
    s = repo.get_session(sid)
    assert s.speaker_separation is True
    raw = repo._conn.execute("SELECT consent_version, consent_at, speaker_consent_version, speaker_consent_at FROM sessions WHERE id = ?",
                             (sid,)).fetchone()
    assert (raw["consent_version"], raw["speaker_consent_version"]) == ("1", "1")   # recording notice + feature notice
    assert raw["speaker_consent_at"] == raw["consent_at"] and raw["speaker_consent_at"]
    assert dict(stt.silences)["system"] == 400
    client.post("/api/v1/recording/stop", json={"session_id": sid})
    # the next session starts clean: consent is per session
    sid2 = begin(client)
    assert repo.get_session(sid2).speaker_separation is False and repo.get_session(sid2).speaker_consent_version is None
    client.post("/api/v1/recording/stop", json={"session_id": sid2})


def test_declining_speaker_consent_gives_an_ordinary_recording(harness):
    client, devices, _, repo, count = setup(harness)
    sid = begin(client)                                           # user ticked recording consent only
    devices.push_all(0.3)
    assert client.get("/api/v1/recording").json()["state"] == "recording"
    assert count.loads == 0
    client.post("/api/v1/recording/stop", json={"session_id": sid})


def test_cancelled_consent_starts_nothing(harness):
    client, devices, _, repo, count = setup(harness)
    # The user cancels the popup: no consent request is ever made, so no receipt exists to start with.
    r = client.post("/api/v1/recording/start", json={"receipt_id": "none", "mode": "online", "mic_device_id": MIC,
                                                      "system_device_id": SYS, "language": "auto"})
    assert r.status_code == 403 and r.json()["error"]["code"] == "CONSENT_REQUIRED"
    assert client.get("/api/v1/recording").json()["state"] == "idle" and count.loads == 0 and devices.open_count == 0


def test_speaker_consent_requires_the_current_notice_the_opt_in_and_a_usable_model(harness):
    client, *_ = setup(harness)
    r = client.post("/api/v1/consent", json=BODY | {"speaker_separation": True})                 # no notice version
    assert r.status_code == 409 and r.json()["error"]["code"] == "CONSENT_OUTDATED"
    r = client.post("/api/v1/consent", json=BODY | {"speaker_separation": True, "speaker_notice_version": "0"})
    assert r.status_code == 409 and r.json()["error"]["code"] == "CONSENT_OUTDATED"
    client.patch("/api/v1/settings", json={"speaker_separation": False})
    r = client.post("/api/v1/consent", json=BODY | SPEAKER)                                      # opt-in is off
    assert r.status_code == 409 and r.json()["error"]["code"] == "SPEAKERS_DISABLED"


def test_speaker_consent_is_refused_without_the_feature(harness):
    svc = SpeakerService(engine_factory=Counting(), experimental=False)
    client, *_ = harness(speakers=svc)
    r = client.post("/api/v1/consent", json=BODY | SPEAKER)
    assert r.status_code == 409 and r.json()["error"]["code"] == "SPEAKERS_UNAVAILABLE"
    client2, *_ = harness(db_name="none.db")                                                     # no service at all
    assert client2.post("/api/v1/consent", json=BODY | SPEAKER).status_code == 409


def test_turning_the_preference_off_after_consent_still_gives_an_ordinary_session(harness):
    client, devices, stt, repo, count = setup(harness)
    rid = client.post("/api/v1/consent", json=BODY | SPEAKER).json()["receipt_id"]
    client.patch("/api/v1/settings", json={"speaker_separation": False})
    with client.websocket_connect("/api/v1/events") as ws:
        ws.receive_json()
        sid = client.post("/api/v1/recording/start", json={"receipt_id": rid, "mode": "online", "mic_device_id": MIC,
                                                           "system_device_id": SYS, "language": "auto"}).json()["session_id"]
        events = [ws.receive_json() for _ in range(3)]
    assert repo.get_session(sid).speaker_separation is False and count.loads == 0
    assert any(e["type"] == "speakers.status" and e["payload"]["state"] == "unavailable" for e in events)
    client.post("/api/v1/recording/stop", json={"session_id": sid})


def test_receipt_cannot_be_reused_and_speaker_consent_does_not_transfer(harness):
    client, *_ = setup(harness)
    rid = client.post("/api/v1/consent", json=BODY | SPEAKER).json()["receipt_id"]
    first = client.post("/api/v1/recording/start", json={"receipt_id": rid, "mode": "online", "mic_device_id": MIC,
                                                          "system_device_id": SYS, "language": "auto"})
    assert first.status_code == 200
    client.post("/api/v1/recording/stop", json={"session_id": first.json()["session_id"]})
    again = client.post("/api/v1/recording/start", json={"receipt_id": rid, "mode": "online", "mic_device_id": MIC,
                                                          "system_device_id": SYS, "language": "auto"})
    assert again.status_code == 403 and again.json()["error"]["code"] == "CONSENT_REQUIRED"


def test_no_audio_is_analysed_before_start(harness):
    client, devices, _, repo, count = setup(harness)
    client.post("/api/v1/consent", json=BODY | SPEAKER)           # consent given, recording not yet started
    assert count.loads == 0 and devices.open_count == 0 and client.app.state.orch.active is None
