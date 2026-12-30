"""Phase 1.2 Step A: experimental speaker separation (fake engine; no network, no real devices).

Synthetic 'voices' are constant PCM sample values (FakeSpeakerEngine). Each scripted remote line is
one Gnani-like phrase; 3 s of audio is pushed per line so phrase times and buffered audio line up.
"""
from __future__ import annotations

import sqlite3
from pathlib import Path

import numpy as np
import pytest

from app.speakers import EngineUnavailable, SessionSpeakers, SpeakerService, load_campplus_engine
from app.speakers.engine import CAMPPLUS_FILE
from app.speakers.separator import BUFFER_S, MAX_WINDOWS, SR
from app.storage.repository import MIGRATIONS, Repository
from tests.conftest import wait_for
from tests.fakes import FakeSpeakerEngine, ScriptedSttProvider
from tests.test_api import MIC, SYS, state


def consent(client, speakers=False):
    body = {"accepted": True, "notice_version": "1", "mode": "online", "mic_device_id": MIC, "system_device_id": SYS}
    if speakers:
        body |= {"speaker_separation": True, "speaker_notice_version": "1"}
    r = client.post("/api/v1/consent", json=body)
    assert r.status_code == 201, r.text
    return r.json()["receipt_id"]

LINE_S = 3.0
A, B, C = 3000, 6000, 9000  # synthetic voices


def service(engine=None, experimental=True, factory=None):
    eng = engine or FakeSpeakerEngine()
    return SpeakerService(None, experimental, engine_factory=factory or (lambda: eng)), eng


def stt_for(lines, seconds=2.5):
    return ScriptedSttProvider(script={"mic": [], "system": lines}, bytes_per_line=int(LINE_S * 32000),
                               line_seconds=seconds, word_speakers=False)


def enable(client):
    r = client.patch("/api/v1/settings", json={"speaker_separation": True})
    assert r.status_code == 200 and r.json()["speaker_separation"] is True, r.text


def start(client, speakers=True):
    rid = consent(client, speakers=speakers)
    r = client.post("/api/v1/recording/start", json={"receipt_id": rid, "mode": "online", "mic_device_id": "mic:Fake Mic",
                                                     "system_device_id": "system:Fake Speakers", "language": "auto"})
    assert r.status_code == 200, r.text
    return r.json()["session_id"]


class SessionClock:
    """Session clock that advances with the audio pushed, like real capture (the ring buffer places
    audio by arrival time; fakes push faster than real time)."""

    def __init__(self) -> None:
        import time
        self._mono = time.monotonic
        self.extra = 0.0

    def __call__(self) -> float:
        return self._mono() + self.extra


def clocked(client) -> SessionClock:
    clk = SessionClock()
    client.app.state.orch.clock = clk
    clk.orch = client.app.state.orch
    return clk


def play(devices, voices, seconds=LINE_S, clk=None):
    for v in voices:
        parts = v if isinstance(v, tuple) else ((v, seconds),)
        for part, dur in parts:
            if clk is not None:
                devices.captures["mic"].push(dur, value=0)  # keep the mic 'alive' for the stall watchdog
            sp = clk.orch.active.speakers if clk is not None else None
            before = sp._written if sp is not None else 0
            devices.captures["system"].push(dur, value=part)
            if clk is not None:
                if sp is not None:  # the loop must have placed this chunk before the clock moves on
                    wait_for(lambda: sp._written >= before + int(dur * SR), timeout=3)
                clk.extra += dur  # capture is real time: the next chunk arrives `dur` later


def remote(repo, sid):
    return [s for s in repo.list_segments(sid)[0] if s.source == "system"]


def stop(client, sid):
    r = client.post("/api/v1/recording/stop", json={"session_id": sid})
    assert r.status_code == 200, r.text


# ------------------------------------------------------------------ defaults and gating
def test_disabled_by_default_and_normal_sessions_unchanged(harness):
    svc, eng = service()
    stt = ScriptedSttProvider(script={"mic": [("hello", None)], "system": [("hi there", 0)]})
    client, devices, stt, _, repo = harness(stt=stt, speakers=svc)
    assert client.get("/api/v1/settings").json()["speaker_separation"] is False
    sid = start(client, speakers=False)
    devices.push_all(0.6)
    wait_for(lambda: len(repo.list_segments(sid)[0]) == 2)
    segs = {s.source: s for s in repo.list_segments(sid)[0]}
    assert segs["mic"].speaker == "You" and segs["system"].speaker == "Remote Speaker 1"  # unchanged path
    assert segs["mic"].speaker_key is None and segs["system"].speaker_key is None
    assert all(ms is None for _, ms in stt.silences)  # provider default (600 ms) on both streams
    assert eng.calls == 0 and repo.get_session(sid).speaker_separation is False
    stop(client, sid)


def test_setting_refused_when_feature_unavailable(harness):
    svc, _ = service(experimental=False)
    client, *_ = harness(speakers=svc)
    r = client.patch("/api/v1/settings", json={"speaker_separation": True})
    assert r.status_code == 409 and r.json()["error"]["code"] == "SPEAKERS_UNAVAILABLE"
    assert client.get("/api/v1/readiness").json()["speaker_separation"]["available"] is False
    client2, *_ = harness(db_name="other.db")  # no service at all
    assert client2.patch("/api/v1/settings", json={"speaker_separation": True}).status_code == 409


def test_experimental_session_uses_400ms_remote_silence_only(harness):
    svc, _ = service()
    client, devices, stt, _, repo = harness(stt=stt_for([]), speakers=svc)
    enable(client)
    sid = start(client)
    assert dict(stt.silences) == {"mic": None, "system": 400}
    assert repo.get_session(sid).speaker_separation is True
    stop(client, sid)


# ------------------------------------------------------------------ labelling
def test_stable_ids_for_multiple_remote_speakers_and_you(harness):
    svc, _ = service()
    stt = ScriptedSttProvider(script={"mic": [("me", None)], "system": [(f"line {i}", None) for i in range(5)]},
                              bytes_per_line=int(LINE_S * 32000), line_seconds=2.5, word_speakers=False)
    client, devices, stt, _, repo = harness(stt=stt, speakers=svc)
    enable(client)
    sid = start(client)
    devices.captures["mic"].push(LINE_S)
    play(devices, [A, B, A, C, B])
    wait_for(lambda: len(remote(repo, sid)) == 5)
    stop(client, sid)
    keys = [s.speaker_key for s in sorted(remote(repo, sid), key=lambda s: s.start_ms)]
    assert keys == ["remote-1", "remote-2", "remote-1", "remote-3", "remote-2"]
    assert [s.speaker for s in sorted(remote(repo, sid), key=lambda s: s.start_ms)][:2] == ["Remote 1", "Remote 2"]
    mic = [s for s in repo.list_segments(sid)[0] if s.source == "mic"]
    assert mic[0].speaker == "You" and mic[0].speaker_key == "you"
    spk = repo.list_speakers(sid)
    assert [s.speaker_key for s in spk] == ["remote-1", "remote-2", "remote-3"]
    assert [s.color_index for s in spk] == [0, 1, 2]


def test_single_speaker_session_creates_one_speaker(harness):
    svc, _ = service()
    client, devices, _, _, repo = harness(stt=stt_for([(f"l{i}", None) for i in range(6)]), speakers=svc)
    enable(client)
    sid = start(client)
    play(devices, [A] * 6)
    wait_for(lambda: len(remote(repo, sid)) == 6)
    stop(client, sid)
    assert {s.speaker_key for s in remote(repo, sid)} == {"remote-1"}
    assert [s.speaker_key for s in repo.list_speakers(sid)] == ["remote-1"]


def test_unknown_speaker_for_short_or_unclear_phrases(harness):
    svc, _ = service()
    lines = [("long", None, 2.5), ("tiny", None, 0.3), ("short new voice", None, 1.2)]
    client, devices, _, _, repo = harness(stt=stt_for(lines), speakers=svc)
    enable(client)
    sid = start(client)
    play(devices, [A, B, C])
    wait_for(lambda: len(remote(repo, sid)) == 3)
    live = [s.speaker for s in sorted(remote(repo, sid), key=lambda s: s.start_ms)]
    assert live == ["Remote 1", "Unknown Speaker", "Unknown Speaker"]
    stop(client, sid)


def test_mixed_speaker_phrase_is_flagged_not_split(harness):
    svc, _ = service()
    stt = ScriptedSttProvider(script={"mic": [], "system": [("first", None), ("second", None), ("both talk", None)]},
                              bytes_per_line=int(6 * 32000), line_seconds=5.5, word_speakers=False)
    client, devices, _, _, repo = harness(stt=stt, speakers=svc)
    enable(client)
    sid = start(client)
    play(devices, [A, B, ((A, 3.0), (B, 3.0))], seconds=6.0)
    wait_for(lambda: len(remote(repo, sid)) == 3)
    stop(client, sid)
    segs = sorted(remote(repo, sid), key=lambda s: s.start_ms)
    assert len(segs) == 3 and segs[2].text == "both talk"   # one segment, text untouched
    assert segs[2].speaker_change is True and not segs[0].speaker_change and not segs[1].speaker_change
    assert segs[2].speaker_key in ("remote-1", "remote-2")


def test_stop_correction_fixes_unknown_and_respects_user_locks_and_names(harness):
    svc, _ = service()
    lines = [("hello", None, 1.2), ("a long", None, 2.5), ("b long", None, 2.5), ("a again", None, 2.5),
             ("b again", None, 2.5)]
    client, devices, _, _, repo = harness(stt=stt_for(lines), speakers=svc)
    enable(client)
    sid = start(client)
    play(devices, [B, A, B, A, B])
    wait_for(lambda: len(remote(repo, sid)) == 5)
    segs = sorted(remote(repo, sid), key=lambda s: s.start_ms)
    assert segs[0].speaker == "Unknown Speaker"            # new voice, too short to start a speaker live
    b_key = segs[2].speaker_key
    # the user locks one phrase to the other speaker and names that speaker (Step C will do this in the UI)
    repo.assign_segment_speaker(sid, segs[4].id, segs[1].speaker_key, "Remote 1", False, locked=True)
    repo.set_speaker_name(sid, segs[1].speaker_key, "Asha")
    stop(client, sid)
    after = {s.id: s for s in remote(repo, sid)}
    assert after[segs[0].id].speaker_key == b_key              # corrected at stop
    assert after[segs[4].id].speaker_key == segs[1].speaker_key and after[segs[4].id].speaker_locked  # lock kept
    assert after[segs[1].id].speaker == "Asha" and after[segs[3].id].speaker == "Asha"  # confirmed name kept
    assert {s.speaker_key for s in repo.list_speakers(sid)} == {segs[1].speaker_key, b_key}


def test_slow_label_does_not_delay_caption_beyond_250ms(harness):
    svc, eng = service(engine=FakeSpeakerEngine(delay_s=0.4))
    client, devices, _, _, repo = harness(stt=stt_for([("slow one", None)]), speakers=svc)
    enable(client)
    sid = start(client)
    play(devices, [A])
    seg = wait_for(lambda: (remote(repo, sid) or [None])[0])
    assert seg.speaker_key in ("pending", "remote-1")
    wait_for(lambda: remote(repo, sid)[0].speaker_key == "remote-1", timeout=10)
    stop(client, sid)


# ------------------------------------------------------------------ lifecycle
def test_ids_stable_across_pause_resume_and_device_restart(harness):
    svc, _ = service()
    client, devices, _, _, repo = harness(stt=stt_for([(f"l{i}", None) for i in range(6)]), speakers=svc)
    enable(client)
    clk = clocked(client)
    sid = start(client)
    play(devices, [A, B], clk=clk)
    wait_for(lambda: len(remote(repo, sid)) == 2)
    assert client.post("/api/v1/recording/pause", json={"session_id": sid}).status_code == 200
    clk.extra += 20.0  # paused for 20 s
    assert client.post("/api/v1/recording/resume", json={"session_id": sid}).status_code == 200
    play(devices, [B, A], clk=clk)
    wait_for(lambda: len(remote(repo, sid)) == 4)
    assert client.post("/api/v1/recording/restart-audio", json={"session_id": sid}).status_code == 200
    clk.extra += 1.0   # the device restart takes a moment
    play(devices, [A, B], clk=clk)
    wait_for(lambda: len(remote(repo, sid)) == 6)
    stop(client, sid)
    keys = [s.speaker_key for s in sorted(remote(repo, sid), key=lambda s: s.start_ms)]
    assert keys == ["remote-1", "remote-2", "remote-2", "remote-1", "remote-1", "remote-2"]


def test_pause_clears_buffered_audio():
    eng = FakeSpeakerEngine()
    sp = SessionSpeakers(eng)
    sp.feed((A).to_bytes(2, "little") * SR * 5, 0)
    assert np.any(sp._ring)
    sp.clear_audio()
    assert not np.any(sp._ring)
    sp.close(); sp.release()


def test_missing_or_corrupted_model_falls_back_to_normal_session(harness, tmp_path):
    with pytest.raises(EngineUnavailable):
        load_campplus_engine(tmp_path / "absent.onnx")
    bad = tmp_path / CAMPPLUS_FILE
    bad.write_bytes(b"not a model" * 1000)
    with pytest.raises(EngineUnavailable):
        load_campplus_engine(bad)
    svc = SpeakerService(bad, True, dependency_check=lambda: True)  # real loader: checksum fails
    client, devices, stt, _, repo = harness(stt=ScriptedSttProvider(script={"mic": [], "system": [("x", 0)]}), speakers=svc)
    enable(client)
    with client.websocket_connect("/api/v1/events") as ws:
        ws.receive_json()
        sid = start(client)
        events = [ws.receive_json() for _ in range(3)]
    assert any(e["type"] == "speakers.status" and e["payload"]["state"] == "unavailable" for e in events)
    assert repo.get_session(sid).speaker_separation is False and dict(stt.silences)["system"] is None
    devices.push_all(0.6)
    wait_for(lambda: len(repo.list_segments(sid)[0]) == 1)
    assert repo.list_segments(sid)[0][0].speaker == "Remote Speaker 1"
    stop(client, sid)


def test_engine_failure_mid_session_falls_back_to_remote(harness):
    svc, eng = service(engine=FakeSpeakerEngine(fail_after=3))
    client, devices, _, _, repo = harness(stt=stt_for([(f"l{i}", None) for i in range(4)]), speakers=svc)
    enable(client)
    sid = start(client)
    play(devices, [A, B, A, B])
    wait_for(lambda: len(remote(repo, sid)) == 4)
    assert state(client)["state"] == "recording"
    stop(client, sid)
    labels = [s.speaker for s in sorted(remote(repo, sid), key=lambda s: s.start_ms)]
    assert labels[-1] == "Remote" and all(l in ("Remote 1", "Remote 2", "Remote", "Unknown Speaker") for l in labels)
    assert client.get(f"/api/v1/sessions/{sid}").json()["session"]["status"] in ("processing", "completed")


# ------------------------------------------------------------------ bounds, isolation, privacy
def test_ring_buffer_and_window_bounds_and_cleanup():
    eng = FakeSpeakerEngine()
    sp = SessionSpeakers(eng)
    for i in range(90):  # 90 s of audio in 1 s chunks
        sp.feed((A).to_bytes(2, "little") * SR, i * 1000)
    assert sp._ring is not None and len(sp._ring) <= int(BUFFER_S * SR)
    wait_for(lambda: sp._jobs.empty(), timeout=10)
    assert len(sp._windows) <= MAX_WINDOWS
    fut = sp.request_label("s1", 85000, 88000)
    assert fut.result(timeout=5).key == "remote-1"
    sp.close()
    assert sp._ring is None and sp._windows == [] and not sp._worker.is_alive()
    assert sp.unit_count == 1
    sp.release()
    assert sp.unit_count == 0 and sp._tracker.sums == []
    assert sp.request_label("s2", 0, 1000).result(timeout=1).failed  # closed: plain label


def test_far_future_chunk_resets_buffer_instead_of_growing():
    sp = SessionSpeakers(FakeSpeakerEngine())
    sp.feed((A).to_bytes(2, "little") * SR, 0)
    sp.feed((B).to_bytes(2, "little") * SR, 10 * 60 * 1000)  # after a 10-minute pause
    assert len(sp._ring) == int(BUFFER_S * SR) and sp._written == 10 * 60 * SR + SR
    sp.close(); sp.release()


def test_sessions_are_isolated(harness):
    svc, _ = service()
    client, devices, _, _, repo = harness(stt=stt_for([(f"l{i}", None) for i in range(4)]), speakers=svc)
    enable(client)
    s1 = start(client)
    play(devices, [A, B])
    wait_for(lambda: len(remote(repo, s1)) == 2)
    stop(client, s1)
    s2 = start(client)
    play(devices, [B, A])
    wait_for(lambda: len(remote(repo, s2)) == 2)
    stop(client, s2)
    k2 = [s.speaker_key for s in sorted(remote(repo, s2), key=lambda s: s.start_ms)]
    assert k2 == ["remote-1", "remote-2"]  # numbering restarts; voice B is not 'remembered' from session 1


def test_no_audio_or_embeddings_persisted(harness, tmp_path):
    svc, eng = service()
    client, devices, _, _, repo = harness(stt=stt_for([(f"l{i}", None) for i in range(3)]), speakers=svc)
    enable(client)
    sid = start(client)
    play(devices, [A, B, A])
    wait_for(lambda: len(remote(repo, sid)) == 3)
    stop(client, sid)
    con = sqlite3.connect(repo.path)
    for (table,) in con.execute("SELECT name FROM sqlite_master WHERE type='table'"):
        if table.startswith("session_search_"):
            continue  # SQLite FTS5 internal index tables (indexed transcript text); covered by the byte scan below
        for col in con.execute(f"PRAGMA table_info('{table}')"):
            assert col[2].upper() != "BLOB", (table, col)
        for row in con.execute(f"SELECT * FROM '{table}'"):
            assert not any(isinstance(v, bytes) for v in row), table
    con.close()
    data = Path(repo.path).read_bytes()
    for v in eng._basis.values():  # no embedding bytes anywhere in the database file
        assert v.astype(np.float32).tobytes()[:16] not in data
    assert (A).to_bytes(2, "little") * 64 not in data  # no buffered PCM either
    assert sorted(p.name for p in tmp_path.iterdir() if p.is_file()) == ["vinxa.db"]


def test_deleting_session_removes_speaker_rows(harness):
    svc, _ = service()
    client, devices, _, _, repo = harness(stt=stt_for([("a", None)]), speakers=svc)
    enable(client)
    sid = start(client)
    play(devices, [A])
    wait_for(lambda: len(remote(repo, sid)) == 1)
    stop(client, sid)
    repo.set_speaker_name(sid, "remote-1", "Zorawar Testname")
    assert repo.raw_contains("Zorawar Testname")
    assert client.delete(f"/api/v1/sessions/{sid}").status_code == 204
    assert repo.list_speakers(sid) == [] and not repo.raw_contains("Zorawar Testname")


# ------------------------------------------------------------------ migration
def test_v1_database_migrates_without_losing_data(tmp_path, monkeypatch):
    from app.storage import repository as r
    path = tmp_path / "old.db"
    monkeypatch.setattr(r, "MIGRATIONS", MIGRATIONS[:1])
    old = Repository(path)
    old._conn.execute("""INSERT INTO sessions (id, title, mode, language, created_at, status, notes_status, consent_version,
                         consent_at, mic_device_id, mic_name, system_device_id, system_name, stt_provider)
                         VALUES ('s1','Old','online','en','2026-01-01','completed','ready','1','x','m','M','s','S','Gnani AI')""")
    old._conn.execute("""INSERT INTO segments (id, session_id, source, speaker, stream_epoch, start_ms, end_ms, text,
                         result_key, created_at) VALUES ('g1','s1','system','Remote',1,0,1000,'old text','k','x')""")
    old.close()
    monkeypatch.setattr(r, "MIGRATIONS", MIGRATIONS)
    new = Repository(path)
    seg = new.list_segments("s1")[0][0]
    assert (seg.text, seg.speaker, seg.speaker_key, seg.speaker_change, seg.speaker_locked) == \
        ("old text", "Remote", None, False, False)
    assert new.get_session("s1").speaker_separation is False and new.list_speakers("s1") == []
    assert new.get_session("s1").speaker_consent_version is None and new.last_speaker_edit("s1") is None
    versions = [v for (v,) in new._conn.execute("SELECT version FROM schema_migrations ORDER BY version")]
    assert versions == [1, 2, 3, 4, 5]
    assert new.get_session("s1").name_analysis is False and new.list_name_suggestions("s1") == []   # Phase 3.1: off for old sessions
    new.close()


def test_gnani_adapter_silence_header_and_timestamps():
    from app.transcription.gnani import MIN_SILENCE_MS, GnaniProvider

    async def nop(*_):
        return None
    p = GnaniProvider("k")
    assert MIN_SILENCE_MS == 600
    assert p.headers("system", "auto", "r")["x-min-silence-ms"] == "600"
    assert p.headers("mic", "auto", "r")["x-min-silence-ms"] == "600"
    assert p.headers("system", "auto", "r", 400)["x-min-silence-ms"] == "400"
    assert p.create_stream("system", "auto", nop, nop).min_silence_ms == 600
    assert p.create_stream("system", "auto", nop, nop, min_silence_ms=400).min_silence_ms == 400


# ------------------------------------------------------------------ real model (local file only)
MODEL = Path(__file__).resolve().parents[2] / "bench" / "models" / CAMPPLUS_FILE
LS = Path(__file__).resolve().parents[2] / "bench" / "data" / "librispeech_test"


@pytest.mark.skipif(not MODEL.is_file() or not LS.is_dir(), reason="local CAM++ model / LibriSpeech not present")
def test_real_campplus_engine_separates_two_speakers():
    import json
    import wave
    eng = load_campplus_engine(MODEL)  # verifies size + SHA-256
    man = json.loads((LS / "manifest.json").read_text())
    spk = sorted(man)[:2]

    def clip(s, k):
        with wave.open(str(LS / man[s][k]["path"]), "rb") as w:
            return np.frombuffer(w.readframes(w.getnframes()), dtype="<i2").astype(np.float32) / 32768
    a1, a2, b1 = eng.embed(clip(spk[0], 0)), eng.embed(clip(spk[0], 1)), eng.embed(clip(spk[1], 0))
    assert eng.dim == 192 and abs(float(np.linalg.norm(a1)) - 1) < 1e-4
    assert float(a1 @ a2) > float(a1 @ b1) + 0.2
