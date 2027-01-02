"""Synthetic only. No real metadata functions, meeting windows, network requests or screen access."""
from __future__ import annotations

import asyncio
import socket
import time
from dataclasses import replace

import pytest

from app.names import uia_base
from app.names.reader import ReaderCapabilities, ReaderError, ReaderRegistry, WindowRef
from app.names.uia_base import UIAReader, extract_hwnd
from app.names.uia_contract import Evidence, Selection, Snapshot, inspect_selected, MAX_NODES
from app.uia_worker import ProcessWorker
from app.window_state import SelectedWindow
from tests.test_uia_reader import EventSink

BOUND = Selection(37, 8, 9, "root-1", "meeting-1")
WINDOW = WindowRef("window:37:0")
CAPS = ReaderCapabilities("test", "Fixture", "caption_uia", ("synthetic",), True, True, True, False, True)
LINE = Evidence("caption", "Asha", "hello", "p1", 1)


class FakeMetadata:
    def __init__(self, state="ready"):
        self.state = state

    def owner(self, hwnd):
        assert hwnd == BOUND.hwnd
        if self.state == "inaccessible":
            raise OSError("sensitive")
        if self.state == "closed":
            return None
        return (7, 9) if self.state == "changed" else (8, 9)

    def minimized(self, hwnd):
        return self.state == "minimized"

    def visible(self, hwnd):
        return self.state != "hidden"


class Tree:
    def __init__(self, selection):
        self.selection = selection
        self.reads = 0

    def probe(self):
        return "ready", self.selection

    def layout_valid(self):
        return True

    def children(self, parent):
        return iter([1]) if parent is None else iter(())

    def project(self, node):
        self.reads += 1
        return LINE


class BlockedRead(Tree):
    def project(self, node):
        time.sleep(60)
        return LINE


class BlockedAttach(Tree):
    def probe(self):
        time.sleep(60)
        return super().probe()


class Restricted(Tree):
    def project(self, node):
        # The blocked socket constructor makes no connection. No file is opened.
        try:
            socket.socket()
        except PermissionError:
            try:
                open("unrelated-synthetic-placeholder", "rb")
            except PermissionError:
                return LINE
        raise AssertionError("audit boundary missing")


def worker(source):
    return ProcessWorker(BOUND, source, FakeMetadata())


def inspect(tree, state="ready"):
    guard = SelectedWindow(BOUND, FakeMetadata(state))
    return inspect_selected(tree, BOUND, attach=False, metadata=guard.state)


@pytest.mark.parametrize("state", ["closed", "hidden", "minimized", "inaccessible", "changed"])
def test_native_gate_prevents_content_access(state):
    tree = Tree(BOUND)
    assert inspect(tree, state) == Snapshot(state)
    assert tree.reads == 0


def test_instance_and_meeting_must_match_before_and_after_read():
    for key in ("instance", "meeting"):
        tree = Tree(replace(BOUND, **{key: "different"}))
        assert inspect(tree) == Snapshot("changed") and not tree.reads

    class Reused(Tree):
        def project(self, node):
            self.selection = replace(BOUND, instance="replacement")
            return LINE

    assert inspect(Reused(BOUND)) == Snapshot("changed")
    tree = Tree(BOUND)
    tree.layout_valid = lambda: False
    assert inspect(tree) == Snapshot("drift") and not tree.reads


def test_depth_node_and_output_overflow_discard_partial_results():
    tree = Tree(BOUND)
    tree.children = lambda _: iter([1])  # cycle
    assert inspect(tree) == Snapshot("overflow") and tree.reads == 10
    tree = Tree(BOUND)
    tree.children = lambda p: iter(range(1000000)) if p is None else iter(())
    assert inspect(tree) == Snapshot("overflow") and tree.reads == 101
    tree.project = lambda node: None
    assert inspect(tree) == Snapshot("overflow")
    assert MAX_NODES == 1000


class Scripted:
    def __init__(self, *samples):
        self.samples = list(samples)
        self.calls = self.kills = self.joins = 0
        self.release = asyncio.Event()

    async def request(self, *, attach):
        if attach:
            return Snapshot("ready")
        self.calls += 1
        if not self.samples:
            await self.release.wait()
            return Snapshot("closed")
        item = self.samples.pop(0)
        if isinstance(item, Exception):
            raise item
        return item

    def interrupt(self):
        self.kills += 1

    async def join(self):
        self.joins += 1


def base(fake, caps=CAPS):
    return UIAReader(caps, BOUND, lambda _: fake, poll_ms=20)


async def until(predicate, timeout=3):
    async with asyncio.timeout(timeout):
        while not predicate():
            await asyncio.sleep(0.01)


def test_registry_is_verified_unambiguous_and_selection_bound():
    first = base(Scripted())
    other = UIAReader(replace(CAPS, reader_id="other"), replace(BOUND, hwnd=38), lambda _: Scripted())
    for invalid in (replace(CAPS, verified=False), replace(CAPS, kind="mock"), replace(CAPS, platforms=())):
        assert not ReaderRegistry([base(Scripted(), invalid)], approvals=(invalid,)).available()
    assert not ReaderRegistry([first]).available()
    assert not ReaderRegistry([first], approvals=(replace(CAPS, reports_duplicates=True),)).available()
    for order in ([first, other], [other, first]):
        registry = ReaderRegistry(order, approvals=(CAPS, other.capabilities))
        assert registry.get() is None and registry.get("test") is first
        assert registry.select(WINDOW) is first
        assert registry.select(WindowRef("window:99:0")) is None
    conflict = base(Scripted(), replace(CAPS, reader_id="conflict"))
    assert ReaderRegistry([first, conflict], approvals=(CAPS, conflict.capabilities)).select(WINDOW) is None
    with pytest.raises(ValueError):
        ReaderRegistry([first, first], approvals=(CAPS,))
    first._capabilities = replace(CAPS, reports_duplicates=True)  # simulate a changed approval
    assert registry.select(WINDOW) is None
    for bad in ("window:0:0", "window:4294967296:0", "window:37:0\n", "screen:37:0"):
        assert extract_hwnd(bad) is None


async def test_base_dedup_heartbeat_and_capability_limits():
    speaking = Evidence("speaking", "Asha", participant_id="p1", duplicates=1)
    sample = Snapshot("ready", (LINE, LINE, speaking, speaking))
    fake = Scripted(*([sample] * 30), Snapshot("ready", (replace(LINE, text="hello everyone"),)))
    sink, reader = EventSink(), base(fake)
    await reader.open(WINDOW, sink)
    await until(lambda: fake.calls == 32)
    await reader.close()
    assert [x.text for x in sink.observations if x.kind == "caption"] == ["hello", "hello everyone"]
    assert 2 <= sum(x.kind == "speaking" for x in sink.observations) <= 3
    assert all(x.duplicates is None for x in sink.observations)
    assert fake.kills == fake.joins == 1


@pytest.mark.parametrize("terminal", ["closed", "changed", "drift", "overflow"])
async def test_base_restoration_terminal_and_idempotent_cleanup(terminal):
    fake = Scripted(Snapshot("minimized"), Snapshot("hidden"), Snapshot("inaccessible"),
                    Snapshot("ready", (LINE,)), Snapshot("ready", (replace(LINE, text="new"),)), Snapshot(terminal))
    sink, reader = EventSink(), base(fake)
    await reader.open(WINDOW, sink)
    await until(lambda: fake.joins)
    await reader.close()
    await reader.close()
    assert [x.text for x in sink.observations] == ["new"]
    expected = {"closed": "window_closed", "overflow": "overflow"}.get(terminal, "failed")
    assert [e for e, _ in sink.events] == ["inaccessible", "window_restored", expected]
    assert fake.kills == fake.joins == 1


async def test_failures_reset_only_on_success_and_are_sanitized(monkeypatch, caplog):
    monkeypatch.setattr(uia_base, "MAX_CONSECUTIVE_FAILURES", 2)
    error = RuntimeError("private-caption-marker")
    fake = Scripted(error, Snapshot("ready"), error, Snapshot("error"), Snapshot("ready", (LINE,)))
    sink, reader = EventSink(), base(fake)
    await reader.open(WINDOW, sink)
    await until(lambda: fake.joins)
    assert fake.calls == 4 and sink.events[-1][0] == "failed" and not sink.observations
    assert "private-caption-marker" not in str(sink.events) + caplog.text


async def test_wrong_binding_and_attachment_deadline_kill_worker(monkeypatch):
    process = worker(BlockedAttach)
    reader = base(process)
    with pytest.raises(ReaderError):
        await reader.open(WindowRef("window:38:0"), EventSink())
    assert not process.alive
    monkeypatch.setattr(uia_base, "ATTACH_TIMEOUT_S", 0.5)
    with pytest.raises(ReaderError):
        await reader.open(WINDOW, EventSink())
    assert not process.alive


async def test_read_timeout_kills_process(monkeypatch):
    process = worker(BlockedRead)
    sink, reader = EventSink(), base(process)
    monkeypatch.setattr(uia_base, "OPERATION_TIMEOUT_S", 0.3)
    await reader.open(WINDOW, sink)
    assert process.alive
    await until(lambda: not process.alive)
    await reader.close()
    assert sink.events[-1][0] == "failed" and not sink.observations


async def test_spawned_adapter_cannot_open_files_or_sockets():
    process = worker(Restricted)
    sink, reader = EventSink(), base(process)
    try:
        await reader.open(WINDOW, sink)
        await until(lambda: sink.observations)
        assert sink.observations[0].text == LINE.text
    finally:
        await reader.close()
    assert not process.alive


async def test_pause_resume_and_revoke_kill_even_blocked_reads():
    from tests.test_names_session import make

    processes = [worker(BlockedRead), worker(BlockedRead)]
    remaining = iter(processes)
    reader = UIAReader(CAPS, BOUND, lambda _: next(remaining))
    analysis, *_, persisted = make(reader=reader)
    analysis.window = WINDOW
    assert await analysis.start()
    await asyncio.sleep(0.1)
    await analysis.pause()
    assert not processes[0].alive and not analysis.status()["reading"]
    await analysis.resume()
    assert processes[1].alive
    await asyncio.sleep(0.1)
    await analysis.revoke()
    assert all(not p.alive for p in processes)
    assert analysis.state == "revoked" and persisted == [[]]
    await analysis.resume()
    assert not analysis.status()["reading"]


async def test_pause_suppresses_visible_backlog_and_revalidates_on_resume():
    first = Scripted(Snapshot("ready", (LINE,)))
    next_worker = Scripted(Snapshot("ready", (LINE,)), Snapshot("ready", (LINE,)),
                           Snapshot("ready", (replace(LINE, text="new"),)))
    workers = iter([first, next_worker])
    reader = UIAReader(CAPS, BOUND, lambda _: next(workers), poll_ms=20)
    sink = EventSink()
    await reader.open(WINDOW, sink)
    await until(lambda: len(sink.observations) == 1)
    await reader.pause()
    assert first.kills == first.joins == 1
    await reader.resume()
    await until(lambda: next_worker.calls >= 4)
    await reader.close()
    assert [r.text for r in sink.observations] == ["hello", "new"]


async def test_changed_instance_during_pause_prevents_resume():
    class Replacement(Scripted):
        async def request(self, *, attach):
            assert attach
            return Snapshot("changed")

    old, new = Scripted(), Replacement()
    workers = iter([old, new])
    reader = UIAReader(CAPS, BOUND, lambda _: next(workers))
    await reader.open(WINDOW, EventSink())
    await reader.pause()
    with pytest.raises(ReaderError):
        await reader.resume()
    assert new.kills == new.joins == 1


async def test_cancel_during_attachment_reaps_the_native_worker():
    process = worker(BlockedAttach)
    reader = base(process)
    opening = asyncio.create_task(reader.open(WINDOW, EventSink()))
    await until(lambda: process.alive)
    opening.cancel()
    with pytest.raises(asyncio.CancelledError):
        await opening
    await reader.close()
    assert not process.alive


async def test_unconfirmed_shutdown_is_visible_and_reader_cannot_restart():
    class Unconfirmed(Scripted):
        async def join(self):
            raise OSError("secret caption")

    reader = base(Unconfirmed())
    await reader.open(WINDOW, EventSink())
    with pytest.raises(ReaderError, match="shutdown"):
        await reader.close()
    with pytest.raises(ReaderError):
        await reader.open(WINDOW, EventSink())


async def test_supported_metadata_and_unapproved_fields():
    sample = Snapshot("ready", (LINE, Evidence("speaking", "Asha", participant_id="p1", duplicates=1)))
    fake = Scripted(sample)
    caps = replace(CAPS, reports_duplicates=True, provides_participant_ids=False, provides_speaking_state=False)
    reader, sink = base(fake, caps), EventSink()
    await reader.open(WINDOW, sink)
    await until(lambda: fake.calls == 2)
    await reader.close()
    assert len(sink.observations) == 1
    row = sink.observations[0]
    assert row.duplicates == 1 and row.participant_id is None


def test_names_import_boundary_and_fixed_native_functions():
    import ast
    from pathlib import Path

    app = Path(__file__).resolve().parents[1] / "app"
    allowed = {"__future__", "asyncio", "bisect", "collections", "dataclasses", "itertools", "logging",
               "re", "threading", "time", "typing", "unicodedata"}
    for module in (app / "names").glob("*.py"):
        for node in ast.walk(ast.parse(module.read_text(encoding="utf8"))):
            if isinstance(node, ast.Import):
                assert all(alias.name in allowed for alias in node.names)
            if isinstance(node, ast.ImportFrom):
                if node.level:
                    assert node.level == 1 and node.module in {"engine", "normalize", "reader", "uia_contract"}
                else:
                    assert node.module in allowed
            if isinstance(node, ast.Call) and isinstance(node.func, ast.Name):
                assert node.func.id not in {"open", "exec", "eval", "__import__", "compile"}
    native = ast.parse((app / "window_state.py").read_text(encoding="utf8"))
    functions = {n.attr for n in ast.walk(native) if isinstance(n, ast.Attribute)
                 and isinstance(n.value, ast.Name) and n.value.id == "dll"}
    assert functions == {"GetWindowThreadProcessId", "IsIconic", "IsWindowVisible"}
