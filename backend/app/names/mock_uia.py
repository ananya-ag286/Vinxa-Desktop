"""Mock UI Automation reader for testing (Phase 3.3).

Simulates a UIA-based reader without requiring Windows UI Automation libraries or real meeting windows.
Used by tests to verify:
- Reader lifecycle (open, poll, close)
- Window state detection (closed, minimized, inaccessible)
- Drift detection
- Error recovery and failure modes
- Safe defaults (reports_duplicates=False, unknown → withhold)

Not used in production. Real platform readers (Meet, Teams, Zoom) will be separate classes after M0."""
from __future__ import annotations
import asyncio
from dataclasses import dataclass, field
from typing import Any

from .reader import (
    MeetingReader,
    Observation,
    ObservationSink,
    ReaderCapabilities,
    ReaderError,
    WindowRef,
)


@dataclass
class MockUIAElement:
    """Mock UI Automation element for testing."""
    name: str = ""
    value: str = ""
    automation_id: str = ""
    class_name: str = ""
    control_type: str = "50000"  # Generic
    children: list[MockUIAElement] = field(default_factory=list)
    _valid: bool = True

    def is_valid(self) -> bool:
        return self._valid

    def invalidate(self) -> None:
        """Simulate element becoming inaccessible (window closed)."""
        self._valid = False

    def find_all_descendants(self, max_depth: int = 10) -> list[MockUIAElement]:
        """Find all descendants (breadth-first, bounded)."""
        results: list[MockUIAElement] = []
        queue = [(self, 0)]
        while queue and len(results) < 1000:
            elem, depth = queue.pop(0)
            if depth >= max_depth:
                continue
            for child in elem.children:
                results.append(child)
                queue.append((child, depth + 1))
        return results


@dataclass
class MockUIAWindow:
    """Mock meeting window with controllable UIA tree."""
    hwnd: int = 12345
    title: str = "Mock Meeting - Test"
    root: MockUIAElement = field(default_factory=MockUIAElement)
    caption_elements: list[MockUIAElement] = field(default_factory=list)
    participant_elements: list[MockUIAElement] = field(default_factory=list)
    is_open: bool = True
    is_visible: bool = True
    drift_detected: bool = False

    def close(self) -> None:
        """Simulate window being closed."""
        self.is_open = False
        self.root.invalidate()

    def minimize(self) -> None:
        """Simulate window being minimized."""
        self.is_visible = False

    def restore(self) -> None:
        """Simulate window being restored."""
        self.is_visible = True

    def trigger_drift(self) -> None:
        """Simulate app update that breaks selectors."""
        self.drift_detected = True

    def add_caption(self, name: str, text: str, automation_id: str = "", duplicates: int = 1) -> None:
        """Add a caption element to the tree."""
        elem = MockUIAElement(
            name=name,
            value=text,
            automation_id=automation_id or f"caption-{len(self.caption_elements)}",
            control_type="50004",  # Text
        )
        self.caption_elements.append(elem)
        self.root.children.append(elem)

    def add_participant(self, name: str, is_speaking: bool = False, automation_id: str = "", 
                       is_self: bool = False, duplicates: int = 1) -> None:
        """Add a participant/tile element."""
        elem = MockUIAElement(
            name=name,
            value="speaking" if is_speaking else "idle",
            automation_id=automation_id or f"participant-{len(self.participant_elements)}",
            control_type="50020",  # ListItem
        )
        self.participant_elements.append(elem)
        self.root.children.append(elem)


class MockUIAReader(MeetingReader):
    """Mock UIA reader that reads from a MockUIAWindow.
    
    Demonstrates the reader interface and lifecycle without requiring Windows UIA or real meeting apps.
    Tests use this to verify error handling, window state detection, drift detection, etc."""

    def __init__(self, window: MockUIAWindow, poll_ms: int = 50, 
                 reports_duplicates: bool = False) -> None:
        self.window = window
        self.poll_ms = poll_ms
        self.capabilities = ReaderCapabilities(
            reader_id="mock_uia",
            label="Mock UIA Reader",
            kind="mock_uia",
            platforms=("Test Platform",),
            provides_text=True,
            provides_participant_ids=True,
            provides_speaking_state=True,
            reports_duplicates=reports_duplicates,  # Safe default: False (unknown)
            verified=False,
        )
        self._sink: ObservationSink | None = None
        self._running = False
        self._task: asyncio.Task | None = None
        self._seq = 0
        self._last_drift_check = 0.0
        self._drift_check_count = 0
        self.opened_count = 0
        self.closed_count = 0

    async def open(self, window_ref: WindowRef, sink: ObservationSink) -> None:
        """Attach to mock window and start polling."""
        if self._running:
            raise ReaderError("ALREADY_OPEN", "Reader already attached")
        
        if not self.window.is_open:
            raise ReaderError("WINDOW_NOT_FOUND", "Window is not open")
        
        if not self.window.is_visible:
            raise ReaderError("CONTENT_PROTECTED", "Window is not accessible")
        
        self._sink = sink
        self._running = True
        self._seq = 0
        self.opened_count += 1
        self._task = asyncio.create_task(self._poll_loop())

    async def close(self) -> None:
        """Stop polling and cleanup."""
        if not self._running:
            return
        self._running = False
        self.closed_count += 1
        if self._task:
            self._task.cancel()
            try:
                await self._task
            except asyncio.CancelledError:
                pass
        self._sink = None

    async def _poll_loop(self) -> None:
        """Poll loop: check window state, read elements, emit observations."""
        interval = self.poll_ms / 1000.0
        was_visible = True
        
        while self._running:
            try:
                # Check window state
                if not self.window.is_open:
                    if self._sink:
                        self._sink.event("window_closed", "Window was closed")
                    self._running = False
                    break
                
                # Track visibility changes
                if not self.window.is_visible and was_visible:
                    was_visible = False
                    if self._sink:
                        self._sink.event("inaccessible", "Window is minimized or hidden")
                elif self.window.is_visible and not was_visible:
                    was_visible = True
                    if self._sink:
                        self._sink.event("window_restored", "")
                
                # Drift check (every ~30s in real reader, every 5 polls here for testing)
                self._drift_check_count += 1
                if self._drift_check_count >= 5:
                    self._drift_check_count = 0
                    if self.window.drift_detected:
                        if self._sink:
                            self._sink.event("failed", "Selector drift detected")
                        self._running = False
                        break
                
                # Read captions (only if window is accessible)
                if self.window.is_visible and self._sink:
                    for elem in self.window.caption_elements:
                        if elem.is_valid():
                            self._seq += 1
                            # Parse: name from element.name, text from element.value
                            # duplicates: if reader doesn't report, always None
                            duplicates = 1 if self.capabilities.reports_duplicates else None
                            obs = Observation(
                                name=elem.name,
                                kind="caption",
                                text=elem.value,
                                t_ms=None,
                                participant_id=elem.automation_id,
                                duplicates=duplicates,
                                is_self=False,
                                seq=self._seq
                            )
                            self._sink.observe(obs)
                    # Clear processed captions (simulate consumed)
                    self.window.caption_elements.clear()
                    
                    # Read participants (only emit speaking once per poll, not repeatedly)
                    for elem in self.window.participant_elements:
                        if elem.is_valid() and elem.value == "speaking":
                            self._seq += 1
                            duplicates = 1 if self.capabilities.reports_duplicates else None
                            obs = Observation(
                                name=elem.name,
                                kind="speaking",
                                text=None,
                                t_ms=None,
                                participant_id=elem.automation_id,
                                duplicates=duplicates,
                                is_self=False,
                                seq=self._seq
                            )
                            self._sink.observe(obs)
                    # Clear speaking state after reading (heartbeat, not persistent)
                    for elem in self.window.participant_elements:
                        if elem.value == "speaking":
                            elem.value = "idle"
                
                await asyncio.sleep(interval)
                
            except asyncio.CancelledError:
                break
            except Exception as e:
                if self._sink:
                    self._sink.event("failed", f"Poll error: {e}")
                self._running = False
                break
