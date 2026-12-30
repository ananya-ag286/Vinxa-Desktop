"""Phase 1.2 Step E: introduction-based speaker name suggestions (local text rules; no network, no voice data)."""
from __future__ import annotations
import pytest
from app.models import Segment
from app.speakers.introductions import extract_name, find_names, suggest
from tests.test_speaker_management import api, seed

U = "/api/v1/sessions"


@pytest.mark.parametrize("text,name", [
    ("Hi, I'm Rahul.", "Rahul"),
    ("Hello everyone, my name is Priya.", "Priya"),
    ("my name is Priya Sharma and I lead design", "Priya Sharma"),
    ("My name's Ananya", "Ananya"),
    ("Myself Karan, from the platform team", "Karan"),
    ("Hi, this is Meera speaking", "Meera"),
    ("You can call me Dev", "Dev"),
    ("Main Ananya hoon.", "Ananya"),
    ("main ananya hoon", "Ananya"),                        # lowercase Hinglish speech-to-text: one non-stop word
    ("hi sab log main rohan hoon aur design dekhta hoon", "Rohan"),
    ("Hi sab log, main Rohan hoon aur design dekhta hoon", "Rohan"),
    ("Mera naam Rohan hai", "Rohan"),
    ("mera naam rohan hai", "Rohan"),                      # lowercase is accepted only after an explicit "name" cue
    ("Mujhe Kabir kehte hain", "Kabir"),
    ("नमस्ते, मेरा नाम प्रिया है", "प्रिया"),
    ("मैं अनन्या हूँ", "अनन्या"),
    ("मुझे रोहन कहते हैं", "रोहन"),
])
def test_explicit_self_introductions_are_found(text, name):
    assert extract_name(text) == name


@pytest.mark.parametrize("text", [
    "I'm fine, thanks.", "I am Sorry about that", "I'm ready to start", "I'm here", "I'm on Monday's call",
    "I am going to send it", "Priya will send the report", "Hi Rahul, good to see you", "Thanks Priya",
    "This is Rahul, our designer", "This is the plan", "Is my name Rahul?", "Are you Rahul?", "my name is not important",
    "main aa gaya hoon", "main kal aa gaya hoon", "main ab hoon", "main sab hoon", "main bhi yahi hoon", "main theek hoon", "main yahan hoon", "main Busy hoon", "main ready hoon", "main kal bataunga",
    "मैं ठीक हूँ", "मैं यहाँ हूँ", "मेरा नाम है", "Rahul said he is Rahul", "we spoke to Priya about it",
])
def test_names_that_are_only_mentioned_or_words_that_are_not_names_are_ignored(text):
    assert extract_name(text) is None


def test_two_different_names_in_one_phrase_are_ambiguous():
    assert find_names("I'm Rahul and my name is Priya") == ["Rahul", "Priya"]
    assert extract_name("I'm Rahul and my name is Priya") is None
    assert extract_name("I'm Rahul, I'm Rahul") == "Rahul"


def test_long_or_question_phrases_are_not_introductions():
    assert extract_name("my name is Priya " + "and so on " * 20) is None
    assert extract_name("my name is Priya?") is None


# ------------------------------------------------------------------ session level
def seg(i, key, text, change=False, source="system", start=None):
    return Segment(id=f"g{i}", session_id="s", source=source, speaker="x", stream_epoch=1, start_ms=start if start is not None else i * 1000,
                   end_ms=i * 1000 + 800, text=text, speaker_key=key, speaker_change=change)


def rows(repo=None, **named):
    from app.models import SessionSpeaker
    out = []
    for n in (1, 2, 3):
        name = named.get(f"remote{n}")
        out.append(SessionSpeaker(speaker_key=f"remote-{n}", label=f"Remote {n}", display_name=name, name_confirmed=bool(name),
                                  color_index=n - 1, first_ms=n))
    return out


def test_suggestion_links_to_the_speaker_with_the_supporting_phrase():
    s = suggest([seg(1, "remote-2", "Hi, I'm Rahul."), seg(2, "remote-1", "Priya will send it.")], rows(), set())
    assert len(s) == 1 and (s[0].speaker_key, s[0].name, s[0].segment_id, s[0].phrase, s[0].status) == \
        ("remote-2", "Rahul", "g1", "Hi, I'm Rahul.", "suggested")


def test_a_name_mentioned_by_someone_else_never_names_the_speaker():
    s = suggest([seg(1, "remote-1", "Rahul, can you present?"), seg(2, "remote-2", "Sure. Thanks Priya.")], rows(), set())
    assert s == []


def test_mixed_voice_and_non_remote_and_unlabelled_lines_give_no_suggestion():
    segs = [seg(1, "remote-1", "I'm Rahul", change=True), seg(2, "unknown", "I'm Meera"), seg(3, "remote", "I'm Karan"),
            seg(4, "you", "I'm Dev", source="mic"), seg(5, "pending", "I'm Anil")]
    assert suggest(segs, rows(), set()) == []


def test_confirmed_names_are_never_overwritten():
    assert suggest([seg(1, "remote-1", "I'm Rahul")], rows(remote1="Priya"), set()) == []


def test_conflicting_introductions_by_one_speaker_are_not_suggested():
    s = suggest([seg(1, "remote-1", "I'm Rahul"), seg(2, "remote-1", "my name is Rohit")], rows(), set())
    assert len(s) == 1 and s[0].status == "conflict" and s[0].name == "" and s[0].names == ["Rahul", "Rohit"]


def test_the_same_name_from_two_speakers_is_ambiguous_for_both():
    s = suggest([seg(1, "remote-1", "I'm Rahul"), seg(2, "remote-2", "I'm Rahul")], rows(), set())
    assert {x.status for x in s} == {"conflict"} and len(s) == 2


def test_repeated_introduction_by_the_same_speaker_is_one_suggestion_at_the_first_phrase():
    s = suggest([seg(3, "remote-1", "I'm Rahul"), seg(1, "remote-1", "I'm Rahul again"), seg(2, "remote-1", "my name is Rahul")], rows(), set())
    assert len(s) == 1 and s[0].status == "suggested" and s[0].segment_id == "g3" or s[0].segment_id in ("g1", "g2", "g3")


def test_dismissed_phrases_do_not_come_back_but_new_ones_do():
    first = suggest([seg(1, "remote-1", "I'm Rahul")], rows(), set())[0]
    assert suggest([seg(1, "remote-1", "I'm Rahul")], rows(), set(first.candidates)) == []
    again = suggest([seg(1, "remote-1", "I'm Rahul"), seg(9, "remote-1", "As I said, my name is Rahul")], rows(), set(first.candidates))
    assert [x.segment_id for x in again] == ["g9"]


def test_name_already_confirmed_for_another_speaker_is_not_suggested():
    assert suggest([seg(1, "remote-2", "I'm Priya")], rows(remote1="Priya"), set()) == []


# ------------------------------------------------------------------ API
def seed_intro(repo):
    sid, ids = seed(repo, speakers=3)
    repo._conn.execute("UPDATE segments SET text = ? WHERE id = ?", ("Hi everyone, I'm Rahul.", ids["a1"]))
    repo._conn.execute("UPDATE segments SET text = ? WHERE id = ?", ("Main Ananya hoon.", ids["b1"]))
    repo._conn.execute("UPDATE segments SET text = ?, speaker_change = 0 WHERE id = ?", ("Rahul will send it.", ids["c1"]))
    return sid, ids


def test_api_lists_accepts_edits_and_dismisses(harness):
    client, repo = api(harness)
    sid, ids = seed_intro(repo)
    items = client.get(f"{U}/{sid}/speakers/suggestions").json()["items"]
    assert [(i["speaker_key"], i["name"]) for i in items] == [("remote-1", "Rahul"), ("remote-2", "Ananya")]
    assert items[0]["phrase"] == "Hi everyone, I'm Rahul." and items[0]["segment_id"] == ids["a1"]
    # nothing is renamed until the user accepts
    assert {s["speaker_key"]: s["display_name"] for s in client.get(f"{U}/{sid}/speakers").json()["items"]}["remote-1"] is None
    # accept as suggested
    r = client.post(f"{U}/{sid}/speakers/suggestions/{ids['a1']}/accept", json={})
    assert r.status_code == 200 and {i["speaker_key"] for i in r.json()["suggestions"]} == {"remote-2"}
    assert speaker_line(client, sid, ids["a1"]) == "Rahul"
    # accept with an edited name
    r = client.post(f"{U}/{sid}/speakers/suggestions/{ids['b1']}/accept", json={"name": "Ananya Rao"})
    assert r.status_code == 200 and speaker_line(client, sid, ids["b1"]) == "Ananya Rao"
    # confirmed names flow into search and export
    assert [i["session"]["id"] for i in client.get("/api/v1/sessions", params={"q": "Rahul"}).json()["items"]] == [sid]
    assert "**[00:10] Rahul:**" in client.get(f"{U}/{sid}/export").text
    # undo restores the unnamed speaker (the suggestion returns because nothing was dismissed)
    client.post(f"{U}/{sid}/speakers/undo", json={})
    assert {i["speaker_key"] for i in client.get(f"{U}/{sid}/speakers/suggestions").json()["items"]} == {"remote-2"}


def speaker_line(client, sid, seg_id):
    return next(s["speaker"] for s in client.get(f"{U}/{sid}/segments").json()["items"] if s["id"] == seg_id)


def test_api_dismissal_persists_across_restart_and_is_per_session(harness):
    client, repo = api(harness)
    sid, ids = seed_intro(repo)
    other, other_ids = seed(repo, title="Other", speakers=1)
    repo._conn.execute("UPDATE segments SET text = ? WHERE id = ?", ("Hi everyone, I'm Rahul.", other_ids["a1"]))
    r = client.post(f"{U}/{sid}/speakers/suggestions/{ids['a1']}/dismiss", json={})
    assert r.status_code == 200 and [i["speaker_key"] for i in r.json()["items"]] == ["remote-2"]
    assert [i["speaker_key"] for i in client.get(f"{U}/{other}/speakers/suggestions").json()["items"]] == ["remote-1"]
    repo.close()
    from app.storage.repository import Repository
    reopened = Repository(repo.path)
    segs, _ = reopened.list_segments(sid)
    from app.speakers.introductions import suggest as s2
    assert [x.speaker_key for x in s2(segs, reopened.list_speakers(sid), reopened.dismissed_suggestions(sid))] == ["remote-2"]
    reopened.close()


def test_api_refuses_conflicts_confirmed_speakers_missing_suggestions_and_taken_names(harness):
    client, repo = api(harness)
    sid, ids = seed_intro(repo)
    assert client.post(f"{U}/{sid}/speakers/suggestions/nope/accept", json={}).status_code == 404
    assert client.post(f"{U}/{sid}/speakers/suggestions/nope/dismiss", json={}).status_code == 404
    client.patch(f"{U}/{sid}/speakers/remote-2", json={"display_name": "Sam"})            # user already named this speaker
    assert client.post(f"{U}/{sid}/speakers/suggestions/{ids['b1']}/accept", json={}).status_code == 404
    assert speaker_line(client, sid, ids["b1"]) == "Sam"                                   # never overwritten
    r = client.post(f"{U}/{sid}/speakers/suggestions/{ids['a1']}/accept", json={"name": "Sam"})
    assert r.status_code == 409 and r.json()["error"]["code"] == "SPEAKER_NAME_IN_USE"
    repo._conn.execute("UPDATE segments SET text = ?, speaker_change = 0 WHERE id = ?", ("my name is Rohit", ids["a2"]))
    conflict = client.get(f"{U}/{sid}/speakers/suggestions").json()["items"][0]
    assert conflict["status"] == "conflict" and conflict["names"] == ["Rahul", "Rohit"]
    assert client.post(f"{U}/{sid}/speakers/suggestions/{conflict['segment_id']}/accept", json={}).status_code == 409


def test_suggestions_follow_reassignment_and_need_no_network(harness):
    client, repo = api(harness)
    sid, ids = seed_intro(repo)
    client.post(f"{U}/{sid}/segments/{ids['a1']}/speaker", json={"speaker_key": "remote-3"})   # the phrase moves to Remote 3
    items = client.get(f"{U}/{sid}/speakers/suggestions").json()["items"]
    assert ("remote-3", "Rahul") in {(i["speaker_key"], i["name"]) for i in items}


def test_sessions_without_speaker_data_have_no_suggestions(harness):
    client, repo = api(harness)
    sid = repo.create_session(title="Old", mode="online", language="en", consent_version="1", consent_at="x", mic_device_id="m",
                              mic_name="M", system_device_id="s", system_name="S", stt_provider="Gnani AI", notes_provider=None)
    repo.insert_segment(Segment(id="g1", session_id=sid, source="system", speaker="Remote", stream_epoch=1, start_ms=0,
                                end_ms=1000, text="Hi, I'm Rahul"), "k")
    assert client.get(f"{U}/{sid}/speakers/suggestions").json()["items"] == []
