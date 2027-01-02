"""One local PowerShell UIA process per authorized inspection interval. Windows only."""
from __future__ import annotations

import ctypes
import json
import msvcrt
import os
import queue
import subprocess
import sys
import threading
import time
from ctypes import wintypes as w
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "backend"))
from app.names.uia_contract import Selection
from app.window_state import SelectedWindow


class Stop(Exception):
    """Only fixed reason codes may be displayed or persisted."""


class Finish(Exception):
    pass


class Pause(Exception):
    pass


def controls() -> None:
    if msvcrt.kbhit():
        key = msvcrt.getwch().lower()
        if key == "p":
            raise Pause
        if key in ("s", "\x1b", "\x03"):
            raise Finish


class Picker:
    """No desktop enumeration. Hit-test only the physical point chosen after consent."""
    def __init__(self) -> None:
        self.api = ctypes.WinDLL("user32.dll", winmode=0x800)
        self.kernel = ctypes.WinDLL("kernel32.dll", winmode=0x800)
        self.api.SetProcessDpiAwarenessContext.argtypes = [w.HANDLE]
        if not self.api.SetProcessDpiAwarenessContext(-4):
            raise Stop
        self.api.GetCursorPos.argtypes = [ctypes.POINTER(w.POINT)]
        self.api.WindowFromPoint.argtypes = [w.POINT]
        self.api.WindowFromPoint.restype = w.HWND
        self.api.GetAncestor.argtypes = [w.HWND, w.UINT]
        self.api.GetAncestor.restype = w.HWND
        self.api.GetWindowThreadProcessId.argtypes = [w.HWND, ctypes.POINTER(w.DWORD)]
        self.api.GetWindowThreadProcessId.restype = w.DWORD
        self.kernel.OpenProcess.argtypes = [w.DWORD, w.BOOL, w.DWORD]
        self.kernel.OpenProcess.restype = w.HANDLE
        self.kernel.QueryFullProcessImageNameW.argtypes = [w.HANDLE, w.DWORD, w.LPWSTR, ctypes.POINTER(w.DWORD)]
        self.kernel.CloseHandle.argtypes = [w.HANDLE]

    def point(self) -> tuple[int, int]:
        point = w.POINT()
        if not self.api.GetCursorPos(ctypes.byref(point)):
            raise Stop
        return point.x, point.y

    def at(self, point: tuple[int, int]) -> int:
        child = self.api.WindowFromPoint(w.POINT(*point))
        if not child or not (root := self.api.GetAncestor(child, 2)):
            raise Stop
        return root

    def pick(self, point: tuple[int, int]) -> tuple[Selection, str]:
        hwnd = self.at(point)
        pid = w.DWORD()
        thread = self.api.GetWindowThreadProcessId(hwnd, ctypes.byref(pid))
        if not thread or not pid.value:
            raise Stop
        handle = self.kernel.OpenProcess(0x1000, False, pid.value)
        if not handle:
            raise Stop
        try:
            size = w.DWORD(32768)
            buf = ctypes.create_unicode_buffer(size.value)
            if not self.kernel.QueryFullProcessImageNameW(handle, 0, buf, ctypes.byref(size)):
                raise Stop
            app = {"chrome.exe": "Chrome", "msedge.exe": "Edge", "ms-teams.exe": "Teams",
                   "zoom.exe": "Zoom"}.get(Path(buf.value).name.lower())
            if app is None:
                raise Stop
        finally:
            self.kernel.CloseHandle(handle)
        # Only native metadata is used here. The worker binds the actual UIA tokens separately.
        return Selection(hwnd, pid.value, thread, "pending-root", "pending-context"), app


class Probe:
    def __init__(self, synthetic: bool = False) -> None:
        script = Path(__file__).with_name("probe.ps1").read_text(encoding="ascii")
        if synthetic:
            script = Path(__file__).with_name("fixture.ps1").read_text(encoding="ascii") + "\n" + script
        exe = Path(os.environ["SystemRoot"]) / "System32/WindowsPowerShell/v1.0/powershell.exe"
        # Fixed local command. All runtime values are JSON on stdin, never script text.
        command = "$synthetic=$" + ("true" if synthetic else "false") + "\n" + script
        env = {k: os.environ[k] for k in ("SystemRoot", "WINDIR", "TEMP", "TMP", "LOCALAPPDATA")
               if k in os.environ}
        self.process = subprocess.Popen([str(exe), "-NoLogo", "-NoProfile", "-NonInteractive", "-Command", command],
                                        stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
                                        creationflags=subprocess.CREATE_NO_WINDOW, env=env)
        self._answers: queue.Queue[bytes] = queue.Queue(2)
        self.synthetic = synthetic
        self._thread = threading.Thread(target=self._receive, daemon=True)
        self._thread.start()
        try:
            if self._wait(8) != b"READY":
                raise Stop
        except BaseException:
            self.close()
            raise

    def _receive(self) -> None:
        assert self.process.stdout
        for line in iter(lambda: self.process.stdout.readline(4096), b""):
            self._answers.put(line.strip())

    def _wait(self, seconds: float) -> bytes:
        deadline = time.monotonic() + seconds
        while time.monotonic() < deadline:
            if not self.synthetic:
                controls()
            try:
                return self._answers.get(timeout=0.04)
            except queue.Empty:
                if self.process.poll() is not None:
                    break
        raise Stop("deadline")

    def request(self, kind: str, **fields) -> dict:
        try:
            assert self.process.stdin
            self.process.stdin.write(json.dumps({"kind": kind, **fields}).encode("ascii") + b"\n")
            self.process.stdin.flush()
            line = self._wait(4 if kind == "bind" else 2)
            if line.startswith(b"STOP:"):
                raise Stop(line[5:].decode("ascii"))
            reply = json.loads(line)
            if not isinstance(reply, dict):
                raise Stop
            return reply
        except BaseException:
            self.close()
            raise

    def close(self) -> None:
        if self.process.poll() is None:
            self.process.kill()
        try:
            self.process.wait(timeout=2)
        except subprocess.TimeoutExpired:
            print("Worker exit unconfirmed. End the inspection process in Task Manager.")
            raise Stop("shutdown") from None
        self._thread.join(timeout=0.5)
        for stream in (self.process.stdin, self.process.stdout):
            if stream:
                stream.close()
