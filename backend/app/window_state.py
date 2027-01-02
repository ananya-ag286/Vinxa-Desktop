"""Narrow Win32 metadata probe for a picker-bound window. No enumeration, titles, pixels or input."""
from __future__ import annotations

import ctypes
import sys
from ctypes import wintypes
from typing import Protocol

from .names.uia_contract import Selection, State


class Metadata(Protocol):
    def owner(self, hwnd: int) -> tuple[int, int] | None: ...
    def minimized(self, hwnd: int) -> bool: ...
    def visible(self, hwnd: int) -> bool: ...


class _User32:
    """Resolve exactly three functions at module load, before worker audit restrictions."""
    def __init__(self) -> None:
        dll = ctypes.WinDLL("user32.dll", winmode=0x800)  # LOAD_LIBRARY_SEARCH_SYSTEM32
        self._owner = dll.GetWindowThreadProcessId
        self._owner.argtypes = [wintypes.HWND, ctypes.POINTER(wintypes.DWORD)]
        self._owner.restype = wintypes.DWORD
        self.minimized = dll.IsIconic
        self.visible = dll.IsWindowVisible
        for flag in (self.minimized, self.visible):
            flag.argtypes = [wintypes.HWND]
            flag.restype = wintypes.BOOL

    def owner(self, hwnd: int) -> tuple[int, int] | None:
        pid = wintypes.DWORD()
        thread = self._owner(hwnd, ctypes.byref(pid))
        return (pid.value, thread) if thread else None


_NATIVE = _User32() if sys.platform == "win32" else None


class SelectedWindow:
    """A future source must also supply live instance and meeting tokens from the bound root."""
    def __init__(self, selected: Selection, metadata: Metadata | None = None) -> None:
        self._selection = selected
        self._metadata = metadata if metadata is not None else _NATIVE

    def state(self) -> State:
        w, api = self._selection, self._metadata
        if api is None:
            return "inaccessible"
        try:
            owner = api.owner(w.hwnd)
            if owner is None:
                return "closed"
            if owner != (w.pid, w.thread_id):
                return "changed"
            if api.minimized(w.hwnd):
                return "minimized"
            return "ready" if api.visible(w.hwnd) else "hidden"
        except OSError:
            return "inaccessible"
