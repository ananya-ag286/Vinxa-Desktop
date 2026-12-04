import uuid

from app.models import ActionItem, EvidenceStatement, Notes, Segment
from app.storage.repository import Repository, build_fts_query


def _session(repo, title="Design sync"):
    return repo.create_session(title=title, mode="online", language="en", consent_version="1",
                               consent_at="2026-12-04T00:00:00Z", mic_device_id="mic:a", mic_name="Mic",
                               system_device_id="system:b", system_name="Speakers", stt_provider="Gnani AI",
                               notes_provider="OpenAI")


def _seg(sid, text, start=0, source="mic"):
    return Segment(id=str(uuid.uuid4()), session_id=sid, source=source, speaker="You" if source == "mic" else "Remote",
                   stream_epoch=1, start_ms=start, end_ms=start + 900, text=text)


def _saved(repo, sid):
    repo.update_session(sid, status="completed")
    repo.rebuild_search(sid)


def test_segment_insert_is_idempotent(repo):
    sid = _session(repo)
    assert repo.insert_segment(_seg(sid, "hello"), "mic:1:0.0:1.0:0")
    assert not repo.insert_segment(_seg(sid, "hello"), "mic:1:0.0:1.0:0")
    assert repo.list_segments(sid)[1] == 1


def test_segments_sorted_across_sources(repo):
    sid = _session(repo)
    repo.insert_segment(_seg(sid, "second", 2000, "system"), "a")
    repo.insert_segment(_seg(sid, "first", 500, "mic"), "b")
    assert [s.text for s in repo.list_segments(sid)[0]] == ["first", "second"]


def test_search_title_transcript_and_notes(repo):
    sid = _session(repo, "Quarterly roadmap")
    seg = _seg(sid, "We will ship the mockup on Thursday")
    repo.insert_segment(seg, "k")
    repo.save_notes(sid, Notes(provider="p", model="m", generated_at="x",
                               summary=[EvidenceStatement(text="Budget approved", evidence_segment_ids=[seg.id])],
                               decisions=[], action_items=[ActionItem(task="Draft contract", owner="Priya",
                                                                      evidence_segment_ids=[seg.id])]))
    _saved(repo, sid)
    other = _session(repo, "Unrelated")
    _saved(repo, other)
    for q in ("roadmap", "mockup", "budget", "contract", "priya", "mock"):
        items, total = repo.list_sessions(q, 30, 0)
        assert total == 1 and items[0][0].id == sid, q
    items, total = repo.list_sessions(None, 30, 0)
    assert total == 2
    assert repo.list_sessions("nonexistentword", 30, 0)[1] == 0


def test_search_snippet_marks_match(repo):
    sid = _session(repo)
    repo.insert_segment(_seg(sid, "the blue dashboard design"), "k")
    _saved(repo, sid)
    items, _ = repo.list_sessions("dashboard", 30, 0)
    assert "\u0002dashboard\u0003" in items[0][1]


def test_search_operators_are_literal(repo):
    sid = _session(repo)
    repo.insert_segment(_seg(sid, "plain text"), "k")
    _saved(repo, sid)
    for q in ('"', "AND", "NOT plain", "plain OR", "*", "col:plain", "(plain", "NEAR(plain text)", "''", "; DROP TABLE"):
        repo.list_sessions(q, 30, 0)  # must not raise
    assert build_fts_query("***") is None
    assert build_fts_query('a"b') == '"a"* "b"*'


def test_search_unicode(repo):
    sid = _session(repo, "बैठक नोट्स")
    repo.insert_segment(_seg(sid, "हम शुक्रवार को लॉन्च करेंगे café"), "k")
    _saved(repo, sid)
    assert repo.list_sessions("शुक्रवार", 30, 0)[1] == 1
    assert repo.list_sessions("cafe", 30, 0)[1] == 1


def test_active_sessions_excluded_from_library(repo):
    sid = _session(repo)
    repo.rebuild_search(sid)
    assert repo.list_sessions(None, 30, 0)[1] == 0


def test_delete_removes_everything_including_file_bytes(tmp_path):
    repo = Repository(tmp_path / "d.db")
    marker = "zyxwvutsrqmarker"
    sid = _session(repo, f"Title {marker}")
    seg = _seg(sid, f"secret {marker} words")
    repo.insert_segment(seg, "k")
    repo.save_notes(sid, Notes(provider="p", model="m", generated_at="x",
                               summary=[EvidenceStatement(text=f"note {marker}", evidence_segment_ids=[seg.id])],
                               decisions=[], action_items=[]))
    _saved(repo, sid)
    assert repo.raw_contains(marker)
    assert repo.delete_session(sid)
    assert repo.get_session(sid) is None
    assert repo.list_segments(sid)[1] == 0
    assert repo.get_notes(sid) is None
    assert repo.list_sessions(marker, 30, 0)[1] == 0
    assert not repo.raw_contains(marker)
    repo.close()
    reopened = Repository(tmp_path / "d.db")
    assert reopened.get_session(sid) is None and reopened.list_sessions(marker, 30, 0)[1] == 0
    reopened.close()


def test_migrations_idempotent(tmp_path):
    Repository(tmp_path / "m.db").close()
    Repository(tmp_path / "m.db").close()
