"""Phase 2 offline MVP: model pack, local provider, explicit mode, no cloud use, offline notes (fakes only; no model, no network)."""
from __future__ import annotations
import asyncio
import hashlib
from pathlib import Path

import numpy as np
import pytest

from app.errors import ApiError
from app.models import Segment
from app.notes.offline import build_offline_notes
from app.transcription.local_whisper import LocalWhisperProvider
from app.transcription.offline_models import OfflineModels
from tests.conftest import wait_for
from tests.fakes import FakeNotesProvider, ScriptedSttProvider
from tests.test_api import MIC, SYS

U = "/api/v1"


class EnergyVad:
    """Test double for the Silero VAD: speech while |x| is above a threshold; a phrase ends after `silence_s` of quiet."""

    def __init__(self, silence_s: float) -> None:
        self.silence, self.speaking = silence_s, False
        self.pos, self.start, self.buf, self.quiet = 0, None, [], 0.0

    def accept(self, x):
        out, loud = [], float(np.abs(x).mean()) > 0.02
        self.speaking = loud
        if loud:
            if self.start is None:
                self.start, self.buf = self.pos, []
            self.buf.append(x)
            self.quiet = 0.0
        elif self.start is not None:
            self.buf.append(x)
            self.quiet += len(x) / 16000
            if self.quiet >= self.silence:
                out.append((self.start, np.concatenate(self.buf)))
                self.start = None
        self.pos += len(x)
        return out

    def flush(self):
        if self.start is None:
            return []
        out, self.start = [(self.start, np.concatenate(self.buf))], None
        return out


class FakeEngine:
    def __init__(self, fail: bool = False) -> None:
        self.calls, self.fail = 0, fail

    def transcribe(self, audio):
        self.calls += 1
        if self.fail:
            raise RuntimeError("boom")
        return f"offline phrase {self.calls}"


def provider(tmp_path, engine=None, available=True) -> LocalWhisperProvider:
    models = OfflineModels(tmp_path / "m")
    if available:
        models.verified = lambda: True  # type: ignore[method-assign]
    return LocalWhisperProvider(models, engine_factory=lambda: engine or FakeEngine(), vad_factory=EnergyVad, dependency_check=lambda: True)


def pcm(seconds, value):
    return int(value).to_bytes(2, "little", signed=True) * int(16000 * seconds)


# ------------------------------------------------------------------ provider
def test_stream_emits_final_phrases_with_stream_times_and_flushes_on_finish(tmp_path):
    results, activity = [], []

    async def go():
        p = provider(tmp_path)
        s = p.create_stream("mic", "en", lambda r: _add(results, r), lambda f: _add(results, f), lambda a: _add(activity, a), request_id="r1", min_silence_ms=400)
        await s.connect()
        for chunk in (pcm(0.1, 0),) * 3 + (pcm(0.1, 4000),) * 10 + (pcm(0.1, 0),) * 6 + (pcm(0.1, 4000),) * 6:   # phrase, pause, phrase still open at finish
            assert s.feed(chunk)
        await asyncio.sleep(0.2)
        await s.finish(5)
        await asyncio.sleep(0.1)
        return p

    p = asyncio.run(go())
    assert [r.text for r in results] == ["offline phrase 1", "offline phrase 2"] and all(r.is_final for r in results)
    assert results[0].start_s == pytest.approx(0.3, abs=0.12) and results[0].end_s > 1.2 and results[0].result_key == "r1-1"
    assert "speaking" in activity and "transcribing" in activity and activity[-1] == "idle"
    assert not p.in_use()                                  # the model reference is released when the stream ends


async def _add(lst, x):
    lst.append(x)


def test_one_shared_engine_for_both_streams_and_engine_errors_are_reported_not_hidden(tmp_path):
    eng, got, fails = FakeEngine(), [], []

    async def go():
        p = provider(tmp_path, eng)
        a = p.create_stream("mic", "en", lambda r: _add(got, r), lambda f: _add(fails, f))
        b = p.create_stream("system", "en", lambda r: _add(got, r), lambda f: _add(fails, f))
        await asyncio.gather(a.connect(), b.connect())
        assert p._refs == 2 and p._engine is eng
        for s in (a, b):
            for c in (pcm(0.1, 4000),) * 8 + (pcm(0.1, 0),) * 8:
                s.feed(c)
        await asyncio.sleep(0.3)
        await asyncio.gather(a.finish(5), b.finish(5))
        bad = provider(tmp_path, FakeEngine(fail=True))
        s = bad.create_stream("mic", "en", lambda r: _add(got, r), lambda f: _add(fails, f))
        await s.connect()
        for c in (pcm(0.1, 4000),) * 8 + (pcm(0.1, 0),) * 8:
            s.feed(c)
        await asyncio.sleep(0.3)
        await s.finish(5)
        await asyncio.sleep(0.1)

    asyncio.run(go())
    assert eng.calls == 2 and len(got) == 2
    assert [f.code for f in fails] == ["OFFLINE_ENGINE_ERROR"]


def test_unavailable_pack_or_dependency_is_reported(tmp_path):
    p = provider(tmp_path, available=False)
    assert p.unavailable()[0] == "OFFLINE_MODEL_MISSING"
    q = LocalWhisperProvider(OfflineModels(tmp_path / "x"), dependency_check=lambda: False)
    assert q.unavailable()[0] == "OFFLINE_DEPENDENCY_MISSING"
    with pytest.raises(ApiError):
        q.acquire()


# ------------------------------------------------------------------ model pack
def pack(files: dict[str, bytes]):
    return [(rel, f"https://example.invalid/{rel}", len(b), hashlib.sha256(b).hexdigest()) for rel, b in files.items()]


FILES = {"whisper-base/model.bin": b"M" * 1000, "silero_vad.onnx": b"V" * 100}


def serve(files, corrupt=None, calls=None):
    def fetch(url):
        rel = url.split("invalid/")[1]
        if calls is not None:
            calls.append(rel)
        data = files[rel] if rel != corrupt else b"x" * len(files[rel])
        for i in range(0, len(data), 300):
            yield data[i:i + 300]
    return fetch


def test_download_verifies_promotes_atomically_and_is_reused(tmp_path):
    calls: list[str] = []
    m = OfflineModels(tmp_path, serve(FILES, calls=calls), pack(FILES))
    assert not m.verified() and m.status()["state"] == "not_installed"
    m.start_download()
    m.wait()
    assert m.verified() and m.status()["state"] == "ready" and not list(tmp_path.rglob("*.part")) and len(calls) == 2
    m.start_download()                                   # already verified: no network use
    assert len(calls) == 2


def test_corrupt_download_is_removed_and_can_be_retried(tmp_path):
    m = OfflineModels(tmp_path, serve(FILES, corrupt="whisper-base/model.bin"), pack(FILES))
    m.start_download()
    m.wait()
    st = m.status()
    assert st["state"] == "error" and "checksum" in st["error"] and not m.verified()
    assert not list(tmp_path.rglob("*.part")) and not (tmp_path / "whisper-base" / "model.bin").exists()
    m.fetch = serve(FILES)
    m.start_download()
    m.wait()
    assert m.verified()


def test_cancel_stops_and_cleans_up(tmp_path):
    def slow(url):
        for _ in range(100):
            import time
            time.sleep(0.02)
            yield b"x" * 10
    m = OfflineModels(tmp_path, slow, pack(FILES))
    m.start_download()
    m.cancel()
    assert m.status()["state"] == "not_installed" and not list(tmp_path.rglob("*.part"))


def test_import_verifies_every_file_and_leaves_the_source_alone(tmp_path):
    src = tmp_path / "src"
    (src / "whisper-base").mkdir(parents=True)
    for rel, b in FILES.items():
        (src / rel).write_bytes(b)
    m = OfflineModels(tmp_path / "dst", files=pack(FILES))
    m.import_from(str(src))
    assert m.verified() and (src / "silero_vad.onnx").exists()
    bad = OfflineModels(tmp_path / "dst2", files=pack(FILES))
    (src / "silero_vad.onnx").write_bytes(b"tampered" * 12)
    with pytest.raises(ApiError) as e:
        bad.import_from(str(src))
    assert e.value.code == "IMPORT_INVALID" and not bad.verified()
    (src / "silero_vad.onnx").unlink()
    with pytest.raises(ApiError) as e2:
        bad.import_from(str(src))
    assert e2.value.code == "IMPORT_INCOMPLETE"
    with pytest.raises(ApiError):
        bad.import_from(str(tmp_path / "missing"))


def test_remove_is_refused_while_in_use(tmp_path):
    m = OfflineModels(tmp_path, serve(FILES), pack(FILES))
    m.start_download()
    m.wait()
    m.bind(lambda: True)
    with pytest.raises(ApiError) as e:
        m.remove()
    assert e.value.code == "MODEL_IN_USE" and m.verified()
    m.bind(lambda: False)
    m.remove()
    assert not m.verified() and m.status()["state"] == "not_installed"


# ------------------------------------------------------------------ API and sessions
def body(mode="offline", speakers=False):
    return {"accepted": True, "notice_version": "1", "mode": mode, "mic_device_id": MIC, "system_device_id": SYS}


def start(client, mode="offline", language="auto"):
    r = client.post(f"{U}/consent", json=body(mode))
    assert r.status_code == 201, r.text
    return client.post(f"{U}/recording/start", json={"receipt_id": r.json()["receipt_id"], "mode": mode, "mic_device_id": "mic:Fake Mic",
                                                      "system_device_id": "system:Fake Speakers", "language": language})


def speak(devices, source, seconds=1.0):
    cap = devices.captures[source]
    cap.push(seconds, value=4000)
    cap.push(1.0, value=0)


def test_offline_mode_is_unavailable_until_the_pack_is_verified(harness, tmp_path):
    client, *_ = harness(offline=provider(tmp_path, available=False))
    r = client.post(f"{U}/consent", json=body())
    assert r.status_code == 409 and r.json()["error"]["code"] == "OFFLINE_MODEL_MISSING"
    info = client.get(f"{U}/offline").json()
    assert info["available"] is False and info["model"]["state"] == "not_installed" and info["languages"] == ["en"]
    assert client.get(f"{U}/readiness").json()["offline_ready"] is False
    assert client.post(f"{U}/offline/model/download", json={"confirmed": False, "expected_bytes": 1}).json()["error"]["code"] == "CONFIRMATION_REQUIRED"
    assert client.post(f"{U}/offline/model/download", json={"confirmed": True, "expected_bytes": 1}).json()["error"]["code"] == "MODEL_CHANGED"
    client2, *_ = harness(db_name="n.db")                         # a build without the offline provider
    assert client2.post(f"{U}/consent", json=body()).status_code == 409


def test_offline_session_never_touches_online_providers_and_keeps_labels_search_export(harness, tmp_path):
    stt = ScriptedSttProvider()
    notes = FakeNotesProvider()
    eng = FakeEngine()
    client, devices, stt, notes, repo = harness(stt=stt, notes=notes, offline=provider(tmp_path, eng))
    assert client.get(f"{U}/readiness").json()["offline_ready"] is True
    r = start(client, language="auto")
    assert r.status_code == 200, r.text
    sid = r.json()["session_id"]
    s = repo.get_session(sid)
    assert (s.mode, s.language, s.stt_provider) == ("offline", "en", "Local Whisper (offline)")
    speak(devices, "mic")
    speak(devices, "system")
    assert wait_for(lambda: len(repo.list_segments(sid)[0]) == 2, timeout=8)
    segs = {x.source: x for x in repo.list_segments(sid)[0]}
    assert segs["mic"].speaker == "You" and segs["system"].speaker.startswith("Remote") and segs["mic"].text.startswith("offline phrase")
    assert client.post(f"{U}/recording/stop", json={"session_id": sid}).status_code == 200
    assert wait_for(lambda: client.get(f"{U}/sessions/{sid}").json()["session"]["notes_status"] == "ready", timeout=8)
    assert stt.streams == [] and notes.calls == []                 # no Gnani stream, no Evon request
    detail = client.get(f"{U}/sessions/{sid}").json()
    assert detail["session"]["notes_provider"] == "Local offline notes (rules, not AI)" and detail["notes"]["provider"].startswith("Local offline")
    found = client.get(f"{U}/sessions", params={"q": "offline phrase"}).json()
    assert [i["session"]["id"] for i in found["items"]] == [sid]
    md = client.get(f"{U}/sessions/{sid}/export").text
    assert "Local Whisper" in md and "Mode:** Offline" in md and "offline phrase" in md and "rules, not AI" in md
    assert client.post(f"{U}/sessions/{sid}/notes/retry", json={}).status_code == 409   # notes exist; offline notes never use the online provider


def test_offline_rejects_hindi_and_online_mode_is_unchanged(harness, tmp_path):
    stt = ScriptedSttProvider(script={"mic": [("hello", None)], "system": []})
    client, devices, stt, notes, repo = harness(stt=stt, offline=provider(tmp_path))
    r = start(client, language="hi")
    assert r.status_code == 409 and r.json()["error"]["code"] == "LANGUAGE_UNSUPPORTED_OFFLINE"
    r = start(client, mode="online", language="en")
    assert r.status_code == 200
    assert repo.get_session(r.json()["session_id"]).mode == "online" and len(stt.streams) == 2
    client.post(f"{U}/recording/stop", json={"session_id": r.json()["session_id"]})


def test_engine_failure_ends_the_offline_session_with_an_error_and_never_falls_back_online(harness, tmp_path):
    stt = ScriptedSttProvider()
    client, devices, stt, notes, repo = harness(stt=stt, offline=provider(tmp_path, FakeEngine(fail=True)))
    sid = start(client).json()["session_id"]
    speak(devices, "mic")
    assert wait_for(lambda: client.get(f"{U}/recording").json()["state"] in ("error", "idle"), timeout=8)
    assert stt.streams == []
    assert repo.get_session(sid).mode == "offline"


def test_removing_the_model_is_refused_during_an_offline_recording(harness, tmp_path):
    client, devices, stt, notes, repo = harness(offline=provider(tmp_path))
    sid = start(client).json()["session_id"]
    r = client.delete(f"{U}/offline/model")
    assert r.status_code == 409 and r.json()["error"]["code"] == "MODEL_IN_USE"
    client.post(f"{U}/recording/stop", json={"session_id": sid})


# ------------------------------------------------------------------ offline notes
def seg(i, text, source="mic", key=None):
    return Segment(id=f"g{i}", session_id="s", source=source, speaker="x", stream_epoch=1, start_ms=i * 1000, end_ms=i * 1000 + 900, text=text,
                   speaker_key=key)


def test_offline_notes_are_grounded_basic_and_honest_about_owners():
    n = build_offline_notes([seg(1, "Welcome everyone to the planning meeting for the launch", key="you"),
                             seg(2, "We decided to use the blue dashboard design for the release", "system", "remote-1"),
                             seg(3, "I will prepare the mockup by Thursday so the team can review", "system", "remote-1"),
                             seg(4, "Someone should check the audio devices before the demo", "system", "remote-2"),
                             seg(5, "okay", "system", "remote-2")])
    assert n.provider.startswith("Local offline notes") and n.summary and all(i.evidence_segment_ids for i in n.summary)
    assert [d.evidence_segment_ids for d in n.decisions] == [["g2"]]
    mine = next(a for a in n.action_items if a.evidence_segment_ids == ["g3"])
    assert (mine.owner_status, mine.owner_key, mine.due_date_text) == ("speaker", "remote-1", "by Thursday")
    other = next(a for a in n.action_items if a.evidence_segment_ids == ["g4"])
    assert (other.owner_status, other.owner_key) == ("unassigned", None)
    assert build_offline_notes([]).summary == []


# ------------------------------------------------------------------ hybrid mode advice (Phase 2 enhancements)
def test_readiness_explains_why_offline_is_unavailable(harness, tmp_path):
    client, *_ = harness(offline=provider(tmp_path, available=False))
    r = client.get(f"{U}/readiness").json()
    assert r["offline_ready"] is False and r["offline_unavailable_reason"]["code"] == "OFFLINE_MODEL_MISSING"
    client2, *_ = harness(db_name="ok.db", offline=provider(tmp_path))
    assert client2.get(f"{U}/readiness").json()["offline_unavailable_reason"] is None


def test_mode_recommendation_is_advice_only_and_off_by_default(harness, tmp_path, monkeypatch):
    import app.main as m
    probes = []
    monkeypatch.setattr(m, "_tcp_reachable", lambda h, p, t: probes.append(h) or True)
    client, *_ = harness(offline=provider(tmp_path))
    assert client.get(f"{U}/mode/recommendation").json()["enabled"] is False and probes == []   # no connection unless enabled
    client.patch(f"{U}/settings", json={"mode_recommendation": True})
    r = client.get(f"{U}/mode/recommendation").json()
    assert r["recommended"] == "online" and probes == ["api.vachana.ai"]
    assert client.get(f"{U}/settings").json()["default_mode"] == "online"               # nothing was changed
    monkeypatch.setattr(m, "_tcp_reachable", lambda h, p, t: False)
    r = client.get(f"{U}/mode/recommendation").json()
    assert r["recommended"] == "offline" and "English" in r["reason"] and r["online_reachable"] is False
    assert client.get(f"{U}/settings").json()["default_mode"] == "online"


def test_mode_recommendation_with_nothing_ready_recommends_nothing(harness, tmp_path, monkeypatch):
    import app.main as m
    monkeypatch.setattr(m, "_tcp_reachable", lambda h, p, t: False)
    client, *_ = harness(offline=provider(tmp_path, available=False))
    client.patch(f"{U}/settings", json={"mode_recommendation": True})
    assert client.get(f"{U}/mode/recommendation").json()["recommended"] is None


# ------------------------------------------------------------------ better offline notes (rules, not AI)
def test_offline_notes_speaker_contributions_and_conservative_ownership():
    n = build_offline_notes([
        seg(1, "Welcome everyone to the planning meeting for the launch", key="you"),
        seg(2, "I will send the budget sheet to finance tomorrow morning", key="you"),
        seg(3, "Maybe I will look at the vendor contract sometime next week", "system", "remote-1"),
        seg(4, "I will update the roadmap document before the review", "system", "unknown"),
        seg(5, "Did we decide to use the blue dashboard design for the release?", "system", "remote-1"),
        seg(6, "If we decided to ship earlier then the schedule would change", "system", "remote-2"),
        seg(7, "We decided to postpone the launch to the second quarter", "system", "remote-2"),
        seg(8, "The pricing page needs a clearer comparison table for the plans", "system", "remote-1"),
    ])
    assert n.speaker_aware is True
    assert {c.speaker_key for c in n.speaker_contributions} <= {"you", "remote-1", "remote-2"}
    assert all(c.evidence_segment_ids and c.text in {s for s in [
        "Welcome everyone to the planning meeting for the launch", "I will send the budget sheet to finance tomorrow morning",
        "Maybe I will look at the vendor contract sometime next week", "Did we decide to use the blue dashboard design for the release?",
        "The pricing page needs a clearer comparison table for the plans", "We decided to postpone the launch to the second quarter",
        "If we decided to ship earlier then the schedule would change"]} for c in n.speaker_contributions)   # extractive: transcript text only
    by = {a.evidence_segment_ids[0]: a for a in n.action_items}
    assert (by["g2"].owner_status, by["g2"].owner_key, by["g2"].due_date_text) == ("speaker", "you", "tomorrow")
    assert (by["g3"].owner_status, by["g3"].owner_key) == ("needs_confirmation", "remote-1")   # hedged
    assert (by["g4"].owner_status, by["g4"].owner_key) == ("needs_confirmation", None)         # first person, voice not identified
    assert [d.evidence_segment_ids for d in n.decisions] == [["g7"]]                           # questions and conditionals are not decisions
    assert all(a.due_date_text is None for a in n.action_items if a.evidence_segment_ids[0] in ("g4",))


def test_offline_notes_for_a_plain_session_keep_the_simple_layout():
    n = build_offline_notes([seg(1, "I will send the report to the team today", key="you"), seg(2, "Thanks that works for everybody here", "system", "remote")])
    assert n.speaker_aware is False and n.speaker_contributions == []


def test_offline_regenerate_is_local_needs_no_confirmation_and_follows_renames(harness, tmp_path):
    client, devices, stt, notes, repo = harness(notes=FakeNotesProvider(), offline=provider(tmp_path))
    sid = start(client).json()["session_id"]
    speak(devices, "mic")
    assert wait_for(lambda: len(repo.list_segments(sid)[0]) == 1, timeout=8)
    client.post(f"{U}/recording/stop", json={"session_id": sid})
    assert wait_for(lambda: client.get(f"{U}/sessions/{sid}").json()["session"]["notes_status"] == "ready", timeout=8)
    r = client.post(f"{U}/sessions/{sid}/notes/regenerate", json={"confirmed": False})       # no confirmation or credits for local notes
    assert r.status_code == 202, r.text
    assert wait_for(lambda: client.get(f"{U}/sessions/{sid}").json()["session"]["notes_status"] == "ready", timeout=8)
    assert notes.calls == [] and stt.streams == []                                           # nothing reached a provider
    assert "rules, not AI" in client.get(f"{U}/sessions/{sid}/export").text


# ------------------------------------------------------------------ overload handling
def test_decoder_backlog_is_reported_as_a_gap_never_dropped_silently(tmp_path):
    import threading
    gate = threading.Event()

    class SlowEngine(FakeEngine):
        def transcribe(self, audio):
            gate.wait(5)
            return super().transcribe(audio)
    got, gaps = [], []
    async def on_gap(a, b, why):
        gaps.append((round(a, 1), why))
    async def go():
        p = provider(tmp_path, SlowEngine())
        p.max_backlog = 1
        s = p.create_stream("mic", "en", lambda r: _add(got, r), lambda f: _add([], f), on_gap=on_gap, min_silence_ms=400)
        await s.connect()
        for _ in range(3):                                 # three phrases while the decoder is busy with the first
            for c in (pcm(0.1, 4000),) * 6 + (pcm(0.1, 0),) * 6:
                s.feed(c)
        await asyncio.sleep(0.3)
        gate.set()
        await s.finish(5)
        await asyncio.sleep(0.1)
        assert p._backlog == 0                               # every reservation was released
    asyncio.run(go())
    assert len(got) == 1 and len(gaps) == 2 and all(why == "OFFLINE_BACKLOG" for _, why in gaps)


# ------------------------------------------------------------------ optional provisional captions (experimental, off by default)
async def _talk(s, seconds, value=4000):
    for _ in range(int(seconds * 10)):
        assert s.feed(pcm(0.1, value))
    await asyncio.sleep(0.25)


def _run_phrase(tmp_path, interim: bool, backlog: int = 0):
    got = []
    async def go():
        p = provider(tmp_path)
        p.interim = interim
        p._backlog = backlog
        s = p.create_stream("mic", "en", lambda r: _add(got, r), lambda f: _add([], f), min_silence_ms=400)
        await s.connect()
        await _talk(s, 2.2)
        await _talk(s, 2.2)
        for _ in range(8):
            s.feed(pcm(0.1, 0))
        await asyncio.sleep(0.3)
        await s.finish(5)
        await asyncio.sleep(0.1)
    asyncio.run(go())
    return got


def test_provisional_captions_are_off_by_default(tmp_path):
    got = _run_phrase(tmp_path, interim=False)
    assert [r.is_final for r in got] == [True]


def test_provisional_captions_precede_one_final_and_never_follow_it(tmp_path):
    got = _run_phrase(tmp_path, interim=True)
    flags = [r.is_final for r in got]
    assert flags.count(True) == 1 and flags[-1] is True and flags.count(False) >= 1      # provisional first, the final last
    assert len({r.result_key for r in got if not r.is_final}) == flags.count(False)       # each provisional has its own key


def test_provisional_captions_pause_while_finals_are_waiting(tmp_path):
    got = _run_phrase(tmp_path, interim=True, backlog=1)
    assert [r.is_final for r in got] == [True]


def test_finals_run_before_queued_provisional_jobs():
    import threading
    from app.transcription.local_whisper import PriorityDecoder
    order, gate = [], threading.Event()
    d = PriorityDecoder()
    d.submit(gate.wait, 2)                         # the decoder is busy
    d.submit(order.append, "interim", priority=1)
    d.submit(order.append, "final-1")
    d.submit(order.append, "final-2")
    gate.set()
    done = threading.Event()
    d.submit(done.set, priority=2)
    assert done.wait(3) and order == ["final-1", "final-2", "interim"]
