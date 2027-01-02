"""Process boundary for trusted window adapters. No platform adapter is registered in this build."""
from __future__ import annotations

import asyncio
import json
import multiprocessing as mp
import os
import sys
from dataclasses import asdict
from multiprocessing.connection import Connection
from typing import Callable

from .window_state import Metadata, SelectedWindow
from .names.uia_contract import MAX_ROWS, Evidence, Selection, Snapshot, Source, inspect_selected

MAX_MESSAGE = 512 * 1024
Factory = Callable[[Selection], Source]


def _restrict(event: str, args: tuple) -> None:
    # Defence in depth for reviewed Python adapters, not a sandbox for malicious native code.
    if event.startswith(("socket.", "subprocess.", "os.exec", "os.spawn", "os.startfile", "winreg.")) or event in {
        "open", "os.system", "os.listdir", "os.scandir", "os.remove", "os.rename", "os.putenv", "os.fork",
        "ctypes.dlopen", "ctypes.dlsym",
    }:
        raise PermissionError("Operation outside reader scope")


def _serve(pipe: Connection, selection: Selection, factory: Factory, metadata: Metadata | None = None) -> None:
    # Spawn imports reviewed modules before this point. Do not inherit provider settings into adapter code.
    os.environ.clear()
    sys.stdout = sys.stderr = None
    sys.addaudithook(_restrict)
    try:
        guard = SelectedWindow(selection, metadata)
        source = factory(selection)  # constructor must not read content
        while True:
            command = pipe.recv_bytes(1)
            if command not in (b"A", b"P"):
                return
            try:
                sample = inspect_selected(source, selection, attach=command == b"A", metadata=guard.state)
                data = json.dumps(asdict(sample), ensure_ascii=False).encode("utf-8")
                if len(data) > MAX_MESSAGE:
                    data = b'{"state":"overflow","rows":[]}'
            except Exception:
                data = b'{"state":"error","rows":[]}'
            pipe.send_bytes(data)
    except BaseException:
        # Never transport exception strings, tracebacks or raw accessibility objects.
        return
    finally:
        pipe.close()


class ProcessWorker:
    """One outstanding request. No worker thread can continue reading after process termination."""
    def __init__(self, selection: Selection, factory: Factory, metadata: Metadata | None = None) -> None:
        self.selection = selection
        self._factory = factory
        self._metadata = metadata
        self._process: mp.Process | None = None
        self._pipe: Connection | None = None
        self._stopped = False

    @property
    def alive(self) -> bool:
        return self._process is not None and self._process.is_alive()

    def _start(self) -> None:
        ctx = mp.get_context("spawn")
        parent, child = ctx.Pipe()
        proc = ctx.Process(target=_serve, args=(child, self.selection, self._factory, self._metadata), daemon=True)
        try:
            proc.start()
            self._process, self._pipe = proc, parent
        except BaseException:
            parent.close()
            raise
        finally:
            child.close()

    async def request(self, *, attach: bool) -> Snapshot:
        if self._stopped:
            raise RuntimeError("Worker stopped")
        if self._process is None:
            if not attach:
                raise RuntimeError("Worker not attached")
            self._start()
        pipe = self._pipe
        assert pipe is not None
        pipe.send_bytes(b"A" if attach else b"P")
        while not pipe.poll():
            if not self.alive:
                raise RuntimeError("Worker exited")
            await asyncio.sleep(0.01)
        # Restricted JSON replies, never unpickle a worker response.
        payload = json.loads(pipe.recv_bytes(MAX_MESSAGE))
        rows = payload["rows"]
        if not isinstance(rows, list) or len(rows) > MAX_ROWS:
            return Snapshot("overflow")
        return Snapshot(payload["state"], tuple(Evidence(**r) for r in rows))

    def interrupt(self) -> None:
        self._stopped = True
        if self._process is not None and self._process.is_alive():
            self._process.kill()
        if self._pipe is not None:
            self._pipe.close()
            self._pipe = None

    async def join(self) -> None:
        self.interrupt()
        async with asyncio.timeout(0.75):
            while self.alive:
                await asyncio.sleep(0.01)
        if self._process is not None:
            self._process.join(0)
            self._process.close()
            self._process = None
