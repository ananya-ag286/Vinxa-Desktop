"""Selector-free worker contract. No native handles or UIA objects leave the worker."""
from __future__ import annotations

from dataclasses import dataclass
from typing import Callable, Iterable, Literal, Protocol

from .reader import MAX_NAME_CHARS, MAX_TEXT_CHARS

MAX_NODES = 1000
MAX_DEPTH = 10
MAX_ROWS = 100
State = Literal["ready", "closed", "changed", "hidden", "minimized", "inaccessible", "drift", "error", "overflow"]


@dataclass(frozen=True)
class Selection:
    """Trusted picker binding. Instance and meeting tokens must survive re-probing, not tab or HWND reuse."""
    hwnd: int
    pid: int
    thread_id: int
    instance: str
    meeting: str

    def __post_init__(self) -> None:
        if (any(type(n) is not int or not 0 < n <= 0xffffffff for n in (self.hwnd, self.pid, self.thread_id))
                or any(not isinstance(x, str) or not x.strip() or len(x) > 200 for x in (self.instance, self.meeting))):
            raise ValueError("Incomplete window identity")


@dataclass(frozen=True)
class Evidence:
    kind: Literal["caption", "speaking"]
    name: str
    text: str | None = None
    participant_id: str | None = None
    duplicates: int | None = None
    is_self: bool = False

    def __post_init__(self) -> None:
        if (not isinstance(self.name, str) or not self.name.strip() or len(self.name) > MAX_NAME_CHARS
                or self.kind not in ("caption", "speaking") or type(self.is_self) is not bool
                or (self.kind == "speaking" and self.text is not None)
                or (self.kind == "caption" and (not isinstance(self.text, str) or not self.text.strip()
                                                or len(self.text) > MAX_TEXT_CHARS))
                or (self.participant_id is not None and (not isinstance(self.participant_id, str)
                                                         or not 0 < len(self.participant_id) <= 128))
                or (self.duplicates is not None and (type(self.duplicates) is not int or self.duplicates < 1))):
            raise ValueError("Invalid meeting evidence")


@dataclass(frozen=True)
class Snapshot:
    state: State
    rows: tuple[Evidence, ...] = ()


class Source(Protocol):
    """Trusted, worker-local adapter. Only traverse the verified meeting evidence subtree, lazily."""
    def probe(self) -> tuple[State, Selection | None]: ...
    def layout_valid(self) -> bool: ...
    def children(self, parent: object | None) -> Iterable[object]: ...
    def project(self, node: object) -> Evidence | None: ...


def inspect_selected(source: Source, expected: Selection, *, attach: bool, metadata: Callable[[], State]) -> Snapshot:
    """A partial traversal must never assert uniqueness. Discard the whole batch on drift or overflow."""
    def check() -> State:
        native = metadata()
        if native != "ready":
            return native
        state, current = source.probe()
        if state == "closed":
            return state
        if current != expected:
            return "changed"
        return state

    state = check()
    if state != "ready" or attach:
        return Snapshot(state)
    if not source.layout_valid():
        return Snapshot("drift")
    rows: list[Evidence] = []
    # DFS keeps at most MAX_DEPTH lazy iterators, including for wide or cyclic trees.
    state = check()
    if state != "ready":
        return Snapshot(state)
    stack = [iter(source.children(None))]
    visited = 0
    while stack:
        state = check()
        if state != "ready":
            return Snapshot(state)
        try:
            node = next(stack[-1])
        except StopIteration:
            stack.pop()
            continue
        visited += 1
        if visited > MAX_NODES or len(stack) > MAX_DEPTH:
            return Snapshot("overflow")
        state = check()
        if state != "ready":
            return Snapshot(state)
        row = source.project(node)
        if row is not None:
            if len(rows) >= MAX_ROWS:
                return Snapshot("overflow")
            rows.append(row)
        state = check()
        if state != "ready":
            return Snapshot(state)
        stack.append(iter(source.children(node)))
    state = check()
    return Snapshot(state, tuple(rows) if state == "ready" else ())


class Worker(Protocol):
    """One disposable process for one selection. interrupt must signal termination before returning."""
    async def request(self, *, attach: bool) -> Snapshot: ...
    def interrupt(self) -> None: ...
    async def join(self) -> None: ...
