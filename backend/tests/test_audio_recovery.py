"""E-02: device rescan, audio-stream recovery, device switching and diagnostics (fake devices)."""
from app.models import Device
from tests.conftest import wait_for
from tests.test_api import MIC, SYS, consent, start, state
from tests.fakes import ScriptedSttProvider


def events_of(client, n=400):
    out = []
    with client.websocket_connect("/api/v1/events") as ws:
        ws.receive_json()
    return out


def test_devices_report_volume_and_scan_time(harness):
    client, devices, *_ = harness()
    body = client.get("/api/v1/devices").json()
    assert body["output_volume"] == {"volume_percent": 50, "muted": False} and body["scanned_at"]
    devices.device_list = [Device(id="mic:USB Headset", name="USB Headset", source="mic", is_default=False,
                                  sample_rate=48000, channels=1)]
    assert [d["id"] for d in client.get("/api/v1/devices").json()["devices"]] == ["mic:USB Headset"]


def test_lost_device_is_recovered_without_ending_session(harness):
    stt = ScriptedSttProvider(script={"mic": [("before", None), ("after", None)], "system": []})
    client, devices, stt, notes, repo = harness(stt=stt)
    sid = start(client)
    devices.push_all(0.6)
    wait_for(lambda: repo.list_segments(sid)[1] == 1)
    opened_before = devices.open_count
    devices.dead["mic"] = True          # e.g. another app grabbed the device / driver reset
    wait_for(lambda: devices.open_count >= opened_before + 2, timeout=6)
    snap = state(client)
    assert snap["state"] == "recording" and snap["active_session"]["id"] == sid
    assert len(stt.streams) == 2        # same STT streams: session and epoch preserved
    devices.push_all(0.6)
    wait_for(lambda: repo.list_segments(sid)[1] == 2)
    assert {s.stream_epoch for s in repo.list_segments(sid)[0]} == {1}


def test_unrecoverable_device_fails_safely_with_message(harness, monkeypatch):
    from app.recording import orchestrator as o
    monkeypatch.setattr(o, "RECOVERY_DELAY_S", 0.05)
    client, devices, *_ = harness()
    sid = start(client)
    devices.fail_open["system"] = True
    devices.dead["system"] = True
    wait_for(lambda: state(client)["state"] == "error", timeout=8)
    err = state(client)["error"]
    assert err["code"] == "DEVICE_UNAVAILABLE" and "saved" in err["message"]
    assert all(not c.alive for c in devices.captures.values())
    assert client.get(f"/api/v1/sessions/{sid}").json()["session"]["status"] in ("failed", "partial")


def test_manual_restart_keeps_session(harness):
    client, devices, stt, *_ = harness()
    sid = start(client)
    before = devices.open_count
    r = client.post("/api/v1/recording/restart-audio", json={"session_id": sid})
    assert r.status_code == 200 and r.json()["state"] == "recording"
    assert devices.open_count == before + 2 and len(stt.streams) == 2


def test_switch_device_requires_fresh_consent(harness):
    client, devices, *_ = harness()
    sid = start(client)
    r = client.post("/api/v1/recording/restart-audio", json={"session_id": sid, "mic_device_id": "mic:Other Mic"})
    assert r.status_code == 403 and r.json()["error"]["code"] == "CONSENT_REQUIRED"
    devices.device_list = [Device(id="mic:Other Mic", name="Other Mic", source="mic", is_default=False,
                                  sample_rate=48000, channels=1),
                           Device(id=SYS, name="Fake Speakers", source="system", is_default=True,
                                  sample_rate=48000, channels=2)]
    rid = consent(client, mic="mic:Other Mic", sys=SYS)
    r = client.post("/api/v1/recording/restart-audio",
                    json={"session_id": sid, "mic_device_id": "mic:Other Mic", "receipt_id": rid})
    assert r.status_code == 200
    s = client.get(f"/api/v1/sessions/{sid}").json()["session"]
    assert s["mic_name"] == "Other Mic" and state(client)["state"] == "recording"


def test_switch_while_paused_applies_on_resume(harness):
    client, devices, *_ = harness()
    sid = start(client)
    client.post("/api/v1/recording/pause", json={"session_id": sid})
    devices.device_list = [Device(id="mic:Other Mic", name="Other Mic", source="mic", is_default=False,
                                  sample_rate=48000, channels=1),
                           Device(id=SYS, name="Fake Speakers", source="system", is_default=True,
                                  sample_rate=48000, channels=2)]
    rid = consent(client, mic="mic:Other Mic", sys=SYS)
    opened = devices.open_count
    client.post("/api/v1/recording/restart-audio", json={"session_id": sid, "mic_device_id": "mic:Other Mic",
                                                         "receipt_id": rid})
    assert devices.open_count == opened  # nothing opened while paused
    assert client.post("/api/v1/recording/resume", json={"session_id": sid}).json()["state"] == "recording"


def test_diagnostics_detect_sound_on_another_output(harness, monkeypatch):
    """Misrouting: Windows meters show sound on a device other than the one being captured."""
    from app.recording import orchestrator as o
    monkeypatch.setattr(o, "DIAG_INTERVAL_S", 0.3)
    client, devices, *_ = harness()
    devices.render_endpoints = lambda: [
        {"name": "Fake Speakers", "is_default": False, "volume_percent": 50, "muted": False, "peak": 0.0},
        {"name": "Bluetooth Headphones", "is_default": True, "volume_percent": 60, "muted": False, "peak": 0.4}]
    with client.websocket_connect("/api/v1/events") as ws:
        ws.receive_json()
        start(client)
        for _ in range(400):
            ev = ws.receive_json()
            if ev["type"] == "audio.diagnostics":
                break
            devices.push_all(0.05)
    hint = next(h for h in ev["payload"]["hints"] if h["code"] == "SYSTEM_AUDIO_MISROUTED")
    assert "Bluetooth Headphones" in hint["message"] and "Fake Speakers" in hint["message"]


def test_sources_are_routed_independently(harness):
    """Mic results become You, system results become Remote; neither stream feeds the other."""
    stt = ScriptedSttProvider(script={"mic": [("mine", None)], "system": [("theirs", None)]})
    client, devices, stt, notes, repo = harness(stt=stt)
    sid = start(client)
    devices.captures["system"].push(0.6)  # only computer audio
    wait_for(lambda: repo.list_segments(sid)[1] == 1)
    assert [(s.source, s.speaker, s.text) for s in repo.list_segments(sid)[0]] == [("system", "Remote", "theirs")]
    assert stt.bytes_by_source.get("mic", 0) == 0
    devices.captures["mic"].push(0.6)
    wait_for(lambda: repo.list_segments(sid)[1] == 2)
    assert {(s.source, s.speaker) for s in repo.list_segments(sid)[0]} == {("system", "Remote"), ("mic", "You")}


def test_diagnostics_hint_for_low_output_volume(harness, monkeypatch):
    from app.recording import orchestrator as o
    monkeypatch.setattr(o, "DIAG_INTERVAL_S", 0.3)
    client, devices, *_ = harness()
    devices.volume = {"volume_percent": 2, "muted": False}
    with client.websocket_connect("/api/v1/events") as ws:
        ws.receive_json()
        start(client)
        for _ in range(400):
            ev = ws.receive_json()
            if ev["type"] == "audio.diagnostics":
                break
            devices.push_all(0.05)
    p = ev["payload"]
    assert p["output_volume"]["volume_percent"] == 2
    assert p["hints"][0]["code"] == "OUTPUT_VOLUME_LOW"
    assert set(p["sources"]) == {"mic", "system"} and "peak_dbfs" in p["sources"]["mic"]
    assert MIC  # imported constant used by helpers
