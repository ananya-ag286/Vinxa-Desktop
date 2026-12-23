"""Phase 1.2 Step F (automated): the whole experimental pipeline end to end with simulated inputs.

Simulated only: fake devices, fake 'voices' (constant PCM values), scripted transcripts and a mocked notes provider.
Nothing here uses the network, a microphone, a model download or provider credits. It is not real-meeting acceptance.
"""
from __future__ import annotations
import json
from app.devmock import MockNotesProvider, MockSttProvider
from app.storage.repository import Repository
from tests.conftest import wait_for
from tests.fakes import FakeSpeakerEngine, ScriptedSttProvider
from tests.test_speakers import A, B, C, LINE_S, clocked, enable, play, remote, service, start, stop
from tests.test_api import MIC, SYS

U = "/api/v1/sessions"

SYSTEM_LINES = [
    ("Hi everyone, I'm Priya from design", None, 2.5),
    ("Hello, my name is Rahul and I handle engineering", None, 2.5),
    ("Good morning, main Ananya hoon", None, 2.5),
    ("I will prepare the design mockup by Thursday", None, 2.5),
    ("We decided to use the blue dashboard design", None, 2.5),
    ("Someone should check the audio devices", None, 2.5),
    ("Rahul will write the release notes by Monday", None, 2.5),
    ("Hi Priya, good to see you", None, 2.5),
]
VOICES = [A, B, C, A, B, C, A, B]          # who "says" each line: A=Priya, B=Rahul, C=Ananya
MIC_LINES = [("Let's start with the launch plan", None, 2.5), ("I will share the notes after the meeting", None, 2.5)]


class CountingNotes(MockNotesProvider):
    def __init__(self) -> None:
        self.calls = 0
        self.speaker_flags: list[bool] = []

    async def complete(self, system: str, user: str, *, speakers: bool = False) -> str:
        self.calls += 1
        self.speaker_flags.append(speakers)
        assert "Remote 1" not in user and "Remote 2" not in user          # speakers are sent as stable ids, never as names
        return await super().complete(system, user, speakers=speakers)


def run_meeting(harness, **kw):
    svc, _ = service()
    stt = ScriptedSttProvider(script={"mic": MIC_LINES, "system": SYSTEM_LINES}, bytes_per_line=int(LINE_S * 32000),
                              line_seconds=2.5, word_speakers=False)
    notes = CountingNotes()
    client, devices, stt, notes, repo = harness(stt=stt, speakers=svc, notes=notes, **kw)
    enable(client)
    clk = clocked(client)
    sid = start(client)
    devices.captures["mic"].push(LINE_S)
    devices.captures["mic"].push(LINE_S)
    play(devices, VOICES[:5], clk=clk)
    assert client.post("/api/v1/recording/pause", json={"session_id": sid}).status_code == 200
    clk.extra += 30.0                                   # a long pause; speakers return afterwards
    assert client.post("/api/v1/recording/resume", json={"session_id": sid}).status_code == 200
    play(devices, VOICES[5:], clk=clk)
    wait_for(lambda: len(remote(repo, sid)) == len(SYSTEM_LINES), timeout=10)
    stop(client, sid)
    assert wait_for(lambda: client.get(f"{U}/{sid}").json()["session"]["notes_status"] == "ready", timeout=10)
    return client, repo, notes, sid


def names(client, sid):
    return {s["speaker_key"]: (s["display_name"] or s["label"]) for s in client.get(f"{U}/{sid}/speakers").json()["items"]}


def test_full_pipeline_with_simultaneous_streams_stable_ids_and_speaker_wise_notes(harness):
    client, repo, notes, sid = run_meeting(harness)
    segs = sorted(repo.list_segments(sid)[0], key=lambda s: s.start_ms)
    mic = [s for s in segs if s.source == "mic"]
    assert len(mic) == 2 and {s.speaker for s in mic} == {"You"}            # microphone kept as You, separate stream
    keys = [s.speaker_key for s in sorted(remote(repo, sid), key=lambda s: s.start_ms)]
    assert keys == ["remote-1", "remote-2", "remote-3", "remote-1", "remote-2", "remote-3", "remote-1", "remote-2"]  # stable across the pause
    assert repo.get_session(sid).speaker_separation is True
    assert notes.calls == 1 and notes.speaker_flags == [True]
    n = client.get(f"{U}/{sid}").json()["notes"]
    assert n["speaker_aware"] and n["review_reason"] is None
    by_task = {a["task"]: a for a in n["action_items"]}
    mock = by_task["prepare the design mockup by Thursday"]
    assert (mock["owner_status"], mock["owner"], mock["due_date_text"]) == ("speaker", "Remote 1", "Thursday")
    named = by_task["write the release notes by Monday"]
    assert (named["owner_status"], named["owner"], named["owner_key"]) == ("named", "Rahul", None)   # a spoken name is not a voice match
    unassigned = by_task["Someone should check the audio devices"]
    assert (unassigned["owner_status"], unassigned["owner"]) == ("unassigned", None)
    assert n["decisions"][0]["speakers"] == ["Remote 2"]
    assert {c["speaker"] for c in n["speaker_contributions"]} >= {"Remote 1", "Remote 2", "Remote 3", "You"}


def test_name_suggestions_confirmation_edit_dismiss_and_propagation(harness):
    client, repo, notes, sid = run_meeting(harness)
    items = client.get(f"{U}/{sid}/speakers/suggestions").json()["items"]
    assert [(i["speaker_key"], i["name"]) for i in items] == [("remote-1", "Priya"), ("remote-2", "Rahul"), ("remote-3", "Ananya")]
    assert names(client, sid)["remote-1"] == "Remote 1"                     # nothing renamed automatically
    by_key = {i["speaker_key"]: i for i in items}
    assert client.post(f"{U}/{sid}/speakers/suggestions/{by_key['remote-1']['segment_id']}/accept", json={}).status_code == 200
    assert client.post(f"{U}/{sid}/speakers/suggestions/{by_key['remote-3']['segment_id']}/accept", json={"name": "Ananya Rao"}).status_code == 200
    client.post(f"{U}/{sid}/speakers/suggestions/{by_key['remote-2']['segment_id']}/dismiss", json={})
    assert names(client, sid) == {"remote-1": "Priya", "remote-2": "Remote 2", "remote-3": "Ananya Rao"}
    assert client.get(f"{U}/{sid}/speakers/suggestions").json()["items"] == []
    n = client.get(f"{U}/{sid}").json()["notes"]
    assert any(c["speaker"] == "Priya" for c in n["speaker_contributions"])
    assert next(a for a in n["action_items"] if a["task"].startswith("prepare"))["owner"] == "Priya"
    assert notes.calls == 1                                                 # no new notes request for any of it
    md = client.get(f"{U}/{sid}/export").text
    assert "**Priya:**" in md and "**Ananya Rao:**" in md and "Remote 2" in md and "- [ ] prepare the design mockup by Thursday \u2014 **Priya**" in md
    assert [i["session"]["id"] for i in client.get("/api/v1/sessions", params={"q": "Priya"}).json()["items"]] == [sid]


def test_corrections_flag_notes_and_regeneration_needs_confirmation_then_clears_flag(harness):
    client, repo, notes, sid = run_meeting(harness)
    ids = {s.speaker_key: s.id for s in remote(repo, sid)}
    client.post(f"{U}/{sid}/speakers/merge", json={"source_key": "remote-3", "target_key": "remote-2"})
    n = client.get(f"{U}/{sid}").json()["notes"]
    assert n["review_reason"] and "merged" in n["review_reason"]
    assert all("Remote 3" not in json.dumps(n[k]) for k in ("summary", "decisions", "action_items", "speaker_contributions"))
    assert "Needs review" in client.get(f"{U}/{sid}/export").text
    assert client.post(f"{U}/{sid}/notes/regenerate", json={"confirmed": False}).status_code == 400 and notes.calls == 1
    client.post(f"{U}/{sid}/speakers/undo", json={})                        # the merge is undone: still needs a review
    assert client.get(f"{U}/{sid}").json()["notes"]["review_reason"]
    assert client.post(f"{U}/{sid}/notes/regenerate", json={"confirmed": True}).status_code == 202
    assert wait_for(lambda: notes.calls == 2 and client.get(f"{U}/{sid}").json()["session"]["notes_status"] == "ready", timeout=10)
    assert client.get(f"{U}/{sid}").json()["notes"]["review_reason"] is None
    assert ids  # sanity


def test_everything_survives_an_application_restart(harness):
    client, repo, notes, sid = run_meeting(harness, db_name="restart.db")
    first = client.get(f"{U}/{sid}/speakers/suggestions").json()["items"][0]
    client.post(f"{U}/{sid}/speakers/suggestions/{first['segment_id']}/accept", json={})
    dismissed = client.get(f"{U}/{sid}/speakers/suggestions").json()["items"][0]
    client.post(f"{U}/{sid}/speakers/suggestions/{dismissed['segment_id']}/dismiss", json={})
    client.post(f"{U}/{sid}/speakers/merge", json={"source_key": "remote-3", "target_key": "remote-2"})
    suggestions_before = client.get(f"{U}/{sid}/speakers/suggestions").json()["items"]
    assert [i["name"] for i in suggestions_before] == ["Ananya"]            # Rahul was dismissed; Ananya now belongs to Remote 2
    before = client.get(f"{U}/{sid}").json()["notes"]
    export_before = client.get(f"{U}/{sid}/export").text
    repo.close()
    client2, *_ , repo2 = harness(db_name="restart.db")                       # a fresh app on the same database
    after = client2.get(f"{U}/{sid}").json()["notes"]
    assert after == before and client2.get(f"{U}/{sid}/export").text == export_before
    assert names(client2, sid)["remote-1"] == "Priya" and "remote-3" not in names(client2, sid)
    assert client2.get(f"{U}/{sid}/speakers").json()["undo"]["available"] is True
    assert client2.get(f"{U}/{sid}/speakers/suggestions").json()["items"] == suggestions_before         # dismissal remembered
    assert client2.post(f"{U}/{sid}/speakers/undo", json={}).status_code == 200                         # undo works after restart
    assert "remote-3" in names(client2, sid)


def test_deleting_the_session_removes_notes_names_suggestions_and_index(harness):
    client, repo, notes, sid = run_meeting(harness)
    first = client.get(f"{U}/{sid}/speakers/suggestions").json()["items"][0]
    client.post(f"{U}/{sid}/speakers/suggestions/{first['segment_id']}/accept", json={"name": "Zebrafish"})
    client.post(f"{U}/{sid}/speakers/suggestions/{client.get(f'{U}/{sid}/speakers/suggestions').json()['items'][0]['segment_id']}/dismiss", json={})
    assert repo.raw_contains("Zebrafish")
    assert client.delete(f"{U}/{sid}").status_code == 204
    assert not repo.raw_contains("Zebrafish") and not repo.raw_contains("prepare the design mockup")
    assert repo.dismissed_suggestions(sid) == set() and repo.list_speakers(sid) == [] and repo.get_notes(sid) is None
    assert client.get(f"{U}/{sid}/speakers/suggestions").status_code == 404


def test_normal_recording_with_the_feature_disabled_is_unchanged_end_to_end(harness):
    svc, eng = service()
    stt = ScriptedSttProvider(script={"mic": [("Let's begin", None)], "system": [("Hi, I'm Priya from design", 0)]})
    notes = CountingNotes()
    client, devices, stt, notes, repo = harness(stt=stt, speakers=svc, notes=notes)
    sid = start(client, speakers=False)                                     # setting off, no speaker consent
    devices.push_all(0.6)
    wait_for(lambda: len(repo.list_segments(sid)[0]) == 2)
    stop(client, sid)
    assert wait_for(lambda: client.get(f"{U}/{sid}").json()["session"]["notes_status"] == "ready", timeout=10)
    assert eng.calls == 0 and notes.speaker_flags == [False]
    n = client.get(f"{U}/{sid}").json()["notes"]
    assert n["speaker_aware"] is False and n["speaker_contributions"] == []
    assert client.get(f"{U}/{sid}/speakers/suggestions").json()["items"] == []   # no speaker keys, so no suggestions


def test_model_failure_falls_back_to_an_ordinary_session_with_ordinary_notes(harness):
    svc, _ = service(engine=FakeSpeakerEngine(fail_after=0))
    stt = ScriptedSttProvider(script={"mic": [], "system": [("Hi, I'm Priya from design", None, 2.5), ("I will send it", None, 2.5)]},
                              bytes_per_line=int(LINE_S * 32000), line_seconds=2.5, word_speakers=False)
    notes = CountingNotes()
    client, devices, stt, notes, repo = harness(stt=stt, speakers=svc, notes=notes)
    enable(client)
    sid = start(client)
    play(devices, [A, B])
    wait_for(lambda: len(remote(repo, sid)) == 2)
    stop(client, sid)
    assert wait_for(lambda: client.get(f"{U}/{sid}").json()["session"]["notes_status"] == "ready", timeout=10)
    assert {s.speaker for s in remote(repo, sid)} == {"Remote"}             # fell back to plain Remote
    assert notes.speaker_flags == [False]                                   # ordinary notes, not speaker-aware
    assert client.get(f"{U}/{sid}/speakers/suggestions").json()["items"] == []


def test_no_speaker_consent_means_no_speaker_processing_even_with_the_setting_on(harness):
    svc, eng = service()
    stt = ScriptedSttProvider(script={"mic": [], "system": [("hello", None, 2.5)]}, bytes_per_line=int(LINE_S * 32000),
                              line_seconds=2.5, word_speakers=False)
    client, devices, stt, _, repo = harness(stt=stt, speakers=svc)
    enable(client)
    sid = start(client, speakers=False)                                     # setting on, but this recording did not consent
    play(devices, [A])
    wait_for(lambda: len(remote(repo, sid)) == 1)
    stop(client, sid)
    assert eng.calls == 0 and repo.get_session(sid).speaker_separation is False and remote(repo, sid)[0].speaker_key is None


# ------------------------------------------------------------------ developer mocks used by the credit-free smoke
def test_mock_providers_are_rule_based_and_scripted_text_survives_pauses():
    import asyncio
    prov = MockSttProvider({"system": ["one", "two"], "mic": ["m"]})
    assert [prov.next_text("system", "s1") for _ in range(3)] == ["one", "two", None]   # then the generic placeholder
    assert prov.next_text("system", "s2") == "one"                                       # the next session starts over
    assert prov.next_text("mic", "s1") == "m"
    stream = prov.create_stream("system", "auto", None, None, request_id="s3-system-1")
    assert stream._next_text("system") == "one" and prov.create_stream("system", "auto", None, None, request_id="s3-system-2")._next_text("system") == "two"
    out = json.loads(asyncio.run(MockNotesProvider().complete(
        "", "<transcript>\n[S1] (00:01) R1: I will send the report by Friday\n[S2] (00:02) R2: Priya will book it\n</transcript>", speakers=True)))
    assert out["action_items"][0]["owner_speaker_id"] == "R1" and out["action_items"][1]["owner_name"] == "Priya"
    assert MIC and SYS
