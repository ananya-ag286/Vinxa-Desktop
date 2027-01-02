"""Phase 3.1: meeting-name analysis through the real application (API, orchestrator, repository, events) with the mock
meeting window and synthetic transcript lines. No real window, screen, microphone or meeting is involved."""
from __future__ import annotations
import json
import re
import time
from pathlib import Path

import pytest

from app.models import Segment
from app.names.mock import MockMeetingWindow, MockReader
from app.names.reader import ReaderRegistry
from app.speakers import SpeakerService
from tests.conftest import wait_for
from tests.fakes import FakeNotesProvider, FakeSpeakerEngine, ScriptedSttProvider
from tests.test_api import MIC, SYS
from tests.test_speakers import clocked, enable

U = "/api/v1"
TITLE = "Secret Quarterly Window - Zoom"
SENT = ["finalize the quarterly budget before friday", "deploy the backend release tomorrow morning", "schedule the customer review meeting next week",
        "prepare the migration plan for database servers", "update the roadmap slides for leadership team", "investigate the failing integration tests today",
        "review the vendor contract pricing estimate", "document the security audit compliance findings"]


class SyntheticRegistry(ReaderRegistry):
    """Only the synthetic API harness can inject a mock. Production rejects it."""
    def __init__(self, reader):
        super().__init__()
        self.mock = reader

    def capabilities(self):
        return [self.mock.capabilities]

    def select(self, window):
        return self.mock


def setup(harness, *, with_reader=True, notes=None):
    svc = SpeakerService(engine_factory=lambda: FakeSpeakerEngine(), dependency_check=lambda: True)
    win = MockMeetingWindow(title=TITLE)
    reader = MockReader(win)
    client, devices, stt, notes, repo = harness(speakers=svc, name_readers=SyntheticRegistry(reader) if with_reader else None,
                                                stt=ScriptedSttProvider(script={"mic": [], "system": []}), notes=notes or FakeNotesProvider())
    enable(client)
    clk = clocked(client)
    events: list[tuple[str, dict]] = []
    hub = client.app.state.hub
    orig = hub.emit
    hub.emit = lambda t, s, p=None: (events.append((t, p)), orig(t, s, p))[1]
    return client, devices, repo, win, reader, clk, events


def consent(client, names=True, speakers=True, notice="1"):
    body = {"accepted": True, "notice_version": "1", "mode": "online", "mic_device_id": MIC, "system_device_id": SYS}
    if speakers:
        body |= {"speaker_separation": True, "speaker_notice_version": "1"}
    if names:
        body |= {"name_analysis": True, "name_notice_version": notice}
    return client.post(f"{U}/consent", json=body)


def start(client, names=True, window=True):
    r = consent(client, names=names)
    assert r.status_code == 201, r.text
    body = {"receipt_id": r.json()["receipt_id"], "mode": "online", "mic_device_id": MIC, "system_device_id": SYS, "language": "auto"}
    if window:
        body["name_window"] = {"id": "window:77:0", "title": TITLE}
    return client.post(f"{U}/recording/start", json=body)


def speak(client, devices, repo, clk, win, sid, who, text, name, caption=True, dur=4.0, step=5.0, dups=1):
    """One remote utterance by cluster `who` (1-based) with a caption that the platform shows `name` for."""
    orch = client.app.state.orch
    start_ms = orch._elapsed_ms()
    repo.ensure_speaker(sid, f"remote-{who}", f"Remote {who}", start_ms)
    repo.insert_segment(Segment(id=f"seg-{start_ms}-{who}", session_id=sid, source="system", speaker=repo.speaker_display(sid, f"remote-{who}", f"Remote {who}"), stream_epoch=1,
                                start_ms=start_ms, end_ms=start_ms + int(dur * 1000), text=text, speaker_key=f"remote-{who}"), f"k{start_ms}{who}")
    if caption:
        win.say(name, text + " zzcaptionmarker", start_ms + 1500, duplicates=dups)
    clk.extra += step
    devices.captures["mic"].push(0.1, value=0)          # keeps the microphone watchdog satisfied while the test clock jumps
    time.sleep(0.3)


def meeting(client, devices, repo, clk, win, sid, n=10, names=("Rahul Sharma", "Priya Nair"), dups=1):
    for i in range(n):
        speak(client, devices, repo, clk, win, sid, i % 2 + 1, SENT[i % len(SENT)] + f" item{i}x", names[i % 2], step=5.0, dups=dups)


def suggestions(client, sid):
    return client.get(f"{U}/sessions/{sid}/speakers/suggestions").json()["items"]


def mw(client, sid):
    return [x for x in suggestions(client, sid) if x.get("source") == "meeting_window"]


def accept(client, sid, n, name=None):
    """Accept the meeting-window suggestion for remote-n exactly as the UI does: with the key of the name that was shown."""
    item = next(x for x in mw(client, sid) if x["speaker_key"] == f"remote-{n}")
    return client.post(f"{U}/sessions/{sid}/speakers/suggestions/mw:remote-{n}/accept", json={"expected_name_key": item["name_key"], "expected_revision": item["evidence"]["revision"], **({"name": name} if name else {})})


def dismiss(client, sid, n):
    item = next(x for x in mw(client, sid) if x["speaker_key"] == f"remote-{n}")
    return client.post(f"{U}/sessions/{sid}/speakers/suggestions/mw:remote-{n}/dismiss", json={"expected_name_key": item["name_key"], "expected_revision": item["evidence"]["revision"]})


def stop(client, sid):
    assert client.post(f"{U}/recording/stop", json={"session_id": sid}).status_code == 200


# ------------------------------------------------------------------ availability and consent gating
def test_name_analysis_is_unavailable_until_a_reader_exists(harness):
    client, *_ = setup(harness, with_reader=False)
    r = client.get(f"{U}/readiness").json()["name_analysis"]
    assert r["available"] is False and r["readers"] == [] and r["reason"]
    assert consent(client).status_code == 409 and consent(client).json()["error"]["code"] == "NAME_READER_UNAVAILABLE"


def test_injected_mock_is_reported_with_its_unverified_capabilities(harness):
    client, *_ = setup(harness)
    r = client.get(f"{U}/readiness").json()["name_analysis"]
    assert r["available"] is True and r["readers"][0]["reader_id"] == "mock" and r["readers"][0]["verified"] is False


def test_name_consent_is_separate_versioned_and_needs_speaker_identification(harness):
    client, *_ = setup(harness)
    assert consent(client, notice="0").json()["error"]["code"] == "CONSENT_OUTDATED"
    assert consent(client, speakers=False).json()["error"]["code"] == "NAME_ANALYSIS_NEEDS_SPEAKERS"
    assert consent(client, names=False).status_code == 201                  # recording consent alone is always enough for recording


def test_choosing_a_window_is_required_and_a_window_without_consent_is_never_opened(harness):
    client, devices, repo, win, reader, clk, events = setup(harness)
    r = start(client, names=True, window=False)
    assert r.status_code == 409 and r.json()["error"]["code"] == "NAME_WINDOW_REQUIRED"
    r = start(client, names=False, window=True)                              # a window id alone does nothing
    assert r.status_code == 200
    sid = r.json()["session_id"]
    time.sleep(0.4)
    assert reader.opened == 0 and client.get(f"{U}/sessions/{sid}").json()["session"]["name_analysis"] is False
    assert client.get(f"{U}/recording/names").json()["state"] == "off"
    stop(client, sid)
    bad = client.post(f"{U}/recording/start", json={"receipt_id": "x", "mode": "online", "mic_device_id": MIC, "system_device_id": SYS,
                                                    "name_window": {"id": "../../etc", "title": "x"}})
    assert bad.status_code == 422                                              # window ids are validated at the trust boundary


# ------------------------------------------------------------------ the whole flow
def test_captions_produce_a_suggestion_that_the_user_accepts_live(harness):
    client, devices, repo, win, reader, clk, events = setup(harness)
    sid = start(client).json()["session_id"]
    assert client.get(f"{U}/sessions/{sid}").json()["session"]["name_analysis"] is True
    assert wait_for(lambda: client.get(f"{U}/recording/names").json()["state"] == "active", timeout=3)
    assert reader.opened == 1 and reader.opened_with.id == "window:77:0"
    meeting(client, devices, repo, clk, win, sid)
    assert wait_for(lambda: len(mw(client, sid)) == 2, timeout=6)
    got = {x["speaker_key"]: x for x in mw(client, sid)}
    assert got["remote-1"]["name"] == "Rahul Sharma" and got["remote-2"]["name"] == "Priya Nair"
    assert got["remote-1"]["segment_id"] == "mw:remote-1" and got["remote-1"]["phrase"] == "" and got["remote-1"]["evidence"]["tier"] in "ABC"
    assert not any(s.speaker == "Rahul Sharma" for s in repo.list_segments(sid)[0])            # suggested, never applied by itself
    events.clear()
    r = accept(client, sid, 1)
    assert r.status_code == 200, r.text
    assert all(s.speaker == "Rahul Sharma" for s in repo.list_segments(sid)[0] if s.speaker_key == "remote-1")
    assert any(t == "speaker.renamed" and p["speaker_key"] == "remote-1" and p["speaker"] == "Rahul Sharma" and p["display_name"] == "Rahul Sharma"
               for t, p in events)
    assert [x["name"] for x in mw(client, sid)] == ["Priya Nair"]
    stop(client, sid)
    assert repo.list_speakers(sid)[0].name_confirmed or repo.list_speakers(sid)[1].name_confirmed


def test_edit_before_accept_uses_the_users_spelling_and_dismiss_is_remembered(harness):
    client, devices, repo, win, reader, clk, events = setup(harness)
    sid = start(client).json()["session_id"]
    meeting(client, devices, repo, clk, win, sid)
    assert wait_for(lambda: len(mw(client, sid)) == 2, timeout=6)
    r = accept(client, sid, 1, "Rahul S.")
    assert r.status_code == 200 and any(s.speaker == "Rahul S." for s in repo.list_segments(sid)[0])
    assert dismiss(client, sid, 2).status_code == 200
    meeting(client, devices, repo, clk, win, sid, n=6)
    assert mw(client, sid) == []                                              # dismissed for this speaker and name, even though evidence continues
    stop(client, sid)


def test_a_confirmed_name_always_wins_over_meeting_evidence(harness):
    client, devices, repo, win, reader, clk, events = setup(harness)
    sid = start(client).json()["session_id"]
    meeting(client, devices, repo, clk, win, sid, n=2)                          # speakers exist now
    assert client.patch(f"{U}/sessions/{sid}/speakers/remote-1", json={"display_name": "Asha Verma"}).status_code == 200
    meeting(client, devices, repo, clk, win, sid, n=10)
    assert wait_for(lambda: any(x["speaker_key"] == "remote-2" for x in mw(client, sid)), timeout=6)
    assert all(x["speaker_key"] != "remote-1" for x in mw(client, sid))
    assert {s.speaker for s in repo.list_segments(sid)[0] if s.speaker_key == "remote-1"} == {"Asha Verma"}
    stop(client, sid)


def test_wrong_or_missing_evidence_withholds_the_name(harness):
    client, devices, repo, win, reader, clk, events = setup(harness)
    sid = start(client).json()["session_id"]
    for i in range(10):                                                          # captions say "Guest" and "Unknown": nothing usable
        speak(client, devices, repo, clk, win, sid, i % 2 + 1, SENT[i % 8] + f" item{i}x", ["Guest", "Unknown"][i % 2])
    for i in range(6):                                                          # and a stretch with no captions at all
        speak(client, devices, repo, clk, win, sid, i % 2 + 1, SENT[i] + f" more{i}y", "Rahul Sharma", caption=False)
    assert mw(client, sid) == []
    assert {s.speaker for s in repo.list_segments(sid)[0]} == {"Remote 1", "Remote 2"}
    stop(client, sid)


# ------------------------------------------------------------------ user controls, failures, cleanup
def test_stop_and_revoke_are_independent_and_recording_continues(harness):
    client, devices, repo, win, reader, clk, events = setup(harness)
    sid = start(client).json()["session_id"]
    meeting(client, devices, repo, clk, win, sid)
    assert wait_for(lambda: len(mw(client, sid)) == 2, timeout=6)
    st = client.post(f"{U}/recording/names/stop", json={}).json()
    assert st["state"] == "stopped" and reader.closed >= 1
    assert client.get(f"{U}/recording").json()["state"] == "recording"          # the recording itself is untouched
    assert len(mw(client, sid)) == 2                                            # a stop keeps the suggestions for review
    win.say("Rahul Sharma", "words after the stop must not matter at all", 0)
    time.sleep(0.2)
    rv = client.post(f"{U}/recording/names/revoke", json={}).json()
    assert rv["state"] == "revoked" and mw(client, sid) == [] and repo.list_name_suggestions(sid) == []
    assert client.get(f"{U}/recording").json()["state"] == "recording"
    speak(client, devices, repo, clk, win, sid, 1, "recording continues normally after revoking consent", "Rahul Sharma")
    assert any("recording continues" in s.text for s in repo.list_segments(sid)[0])
    stop(client, sid)
    assert client.post(f"{U}/recording/names/stop", json={}).status_code == 409           # nothing to stop any more


def test_window_closure_and_reader_failure_never_disturb_recording(harness):
    client, devices, repo, win, reader, clk, events = setup(harness)
    sid = start(client).json()["session_id"]
    meeting(client, devices, repo, clk, win, sid, n=4)
    win.open = False
    assert wait_for(lambda: client.get(f"{U}/recording/names").json()["state"] == "window_closed", timeout=3)
    assert client.get(f"{U}/recording").json()["state"] == "recording"
    speak(client, devices, repo, clk, win, sid, 1, "the transcript keeps growing without the meeting window", "Rahul Sharma")
    stop(client, sid)
    s = client.get(f"{U}/sessions/{sid}").json()["session"]
    assert s["status"] == "completed" and s["segment_count"] >= 5
    client2, devices2, repo2, win2, reader2, clk2, events2 = setup(harness_factory(harness))     # a reader that fails at open
    win2.protected = True
    sid2 = start(client2).json()["session_id"]
    assert wait_for(lambda: client2.get(f"{U}/recording/names").json()["state"] == "failed", timeout=3)
    assert client2.get(f"{U}/recording").json()["state"] == "recording"
    stop(client2, sid2)


def harness_factory(h):
    """A second application instance in the same test (own database file)."""
    def make(**kw):
        return h(db_name="second.db", **kw)
    return make


def test_pause_stops_reading_and_resume_continues(harness):
    client, devices, repo, win, reader, clk, events = setup(harness)
    sid = start(client).json()["session_id"]
    assert wait_for(lambda: client.get(f"{U}/recording/names").json()["state"] == "active", timeout=3)
    assert client.post(f"{U}/recording/pause", json={"session_id": sid}).status_code == 200
    assert client.get(f"{U}/recording/names").json()["reading"] is False
    before = client.get(f"{U}/recording/names").json()["dropped"]
    win.say("Rahul Sharma", "spoken while paused must be dropped", client.app.state.orch._elapsed_ms())
    time.sleep(0.2)
    assert reader._task is None and len(win.captions) == 1  # the reader did not drain paused content
    assert client.get(f"{U}/recording/names").json()["dropped"] == before
    # Independently simulate a callback already in flight when pause took effect.
    reader._sink.observe(win.captions[0])
    assert client.get(f"{U}/recording/names").json()["dropped"] == before + 1
    assert client.post(f"{U}/recording/resume", json={"session_id": sid}).status_code == 200
    assert client.get(f"{U}/recording/names").json()["reading"] is True
    assert not win.captions and reader._task is not None
    stop(client, sid)


def test_stop_forgets_evidence_and_only_aggregates_are_stored(harness, caplog):
    caplog.set_level("DEBUG")
    client, devices, repo, win, reader, clk, events = setup(harness)
    sid = start(client).json()["session_id"]
    meeting(client, devices, repo, clk, win, sid)
    assert wait_for(lambda: len(mw(client, sid)) == 2, timeout=6)
    stop(client, sid)
    orch = client.app.state.orch
    assert orch.active is None and reader.closed >= 1
    assert [r["name"] for r in repo.list_name_suggestions(sid)] == ["Priya Nair", "Rahul Sharma"] or len(repo.list_name_suggestions(sid)) == 2
    dump = "\n".join(repo._conn.iterdump())
    assert "zzcaptionmarker" not in dump and TITLE not in dump and "Secret Quarterly" not in dump       # no caption text, no window title
    assert "zzcaptionmarker" not in caplog.text and TITLE not in caplog.text and "Rahul Sharma" not in caplog.text
    sid2 = start(client).json()["session_id"]                                                           # a new session starts clean
    assert mw(client, sid2) == [] and client.get(f"{U}/recording/names").json()["suggestions"] == 0
    stop(client, sid2)


# ------------------------------------------------------------------ live rename and undo
def test_live_rename_updates_lines_events_and_undo_keeps_speakers_created_since(harness):
    client, devices, repo, win, reader, clk, events = setup(harness)
    sid = start(client).json()["session_id"]
    speak(client, devices, repo, clk, win, sid, 1, "first speaker says hello to the whole team", "Rahul Sharma", caption=False)
    events.clear()
    r = client.patch(f"{U}/sessions/{sid}/speakers/remote-1", json={"display_name": "Rahul Sharma"})
    assert r.status_code == 200 and r.json()["undo"]["available"] is True
    assert [(t, p["speaker"]) for t, p in events if t == "speaker.renamed"] == [("speaker.renamed", "Rahul Sharma")]
    speak(client, devices, repo, clk, win, sid, 2, "a second speaker appears after the rename", "Priya Nair", caption=False)
    events.clear()
    assert client.post(f"{U}/sessions/{sid}/speakers/undo", json={}).status_code == 200
    assert {s.speaker for s in repo.list_segments(sid)[0]} == {"Remote 1", "Remote 2"}
    assert {s.speaker_key for s in repo.list_speakers(sid)} == {"remote-1", "remote-2"}                 # the newer speaker survived the undo
    assert any(t == "speaker.renamed" and p["speaker"] == "Remote 1" and p["display_name"] is None for t, p in events)
    assert client.post(f"{U}/sessions/{sid}/speakers/undo", json={}).status_code == 404
    client.patch(f"{U}/sessions/{sid}/speakers/remote-2", json={"display_name": "Priya Nair"})
    assert client.patch(f"{U}/sessions/{sid}/speakers/remote-1", json={"display_name": "priya nair"}).status_code == 409   # names stay unique
    stop(client, sid)


# ------------------------------------------------------------------ names survive every later speaker operation
def _seed_named(repo):
    sid = repo.create_session(title="t", mode="online", language="en", consent_version="1", consent_at="x", mic_device_id="m", mic_name="M",
                              system_device_id="s", system_name="S", stt_provider="Gnani AI", notes_provider=None, speaker_separation=True)
    for i, key in enumerate(("remote-1", "remote-2", "remote-3")):
        repo.ensure_speaker(sid, key, f"Remote {i + 1}", i * 10000)
        repo.insert_segment(Segment(id=f"a{i}", session_id=sid, source="system", speaker=f"Remote {i + 1}", stream_epoch=1, start_ms=i * 10000,
                                    end_ms=i * 10000 + 3000, text=f"line {i} with several words in it here", speaker_key=key), f"r{i}")
    repo.rename_speaker(sid, "remote-1", "Rahul Sharma")
    return sid


def test_confirmed_names_survive_correction_merge_reassign_and_word_split(harness):
    client, devices, repo, win, reader, clk, events = setup(harness)
    sid = _seed_named(repo)
    # stop-time correction relabels automatically: it must show the confirmed name for that key and never touch it
    assert repo.assign_segment_speaker(sid, "a1", "remote-1", "Remote 1", False)
    assert repo.list_segments(sid)[0][1].speaker == "Rahul Sharma"
    # the user merges another speaker into the named one: the name stays, no conflict
    repo.merge_speakers(sid, "remote-3", "remote-1")
    assert {s.speaker for s in repo.list_segments(sid)[0] if s.speaker_key == "remote-1"} == {"Rahul Sharma"}
    # a line is moved to the named speaker by hand
    repo.reassign_segment(sid, "a1", "remote-1")
    assert next(s for s in repo.list_segments(sid)[0] if s.id == "a1").speaker == "Rahul Sharma"
    # a word-level split gives its first part to the named speaker: shown with the name, text preserved
    seg = next(s for s in repo.list_segments(sid)[0] if s.id == "a0")
    second = Segment(id="a0b", session_id=sid, source="system", speaker="Remote 2", stream_epoch=1, start_ms=1500, end_ms=3000,
                     text="several words in it here", speaker_key="remote-2")
    assert repo.split_segment(sid, "a0", seg.text, "line 0 with", "remote-1", "Remote 1", second, "a0:split")
    parts = {s.id: s for s in repo.list_segments(sid)[0]}
    assert parts["a0"].speaker == "Rahul Sharma" and parts["a0"].text + " " + parts["a0b"].text == "line 0 with several words in it here"
    assert repo.list_speakers(sid)[0].name_confirmed and repo.list_speakers(sid)[0].display_name == "Rahul Sharma"


def test_names_resolve_in_notes_action_items_and_markdown_without_regenerating(harness):
    from app.notes.offline import build_offline_notes
    from app.services.export import to_markdown
    client, devices, repo, win, reader, clk, events = setup(harness)
    sid = repo.create_session(title="t", mode="offline", language="en", consent_version="1", consent_at="x", mic_device_id="m", mic_name="M",
                              system_device_id="s", system_name="S", stt_provider="Local", notes_provider=None, speaker_separation=True)
    lines = [("remote-1", "I will send the budget sheet to finance tomorrow morning"), ("remote-2", "We decided to postpone the launch to the second quarter"),
             ("remote-1", "The pricing page needs a clearer comparison table for the plans"), ("remote-2", "Thanks everyone that works for the whole team here")]
    for i, (key, text) in enumerate(lines):
        repo.ensure_speaker(sid, key, "Remote " + key[-1], i * 8000)
        repo.insert_segment(Segment(id=f"n{i}", session_id=sid, source="system", speaker="Remote " + key[-1], stream_epoch=1, start_ms=i * 8000,
                                    end_ms=i * 8000 + 4000, text=text, speaker_key=key), f"nk{i}")
    repo.update_session(sid, status="completed", ended_at="2026-01-01T00:00:00Z", notes_status="ready")
    repo.save_notes(sid, build_offline_notes(repo.list_segments(sid)[0]))
    before = repo.get_notes_view(sid)
    assert any(a.owner == "Remote 1" for a in before.action_items)
    calls_before = len(client.app.state.notes.provider.calls) if client.app.state.notes.provider else 0
    assert client.patch(f"{U}/sessions/{sid}/speakers/remote-1", json={"display_name": "Rahul Sharma"}).status_code == 200
    after = repo.get_notes_view(sid)
    assert any(a.owner == "Rahul Sharma" for a in after.action_items) and not any(a.owner == "Remote 1" for a in after.action_items)
    assert any(c.speaker == "Rahul Sharma" for c in after.speaker_contributions)
    md = to_markdown(repo.get_session(sid), after, repo.list_segments(sid)[0])
    assert "Rahul Sharma" in md and "Remote 1" not in md
    assert (len(client.app.state.notes.provider.calls) if client.app.state.notes.provider else 0) == calls_before     # no provider request


# ------------------------------------------------------------------ privacy: what leaves this PC
def test_confirmed_and_suggested_names_are_never_sent_to_the_notes_provider(harness):
    import asyncio
    from app.notes.generator import generate_notes, generate_speaker_notes
    provider = FakeNotesProvider()
    segs = [Segment(id="g1", session_id="s", source="system", speaker="Wilhelmina Okafor", stream_epoch=1, start_ms=0, end_ms=3000,
                    text="we need to finish the backend before the release", speaker_key="remote-1"),
            Segment(id="g2", session_id="s", source="system", speaker="Zoltan Quimby", stream_epoch=1, start_ms=4000, end_ms=7000,
                    text="I will prepare the presentation for the customer review", speaker_key="remote-2"),
            Segment(id="g3", session_id="s", source="mic", speaker="You", stream_epoch=1, start_ms=8000, end_ms=9000,
                    text="sounds good to me", speaker_key="you")]
    asyncio.run(generate_speaker_notes(provider, segs))
    plain = [s.model_copy(update={"speaker_key": None}) for s in segs]            # also the ordinary (non speaker-aware) notes path
    asyncio.run(generate_notes(provider, plain))
    assert len(provider.calls) >= 2
    sent = "\n".join(f"{system}\n{user}" for system, user in provider.calls)
    assert "Wilhelmina" not in sent and "Zoltan" not in sent and "Okafor" not in sent and "Quimby" not in sent
    assert "R1" in sent or "Remote" in sent


def test_speech_providers_only_receive_audio_and_the_names_package_has_no_network_code():
    root = Path(__file__).resolve().parents[1] / "app" / "names"
    banned = re.compile(r"^\s*(import|from)\s+(socket|http|httpx|requests|urllib|websockets|aiohttp|ftplib|smtplib|ssl|subprocess|ctypes|webbrowser)\b", re.M)
    for f in root.glob("*.py"):
        assert not banned.search(f.read_text(encoding="utf-8")), f.name
    # the speech-to-text interface carries PCM bytes, a language and timing only; there is no field for a participant name
    from app.transcription import base
    import inspect
    assert "name" not in inspect.signature(base.SttStream.feed).parameters
    assert "name" not in " ".join(inspect.signature(base.SttProvider.create_stream).parameters)


# ------------------------------------------------------------------ Phase 3.2 part 1: duplicate-name safety through the application
def test_a_reader_that_cannot_tell_whether_names_are_unique_never_gets_a_suggestion(harness):
    client, devices, repo, win, reader, clk, events = setup(harness)
    sid = start(client).json()["session_id"]
    meeting(client, devices, repo, clk, win, sid, n=14, dups=None)                  # strong, clean evidence, uniqueness unknown
    time.sleep(0.6)
    assert mw(client, sid) == [] and repo.list_name_suggestions(sid) == []
    assert wait_for(lambda: client.get(f"{U}/recording/names").json()["withheld"] == 2, timeout=4)    # the user is told, not left guessing
    assert {s.speaker for s in repo.list_segments(sid)[0]} == {"Remote 1", "Remote 2"}
    stop(client, sid)


def test_a_namesake_who_appears_later_withdraws_the_suggestion_and_a_stale_accept_is_refused(harness):
    client, devices, repo, win, reader, clk, events = setup(harness)
    sid = start(client).json()["session_id"]
    meeting(client, devices, repo, clk, win, sid, n=10)
    assert wait_for(lambda: len(mw(client, sid)) == 2, timeout=6)
    shown = next(x for x in mw(client, sid) if x["speaker_key"] == "remote-1")
    events.clear()
    for i in range(6):                                           # a third voice joins and is captioned with the same name, and the reader now reports it
        speak(client, devices, repo, clk, win, sid, 3, SENT[(i + 3) % len(SENT)] + f" third{i}z", "Rahul Sharma", dups=2)
    assert wait_for(lambda: not any(x["speaker_key"] == "remote-1" for x in mw(client, sid)), timeout=6)
    assert any(t == "speaker.suggestions" for t, _ in events)
    assert client.get(f"{U}/recording/names").json()["withdrawn"] >= 1
    r = client.post(f"{U}/sessions/{sid}/speakers/suggestions/mw:remote-1/accept", json={"expected_name_key": shown["name_key"], "expected_revision": shown["evidence"]["revision"]})
    assert r.status_code == 409 and r.json()["error"]["code"] == "SUGGESTION_STALE"          # the user still had the old card open
    assert {s.speaker for s in repo.list_segments(sid)[0] if s.speaker_key == "remote-1"} == {"Remote 1"}
    stop(client, sid)


def test_accept_and_dismiss_need_the_shown_name_and_refuse_a_changed_one(harness):
    client, devices, repo, win, reader, clk, events = setup(harness)
    sid = start(client).json()["session_id"]
    meeting(client, devices, repo, clk, win, sid)
    assert wait_for(lambda: len(mw(client, sid)) == 2, timeout=6)
    revision = next(x for x in mw(client, sid) if x["speaker_key"] == "remote-1")["evidence"]["revision"]
    base = f"{U}/sessions/{sid}/speakers/suggestions/mw:remote-1"
    assert client.post(f"{base}/accept", json={}).status_code == 422                          # no name shown: refused, nothing applied
    r = client.post(f"{base}/accept", json={"expected_name_key": "somebody else", "expected_revision": revision})
    assert r.status_code == 409 and r.json()["error"]["code"] == "SUGGESTION_STALE"
    assert client.post(f"{base}/dismiss", json={"expected_name_key": "somebody else", "expected_revision": revision}).status_code == 409
    assert client.post(f"{base}/dismiss", json={}).status_code == 422
    assert not any(s.name_confirmed for s in repo.list_speakers(sid)) and len(mw(client, sid)) == 2          # nothing changed
    assert accept(client, sid, 1).status_code == 200
    stop(client, sid)


def test_suggestions_for_an_ended_analysis_are_dropped_when_stop_time_correction_moved_lines(harness):
    client, devices, repo, win, reader, clk, events = setup(harness)
    sid = start(client).json()["session_id"]
    meeting(client, devices, repo, clk, win, sid)
    assert wait_for(lambda: len(mw(client, sid)) == 2, timeout=6)
    win.open = False                                                                           # the window closes: the suggestions were made for the live labels
    assert wait_for(lambda: client.get(f"{U}/recording/names").json()["state"] == "window_closed", timeout=3)
    assert len(mw(client, sid)) == 2
    client.app.state.orch.active.labels_changed = True                                         # stop-time correction then relabels lines
    stop(client, sid)
    assert repo.list_name_suggestions(sid) == [] and mw(client, sid) == []


def test_manual_merge_or_reassignment_invalidates_meeting_window_suggestions(harness):
    client, devices, repo, win, reader, clk, events = setup(harness)
    sid = _seed_named(repo)
    rows = [{"speaker_key": "remote-2", "name_key": "priya nair", "name": "Priya Nair", "status": "suggested", "evidence": {"tier": "A"}}]
    repo.replace_name_suggestions(sid, rows)
    repo.rename_speaker(sid, "remote-1", None)
    assert len(repo.list_name_suggestions(sid)) == 1                                           # renaming does not change who said what
    repo.reassign_segment(sid, "a2", "remote-2")
    assert repo.list_name_suggestions(sid) == []
    repo.replace_name_suggestions(sid, rows)
    repo.merge_speakers(sid, "remote-1", "remote-2")
    assert repo.list_name_suggestions(sid) == []

def test_card_revision_and_confirmed_name_protection(harness):
    client, _, repo, *_ = setup(harness)
    sid = _seed_named(repo)
    row = {"speaker_key": "remote-2", "name_key": "priya nair", "name": "Priya Nair",
           "status": "suggested", "evidence": {"revision": 3}}
    repo.replace_name_suggestions(sid, [row])
    base = f"{U}/sessions/{sid}/speakers/suggestions/mw:remote-2"
    old = {"expected_name_key": "priya nair", "expected_revision": 3}
    for action in ("accept", "dismiss"):
        for invalid in ({"expected_name_key": "priya nair"}, {"expected_revision": 3},
                        *({**old, "expected_revision": v} for v in (True, "3", 1.2, 0, -1, 2**53)),
                        *({**old, "expected_name_key": v} for v in ("", " ", "a\nb", "a/b", "a" * 81, 42))):
            assert client.post(f"{base}/{action}", json=invalid).status_code == 422
        assert client.post(f"{base}0x/{action}", json=old).status_code == 422
    repo.replace_name_suggestions(sid, [])
    assert client.post(f"{base}/dismiss", json=old).status_code == 409
    repo.replace_name_suggestions(sid, [{**row, "evidence": {"revision": 5}}])
    for action in ("accept", "dismiss"):
        r = client.post(f"{base}/{action}", json=old)
        assert r.status_code == 409 and r.json()["error"]["code"] == "SUGGESTION_STALE"
    assert len(mw(client, sid)) == 1
    fresh = {**old, "expected_revision": 5}
    assert client.post(f"{base}/accept", json=fresh).status_code == 200
    assert client.post(f"{base}/accept", json={**fresh, "name": "Another"}).status_code == 409
    assert any(s.display_name == "Priya Nair" and s.name_confirmed for s in repo.list_speakers(sid))
    assert client.post(f"{U}/sessions/{sid}/speakers/undo", json={}).status_code == 200
    assert client.post(f"{base}/accept", json=fresh).status_code == 409


def test_conflict_is_dismissible_but_cannot_be_accepted(harness):
    client, _, repo, *_ = setup(harness)
    sid = _seed_named(repo)
    repo.replace_name_suggestions(sid, [{"speaker_key": "remote-2", "name_key": "~conflict", "name": "",
        "status": "conflict", "evidence": {"revision": 2, "names": ["Priya", "Asha"]}}])
    base = f"{U}/sessions/{sid}/speakers/suggestions/mw:remote-2"
    body = {"expected_name_key": "~conflict", "expected_revision": 2}
    assert client.post(f"{base}/accept", json=body).json()["error"]["code"] == "SUGGESTION_CONFLICT"
    assert client.post(f"{base}/dismiss", json=body).status_code == 200
    assert client.post(f"{base}/dismiss", json=body).status_code == 409


def test_production_registry_refuses_injected_mock_even_when_selected(harness):
    reader = MockReader(MockMeetingWindow())
    client, *_ = harness(name_readers=ReaderRegistry([reader]))
    readiness = client.get(f"{U}/readiness").json()["name_analysis"]
    assert not readiness["available"] and readiness["readers"] == []
    assert reader.opened == 0
