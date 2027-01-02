"""Consent-scoped UIA lifecycle. Platform sources and trusted picker bindings require M0."""
from __future__ import annotations

import asyncio
import re
import time
from typing import Callable

from .reader import Observation, ObservationSink, ReaderCapabilities, ReaderError, ReaderEventKind, WindowRef
from .uia_contract import MAX_ROWS, Evidence, Selection, Snapshot, Worker

DEFAULT_POLL_MS = 200
MAX_CONSECUTIVE_FAILURES = 10
ATTACH_TIMEOUT_S = 4.0
OPERATION_TIMEOUT_S = 1.0
HEARTBEAT_S = 0.5


def extract_hwnd(window_id: str) -> int | None:
    match = re.fullmatch(r"window:([1-9][0-9]{0,9}):[0-9]{1,10}", window_id)
    if match and (value := int(match[1])) <= 0xffffffff:
        return value
    return None


class UIAReader:
    """One selection, one worker at a time. Factories are internal dependencies, never IPC values."""
    def __init__(self, capabilities: ReaderCapabilities, selection: Selection,
                 worker_factory: Callable[[Selection], Worker], *, poll_ms: int = DEFAULT_POLL_MS) -> None:
        self._capabilities = capabilities
        self._selection = selection
        self._factory = worker_factory
        self._interval = max(0.02, poll_ms / 1000)
        self._sink: ObservationSink | None = None
        self._worker: Worker | None = None
        self._task: asyncio.Task | None = None
        self._generation = 0
        self._paused = False
        self._seq = 0
        self._captions: set[Evidence] = set()
        self._beats: dict[str, float] = {}
        self._retiring: set[asyncio.Task] = set()
        self._shutdown_failed = False

    @property
    def capabilities(self) -> ReaderCapabilities:
        return self._capabilities

    def matches(self, window: WindowRef) -> bool:
        return extract_hwnd(window.id) == self._selection.hwnd

    async def open(self, window: WindowRef, sink: ObservationSink) -> None:
        if self._sink is not None:
            raise ReaderError("ALREADY_OPEN", "Reader is already active.")
        if not self.matches(window):
            raise ReaderError("WINDOW_NOT_FOUND", "Choose the meeting window again.")
        self._sink, self._seq = sink, 0
        await self._attach(resuming=False)

    async def _attach(self, *, resuming: bool) -> None:
        generation = self._generation
        try:
            await self._drain()
            if generation != self._generation:
                return
            worker = self._factory(self._selection)
            self._worker = worker
            async with asyncio.timeout(ATTACH_TIMEOUT_S):
                sample = await worker.request(attach=True)
            if generation != self._generation:
                return
            if sample.state != "ready" or sample.rows:
                raise ReaderError("CONTENT_PROTECTED", "The selected window is unavailable.")
            self._paused = False
            self._task = asyncio.create_task(self._poll(worker, generation, resuming))
        except asyncio.CancelledError:
            if generation == self._generation:
                await self.close()
            raise
        except Exception:
            if generation == self._generation:
                await self.close()
            raise ReaderError("WINDOW_NOT_FOUND", "Could not verify the selected window.") from None

    def interrupt(self) -> None:
        """Invalidate delivery and signal the OS before yielding, including while attaching."""
        self._generation += 1
        task, self._task = self._task, None
        worker, self._worker = self._worker, None
        self._captions.clear()
        self._beats.clear()
        if task and task is not asyncio.current_task():
            task.cancel()
        if worker:
            try:
                worker.interrupt()
            except Exception:
                self._shutdown_failed = True
            finally:
                cleanup = asyncio.create_task(self._reap(worker))
                self._retiring.add(cleanup)
                cleanup.add_done_callback(self._retiring.discard)

    async def _reap(self, worker: Worker) -> None:
        try:
            async with asyncio.timeout(1.0):
                await worker.join()
        except Exception:
            self._shutdown_failed = True
            if self._sink:
                self._sink.event("failed", "Could not confirm reader shutdown.")

    async def _drain(self) -> None:
        if self._retiring:
            await asyncio.gather(*(asyncio.shield(task) for task in tuple(self._retiring)))
        if self._shutdown_failed:
            raise ReaderError("READER_SHUTDOWN", "Could not confirm reader shutdown.")

    async def pause(self) -> None:
        if self._sink is not None:
            self._paused = True
            self.interrupt()
            await self._drain()

    async def resume(self) -> None:
        if self._sink is not None and self._paused:
            self._paused = False
            await self._attach(resuming=True)

    async def close(self) -> None:
        self._sink = None
        self._paused = False
        self.interrupt()
        await self._drain()

    async def _poll(self, worker: Worker, generation: int, baseline: bool) -> None:
        failures = 0
        blocked = False
        try:
            while generation == self._generation and self._sink is not None:
                try:
                    async with asyncio.timeout(OPERATION_TIMEOUT_S):
                        sample = await worker.request(attach=False)
                except TimeoutError:
                    self._terminal(generation, "failed", "Meeting window read timed out.")
                    return
                except Exception:
                    sample = Snapshot("error")
                if generation != self._generation:
                    return
                if sample.state == "closed":
                    self._terminal(generation, "window_closed", "The selected window closed.")
                    return
                if sample.state == "overflow" or len(sample.rows) > MAX_ROWS:
                    self._terminal(generation, "overflow", "Evidence limits exceeded.")
                    return
                if sample.state in ("changed", "drift"):
                    self._terminal(generation, "failed", "Window identity or layout changed.")
                    return
                if sample.state == "ready":
                    failures = 0
                    if blocked:
                        self._sink.event("window_restored")
                        blocked = False
                    self._publish(sample.rows, baseline)
                    baseline = False
                else:
                    if sample.state not in ("hidden", "minimized", "inaccessible"):
                        failures += 1
                        if failures >= MAX_CONSECUTIVE_FAILURES:
                            self._terminal(generation, "failed", "Repeated accessibility errors.")
                            return
                    if not blocked:
                        self._sink.event("inaccessible", "The selected meeting window is unavailable.")
                        blocked = baseline = True
                        self._captions.clear()
                if generation == self._generation:
                    await asyncio.sleep(max(self._interval, min(1.0, failures * 0.1)))
        except asyncio.CancelledError:
            self._terminal(generation, "failed", "Meeting reader cancelled.")
            raise
        except Exception:
            self._terminal(generation, "failed", "Meeting reader stopped.")

    def _terminal(self, generation: int, kind: ReaderEventKind, message: str) -> None:
        if generation != self._generation:
            return
        sink, self._sink = self._sink, None
        self.interrupt()
        if sink:
            sink.event(kind, message)

    def _publish(self, rows: tuple[Evidence, ...], baseline: bool) -> None:
        sink, caps = self._sink, self.capabilities
        if not sink:
            return
        now = time.monotonic()
        self._beats = {key: t for key, t in self._beats.items() if now - t < HEARTBEAT_S}
        visible: set[Evidence] = set()
        for row in rows:
            pid = row.participant_id if caps.provides_participant_ids else None
            duplicates = row.duplicates if caps.reports_duplicates else None
            if row.kind == "caption":
                if not caps.provides_text:
                    continue
                key = Evidence(row.kind, row.name, row.text, pid, duplicates, row.is_self)
                repeat = key in self._captions or key in visible
                visible.add(key)
                if baseline or repeat:
                    continue
            else:
                identity = pid or row.name
                if baseline or not caps.provides_speaking_state or identity in self._beats:
                    continue
                self._beats[identity] = now
            self._seq += 1
            sink.observe(Observation(row.name, row.kind, row.text, None, pid, duplicates, row.is_self, self._seq))
        self._captions = visible
