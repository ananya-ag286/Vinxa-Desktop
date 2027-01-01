"""Tests for UI Automation reader infrastructure (Phase 3.3).

Tests the M0-independent parts:
- Reader lifecycle (open, poll, close)
- Window state detection (closed, minimized, restored)
- Drift detection
- Error recovery
- Safe defaults (reports_duplicates=False → duplicates=None)
- Window ID extraction (HWND from Electron desktopCapturer format)

Uses MockUIAReader and MockUIAWindow (no real UIA libraries or meeting windows needed).
Platform-specific readers (Meet, Teams, Zoom) will have separate tests after M0."""
from __future__ import annotations
import asyncio
import pytest
from app.names.mock_uia import MockUIAReader, MockUIAWindow
from app.names.reader import WindowRef
from app.names.uia_base import extract_hwnd


class EventSink:
    """Test helper: collects observations and events."""
    def __init__(self) -> None:
        self.observations: list = []
        self.events: list[tuple[str, str]] = []

    def observe(self, obs) -> None:
        self.observations.append(obs)

    def event(self, kind: str, message: str = "") -> None:
        self.events.append((kind, message))


def test_window_id_extraction():
    """Electron desktopCapturer returns window IDs like 'window:12345:0' where 12345 is HWND."""
    # Valid format
    hwnd = extract_hwnd("window:12345:0")
    assert hwnd == 12345
    
    # Invalid formats
    assert extract_hwnd("invalid") is None
    assert extract_hwnd("window:abc:0") is None
    assert extract_hwnd("12345") is None
    assert extract_hwnd("") is None


@pytest.mark.asyncio
async def test_reader_lifecycle():
    """Reader can open, poll, and close."""
    window = MockUIAWindow(title="Test Meeting")
    reader = MockUIAReader(window, poll_ms=20)
    sink = EventSink()
    
    window_ref = WindowRef(id="window:12345:0", title="Test Meeting")
    await reader.open(window_ref, sink)
    
    assert reader.opened_count == 1
    assert reader._running
    
    # Let it poll a few times
    await asyncio.sleep(0.1)
    
    await reader.close()
    assert reader.closed_count == 1
    assert not reader._running


@pytest.mark.asyncio
async def test_window_closed_detection():
    """Reader detects when window is closed and emits window_closed event."""
    window = MockUIAWindow()
    reader = MockUIAReader(window, poll_ms=20)
    sink = EventSink()
    
    await reader.open(WindowRef("window:12345:0", "Test"), sink)
    await asyncio.sleep(0.05)
    
    # Close window
    window.close()
    await asyncio.sleep(0.1)  # Give reader time to detect
    
    events = [kind for kind, _ in sink.events]
    assert "window_closed" in events
    assert not reader._running


@pytest.mark.asyncio
async def test_window_minimized_and_restored():
    """Reader detects minimized window (inaccessible) and restoration."""
    window = MockUIAWindow()
    reader = MockUIAReader(window, poll_ms=20)
    sink = EventSink()
    
    await reader.open(WindowRef("window:12345:0", "Test"), sink)
    await asyncio.sleep(0.05)
    
    # Minimize
    window.minimize()
    await asyncio.sleep(0.1)
    
    events = [kind for kind, _ in sink.events]
    assert "inaccessible" in events
    
    # Restore
    sink.events.clear()
    window.restore()
    await asyncio.sleep(0.1)
    
    events = [kind for kind, _ in sink.events]
    assert "window_restored" in events
    
    await reader.close()


@pytest.mark.asyncio
async def test_drift_detection():
    """Reader detects selector drift (app update) and emits failed event."""
    window = MockUIAWindow()
    reader = MockUIAReader(window, poll_ms=20)
    sink = EventSink()
    
    await reader.open(WindowRef("window:12345:0", "Test"), sink)
    await asyncio.sleep(0.05)
    
    # Trigger drift (app update broke selectors)
    window.trigger_drift()
    await asyncio.sleep(0.3)  # Wait for drift check (every 5 polls in mock)
    
    events = [kind for kind, _ in sink.events]
    assert "failed" in events
    assert any("drift" in msg.lower() for _, msg in sink.events)
    assert not reader._running


@pytest.mark.asyncio
async def test_caption_observations():
    """Reader emits caption observations."""
    window = MockUIAWindow()
    reader = MockUIAReader(window, poll_ms=20)
    sink = EventSink()
    
    await reader.open(WindowRef("window:12345:0", "Test"), sink)
    
    # Add captions
    window.add_caption("Alice", "Hello everyone", automation_id="cap1")
    window.add_caption("Bob", "Hi Alice", automation_id="cap2")
    
    await asyncio.sleep(0.1)
    
    await reader.close()
    
    assert len(sink.observations) == 2
    obs1, obs2 = sink.observations
    assert obs1.name == "Alice"
    assert obs1.text == "Hello everyone"
    assert obs1.kind == "caption"
    assert obs2.name == "Bob"
    assert obs2.text == "Hi Alice"


@pytest.mark.asyncio
async def test_speaking_observations():
    """Reader emits speaking observations from participant elements."""
    window = MockUIAWindow()
    reader = MockUIAReader(window, poll_ms=20)
    sink = EventSink()
    
    await reader.open(WindowRef("window:12345:0", "Test"), sink)
    
    # Add participants
    window.add_participant("Alice", is_speaking=True)
    window.add_participant("Bob", is_speaking=False)
    
    await asyncio.sleep(0.1)
    
    await reader.close()
    
    # Only Alice should emit speaking
    speaking_obs = [o for o in sink.observations if o.kind == "speaking"]
    assert len(speaking_obs) == 1
    assert speaking_obs[0].name == "Alice"


@pytest.mark.asyncio
async def test_safe_default_duplicates_none():
    """Reader with reports_duplicates=False always emits duplicates=None (safe default)."""
    window = MockUIAWindow()
    reader = MockUIAReader(window, poll_ms=20, reports_duplicates=False)  # Cannot tell
    sink = EventSink()
    
    await reader.open(WindowRef("window:12345:0", "Test"), sink)
    
    window.add_caption("Alice", "Test caption", duplicates=1)  # Element shows 1
    await asyncio.sleep(0.1)
    
    await reader.close()
    
    # Even though element showed duplicates=1, reader capability says it can't tell
    # So observation must have duplicates=None (unknown → withhold in engine)
    assert len(sink.observations) == 1
    assert sink.observations[0].duplicates is None


@pytest.mark.asyncio
async def test_reports_duplicates_true():
    """Reader with reports_duplicates=True reports actual duplicate count."""
    window = MockUIAWindow()
    reader = MockUIAReader(window, poll_ms=20, reports_duplicates=True)
    sink = EventSink()
    
    await reader.open(WindowRef("window:12345:0", "Test"), sink)
    
    window.add_caption("Alice", "Test", duplicates=1)
    await asyncio.sleep(0.1)
    
    await reader.close()
    
    # Reader claims it can report duplicates, so it passes through
    assert len(sink.observations) == 1
    assert sink.observations[0].duplicates == 1


@pytest.mark.asyncio
async def test_cannot_open_twice():
    """Reader refuses to open if already attached."""
    from app.names.reader import ReaderError
    window = MockUIAWindow()
    reader = MockUIAReader(window, poll_ms=20)
    sink = EventSink()
    
    await reader.open(WindowRef("window:12345:0", "Test"), sink)
    
    with pytest.raises(ReaderError) as exc:
        await reader.open(WindowRef("window:12345:0", "Test"), sink)
    assert exc.value.code == "ALREADY_OPEN"
    
    await reader.close()


@pytest.mark.asyncio
async def test_cannot_open_closed_window():
    """Reader refuses to open if window is not accessible."""
    from app.names.reader import ReaderError
    window = MockUIAWindow()
    window.close()
    reader = MockUIAReader(window, poll_ms=20)
    sink = EventSink()
    
    with pytest.raises(ReaderError) as exc:
        await reader.open(WindowRef("window:12345:0", "Test"), sink)
    assert exc.value.code == "WINDOW_NOT_FOUND"


@pytest.mark.asyncio
async def test_cannot_open_minimized_window():
    """Reader refuses to open if window is minimized (not visible)."""
    from app.names.reader import ReaderError
    window = MockUIAWindow()
    window.minimize()
    reader = MockUIAReader(window, poll_ms=20)
    sink = EventSink()
    
    with pytest.raises(ReaderError) as exc:
        await reader.open(WindowRef("window:12345:0", "Test"), sink)
    assert exc.value.code == "CONTENT_PROTECTED"


@pytest.mark.asyncio
async def test_close_is_idempotent():
    """Calling close() multiple times is safe."""
    window = MockUIAWindow()
    reader = MockUIAReader(window, poll_ms=20)
    sink = EventSink()
    
    await reader.open(WindowRef("window:12345:0", "Test"), sink)
    await reader.close()
    await reader.close()  # Second close should not error
    assert reader.closed_count == 1  # Only counted once


@pytest.mark.asyncio
async def test_no_observations_when_minimized():
    """Reader does not emit observations when window is minimized."""
    window = MockUIAWindow()
    reader = MockUIAReader(window, poll_ms=20)
    sink = EventSink()
    
    await reader.open(WindowRef("window:12345:0", "Test"), sink)
    window.minimize()
    await asyncio.sleep(0.05)
    
    # Add captions while minimized
    window.add_caption("Alice", "Should not be read")
    await asyncio.sleep(0.1)
    
    await reader.close()
    
    # No caption observations (window was inaccessible)
    assert len(sink.observations) == 0
    # But we got the inaccessible event
    assert any(kind == "inaccessible" for kind, _ in sink.events)
