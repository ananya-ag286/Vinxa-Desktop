"""Phase 1.2 Step C: speaker management in saved sessions (rename / merge / reassign / undo)."""
from __future__ import annotations

import sqlite3

from app.models import Segment
from app.speakers import SpeakerService
from app.storage.repository import Repository
from tests.fakes import FakeSpeakerEngine, ScriptedSttProvider
from tests.test_api import MIC, SYS

U = "/api/v1/sessions"


def seed(repo: Repository, title="Planning", speakers=3):
    """A saved session with You, Remote 1..N, Unknown Speaker and a plain-Remote line. Returns ids by name."""
    sid = repo.create_session(title=title, mode="online", language="auto", consent_version="1", consent_at="x",
                              mic_device_id="m", mic_name="Mic", system_device_id="s", system_name="Spk",
                              stt_provider="Gnani AI", notes_provider=None, speaker_separation=True,
                              speaker_consent_version="1", speaker_consent_at="x")
    ids: dict[str, str] = {}

    def add(name, source, speaker, key, start, text, change=False):
        seg = Segment(id=f"{sid[:8]}-{name}", session_id=sid, source=source, speaker=speaker, stream_epoch=1,
                      start_ms=start, end_ms=start + 2000, text=text, speaker_key=key, speaker_change=change)
        assert repo.insert_segment(seg, f"k-{name}")
        ids[name] = seg.id
    for n in range(1, speakers + 1):
        repo.ensure_speaker(sid, f"remote-{n}", f"Remote {n}", n * 10_000)
    add("you", "mic", "You", "you", 0, "hello from me")
    add("a1", "system", "Remote 1", "remote-1", 10_000, "alpha first")
    add("b1", "system", "Remote 2", "remote-2", 20_000, "bravo first")
    add("c1", "system", "Remote 3", "remote-3", 30_000, "charlie first")
    add("a2", "system", "Remote 1", "remote-1", 40_000, "alpha second", change=True)
    add("u1", "system", "Unknown Speaker", "unknown", 50_000, "who said this")
    add("p1", "system", "Remote", "remote", 60_000, "fallback line")
    repo.update_session(sid, status="completed", ended_at="2026-01-01T00:00:00Z", notes_status="ready")
    repo.rebuild_search(sid)
    return sid, ids


def speaker_of(repo, sid, seg_id):
    return next(s for s in repo.list_segments(sid)[0] if s.id == seg_id)


def api(harness, **kw):
    svc = SpeakerService(engine_factory=lambda: FakeSpeakerEngine(), dependency_check=lambda: True)
    client, devices, stt, notes, repo = harness(speakers=svc, **kw)
    return client, repo


# ------------------------------------------------------------------ listing
def test_lists_speakers_with_counts_and_non_editable_buckets(harness):
    client, repo = api(harness)
    sid, ids = seed(repo)
    body = client.get(f"{U}/{sid}/speakers").json()
    by = {s["speaker_key"]: s for s in body["items"]}
    assert by["remote-1"]["segment_count"] == 2 and by["remote-1"]["speech_ms"] == 4000 and by["remote-1"]["editable"]
    assert by["unknown"]["editable"] is False and by["unknown"]["label"] == "Unknown Speaker"
    assert by["remote"]["editable"] is False and "you" not in by
    assert body["undo"] == {"available": False, "summary": None}


def test_sessions_without_speaker_data_still_work(harness):
    client, repo = api(harness)
    sid = repo.create_session(title="Old", mode="online", language="en", consent_version="1", consent_at="x", mic_device_id="m",
                              mic_name="M", system_device_id="s", system_name="S", stt_provider="Gnani AI", notes_provider=None)
    repo.insert_segment(Segment(id="g1", session_id=sid, source="system", speaker="Remote", stream_epoch=1, start_ms=0,
                                end_ms=1000, text="old line"), "k")
    repo.update_session(sid, status="completed", ended_at="x")
    assert client.get(f"{U}/{sid}/speakers").json()["items"] == []
    assert "old line" in client.get(f"{U}/{sid}/export").text
    r = client.patch(f"{U}/{sid}/speakers/remote-1", json={"display_name": "X"})
    assert r.status_code == 404 and r.json()["error"]["code"] == "SPEAKER_NOT_FOUND"


# ------------------------------------------------------------------ rename
def test_rename_updates_transcript_search_and_export_and_persists_across_restart(harness, tmp_path):
    client, repo = api(harness, db_name="rename.db")
    sid, ids = seed(repo)
    r = client.patch(f"{U}/{sid}/speakers/remote-1", json={"display_name": "  Asha   Verma "})
    assert r.status_code == 200 and r.json()["summary"] == "Renamed Remote 1 to Asha Verma"
    segs = {s.id: s for s in repo.list_segments(sid)[0]}
    assert segs[ids["a1"]].speaker == segs[ids["a2"]].speaker == "Asha Verma"
    assert segs[ids["b1"]].speaker == "Remote 2" and segs[ids["you"]].speaker == "You"
    hit = client.get(U, params={"q": "Asha"}).json()
    assert [i["session"]["id"] for i in hit["items"]] == [sid]                         # search sees the name
    md = client.get(f"{U}/{sid}/export").text
    assert "Asha Verma" in md and "alpha first" in md
    # restart: close and reopen the same database file
    repo.close()
    again = Repository(tmp_path / "rename.db")
    try:
        assert [s.display_name for s in again.list_speakers(sid) if s.speaker_key == "remote-1"] == ["Asha Verma"]
        assert speaker_of(again, sid, ids["a1"]).speaker == "Asha Verma" and again.last_speaker_edit(sid)
    finally:
        again.close()


def test_rename_validation(harness):
    client, repo = api(harness)
    sid, ids = seed(repo)
    patch = lambda key, name: client.patch(f"{U}/{sid}/speakers/{key}", json={"display_name": name})  # noqa: E731
    assert patch("remote-1", "Asha").status_code == 200
    r = patch("remote-2", "asha")                                                        # duplicate, case-insensitive
    assert r.status_code == 409 and r.json()["error"]["code"] == "SPEAKER_NAME_IN_USE"
    assert patch("remote-2", "Remote 3").json()["error"]["code"] == "SPEAKER_NAME_IN_USE"   # another speaker's label
    assert patch("remote-2", "You").json()["error"]["code"] == "SPEAKER_NAME_IN_USE"
    assert patch("remote-2", "x" * 61).status_code == 422
    assert patch("unknown", "Bob").json()["error"]["code"] == "SPEAKER_NOT_EDITABLE"
    assert patch("you", "Bob").json()["error"]["code"] == "SPEAKER_NOT_EDITABLE"
    assert patch("remote-9", "Bob").json()["error"]["code"] == "SPEAKER_NOT_FOUND"
    cleared = patch("remote-1", None)                                                    # clearing restores the label
    assert cleared.status_code == 200 and speaker_of(repo, sid, ids["a1"]).speaker == "Remote 1"
    assert repo.list_speakers(sid)[0].name_confirmed is False


def test_markup_in_names_is_stored_as_text_and_escaped_in_export(harness):
    client, repo = api(harness)
    sid, ids = seed(repo)
    client.patch(f"{U}/{sid}/speakers/remote-3", json={"display_name": "<b>Eve</b> [x](y)"})
    md = client.get(f"{U}/{sid}/export").text
    assert "<b>" not in md and "\\<b\\>" in md


# ------------------------------------------------------------------ merge
def test_merge_moves_lines_locks_them_and_removes_the_source(harness):
    client, repo = api(harness)
    sid, ids = seed(repo)
    r = client.post(f"{U}/{sid}/speakers/merge", json={"source_key": "remote-3", "target_key": "remote-1"})
    assert r.status_code == 200 and r.json()["summary"] == "Merged Remote 3 into Remote 1"
    c1 = speaker_of(repo, sid, ids["c1"])
    assert (c1.speaker_key, c1.speaker, c1.speaker_locked) == ("remote-1", "Remote 1", True)
    assert [s.speaker_key for s in repo.list_speakers(sid)] == ["remote-1", "remote-2"]
    assert {i["speaker_key"] for i in r.json()["items"]} >= {"remote-1", "remote-2", "unknown"}
    assert client.post(f"{U}/{sid}/speakers/merge", json={"source_key": "remote-1", "target_key": "remote-1"}).status_code == 422
    bad = client.post(f"{U}/{sid}/speakers/merge", json={"source_key": "unknown", "target_key": "remote-1"})
    assert bad.status_code == 409 and bad.json()["error"]["code"] == "SPEAKER_NOT_EDITABLE"


def test_merge_name_rules(harness):
    client, repo = api(harness)
    sid, ids = seed(repo)
    client.patch(f"{U}/{sid}/speakers/remote-3", json={"display_name": "Chen"})
    client.post(f"{U}/{sid}/speakers/merge", json={"source_key": "remote-3", "target_key": "remote-1"})   # only source named
    assert speaker_of(repo, sid, ids["a1"]).speaker == "Chen" and speaker_of(repo, sid, ids["c1"]).speaker == "Chen"
    client.patch(f"{U}/{sid}/speakers/remote-2", json={"display_name": "Dev"})
    client.post(f"{U}/{sid}/speakers/merge", json={"source_key": "remote-2", "target_key": "remote-1"})   # both named: target wins
    assert {s.speaker for s in repo.list_segments(sid)[0] if s.speaker_key == "remote-1"} == {"Chen"}


# ------------------------------------------------------------------ reassign
def test_reassign_unknown_line_to_existing_speaker_and_lock_it(harness):
    client, repo = api(harness)
    sid, ids = seed(repo)
    r = client.post(f"{U}/{sid}/segments/{ids['u1']}/speaker", json={"speaker_key": "remote-2"})
    assert r.status_code == 200 and r.json()["summary"] == "Assigned a line to Remote 2"
    u1 = speaker_of(repo, sid, ids["u1"])
    assert (u1.speaker_key, u1.speaker, u1.speaker_locked, u1.speaker_change) == ("remote-2", "Remote 2", True, False)
    # automatic labelling (late label / stop-time correction) can no longer move it
    assert repo.assign_segment_speaker(sid, ids["u1"], "remote-1", "Remote 1", False) is False
    assert speaker_of(repo, sid, ids["u1"]).speaker_key == "remote-2"


def test_reassign_to_new_speaker_unknown_and_named_speaker(harness):
    client, repo = api(harness)
    sid, ids = seed(repo)
    client.patch(f"{U}/{sid}/speakers/remote-2", json={"display_name": "Bea"})
    client.post(f"{U}/{sid}/segments/{ids['a2']}/speaker", json={"speaker_key": "remote-2"})
    assert speaker_of(repo, sid, ids["a2"]).speaker == "Bea"                              # takes the confirmed name
    r = client.post(f"{U}/{sid}/segments/{ids['p1']}/speaker", json={"speaker_key": "new"})
    new = speaker_of(repo, sid, ids["p1"])
    assert (new.speaker_key, new.speaker) == ("remote-4", "Remote 4") and r.status_code == 200
    assert "remote-4" in [s.speaker_key for s in repo.list_speakers(sid)]
    client.post(f"{U}/{sid}/segments/{ids['c1']}/speaker", json={"speaker_key": "unknown"})
    assert speaker_of(repo, sid, ids["c1"]).speaker == "Unknown Speaker"
    assert "remote-3" not in [s.speaker_key for s in repo.list_speakers(sid)]            # emptied, unnamed speaker disappears


def test_reassign_rules_and_scoping(harness):
    client, repo = api(harness)
    sid, ids = seed(repo)
    sid2, ids2 = seed(repo, title="Other")
    r = client.post(f"{U}/{sid}/segments/{ids['you']}/speaker", json={"speaker_key": "remote-1"})
    assert r.status_code == 409 and r.json()["error"]["code"] == "SPEAKER_NOT_EDITABLE"          # microphone line
    r = client.post(f"{U}/{sid}/segments/{ids2['a1']}/speaker", json={"speaker_key": "remote-2"})  # another session's line
    assert r.status_code == 404 and r.json()["error"]["code"] == "SEGMENT_NOT_FOUND"
    assert speaker_of(repo, sid2, ids2["a1"]).speaker_key == "remote-1"
    assert client.post(f"{U}/{sid}/segments/{ids['a1']}/speaker", json={"speaker_key": "remote-9"}).status_code == 404
    assert client.post(f"{U}/{sid}/segments/{ids['a1']}/speaker", json={"speaker_key": "you"}).status_code == 409
    assert client.post(f"{U}/nope/segments/{ids['a1']}/speaker", json={"speaker_key": "remote-2"}).status_code == 404


def test_edits_are_scoped_to_their_session(harness):
    client, repo = api(harness)
    sid, ids = seed(repo)
    sid2, ids2 = seed(repo, title="Other")
    client.patch(f"{U}/{sid}/speakers/remote-1", json={"display_name": "Asha"})
    client.post(f"{U}/{sid}/speakers/merge", json={"source_key": "remote-3", "target_key": "remote-2"})
    assert [s.speaker for s in repo.list_segments(sid2)[0] if s.speaker_key == "remote-1"] == ["Remote 1", "Remote 1"]
    assert [s.speaker_key for s in repo.list_speakers(sid2)] == ["remote-1", "remote-2", "remote-3"]
    assert repo.last_speaker_edit(sid2) is None
    assert client.post(f"{U}/{sid2}/speakers/undo", json={}).status_code == 404            # nothing to undo there


# ------------------------------------------------------------------ undo
def test_undo_reverts_rename_merge_and_reassign_in_order_and_survives_restart(harness, tmp_path):
    client, repo = api(harness, db_name="undo.db")
    sid, ids = seed(repo)
    before = [(s.id, s.speaker_key, s.speaker, s.speaker_locked) for s in repo.list_segments(sid)[0]]
    rows_before = [s.model_dump() for s in repo.list_speakers(sid)]
    client.patch(f"{U}/{sid}/speakers/remote-1", json={"display_name": "Asha"})
    client.post(f"{U}/{sid}/speakers/merge", json={"source_key": "remote-3", "target_key": "remote-2"})
    client.post(f"{U}/{sid}/segments/{ids['u1']}/speaker", json={"speaker_key": "new"})
    assert client.get(f"{U}/{sid}/speakers").json()["undo"]["summary"] == "Assigned a line to Remote 3"
    repo.close()                                                                      # restart in the middle
    repo2 = Repository(tmp_path / "undo.db")
    svc = SpeakerService(engine_factory=lambda: FakeSpeakerEngine(), dependency_check=lambda: True)
    client2, _, _, _, repo3 = harness(speakers=svc, db_name="undo.db")
    for expected in ("Assigned a line to Remote 3", "Merged Remote 3 into Remote 2", "Renamed Remote 1 to Asha"):
        r = client2.post(f"{U}/{sid}/speakers/undo", json={})
        assert r.status_code == 200 and r.json()["summary"] == expected
    after = [(s.id, s.speaker_key, s.speaker, s.speaker_locked) for s in repo3.list_segments(sid)[0]]
    assert after == before and [s.model_dump() for s in repo3.list_speakers(sid)] == rows_before
    r = client2.post(f"{U}/{sid}/speakers/undo", json={})
    assert r.status_code == 404 and r.json()["error"]["code"] == "NOTHING_TO_UNDO"
    repo2.close()


def test_undo_log_is_bounded(harness):
    client, repo = api(harness)
    sid, ids = seed(repo)
    for i in range(repo.EDIT_LOG_LIMIT + 8):
        client.patch(f"{U}/{sid}/speakers/remote-1", json={"display_name": f"Name {i}"})
    n = repo._conn.execute("SELECT COUNT(*) FROM speaker_edits WHERE session_id = ?", (sid,)).fetchone()[0]
    assert n == repo.EDIT_LOG_LIMIT


# ------------------------------------------------------------------ safety
def test_active_recording_cannot_be_edited(harness):
    svc = SpeakerService(engine_factory=lambda: FakeSpeakerEngine(), dependency_check=lambda: True)
    client, devices, *_ , repo = harness(speakers=svc, stt=ScriptedSttProvider(script={"mic": [], "system": []}))
    rid = client.post("/api/v1/consent", json={"accepted": True, "notice_version": "1", "mode": "online", "mic_device_id": MIC,
                                                "system_device_id": SYS}).json()["receipt_id"]
    sid = client.post("/api/v1/recording/start", json={"receipt_id": rid, "mode": "online", "mic_device_id": MIC,
                                                       "system_device_id": SYS, "language": "auto"}).json()["session_id"]
    # Phase 3.1: names can be changed while recording, but only for speakers that exist; merging and moving lines wait.
    assert client.patch(f"{U}/{sid}/speakers/remote-1", json={"display_name": "X"}).status_code == 404
    r = client.post(f"{U}/{sid}/speakers/merge", json={"source_key": "remote-1", "target_key": "remote-2"})
    assert r.status_code == 409 and r.json()["error"]["code"] == "RECORDING_ACTIVE"
    assert client.post(f"{U}/{sid}/segments/nope/speaker", json={"speaker_key": "unknown"}).status_code == 409
    assert client.post(f"{U}/{sid}/speakers/undo", json={}).status_code == 404
    client.post("/api/v1/recording/stop", json={"session_id": sid})


def test_unknown_fields_and_bodies_are_rejected(harness):
    client, repo = api(harness)
    sid, ids = seed(repo)
    assert client.patch(f"{U}/{sid}/speakers/remote-1", json={"display_name": "A", "x": 1}).status_code == 422
    assert client.post(f"{U}/{sid}/speakers/merge", json={"source_key": "remote-1"}).status_code == 422
    assert client.post(f"{U}/{sid}/segments/{ids['a1']}/speaker", json={}).status_code == 422


def test_session_updated_event_is_emitted_for_open_pages(harness):
    client, repo = api(harness)
    sid, ids = seed(repo)
    with client.websocket_connect("/api/v1/events") as ws:
        ws.receive_json()
        client.patch(f"{U}/{sid}/speakers/remote-1", json={"display_name": "Asha"})
        ev = ws.receive_json()
    assert ev["type"] == "session.updated" and ev["session_id"] == sid


def test_deletion_removes_speaker_rows_names_and_undo_log(harness):
    client, repo = api(harness)
    sid, ids = seed(repo)
    client.patch(f"{U}/{sid}/speakers/remote-1", json={"display_name": "Zorawar Testname"})
    assert repo.raw_contains("Zorawar Testname")
    assert client.delete(f"{U}/{sid}").status_code == 204
    con = sqlite3.connect(repo.path)
    for table in ("session_speakers", "speaker_edits", "segments"):
        assert con.execute(f"SELECT COUNT(*) FROM {table} WHERE session_id = ?", (sid,)).fetchone()[0] == 0
    con.close()
    assert not repo.raw_contains("Zorawar Testname")


def test_automatic_late_labels_never_overwrite_user_names(harness):
    client, repo = api(harness)
    sid, ids = seed(repo)
    client.patch(f"{U}/{sid}/speakers/remote-2", json={"display_name": "Bea"})
    assert repo.assign_segment_speaker(sid, ids["u1"], "remote-2", "Remote 2", False)     # automatic assignment
    assert speaker_of(repo, sid, ids["u1"]).speaker == "Bea"                              # shows the confirmed name
