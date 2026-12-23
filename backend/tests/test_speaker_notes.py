"""Phase 1.2 Step D: speaker-aware notes and action items (mocked provider, no network)."""
from __future__ import annotations
import json
import pytest
from app.models import Notes, Segment
from app.notes.generator import NotesError
from app.notes.speaker_notes import (build_speaker_chunks, id_tables, is_speaker_aware, prompt_id, to_stored_text,
                                     validate_speaker_output)
from tests.conftest import wait_for
from tests.fakes import FakeNotesProvider
from tests.test_speaker_management import api, seed

U = "/api/v1/sessions"


def seg(i, source, key, text, start=None):
    return Segment(id=f"seg{i}", session_id="s", source=source, speaker="x", stream_epoch=1, start_ms=(start if start is not None else i * 1000),
                   end_ms=i * 1000 + 900, text=text, speaker_key=key)


MEETING = [
    seg(1, "mic", "you", "Let's plan the launch."),
    seg(2, "system", "remote-1", "I will prepare the design mockup by Thursday."),
    seg(3, "system", "remote-2", "We decided to use the blue dashboard design."),
    seg(4, "system", "unknown", "Somebody should check the audio devices."),
    seg(5, "system", "remote-1", "Priya will write the release notes by Friday."),
]


def validate(payload: dict, segments=MEETING):
    _, id_map = build_speaker_chunks(segments, 40_000)
    _, pid_to_key = id_tables(segments)
    return validate_speaker_output(json.dumps(payload), id_map, pid_to_key)


def base(**over):
    p = {"summary": [], "speaker_contributions": [], "decisions": [], "action_items": []}
    p.update(over)
    return p


def action(task, **kw):
    a = {"task": task, "owner_speaker_id": None, "owner_name": None, "owner_confidence": None, "due_date_text": None,
         "evidence_segment_ids": ["S2"]}
    a.update(kw)
    return a


# ------------------------------------------------------------------ ids and prompt
def test_prompt_uses_stable_ids_never_names():
    chunks, _ = build_speaker_chunks(MEETING, 40_000)
    text = chunks[0]
    assert "[S1] (00:01) YOU:" in text and "[S2] (00:02) R1:" in text and "[S4] (00:04) UNKNOWN:" in text
    assert "Remote 1" not in text
    assert [prompt_id(k) for k in ("you", "remote-12", "unknown", "remote", "pending")] == ["YOU", "R12", "UNKNOWN", "REMOTE", "REMOTE"]


def test_speaker_aware_only_for_sessions_that_used_identification():
    assert is_speaker_aware(MEETING, True)
    assert not is_speaker_aware(MEETING, False)
    assert not is_speaker_aware([seg(1, "system", "remote", "x")], True)


def test_ids_in_text_become_stable_tokens_and_unknown_ids_are_removed():
    _, to_key = id_tables(MEETING)
    assert to_stored_text("{{R1}} agreed with R2; {{R9}} too", to_key) == "{{remote-1}} agreed with {{remote-2}}; a speaker too"
    assert to_stored_text("{{remote-1}}", to_key) == "a speaker"   # provider cannot smuggle keys in


# ------------------------------------------------------------------ validation
def test_contributions_must_be_credited_to_a_speaker_who_said_a_cited_line():
    v = validate(base(speaker_contributions=[
        {"speaker_id": "R1", "text": "Offered to prepare the mockup", "evidence_segment_ids": ["S2"]},
        {"speaker_id": "R2", "text": "Claims R1's line", "evidence_segment_ids": ["S2"]},          # R2 did not say S2
        {"speaker_id": "R9", "text": "Invented speaker", "evidence_segment_ids": ["S2"]},
        {"speaker_id": "YOU", "text": "No evidence", "evidence_segment_ids": ["S99"]},
    ]))
    assert [(c.speaker_key, c.text) for c in v.contributions] == [("remote-1", "Offered to prepare the mockup")]
    assert v.dropped == 3


def test_decision_speakers_are_kept_only_when_their_own_lines_are_cited():
    v = validate(base(decisions=[{"text": "Use the blue dashboard", "speaker_ids": ["R2", "R1", "R7"], "evidence_segment_ids": ["S3"]}]))
    assert v.decisions[0].speaker_keys == ["remote-2"]


def test_action_owner_confident_and_spoken_is_the_speaker():
    v = validate(base(action_items=[action("Prepare mockup", owner_speaker_id="R1", owner_confidence="high",
                                            due_date_text="Thursday")]))
    a = v.action_items[0]
    assert (a.owner_status, a.owner_key, a.owner, a.due_date_text) == ("speaker", "remote-1", None, "Thursday")


def test_owner_who_did_not_speak_the_cited_line_needs_confirmation():
    a = validate(base(action_items=[action("Prepare mockup", owner_speaker_id="R2", owner_confidence="high")])).action_items[0]
    assert (a.owner_status, a.owner_key) == ("needs_confirmation", None)


def test_low_confidence_keeps_only_a_possible_owner():
    a = validate(base(action_items=[action("Prepare mockup", owner_speaker_id="R1", owner_confidence="low")])).action_items[0]
    assert (a.owner_status, a.owner_key) == ("needs_confirmation", "remote-1")


def test_unknown_and_plain_remote_speakers_are_never_owners():
    a = validate(base(action_items=[action("Check audio", owner_speaker_id="UNKNOWN", owner_confidence="high",
                                            evidence_segment_ids=["S4"])])).action_items[0]
    assert (a.owner_status, a.owner_key) == ("needs_confirmation", None)


def test_named_owner_must_be_in_the_cited_lines_and_is_not_matched_to_a_voice():
    ok = validate(base(action_items=[action("Write release notes", owner_name="Priya", owner_confidence="high",
                                             evidence_segment_ids=["S5"], due_date_text="Friday")])).action_items[0]
    assert (ok.owner_status, ok.owner, ok.owner_key, ok.due_date_text) == ("named", "Priya", None, "Friday")
    bad = validate(base(action_items=[action("Write release notes", owner_name="Rahul", owner_confidence="high",
                                              evidence_segment_ids=["S5"])])).action_items[0]
    assert (bad.owner_status, bad.owner) == ("needs_confirmation", None)  # the name is not in the transcript


def test_no_owner_is_unassigned_and_invented_deadlines_are_dropped():
    a = validate(base(action_items=[action("Check audio", due_date_text="next quarter", evidence_segment_ids=["S4"])])).action_items[0]
    assert (a.owner_status, a.owner, a.owner_key, a.due_date_text) == ("unassigned", None, None, None)


def test_items_without_evidence_are_dropped_and_garbage_is_rejected():
    v = validate(base(summary=[{"text": "Invented", "evidence_segment_ids": ["S42"]}], action_items=[action("x", evidence_segment_ids=[])]))
    assert v.summary == [] and v.action_items == [] and v.dropped == 2
    with pytest.raises(NotesError):
        validate_speaker_output("not json", {}, {})


# ------------------------------------------------------------------ end to end through the API
def notes_reply(user: str) -> str:
    """A mocked provider answer for the seeded session: S2=R1 alpha first, S3=R2, S4=R3, S5=R1 (alpha second)."""
    return json.dumps(base(
        summary=[{"text": "{{R1}} and {{R2}} opened the discussion.", "evidence_segment_ids": ["S2", "S3"]}],
        speaker_contributions=[{"speaker_id": "R1", "text": "Raised alpha twice", "evidence_segment_ids": ["S2", "S5"]},
                               {"speaker_id": "R2", "text": "Raised bravo", "evidence_segment_ids": ["S3"]}],
        decisions=[{"text": "Go with alpha, proposed by {{R1}}", "speaker_ids": ["R1"], "evidence_segment_ids": ["S2"]}],
        action_items=[action("Send the alpha report", owner_speaker_id="R1", owner_confidence="high", evidence_segment_ids=["S2"]),
                      action("Review bravo", owner_speaker_id="R2", owner_confidence="low", evidence_segment_ids=["S3"])]))


def generate(client, sid, confirmed=True):
    r = client.post(f"{U}/{sid}/notes/regenerate", json={"confirmed": confirmed})
    if r.status_code == 202:
        assert wait_for(lambda: client.get(f"{U}/{sid}").json()["session"]["notes_status"] == "ready")
    return r


def setup(harness):
    provider = FakeNotesProvider(responder=notes_reply)
    client, repo = api(harness, notes=provider)
    sid, ids = seed(repo, speakers=3)
    return client, repo, provider, sid, ids


def test_regeneration_needs_confirmation_and_makes_no_request_without_it(harness):
    client, repo, provider, sid, _ = setup(harness)
    r = client.post(f"{U}/{sid}/notes/regenerate", json={"confirmed": False})
    assert r.status_code == 400 and r.json()["error"]["code"] == "CONFIRMATION_REQUIRED"
    assert provider.calls == []
    assert client.post(f"{U}/{sid}/notes/regenerate", json={}).status_code == 422


def test_speaker_aware_notes_are_generated_with_ids_only_and_displayed_with_names(harness):
    client, repo, provider, sid, _ = setup(harness)
    client.patch(f"{U}/{sid}/speakers/remote-1", json={"display_name": "Priya"})
    assert generate(client, sid).status_code == 202
    system, user = provider.calls[-1]
    assert provider.speaker_flags[-1] is True and "R1" in user and "Priya" not in user and "Remote 1" not in user
    notes = client.get(f"{U}/{sid}").json()["notes"]
    assert notes["speaker_aware"] and notes["review_reason"] is None
    assert notes["summary"][0]["text"] == "Priya and Remote 2 opened the discussion."
    assert {c["speaker"] for c in notes["speaker_contributions"]} == {"Priya", "Remote 2"}
    assert notes["decisions"][0]["speakers"] == ["Priya"] and notes["decisions"][0]["text"] == "Go with alpha, proposed by Priya"
    mine, doubtful = notes["action_items"]
    assert (mine["owner_status"], mine["owner"]) == ("speaker", "Priya")
    assert (doubtful["owner_status"], doubtful["owner"]) == ("needs_confirmation", "Remote 2")  # only a possible owner


def test_rename_updates_notes_search_and_export_without_another_provider_request(harness):
    client, repo, provider, sid, _ = setup(harness)
    generate(client, sid)
    calls = len(provider.calls)
    client.patch(f"{U}/{sid}/speakers/remote-1", json={"display_name": "Priya"})
    notes = client.get(f"{U}/{sid}").json()["notes"]
    assert notes["summary"][0]["text"].startswith("Priya and")
    assert notes["review_reason"] is None                       # a rename does not make notes stale
    assert len(provider.calls) == calls                         # no new request
    found = client.get("/api/v1/sessions", params={"q": "Priya"}).json()
    assert [i["session"]["id"] for i in found["items"]] == [sid]
    md = client.get(f"{U}/{sid}/export").text
    assert "## By speaker" in md and "**Priya:** Raised alpha twice" in md and "Send the alpha report \u2014 **Priya**" in md
    assert "Review bravo \u2014 **Needs confirmation (possibly Remote 2)**" in md
    client.patch(f"{U}/{sid}/speakers/remote-1", json={"display_name": None})
    assert client.get(f"{U}/{sid}").json()["notes"]["summary"][0]["text"].startswith("Remote 1 and")


def test_merge_remaps_references_and_flags_review(harness):
    client, repo, provider, sid, _ = setup(harness)
    generate(client, sid)
    client.post(f"{U}/{sid}/speakers/merge", json={"source_key": "remote-2", "target_key": "remote-1"})
    notes = client.get(f"{U}/{sid}").json()["notes"]
    assert "needs review" in client.get(f"{U}/{sid}").text.lower() or notes["review_reason"]
    assert notes["review_reason"].startswith("Speakers were merged")
    assert notes["summary"][0]["text"] == "Remote 1 and Remote 1 opened the discussion."   # no dangling reference
    assert all(c["speaker"] == "Remote 1" for c in notes["speaker_contributions"])
    assert "Needs review" in client.get(f"{U}/{sid}/export").text


def test_reassign_and_undo_of_assignments_flag_review_but_rename_undo_does_not(harness):
    client, repo, provider, sid, ids = setup(harness)
    generate(client, sid)
    client.patch(f"{U}/{sid}/speakers/remote-3", json={"display_name": "Sam"})
    client.post(f"{U}/{sid}/speakers/undo", json={})            # undoing a rename
    assert client.get(f"{U}/{sid}").json()["notes"]["review_reason"] is None
    client.post(f"{U}/{sid}/segments/{ids['a1']}/speaker", json={"speaker_key": "remote-2"})
    assert "different speaker" in client.get(f"{U}/{sid}").json()["notes"]["review_reason"]
    generate(client, sid)                                       # regenerating clears the flag
    assert client.get(f"{U}/{sid}").json()["notes"]["review_reason"] is None
    client.post(f"{U}/{sid}/speakers/undo", json={})
    assert "undone" in client.get(f"{U}/{sid}").json()["notes"]["review_reason"]


def test_speaker_removed_by_reassignment_never_leaves_a_blank_or_wrong_owner(harness):
    client, repo, provider, sid, ids = setup(harness)
    generate(client, sid)
    client.post(f"{U}/{sid}/segments/{ids['b1']}/speaker", json={"speaker_key": "remote-1"})   # remote-2 had one line only
    notes = client.get(f"{U}/{sid}").json()["notes"]
    by = {a["task"]: a for a in notes["action_items"]}
    assert by["Review bravo"]["owner"] is None and by["Review bravo"]["owner_status"] == "needs_confirmation"
    assert "a speaker" not in json.dumps(notes["action_items"]) and notes["review_reason"]


def test_normal_sessions_keep_the_original_notes_flow(harness):
    provider = FakeNotesProvider()
    client, repo = api(harness, notes=provider)
    sid = repo.create_session(title="Plain", mode="online", language="en", consent_version="1", consent_at="x", mic_device_id="m",
                              mic_name="M", system_device_id="s", system_name="S", stt_provider="Gnani AI", notes_provider=None)
    repo.insert_segment(Segment(id="g1", session_id=sid, source="system", speaker="Remote", stream_epoch=1, start_ms=0,
                                end_ms=1000, text="We launch on Monday."), "k")
    repo.update_session(sid, status="completed", ended_at="x", notes_status="failed")
    assert client.post(f"{U}/{sid}/notes/retry", json={}).status_code == 202
    assert wait_for(lambda: client.get(f"{U}/{sid}").json()["session"]["notes_status"] == "ready")
    assert provider.speaker_flags == [False] and "YOU" not in provider.calls[0][1]
    n = client.get(f"{U}/{sid}").json()["notes"]
    assert n["speaker_aware"] is False and n["speaker_contributions"] == [] and n["review_reason"] is None
    assert "## By speaker" not in client.get(f"{U}/{sid}/export").text


def test_notes_written_before_this_version_still_load(harness):
    client, repo, provider, sid, _ = setup(harness)
    generate(client, sid)
    repo._conn.execute("UPDATE notes SET extra_json = NULL")      # a row as the previous version stored it
    repo._conn.execute("UPDATE notes SET action_items_json = ?", (json.dumps([
        {"task": "Old task", "owner": "You", "due_date_text": None, "evidence_segment_ids": ["x"]}]),))
    n = client.get(f"{U}/{sid}").json()["notes"]
    assert n["action_items"][0]["owner"] == "You" and n["action_items"][0]["owner_status"] is None and n["speaker_aware"] is False
    md = client.get(f"{U}/{sid}/export").text
    assert "Old task \u2014 **You**" in md


def test_session_deletion_removes_speaker_notes_and_dismissals(harness):
    client, repo, provider, sid, _ = setup(harness)
    generate(client, sid)
    repo.dismiss_suggestion(sid, "seg-x", "zebra-name")
    assert client.delete(f"{U}/{sid}").status_code == 204
    assert not repo.raw_contains("Raised alpha twice") and not repo.raw_contains("zebra-name")
    assert repo.get_notes(sid) is None and repo.dismissed_suggestions(sid) == set()


def test_notes_model_roundtrip_is_additive():
    n = Notes(provider="p", model="m", generated_at="t", summary=[], decisions=[], action_items=[])
    assert n.speaker_aware is False and n.speaker_contributions == [] and n.review_reason is None
