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
ReaderEventKind = Literal["window_closed", "window_changed", "window_restored", "inaccessible", "failed"]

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

    async def open(self, window: WindowRef, sink: ObservationSink) -> None:
        """Start reading `window` only. Raises ReaderError (for example WINDOW_NOT_FOUND, CONTENT_PROTECTED)."""

    async def close(self) -> None:
        """Stop reading and release everything (idempotent)."""


class ReaderRegistry:
    """The readers available in this build. Production starts empty: the feature is reported unavailable, never faked."""

    def __init__(self, readers: list[MeetingReader] | None = None) -> None:
        self._readers = {r.capabilities.reader_id: r for r in (readers or [])}

    def capabilities(self) -> list[ReaderCapabilities]:
        return [r.capabilities for r in self._readers.values()]

    def available(self) -> bool:
        return bool(self._readers)

    def get(self, reader_id: str | None = None) -> MeetingReader | None:
        if reader_id is None:
            return next(iter(self._readers.values()), None)
        return self._readers.get(reader_id)


def valid_window(w: WindowRef) -> bool:
    return bool(WINDOW_ID_RE.match(w.id)) and len(w.title) <= 200
