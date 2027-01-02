"""Phase 3.1: consent-gated reader lifecycle (mock meeting window, synthetic observations only). No real window is touched."""
from __future__ import annotations
import asyncio

from app.names.mock import MockMeetingWindow, MockReader
from app.names.reader import Observation, ReaderError, WindowRef
from app.names.session import INBOX_MAX, NameAnalysis
from tests.test_names_engine import _conversation


class Clock:
    now = 0

    def __call__(self) -> int:
        return self.now


def make(window=None, reader=None, turns=None):
    win = window or MockMeetingWindow(title="Quarterly sync")
    rd = reader or MockReader(win)
    clock, events, persisted = Clock(), [], []
    conv_turns, _ = _conversation(n_turns=12)
    a = NameAnalysis(session_id="s1", reader=rd, window=WindowRef("window:1:0", "Quarterly sync"), now_ms=clock,
                     emit=lambda t, p: events.append((t, p)), load_turns=lambda: [t for t in (turns or conv_turns) if t.end_ms <= clock.now],
                     load_context=lambda: ({}, set()), persist=lambda rows: persisted.append(rows), eval_every_ms=1000)
    return a, win, rd, clock, events, persisted


async def drive(a, win, clock, until_s=240, step=5, obs=None):
    """Replay a conversation through the mock window the way a live meeting would: time passes, captions appear, the session evaluates."""
    _, observations = _conversation(n_turns=12) if obs is None else (None, obs)
    for t in range(step, until_s, step):
        clock.now = t * 1000
        for o in observations:
            if (t - step) * 1000 < o.t_ms <= t * 1000:
                win.say(o.name, o.text or "", o.t_ms)
        await asyncio.sleep(0.06)
        await a.maybe_evaluate()


def run(coro):
    return asyncio.run(coro)


def test_captions_flow_through_the_reader_to_aggregated_suggestions_only():
    async def go():
        a, win, rd, clock, events, persisted = make()
        assert await a.start() and a.state == "active"
        await drive(a, win, clock)
        await a.stop()
        return a, rd, events, persisted
    a, rd, events, persisted = run(go())
    rows = [r for rows in persisted for r in rows if r["status"] == "suggested"]
    assert {r["name"] for r in rows} == {"Rahul Sharma", "Priya Nair"}
    for r in rows:
        assert set(r) == {"speaker_key", "name_key", "name", "status", "evidence"}
        assert isinstance(r['evidence']['revision'], int) and r['evidence']['revision'] >= 1      # lets the UI refuse a card that changed since
        assert "text" not in r["evidence"] and all(isinstance(v, (int, float, str, bool, list)) for v in r["evidence"].values())
    assert rd.closed >= 1 and a.state == "stopped" and not a.engine._pending and not a.engine._text and not a._inbox
    assert any(t == "speaker.suggestions" for t, _ in events)


def test_a_protected_or_missing_window_ends_the_analysis_cleanly():
    async def go(**kw):
        win = MockMeetingWindow(**kw)
        a, win, rd, clock, events, persisted = make(window=win)
        ok = await a.start()
        return ok, a, rd, events
    ok, a, rd, events = run(go(protected=True))
    assert not ok and a.state == "failed" and "protected" in a.message.lower() and rd.closed == 1 and rd.opened == 0
    ok, a, rd, events = run(go(open=False))
    assert not ok and a.state == "failed"
    assert [p["state"] for t, p in events if t == "names.status"][-1] == "failed"


def test_unexpected_reader_exception_never_escapes():
    class Broken(MockReader):
        async def open(self, window, sink):
            raise RuntimeError("boom")
    async def go():
        a, *_ = make(reader=Broken(MockMeetingWindow()))
        return await a.start(), a
    ok, a = run(go())
    assert not ok and a.state == "failed" and "boom" not in a.message


def test_stale_future_garbage_and_paused_observations_are_dropped():
    async def go():
        a, win, rd, clock, events, persisted = make()
        await a.start()
        clock.now = 100_000
        sink = a._sink
        sink.observe(Observation("Rahul Sharma", "caption", "words words words", 50_000))            # stale
        sink.observe(Observation("Rahul Sharma", "caption", "words words words", 130_000))           # from the future
        sink.observe(Observation("x" * 300, "caption", "words words words", 100_000))                # oversized name
        sink.observe("not an observation")                                                          # type: ignore[arg-type]
        await a.pause()
        sink.observe(Observation("Rahul Sharma", "caption", "words words words", 100_000))          # paused
        dropped_before_resume = a.dropped
        await a.resume()
        sink.observe(Observation("Rahul Sharma", "caption", "words words words", 100_000))
        return a, dropped_before_resume
    a, dropped = run(go())
    assert dropped == 5 and len(a._inbox) == 1


def test_window_closure_keeps_suggestions_found_so_far_and_stops_reading():
    async def go():
        a, win, rd, clock, events, persisted = make()
        await a.start()
        await drive(a, win, clock, until_s=150)
        win.open = False
        await asyncio.sleep(0.2)
        win.say("Rahul Sharma", "late line that must be ignored forever", 150_000)
        await asyncio.sleep(0.1)
        return a, rd, persisted
    a, rd, persisted = run(go())
    assert a.state == "window_closed" and rd.closed >= 1 and a._wiped
    assert persisted and any(r["status"] == "suggested" for r in persisted[-1])              # what was learned is kept, never wiped by the closure
    assert not a._inbox and not a.engine._names


def test_window_switch_suspends_reading_and_discards_what_may_belong_to_another_window():
    async def go():
        a, win, rd, clock, events, persisted = make()
        await a.start()
        clock.now = 10_000
        win.say("Rahul Sharma", "this line arrives first from the right window", 9_500)
        await asyncio.sleep(0.1)
        queued = len(a._inbox)
        win.title = "Another tab"
        await asyncio.sleep(0.1)
        win.say("Priya Nair", "line from some other meeting entirely here", 10_000)
        await asyncio.sleep(0.1)
        states = (a.state, len(a._inbox))
        win.title = "Quarterly sync"
        await asyncio.sleep(0.1)
        win.say("Rahul Sharma", "back in the original window again now", 10_500)
        await asyncio.sleep(0.1)
        return queued, states, a.state, len(a._inbox)
    queued, during, after_state, after_n = run(go())
    assert queued == 1 and during == ("suspended", 0) and after_state == "active" and after_n == 1


def test_protected_content_suspends_and_never_reads():
    async def go():
        a, win, rd, clock, events, persisted = make()
        await a.start()
        clock.now = 5_000
        win.protected = True
        await asyncio.sleep(0.1)
        win.say("Rahul Sharma", "should never be read from protected content", 5_000)
        await asyncio.sleep(0.1)
        return a
    a = run(go())
    assert a.state == "suspended" and len(a._inbox) == 0 and "protected" in a.message.lower()


def test_reader_failure_while_running_ends_analysis_but_keeps_earlier_suggestions():
    async def go():
        a, win, rd, clock, events, persisted = make()
        await a.start()
        await drive(a, win, clock, until_s=150)
        win.fail_next_poll = True
        await asyncio.sleep(0.2)
        return a, persisted
    a, persisted = run(go())
    assert a.state == "failed" and any(r["status"] == "suggested" for r in persisted[-1])


def test_revoke_discards_everything_and_nothing_is_persisted_afterwards():
    async def go():
        a, win, rd, clock, events, persisted = make()
        await a.start()
        await drive(a, win, clock, until_s=150)
        n = len(persisted)
        await a.revoke()
        after_revoke = list(persisted[n:])
        win.say("Rahul Sharma", "words after consent was withdrawn here", clock.now)
        await asyncio.sleep(0.1)
        await a.maybe_evaluate()
        await a.finalize()
        return a, rd, after_revoke, persisted
    a, rd, after_revoke, persisted = run(go())
    assert a.state == "revoked" and rd.closed >= 1 and after_revoke == [[]] and persisted[-1] == []
    assert not a._inbox and not a.engine._names and not a.engine._text and not a.engine._pending and not a.engine._samples


def test_withdrawing_consent_while_an_evaluation_is_running_persists_nothing():
    async def go():
        a, win, rd, clock, events, persisted = make()
        await a.start()
        clock.now = 120_000
        original = a._run_engine

        def slow(batch, now):
            import time
            time.sleep(0.3)
            return original(batch, now)
        a._run_engine = slow  # type: ignore[method-assign]
        task = asyncio.ensure_future(a._evaluate())
        await asyncio.sleep(0.05)
        await a.revoke()
        await task
        return persisted
    persisted = run(go())
    assert persisted == [[]]                                           # only the revoke itself


def test_discard_for_failure_or_shutdown_stops_reading_and_forgets_without_a_final_evaluation():
    async def go():
        a, win, rd, clock, events, persisted = make()
        await a.start()
        await drive(a, win, clock, until_s=60)
        n = len(persisted)
        await a.discard()
        return a, rd, persisted, n
    a, rd, persisted, n = run(go())
    assert rd.closed >= 1 and a._wiped and len(persisted) == n and a.state == "stopped"


def test_inbox_is_bounded():
    async def go():
        a, *_ = make()
        await a.start()
        for i in range(INBOX_MAX + 500):
            a._sink.observe(Observation("Rahul Sharma", "caption", "some caption words go here", 0))
        assert len(a._inbox) == INBOX_MAX and a.dropped == 500
        assert a.state == "failed" and not await a.ready_for_action()
        await asyncio.sleep(0)
        return a
    analysis = run(go())
    assert not analysis._inbox and analysis._wiped and analysis.reader.closed == 1


def test_two_sessions_never_share_evidence():
    async def go():
        a, win_a, *_rest_a = make()
        b, win_b, *_rest_b = make()
        await a.start()
        await b.start()
        a._sink.observe(Observation("Rahul Sharma", "caption", "private words for the first session only", 0))
        return a, b
    a, b = run(go())
    assert len(a._inbox) == 1 and len(b._inbox) == 0 and a.engine is not b.engine


async def test_recreated_card_and_changed_conflict_get_new_revisions(monkeypatch):
    from app.names.engine import Conflict, EvalResult, Held, Suggestion

    a, _, _, _, _, persisted = make()
    card = Suggestion("remote-1", "Priya", "priya", "A", "high", 3, 10, 2, 1, 1, ("text",))
    held = Held("remote-2", "Other", "duplicate_unverified")
    results = iter([EvalResult([card]), EvalResult([card], held=[held]), EvalResult(), EvalResult([card]),
                    EvalResult(conflicts=[Conflict("remote-1", ["Priya", "Asha"])]),
                    EvalResult(conflicts=[Conflict("remote-1", ["Priya", "Ravi"])])])
    monkeypatch.setattr(a.engine, "evaluate", lambda *args: next(results))
    for _ in range(6):
        await a._evaluate()
    assert [rows[0]["evidence"]["revision"] if rows else None for rows in persisted] == [1, None, 3, 4, 5]


async def test_context_change_during_worker_evaluation_cannot_republish_a_card(monkeypatch):
    import threading
    from app.names.engine import Conflict, EvalResult

    a, _, _, _, _, persisted = make()
    started, release = threading.Event(), threading.Event()

    def evaluate(*args):
        started.set()
        assert release.wait(5)
        return EvalResult(conflicts=[Conflict("remote-1", ["Priya", "Ravi"])])

    monkeypatch.setattr(a.engine, "evaluate", evaluate)
    task = asyncio.create_task(a._evaluate())
    assert await asyncio.to_thread(started.wait, 3)
    a.speaker_context_changed()
    release.set()
    await task
    assert persisted == []


async def test_pending_withdrawal_is_published_before_an_action(monkeypatch):
    from app.names.engine import Conflict, EvalResult

    a, _, _, _, _, persisted = make()
    results = iter([EvalResult(conflicts=[Conflict("remote-1", ["Priya", "Ravi"])]), EvalResult()])
    monkeypatch.setattr(a.engine, "evaluate", lambda *args: next(results))
    await a.start()
    await a._evaluate()
    assert persisted[-1]
    a._sink.observe(Observation("Priya", duplicates=2))
    assert await a.ready_for_action()
    assert persisted[-1] == []
    await a.revoke()
    assert not await a.ready_for_action()


async def test_revoke_does_not_wait_for_engine_or_allow_late_publication(monkeypatch):
    import threading
    from app.names.engine import EvalResult

    a, _, rd, _, _, persisted = make()
    entered, release = threading.Event(), threading.Event()

    def busy(*args):
        entered.set()
        assert release.wait(5)
        return EvalResult()

    monkeypatch.setattr(a.engine, "evaluate", busy)
    await a.start()
    task = asyncio.create_task(a._evaluate())
    assert await asyncio.to_thread(entered.wait, 2)
    try:
        async with asyncio.timeout(1):
            await a.revoke()
        assert a.state == "revoked" and rd.closed == 1
    finally:
        release.set()
        await task
    assert persisted == [[]] and not await a.ready_for_action()
