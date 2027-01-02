"""Meeting-window reader abstraction (Phase 3.1). Platform-specific readers (UI Automation, OCR) plug in here later.

A reader reads ONE window the user chose, only after the user's separate consent, and reports what it sees as
`Observation`s: "this participant name, with this caption text, was shown at this time". It must never return screen pixels,
chat text or anything else. No reader for a real meeting application exists yet; the readers that ship are the empty registry
(production) and the controllable mock in `mock.py` (tests). Selectors for Meet, Zoom or Teams may only be added after the
supervised M0 inspection (docs/BACKEND.md section 10.15).

Observation contract:
- `caption`: a caption line, `name` is the speaker the platform shows, `text` the caption text (may be a growing partial line).
- `speaking`: heartbeat, at most one per 500 ms while the participant is shown as speaking; no text.
- `border`: like `speaking` but derived from a visual highlight (weaker).
- duplicates is 1 only when the reader has seen the participant list and exactly one tile shows the name; 2 or more means a duplicate;
  None means unknown. Unknown is treated as uncertainty by the engine: such a name is withheld or needs an explicit review.
- 	_ms is session time (the same clock as transcript segments). Readers that cannot tell leave it None and the session
  stamps the arrival time.
"""
from __future__ import annotations
import re
from dataclasses import dataclass, field
from typing import Literal, Protocol

ObservationKind = Literal["caption", "speaking", "border"]
ReaderEventKind = Literal["window_closed", "window_changed", "window_restored", "inaccessible", "overflow", "failed"]

MAX_NAME_CHARS = 120
MAX_TEXT_CHARS = 400
WINDOW_ID_RE = re.compile(r"^[A-Za-z0-9:_\-.]{1,120}$")


@dataclass(frozen=True)
class ReaderCapabilities:
    reader_id: str
    label: str
    kind: str                           # "caption_uia" | "ocr" | "mock" ...
    platforms: tuple[str, ...] = ()     # human labels such as "Google Meet in Chrome"
    provides_text: bool = False
    provides_participant_ids: bool = False
    provides_speaking_state: bool = False
    # True only if the reader sees the whole participant list and sets Observation.duplicates for every name. A reader that cannot
    # tell must say so: an unknown duplicate state is NEVER treated as proof that a name is unique.
    reports_duplicates: bool = False
    verified: bool = False              # True only after the supervised platform test passed


@dataclass(frozen=True)
class WindowRef:
    """The one window the user picked. `id` is opaque (for example Electron's `window:123:0`); `title` is shown, never stored."""
    id: str
    title: str = ""


@dataclass
class Observation:
    name: str
    kind: ObservationKind = "caption"
    text: str | None = None
    t_ms: int | None = None
    participant_id: str | None = None   # a stable id for the tile/participant when the application exposes one
    duplicates: int | None = None       # how many tiles currently show this exact name; None = the reader cannot tell (uncertain, not unique)
    is_self: bool = False               # the application marks this as the user's own tile
    seq: int = field(default=0, compare=False)


class ReaderError(Exception):
    def __init__(self, code: str, message: str) -> None:
        super().__init__(message)
        self.code, self.message = code, message


class ObservationSink(Protocol):
    def observe(self, obs: Observation) -> None: ...
    def event(self, kind: ReaderEventKind, message: str = "") -> None: ...


class MeetingReader(Protocol):
    capabilities: ReaderCapabilities

    def matches(self, window: WindowRef) -> bool:
        """Pure comparison with a trusted picker binding. No probing before consent."""

    def interrupt(self) -> None:
        """Synchronously stop issuing reads and signal termination."""

    async def pause(self) -> None: ...
    async def resume(self) -> None: ...

    async def open(self, window: WindowRef, sink: ObservationSink) -> None:
        """Start reading `window` only. Raises ReaderError (for example WINDOW_NOT_FOUND, CONTENT_PROTECTED)."""

    async def close(self) -> None:
        """Stop reading and release everything (idempotent)."""


class ReaderRegistry:
    """The readers available in this build. Production starts empty: the feature is reported unavailable, never faked."""

    def __init__(self, readers: list[MeetingReader] | None = None, *,
                 approvals: tuple[ReaderCapabilities, ...] = ()) -> None:
        # A reader cannot authorize itself. Only the trusted composition root supplies M0 approvals.
        self._readers: dict[str, MeetingReader] = {}
        self._approved = {c.reader_id: c for c in approvals}
        if len(self._approved) != len(approvals):
            raise ValueError("Duplicate reader approval")
        for reader in readers or ():
            caps = reader.capabilities
            if (self._approved.get(caps.reader_id) != caps or caps.verified is not True or caps.kind != "caption_uia" or not caps.reader_id or not caps.platforms
                    or not (caps.provides_text or caps.provides_speaking_state)):
                continue
            if caps.reader_id in self._readers:
                raise ValueError("Duplicate meeting reader ID")
            self._readers[caps.reader_id] = reader

    def capabilities(self) -> list[ReaderCapabilities]:
        return [self._approved[k] for k in sorted(self._readers) if self._readers[k].capabilities == self._approved[k]]

    def available(self) -> bool:
        return bool(self.capabilities())

    def get(self, reader_id: str | None = None) -> MeetingReader | None:
        eligible = [c.reader_id for c in self.capabilities() if reader_id is None or c.reader_id == reader_id]
        return self._readers[eligible[0]] if len(eligible) == 1 else None

    def select(self, window: WindowRef) -> MeetingReader | None:
        if not valid_window(window):
            return None
        try:
            matches = [self._readers[c.reader_id] for c in self.capabilities() if self._readers[c.reader_id].matches(window)]
        except Exception:
            return None
        return matches[0] if len(matches) == 1 else None


def valid_window(w: WindowRef) -> bool:
    return bool(WINDOW_ID_RE.fullmatch(w.id)) and len(w.title) <= 200
