"""A locally controlled mock meeting window and reader. Used by tests and development only: it is never registered in the
production registry. It lets the reader interface, the consent gating, window closure/switching, protected content and
failure handling be exercised without any real meeting application, screen or window."""
from __future__ import annotations
import asyncio
import itertools
from dataclasses import dataclass, field

from .reader import Observation, ObservationSink, ReaderCapabilities, ReaderError, WindowRef


@dataclass
class MockMeetingWindow:
    """The "application" side: tests drive it (people speak, the window closes, content becomes protected...)."""
    title: str = "Mock Meeting"
    captions: list[Observation] = field(default_factory=list)       # lines shown since the last poll
    open: bool = True
    protected: bool = False
    fail_next_poll: bool = False
    _seq: itertools.count = field(default_factory=lambda: itertools.count(1))

    def say(self, name: str, text: str, t_ms: int | None = None, *, participant_id: str | None = None, duplicates: int | None = 1,
            is_self: bool = False, kind: str = "caption") -> None:
        self.captions.append(Observation(name, kind, text or None, t_ms, participant_id, duplicates, is_self, next(self._seq)))  # type: ignore[arg-type]

    def drain(self) -> list[Observation]:
        out, self.captions = self.captions, []
        return out


class MockReader:
    """A polling reader over a MockMeetingWindow. `events` records what the session told it (for assertions)."""
    capabilities = ReaderCapabilities("mock", "Mock meeting window", "mock", ("test window",), provides_text=True,
                                      provides_participant_ids=True, provides_speaking_state=True, reports_duplicates=True, verified=False)

    def __init__(self, window: MockMeetingWindow, poll_s: float = 0.02, reports_duplicates: bool = True) -> None:
        self.capabilities = ReaderCapabilities("mock", "Mock meeting window", "mock", ("test window",), provides_text=True, provides_participant_ids=True,
                                               provides_speaking_state=True, reports_duplicates=reports_duplicates, verified=False)
        self.window, self.poll_s = window, poll_s
        self.opened_with: WindowRef | None = None
        self.opened = 0
        self.closed = 0
        self._task: asyncio.Task | None = None
        self._sink: ObservationSink | None = None

    async def open(self, window: WindowRef, sink: ObservationSink) -> None:
        if not self.window.open:
            raise ReaderError("WINDOW_NOT_FOUND", "The chosen window is not open.")
        if self.window.protected:
            raise ReaderError("CONTENT_PROTECTED", "The window's content is protected and cannot be read.")
        self.opened_with, self._sink = window, sink
        self.opened += 1
        self._task = asyncio.ensure_future(self._poll())

    async def _poll(self) -> None:
        title_ok, blocked = True, False
        try:
            while True:
                await asyncio.sleep(self.poll_s)
                assert self._sink is not None
                if self.window.fail_next_poll:
                    self.window.fail_next_poll = False
                    self._sink.event("failed", "The reader stopped unexpectedly.")
                    return
                if not self.window.open:
                    self._sink.event("window_closed", "The meeting window was closed.")
                    return
                same = self.opened_with is not None and self.window.title == self.opened_with.title
                if same != title_ok:                      # the user switched this window to something else, or back
                    title_ok = same
                    self._sink.event("window_restored" if same else "window_changed", "")
                if self.window.protected != blocked:
                    blocked = self.window.protected
                    if blocked:
                        self._sink.event("inaccessible", "The window's content is protected.")
                    else:
                        self._sink.event("window_restored", "")
                if blocked or not title_ok:
                    self.window.captions.clear()          # nothing is read from a protected or switched window
                    continue
                for ob in self.window.drain():
                    self._sink.observe(ob)
        except asyncio.CancelledError:
            pass

    def matches(self, window: WindowRef) -> bool:
        return True

    def interrupt(self) -> None:
        if self._task:
            self._task.cancel()
            self._task = None

    async def pause(self) -> None:
        self.interrupt()
        self.window.captions.clear()

    async def resume(self) -> None:
        self.window.captions.clear()
        if self._sink:
            self._task = asyncio.create_task(self._poll())

    async def close(self) -> None:
        self.closed += 1
        if self._task is not None:
            self._task.cancel()
            self._task = None
        self._sink = None
