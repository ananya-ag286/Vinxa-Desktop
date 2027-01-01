"""Base Windows UI Automation reader infrastructure (Phase 3.3).

Provides reusable UIA client, element tree navigation, polling loop and error recovery. Platform-specific readers
(Meet, Teams, Zoom) subclass `UIAReader` and provide selectors and interpretation logic. No production selectors
exist yet; they may only be added after the supervised M0 inspection documents the accessibility tree structure
for each platform (docs/BACKEND.md section 10.16, M0_INSPECTION_GUIDE.md).

Design principles:
- Read ONE chosen window only, never enumerate all windows or applications
- Poll at a bounded rate (default 200ms), never block the async event loop
- Bounded inbox (MAX_INBOX), drop old when full
- Fail gracefully: window closed/minimized/inaccessible → event, never crash recording
- Selector drift detection: verify expected elements exist, emit failure if structure changed
- No screenshots, no window contents beyond accessible name/value properties
- No retention of observations beyond the inbox
- Thread-safe: all UIA calls in dedicated executor, never block async loop

Window identification:
- Electron's desktopCapturer returns window IDs like "window:123:0" where 123 is the native HWND
- We extract HWND and use UI Automation's FromHandle to get the root element
- Window existence is re-verified on every poll (handle may become invalid)

Error recovery:
- Window closed/destroyed → emit window_closed event, stop polling
- Window minimized → treat as inaccessible, emit inaccessible event, continue polling (may restore)
- Access denied (protected content) → emit inaccessible, continue polling
- Selector drift (app update) → emit failed, stop polling
- Repeated failures → back off, eventual timeout"""
from __future__ import annotations
import asyncio
import ctypes
import logging
import re
import time
from abc import ABC, abstractmethod
from collections import deque
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
from typing import Any

from .reader import (
    MeetingReader,
    Observation,
    ObservationSink,
    ReaderCapabilities,
    ReaderError,
    ReaderEventKind,
    WindowRef,
)

log = logging.getLogger(__name__)

# Try comtypes first (more stable for UI Automation), pywinauto is fallback
try:
    import comtypes.client  # type: ignore
    from comtypes import COMError  # type: ignore
    UIA_AVAILABLE = True
    UIA_BACKEND = "comtypes"
except ImportError:
    try:
        import pywinauto  # type: ignore
        from pywinauto.findwindows import ElementNotFoundError  # type: ignore
        UIA_AVAILABLE = True
        UIA_BACKEND = "pywinauto"
    except ImportError:
        UIA_AVAILABLE = False
        UIA_BACKEND = "none"

DEFAULT_POLL_MS = 200
MAX_INBOX = 500
DRIFT_CHECK_INTERVAL_S = 30.0
MAX_CONSECUTIVE_FAILURES = 10
WINDOW_ID_PATTERN = re.compile(r"^window:(\d+):\d+$")  # Electron desktopCapturer format


@dataclass
class UIAElement:
    """Thin wrapper around a UI Automation element.
    
    Abstracts comtypes/pywinauto differences. All property access is safe (returns empty string on error).
    Platform-specific readers use this to navigate trees and extract properties."""
    raw: Any
    backend: str

    def is_valid(self) -> bool:
        """Check if element is still accessible (window may have closed)."""
        try:
            if self.backend == "comtypes":
                _ = self.raw.CurrentName  # Access will fail if element destroyed
                return True
            elif self.backend == "pywinauto":
                _ = self.raw.window_text()
                return True
        except Exception:
            return False
        return False

    @property
    def name(self) -> str:
        """Element name (often the visible text or label)."""
        try:
            if self.backend == "comtypes":
                return self.raw.CurrentName or ""
            elif self.backend == "pywinauto":
                return self.raw.window_text() or ""
        except Exception:
            pass
        return ""

    @property
    def value(self) -> str:
        """Element value (for text fields, sliders, etc)."""
        try:
            if self.backend == "comtypes":
                # Try Value pattern
                val_pattern = self.raw.GetCurrentPattern(10002)  # UIA_ValuePatternId
                if val_pattern:
                    return val_pattern.CurrentValue or ""
            elif self.backend == "pywinauto":
                props = self.raw.legacy_properties()
                return props.get("Value", "") or ""
        except Exception:
            pass
        return ""

    @property
    def automation_id(self) -> str:
        """Automation ID (stable identifier for testing/automation)."""
        try:
            if self.backend == "comtypes":
                return self.raw.CurrentAutomationId or ""
            elif self.backend == "pywinauto":
                return self.raw.automation_id() or ""
        except Exception:
            pass
        return ""

    @property
    def class_name(self) -> str:
        """Element class name."""
        try:
            if self.backend == "comtypes":
                return self.raw.CurrentClassName or ""
            elif self.backend == "pywinauto":
                return self.raw.class_name() or ""
        except Exception:
            pass
        return ""

    @property
    def control_type(self) -> str:
        """UI Automation control type (Button, Text, List, etc)."""
        try:
            if self.backend == "comtypes":
                # Control type is an int, map to name
                ct = self.raw.CurrentControlType
                # Common types: 50000=Button, 50004=Text, 50008=Edit, etc
                # Platform readers will use specific types from M0 findings
                return str(ct)
            elif self.backend == "pywinauto":
                return self.raw.element_info.control_type or ""
        except Exception:
            pass
        return ""

    def find_all_descendants(self, max_depth: int = 10) -> list[UIAElement]:
        """Walk tree to find all descendant elements (bounded depth).
        
        Platform-specific readers filter this list using automation IDs, names, etc.
        This is a simple breadth-first walk; platform readers may optimize with targeted queries."""
        results: list[UIAElement] = []
        if not self.is_valid():
            return results
        
        try:
            if self.backend == "comtypes":
                self._walk_comtypes_bfs(self.raw, results, max_depth)
            elif self.backend == "pywinauto":
                # pywinauto has built-in descendants()
                found = self.raw.descendants()
                results = [UIAElement(el, "pywinauto") for el in found[:1000]]  # Bounded
        except Exception as e:
            log.debug(f"find_all_descendants failed: {e}")
        
        return results

    def _walk_comtypes_bfs(self, root: Any, results: list[UIAElement], max_depth: int) -> None:
        """Breadth-first walk of comtypes UIA tree (bounded)."""
        queue: list[tuple[Any, int]] = [(root, 0)]
        visited = 0
        
        while queue and visited < 1000:  # Bounded total elements
            elem, depth = queue.pop(0)
            visited += 1
            
            if depth >= max_depth:
                continue
            
            try:
                # Get TreeWalker to navigate siblings/children
                # This is simplified; proper implementation uses IUIAutomation.ControlViewWalker
                # For now, try GetFirstChild / GetNextSibling
                child = elem.FindFirst(1, None)  # TreeScope_Children
                while child:
                    results.append(UIAElement(child, "comtypes"))
                    queue.append((child, depth + 1))
                    # Next sibling
                    try:
                        child = child.FindNext(None)
                    except Exception:
                        break
            except Exception:
                pass


def extract_hwnd(window_id: str) -> int | None:
    """Extract Windows HWND from Electron's desktopCapturer window ID format.
    
    Format: "window:123:0" where 123 is the HWND (handle to window).
    Returns None if format doesn't match."""
    match = WINDOW_ID_PATTERN.match(window_id)
    if not match:
        return None
    try:
        hwnd = int(match.group(1))
        return hwnd
    except Exception:
        pass
    return None


def is_window_visible(hwnd: int) -> bool:
    """Check if window is visible (not minimized, not hidden)."""
    try:
        return bool(ctypes.windll.user32.IsWindowVisible(hwnd))
    except Exception:
        return False


class UIAReader(ABC, MeetingReader):
    """Base class for UI Automation-based meeting readers.

    Subclasses implement:
    - capabilities: reader metadata (reader_id, platforms, evidence kinds, reports_duplicates)
    - _find_caption_elements(): locate caption lines in the window
    - _find_participant_elements(): locate participant list/tiles
    - _parse_caption(): extract (name, text, duplicates, is_self, participant_id) from caption element
    - _parse_participant(): extract (name, is_speaking, duplicates, is_self, participant_id) from participant element
    - _check_drift(): verify expected elements exist (selector validation)

    The base class handles:
    - Window attachment via UI Automation (HWND extraction, FromHandle)
    - Polling loop (bounded rate, non-blocking, runs in executor)
    - Window state monitoring (closed, minimized, inaccessible)
    - Error recovery (back off on failures, eventual timeout)
    - Drift detection (periodic selector validation)
    - Thread safety (all UIA calls in dedicated executor)
    
    Safe defaults:
    - reports_duplicates=False (reader cannot tell → withhold names)
    - Unknown duplicate state is never treated as proof of uniqueness
    - Window closed/inaccessible → emit event, stop gracefully
    - Selector drift → emit failure, stop (don't guess)"""

    def __init__(self, poll_ms: int = DEFAULT_POLL_MS) -> None:
        if not UIA_AVAILABLE:
            raise RuntimeError(f"UI Automation not available: comtypes and pywinauto both missing")
        self.poll_ms = poll_ms
        self._window: WindowRef | None = None
        self._sink: ObservationSink | None = None
        self._hwnd: int | None = None
        self._root: UIAElement | None = None
        self._running = False
        self._task: asyncio.Task | None = None
        self._executor = ThreadPoolExecutor(max_workers=1, thread_name_prefix="uia-reader")
        self._last_drift_check = 0.0
        self._consecutive_failures = 0
        self._last_window_check = 0.0
        self._is_accessible = True
        self._seq = 0

    @property
    @abstractmethod
    def capabilities(self) -> ReaderCapabilities:
        """Reader metadata. Must include `reports_duplicates` flag (critical for Phase 3.2 safety)."""
        pass

    @abstractmethod
    def _find_caption_elements(self, root: UIAElement) -> list[UIAElement]:
        """Locate caption line elements. Platform-specific selectors from M0 findings."""
        pass

    @abstractmethod
    def _find_participant_elements(self, root: UIAElement) -> list[UIAElement]:
        """Locate participant/tile elements. Platform-specific selectors from M0 findings."""
        pass

    @abstractmethod
    def _parse_caption(self, element: UIAElement) -> tuple[str, str, int | None, bool, str | None] | None:
        """Parse caption element -> (name, text, duplicates, is_self, participant_id). None if unparseable."""
        pass

    @abstractmethod
    def _parse_participant(self, element: UIAElement) -> tuple[str, bool, int | None, bool, str | None] | None:
        """Parse participant element -> (name, is_speaking, duplicates, is_self, participant_id). None if unparseable."""
        pass

    @abstractmethod
    def _check_drift(self, root: UIAElement) -> bool:
        """Verify expected accessibility tree structure. True = OK, False = app updated / selectors broken."""
        pass

    async def open(self, window: WindowRef, sink: ObservationSink) -> None:
        """Attach to the chosen window and start polling."""
        if self._running:
            raise ReaderError("ALREADY_OPEN", "Reader is already attached to a window")
        
        self._window = window
        self._sink = sink
        self._running = True
        self._seq = 0
        self._consecutive_failures = 0

        # Extract HWND and attach
        try:
            self._hwnd = await asyncio.to_thread(extract_hwnd, window.id)
            if self._hwnd is None:
                raise ReaderError("WINDOW_NOT_FOUND", f"Invalid window ID format: {window.id}")
            
            self._root = await asyncio.get_event_loop().run_in_executor(
                self._executor, self._attach_window, self._hwnd
            )
        except ReaderError:
            self._running = False
            raise
        except Exception as e:
            self._running = False
            log.error(f"Failed to attach to window {window.id}: {e}")
            raise ReaderError("WINDOW_NOT_FOUND", f"Could not attach to window: {e}")

        # Start polling loop
        self._task = asyncio.create_task(self._poll_loop())
        log.info(f"{self.capabilities.reader_id} attached to window {window.id} (HWND {self._hwnd})")

    async def close(self) -> None:
        """Stop polling and release resources."""
        if not self._running:
            return
        self._running = False
        if self._task:
            self._task.cancel()
            try:
                await self._task
            except asyncio.CancelledError:
                pass
        self._root = None
        self._window = None
        self._sink = None
        self._hwnd = None
        log.info(f"{self.capabilities.reader_id} closed")

    def _attach_window(self, hwnd: int) -> UIAElement:
        """Attach to window via UI Automation. Runs in executor."""
        if UIA_BACKEND == "comtypes":
            try:
                # Get IUIAutomation instance
                uia = comtypes.client.GetModule("UIAutomationCore.dll")  # type: ignore
                # Create automation object
                automation = comtypes.client.CreateObject("{ff48dba4-60ef-4201-aa87-54103eef594e}",
                                                           interface=uia.IUIAutomation)  # type: ignore
                # Get element from HWND
                element = automation.ElementFromHandle(hwnd)
                if element is None:
                    raise ReaderError("WINDOW_NOT_FOUND", "Window handle not found")
                return UIAElement(element, "comtypes")
            except Exception as e:
                log.error(f"comtypes UIA attachment failed: {e}")
                raise ReaderError("CONTENT_PROTECTED", f"Window is not accessible: {e}")
        
        elif UIA_BACKEND == "pywinauto":
            try:
                from pywinauto import Application  # type: ignore
                app = Application(backend="uia").connect(handle=hwnd)
                window = app.window(handle=hwnd)
                return UIAElement(window, "pywinauto")
            except Exception as e:
                log.error(f"pywinauto UIA attachment failed: {e}")
                raise ReaderError("CONTENT_PROTECTED", f"Window is not accessible: {e}")
        
        else:
            raise ReaderError("NO_UIA", "UI Automation backend not available")

    async def _poll_loop(self) -> None:
        """Main polling loop: check window state, read elements, emit observations."""
        interval = self.poll_ms / 1000.0
        next_poll = time.monotonic()

        while self._running:
            try:
                now = time.monotonic()
                if now >= next_poll:
                    await self._poll_once()
                    next_poll = now + interval
                    
                    # Reset failure counter on success
                    if self._consecutive_failures > 0:
                        self._consecutive_failures = max(0, self._consecutive_failures - 1)
                else:
                    await asyncio.sleep(min(0.05, next_poll - now))
            except asyncio.CancelledError:
                break
            except Exception as e:
                self._consecutive_failures += 1
                log.exception(f"Poll loop error ({self._consecutive_failures}/{MAX_CONSECUTIVE_FAILURES}): {e}")
                
                if self._consecutive_failures >= MAX_CONSECUTIVE_FAILURES:
                    if self._sink:
                        self._sink.event("failed", f"Reader failed after {MAX_CONSECUTIVE_FAILURES} consecutive errors")
                    self._running = False
                    break
                
                # Back off on repeated failures
                await asyncio.sleep(min(5.0, self._consecutive_failures * 0.5))

    async def _poll_once(self) -> None:
        """One poll cycle: check window, read elements, emit observations."""
        if not self._root or not self._sink or self._hwnd is None:
            return

        # Check window state periodically (every ~1s, not every poll)
        now = time.monotonic()
        if now - self._last_window_check >= 1.0:
            self._last_window_check = now
            
            window_exists = await asyncio.get_event_loop().run_in_executor(
                self._executor, lambda: ctypes.windll.user32.IsWindow(self._hwnd)
            )
            if not window_exists:
                self._sink.event("window_closed", "The meeting window was closed")
                self._running = False
                return
            
            is_visible = await asyncio.get_event_loop().run_in_executor(
                self._executor, is_window_visible, self._hwnd
            )
            if not is_visible and self._is_accessible:
                self._is_accessible = False
                self._sink.event("inaccessible", "The window is minimized or hidden")
            elif is_visible and not self._is_accessible:
                self._is_accessible = True
                self._sink.event("window_restored", "")

        # Don't read if window is inaccessible
        if not self._is_accessible:
            return

        # Drift check (periodically verify tree structure)
        if now - self._last_drift_check >= DRIFT_CHECK_INTERVAL_S:
            try:
                drift_ok = await asyncio.get_event_loop().run_in_executor(
                    self._executor, self._check_drift, self._root
                )
                if not drift_ok:
                    log.warning(f"{self.capabilities.reader_id}: selector drift detected")
                    self._sink.event("failed", "Meeting window structure changed (app update?)")
                    self._running = False
                    return
                self._last_drift_check = now
            except Exception as e:
                log.error(f"Drift check failed: {e}")
                self._consecutive_failures += 1

        # Read captions
        if self.capabilities.provides_text:
            try:
                caption_elements = await asyncio.get_event_loop().run_in_executor(
                    self._executor, self._find_caption_elements, self._root
                )
                for el in caption_elements[:50]:  # Bounded per poll
                    parsed = await asyncio.get_event_loop().run_in_executor(
                        self._executor, self._parse_caption, el
                    )
                    if parsed:
                        name, text, duplicates, is_self, participant_id = parsed
                        # Safe default: if reader doesn't report duplicates, always None
                        if not self.capabilities.reports_duplicates:
                            duplicates = None
                        self._seq += 1
                        obs = Observation(name, "caption", text, None, participant_id, duplicates, is_self, self._seq)
                        self._sink.observe(obs)
            except Exception as e:
                log.debug(f"Caption read failed: {e}")
                self._consecutive_failures += 1

        # Read participants (for speaking indicators, duplicate counting)
        if self.capabilities.provides_speaking_state or self.capabilities.reports_duplicates:
            try:
                participant_elements = await asyncio.get_event_loop().run_in_executor(
                    self._executor, self._find_participant_elements, self._root
                )
                for el in participant_elements[:50]:  # Bounded
                    parsed = await asyncio.get_event_loop().run_in_executor(
                        self._executor, self._parse_participant, el
                    )
                    if parsed:
                        name, is_speaking, duplicates, is_self, participant_id = parsed
                        # Safe default
                        if not self.capabilities.reports_duplicates:
                            duplicates = None
                        if is_speaking and self.capabilities.provides_speaking_state:
                            self._seq += 1
                            obs = Observation(name, "speaking", None, None, participant_id, duplicates, is_self, self._seq)
                            self._sink.observe(obs)
            except Exception as e:
                log.debug(f"Participant read failed: {e}")
                self._consecutive_failures += 1


def is_uia_available() -> bool:
    """Check if Windows UI Automation is available on this system."""
    return UIA_AVAILABLE
