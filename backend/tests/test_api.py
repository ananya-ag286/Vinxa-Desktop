import json
import re

import pytest
from starlette.websockets import WebSocketDisconnect

from app.errors import ApiError
from tests.conftest import TOKEN, wait_for
from tests.fakes import FakeNotesProvider, ScriptedSttProvider

MIC, SYS = "mic:Fake Mic", "system:Fake Speakers"


def consent(client, mic=MIC, sys=SYS):
    r = client.post("/api/v1/consent", json={"accepted": True, "notice_version": "1", "mode": "online",
                                             "mic_device_id": mic, "system_device_id": sys})
    assert r.status_code == 201, r.text
    return r.json()["receipt_id"]


def start(client, title="Design sync"):
    rid = consent(client)
    r = client.post("/api/v1/recording/start", json={"receipt_id": rid, "mode": "online", "mic_device_id": MIC,
                                                     "system_device_id": SYS, "language": "en", "title": title})
    assert r.status_code == 200, r.text
    return r.json()["session_id"]


def state(client):
    return client.get("/api/v1/recording").json()


# ------------------------------------------------------------------ local security

def test_requires_token(harness):
    client, *_ = harness()
    assert client.get("/api/v1/health").status_code == 200
    bad = client.get("/api/v1/health", headers={"Authorization": "Bearer wrong"})
    assert bad.status_code == 401 and bad.json()["error"]["code"] == "LOCAL_AUTH_FAILED"
    assert client.get("/api/v1/health", headers={"Authorization": ""}).status_code == 401


def test_rejects_browser_origin_and_foreign_host(harness):
    client, *_ = harness()
    assert client.get("/api/v1/health", headers={"Origin": "https://evil.example"}).status_code == 401
    assert client.get("/api/v1/health", headers={"Host": "evil.example"}).status_code == 401


def test_websocket_requires_token(harness):
    client, *_ = harness()
    with pytest.raises(WebSocketDisconnect):
        with client.websocket_connect("/api/v1/events", headers={"Authorization": "Bearer nope"}) as ws:
            ws.receive_json()
    with client.websocket_connect("/api/v1/events", headers={"Authorization": f"Bearer {TOKEN}"}) as ws:
        first = ws.receive_json()
        assert first["type"] == "snapshot" and first["payload"]["state"] == "idle"


def test_extra_fields_rejected(harness):
    client, *_ = harness()
    r = client.post("/api/v1/consent", json={"accepted": True, "notice_version": "1", "mode": "online",
                                             "mic_device_id": MIC, "system_device_id": SYS, "evil": 1})
    assert r.status_code == 422 and r.json()["error"]["code"] == "INVALID_REQUEST"


# ------------------------------------------------------------------ consent gate

def test_start_without_consent_captures_nothing(harness):
    client, devices, stt, *_ = harness()
    r = client.post("/api/v1/recording/start", json={"receipt_id": "made-up", "mode": "online",
                                                     "mic_device_id": MIC, "system_device_id": SYS})
    assert r.status_code == 403 and r.json()["error"]["code"] == "CONSENT_REQUIRED"
    assert devices.opened == [] and stt.streams == []


def test_consent_false_rejected(harness):
    client, *_ = harness()
    r = client.post("/api/v1/consent", json={"accepted": False, "notice_version": "1", "mode": "online",
                                             "mic_device_id": MIC, "system_device_id": SYS})
    assert r.status_code == 422


def test_receipt_single_use_and_bound_to_devices(harness):
    client, devices, *_ = harness()
    rid = consent(client)
    r = client.post("/api/v1/recording/start", json={"receipt_id": rid, "mode": "online",
                                                     "mic_device_id": MIC, "system_device_id": "system:Other"})
    assert r.status_code == 403
    r = client.post("/api/v1/recording/start", json={"receipt_id": rid, "mode": "online",
                                                     "mic_device_id": MIC, "system_device_id": SYS})
    assert r.status_code == 403  # consumed by the first attempt
    assert devices.opened == []


def test_offline_mode_unavailable(harness):
    client, *_ = harness()
    r = client.post("/api/v1/consent", json={"accepted": True, "notice_version": "1", "mode": "offline",
                                             "mic_device_id": MIC, "system_device_id": SYS})
    assert r.status_code == 409 and r.json()["error"]["code"] == "MODE_UNAVAILABLE"


def test_missing_provider_blocks_start(harness):
    client, devices, *_ = harness()
    client.app.state.orch.stt = None
    rid = consent(client)
    r = client.post("/api/v1/recording/start", json={"receipt_id": rid, "mode": "online",
                                                     "mic_device_id": MIC, "system_device_id": SYS})
    assert r.status_code == 503 and r.json()["error"]["code"] == "PROVIDER_NOT_CONFIGURED"
    assert devices.opened == []


def test_provider_auth_failure_opens_no_devices_and_leaves_no_session(harness):
    stt = ScriptedSttProvider(connect_error=ApiError(503, "PROVIDER_AUTH_FAILED", "bad key"))
    client, devices, *_ = harness(stt=stt)
    rid = consent(client)
    r = client.post("/api/v1/recording/start", json={"receipt_id": rid, "mode": "online",
                                                     "mic_device_id": MIC, "system_device_id": SYS})
    assert r.json()["error"]["code"] == "PROVIDER_AUTH_FAILED"
    assert devices.opened == [] and state(client)["state"] == "idle"
    assert client.get("/api/v1/sessions").json()["total"] == 0


def test_device_open_failure_releases_everything(harness):
    client, devices, stt, *_ = harness()
    devices.fail_open["system"] = True
    rid = consent(client)
    r = client.post("/api/v1/recording/start", json={"receipt_id": rid, "mode": "online",
                                                     "mic_device_id": MIC, "system_device_id": SYS})
    assert r.status_code == 503
    assert devices.opened == ["mic"] and "mic" in devices.closed  # no silent mic-only recording
    assert all(s.closed for s in stt.streams)
    assert state(client)["state"] == "idle"


# ------------------------------------------------------------------ full lifecycle

def test_full_lifecycle_dual_source_pause_resume_stop_notes_search_export_delete(harness):
    stt = ScriptedSttProvider(script={
        "mic": [("I will update the recording controls by Friday.", None), ("We need someone to check devices.", None)],
        "system": [("We decided to use the blue dashboard design.", 0), ("Priya will prepare the mockup.", 1)],
    }, duplicate_finals=True)
    def responder(user: str) -> str:
        ids = {}
        for line in user.splitlines():
            m = re.match(r"\[(S\d+)\] \(\d\d:\d\d\) [^:]+: (.*)", line)
            if m:
                ids[m.group(2)] = m.group(1)
        dashboard = ids["We decided to use the blue dashboard design."]
        controls = ids["I will update the recording controls by Friday."]
        return json.dumps({
            "summary": [{"text": "Launch plan reviewed.", "evidence_segment_ids": [dashboard, controls]}],
            "decisions": [{"text": "Use the blue dashboard design.", "evidence_segment_ids": [dashboard]}],
            "action_items": [{"task": "Update recording controls", "owner": "You", "due_date_text": "Friday",
                              "evidence_segment_ids": [controls]}],
        })

    client, devices, stt, notes, repo = harness(stt=stt, notes=FakeNotesProvider(responder=responder))

    with client.websocket_connect("/api/v1/events") as ws:
        assert ws.receive_json()["type"] == "snapshot"
        sid = start(client)
        snap = state(client)
        assert snap["state"] == "recording" and snap["capture_active"] and snap["active_session"]["id"] == sid
        assert sorted(devices.opened) == ["mic", "system"]

        # Epoch 1: first line from each source.
        devices.push_all(0.5)
        wait_for(lambda: repo.list_segments(sid)[1] == 2)

        # Pause: capture closed; frames pushed while paused never reach STT.
        assert client.post("/api/v1/recording/pause", json={"session_id": sid}).json()["state"] == "paused"
        before = dict(stt.bytes_by_source)
        devices.push_all(2.0)
        assert stt.bytes_by_source == before
        assert not state(client)["capture_active"]

        # Resume: new epoch, new streams.
        assert client.post("/api/v1/recording/resume", json={"session_id": sid}).json()["state"] == "recording"
        devices.push_all(0.5)
        wait_for(lambda: repo.list_segments(sid)[1] == 4)

        assert client.post("/api/v1/recording/stop", json={"session_id": sid}).json()["state"] == "idle"

        types = []
        while "session.updated" not in types or not any(t == "recording.state" for t in types):
            types.append(ws.receive_json()["type"])
        assert {"recording.state", "transcript.interim", "transcript.final"} <= set(types)

    # Duplicate provider finals were not stored twice; labels and epochs are correct.
    segments = client.get(f"/api/v1/sessions/{sid}/segments").json()["items"]
    assert len(segments) == 4
    assert {s["speaker"] for s in segments} == {"You", "Remote Speaker 1", "Remote Speaker 2"}
    assert sorted({s["stream_epoch"] for s in segments}) == [1, 2]
    assert [s["start_ms"] for s in segments] == sorted(s["start_ms"] for s in segments)

    # Notes generated automatically after stop.
    wait_for(lambda: client.get(f"/api/v1/sessions/{sid}").json()["session"]["notes_status"] == "ready")
    detail = client.get(f"/api/v1/sessions/{sid}").json()
    assert detail["session"]["status"] == "completed"
    assert detail["notes"]["decisions"][0]["text"] == "Use the blue dashboard design."
    assert detail["notes"]["action_items"][0]["owner"] == "You"
    seg_ids = {s["id"] for s in segments}
    assert set(detail["notes"]["action_items"][0]["evidence_segment_ids"]) <= seg_ids
    assert detail["session"]["active_duration_ms"] <= detail["session"]["elapsed_ms"]

    # Search title, transcript, notes.
    for q in ("design sync", "mockup", "launch plan"):
        assert client.get("/api/v1/sessions", params={"q": q}).json()["total"] == 1, q

    # Export Markdown.
    r = client.get(f"/api/v1/sessions/{sid}/export", params={"format": "markdown"})
    assert r.status_code == 200 and r.headers["content-type"].startswith("text/markdown")
    md = r.text
    assert md.startswith("# Design sync") and "## Decisions" in md and "**You**" in md and "Remote Speaker 1" in md
    assert r.headers["x-suggested-filename"] == "Design sync.md"

    # Permanent deletion.
    assert client.delete(f"/api/v1/sessions/{sid}").status_code == 204
    assert client.get(f"/api/v1/sessions/{sid}").status_code == 404
    assert client.get("/api/v1/sessions", params={"q": "mockup"}).json()["total"] == 0
    assert not repo.raw_contains("mockup")


def test_single_active_session(harness):
    client, *_ = harness()
    start(client)
    rid = consent(client)
    r = client.post("/api/v1/recording/start", json={"receipt_id": rid, "mode": "online",
                                                     "mic_device_id": MIC, "system_device_id": SYS})
    assert r.status_code == 409 and r.json()["error"]["code"] == "RECORDING_ACTIVE"


def test_invalid_transitions(harness):
    client, *_ = harness()
    assert client.post("/api/v1/recording/pause", json={"session_id": "x"}).status_code == 409
    sid = start(client)
    assert client.post("/api/v1/recording/resume", json={"session_id": sid}).status_code == 409
    client.post("/api/v1/recording/stop", json={"session_id": sid})
    assert client.post("/api/v1/recording/stop", json={"session_id": sid}).status_code == 409


def test_active_session_cannot_be_deleted_or_exported(harness):
    client, *_ = harness()
    sid = start(client)
    assert client.delete(f"/api/v1/sessions/{sid}").status_code == 409
    assert client.get(f"/api/v1/sessions/{sid}/export").status_code == 409
    assert client.get("/api/v1/sessions").json()["total"] == 0  # active excluded from library


def test_provider_failure_mid_session_saves_partial(harness):
    stt = ScriptedSttProvider(script={"mic": [("hello there", None)], "system": []})
    client, devices, stt, notes, repo = harness(stt=stt)
    sid = start(client)
    devices.push_all(0.6)
    wait_for(lambda: repo.list_segments(sid)[1] == 1)
    portal = client.portal
    portal.call(stt.streams[0].fail)
    wait_for(lambda: state(client)["state"] == "error")
    snap = state(client)
    assert snap["error"]["code"] == "NETWORK_UNAVAILABLE" and not snap["capture_active"]
    assert all(not c.alive for c in devices.captures.values())
    session = client.get(f"/api/v1/sessions/{sid}").json()["session"]
    assert session["status"] == "partial" and session["partial_reason"]
    # Cannot start again until acknowledged.
    assert client.post("/api/v1/recording/acknowledge-error", json={}).json()["state"] == "idle"
    wait_for(lambda: client.get(f"/api/v1/sessions/{sid}").json()["session"]["notes_status"] == "ready")


def test_device_lost_mid_session_is_recovered_by_watchdog(harness):
    client, devices, stt, notes, repo = harness()
    sid = start(client)
    opened = devices.open_count
    devices.dead["system"] = True
    wait_for(lambda: devices.open_count >= opened + 2, timeout=5)
    snap = state(client)
    assert snap["state"] == "recording" and snap["active_session"]["id"] == sid


def test_audio_backlog_fails_safely(harness):
    stt = ScriptedSttProvider(overflow_bytes=100)
    client, devices, *_ = harness(stt=stt)
    start(client)
    devices.push_all(0.1)
    wait_for(lambda: state(client)["state"] == "error")
    assert state(client)["error"]["code"] == "AUDIO_BACKLOG"


def test_notes_failure_preserves_transcript_and_retry(harness):
    from app.notes.generator import NotesError
    stt = ScriptedSttProvider(script={"mic": [("Let's ship on Friday.", None)], "system": []})
    failing = FakeNotesProvider(error=NotesError("NOTES_PROVIDER_UNAVAILABLE", "Could not reach the notes provider."))
    client, devices, stt, notes, repo = harness(stt=stt, notes=failing)
    sid = start(client)
    devices.push_all(0.6)
    wait_for(lambda: repo.list_segments(sid)[1] == 1)
    client.post("/api/v1/recording/stop", json={"session_id": sid})
    wait_for(lambda: client.get(f"/api/v1/sessions/{sid}").json()["session"]["notes_status"] == "failed")
    s = client.get(f"/api/v1/sessions/{sid}").json()["session"]
    assert s["notes_error"] == "Could not reach the notes provider." and s["segment_count"] == 1
    assert "Notes generation failed" in client.get(f"/api/v1/sessions/{sid}/export").text
    failing.error = None
    assert client.post(f"/api/v1/sessions/{sid}/notes/retry", json={}).status_code == 202
    wait_for(lambda: client.get(f"/api/v1/sessions/{sid}").json()["session"]["notes_status"] == "ready")


def test_empty_session_notes_unavailable_without_provider_call(harness):
    client, devices, stt, notes, repo = harness()
    sid = start(client)
    client.post("/api/v1/recording/stop", json={"session_id": sid})
    wait_for(lambda: client.get(f"/api/v1/sessions/{sid}").json()["session"]["notes_status"] == "unavailable")
    assert notes.calls == []


def test_rename_updates_search(harness):
    client, *_ = harness()
    sid = start(client)
    client.post("/api/v1/recording/stop", json={"session_id": sid})
    r = client.patch(f"/api/v1/sessions/{sid}", json={"title": "  Budget   review "})
    assert r.json()["title"] == "Budget review"
    assert client.get("/api/v1/sessions", params={"q": "budget"}).json()["total"] == 1


def test_restart_recovers_interrupted_session(harness, tmp_path):
    from app.storage.repository import Repository
    r = Repository(tmp_path / "crash.db")
    sid = r.create_session(title="Crashed", mode="online", language="en", consent_version="1", consent_at="x",
                           mic_device_id=MIC, mic_name="m", system_device_id=SYS, system_name="s",
                           stt_provider="Gnani AI", notes_provider=None)
    r.close()
    client, *_ = harness(db_name="crash.db")
    s = client.get(f"/api/v1/sessions/{sid}").json()["session"]
    assert s["status"] == "failed" and s["notes_status"] == "unavailable"


def test_restart_recovers_partial_session_with_duration(harness, tmp_path):
    import uuid as _uuid
    from app.models import Segment
    from app.storage.repository import Repository
    r = Repository(tmp_path / "crash2.db")
    sid = r.create_session(title="Killed", mode="online", language="en", consent_version="1", consent_at="x",
                           mic_device_id=MIC, mic_name="m", system_device_id=SYS, system_name="s",
                           stt_provider="Gnani AI", notes_provider=None)
    r.insert_segment(Segment(id=str(_uuid.uuid4()), session_id=sid, source="mic", speaker="You", stream_epoch=1,
                             start_ms=1000, end_ms=7400, text="hello"), "k")
    r.close()
    client, *_ = harness(db_name="crash2.db")
    s = client.get(f"/api/v1/sessions/{sid}").json()["session"]
    assert s["status"] == "partial" and s["notes_status"] == "failed" and s["active_duration_ms"] == 7400
    assert client.post(f"/api/v1/sessions/{sid}/notes/retry", json={}).status_code == 202


def test_settings_roundtrip_and_validation(harness):
    client, *_ = harness()
    assert client.get("/api/v1/settings").json()["language"] == "auto"  # Auto-detect is the default
    r = client.patch("/api/v1/settings", json={"mic_device_id": MIC, "language": "hinglish"})
    assert r.json()["mic_device_id"] == MIC and r.json()["language"] == "auto"  # not manual: stays Auto-detect
    r = client.patch("/api/v1/settings", json={"language": "hinglish", "language_manual": True})
    assert r.json()["language"] == "hinglish" and r.json()["language_manual"] is True
    assert client.patch("/api/v1/settings", json={"language": "auto"}).json()["language_manual"] is False
    assert client.patch("/api/v1/settings", json={"language": "xx"}).status_code == 422
    assert client.patch("/api/v1/settings", json={"api_key": "x"}).status_code == 422


def test_readiness_and_devices(harness):
    client, *_ = harness()
    r = client.get("/api/v1/readiness").json()
    assert r["online_ready"] and r["notes_ready"] and r["offline_ready"] is False and r["notice_version"] == "1"
    assert {d["source"] for d in client.get("/api/v1/devices").json()["devices"]} == {"mic", "system"}


def test_search_query_limits(harness):
    client, *_ = harness()
    assert client.get("/api/v1/sessions", params={"q": "x" * 300}).status_code == 422
    assert client.get("/api/v1/sessions", params={"q": '"); DROP TABLE sessions; --'}).status_code == 200
    assert client.get("/api/v1/sessions", params={"limit": 1000}).status_code == 422
