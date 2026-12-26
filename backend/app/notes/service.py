"""Background notes worker: one job at a time, independent of the recording lock."""
from __future__ import annotations

import asyncio
import logging

from ..events import EventHub
from ..storage.repository import Repository
from .generator import NotesError, NotesProvider, generate_notes, generate_speaker_notes
from .speaker_notes import is_speaker_aware

log = logging.getLogger("vinxa.notes")


class NotesService:
    def __init__(self, repo: Repository, hub: EventHub, provider: NotesProvider | None, offline_builder=None) -> None:
        self.offline_builder = offline_builder   # sync (segments) -> Notes; used for offline sessions so their text never leaves the PC
        self.repo = repo
        self.hub = hub
        self.provider = provider
        self._queue: asyncio.Queue[str] = asyncio.Queue()
        self._worker: asyncio.Task | None = None
        self.busy: set[str] = set()

    def start(self) -> None:
        if self._worker is None:
            self._worker = asyncio.create_task(self._run())

    async def stop(self) -> None:
        if self._worker is not None:
            self._worker.cancel()
            try:
                await self._worker
            except asyncio.CancelledError:
                pass
            self._worker = None

    def enqueue(self, session_id: str) -> None:
        self.busy.add(session_id)
        self.repo.update_session(session_id, notes_status="pending", notes_error=None)
        self._emit(session_id)
        self._queue.put_nowait(session_id)

    async def wait_idle(self) -> None:
        """Test helper."""
        await self._queue.join()

    def _emit(self, session_id: str) -> None:
        session = self.repo.get_session(session_id)
        if session is not None:
            self.hub.emit("session.updated", session_id, {"session": session.model_dump()})

    def _complete_status(self, session_id: str, **fields) -> None:
        session = self.repo.get_session(session_id)
        if session is None:
            return
        if session.status == "processing":
            fields["status"] = "completed"
        self.repo.update_session(session_id, **fields)

    async def _run(self) -> None:
        while True:
            session_id = await self._queue.get()
            try:
                await self._process(session_id)
            except Exception:
                log.exception("notes job crashed")
                if self.repo.get_session(session_id) is not None:
                    self._complete_status(session_id, notes_status="failed",
                                          notes_error="Notes generation failed unexpectedly. Try again.")
            finally:
                self.busy.discard(session_id)
                self._emit(session_id)
                self._queue.task_done()

    async def _process(self, session_id: str) -> None:
        session = self.repo.get_session(session_id)
        if session is None:
            return
        segments, _ = self.repo.list_segments(session_id)
        if not segments:
            self._complete_status(session_id, notes_status="unavailable", notes_error="No speech was transcribed.")
            return
        if session.mode == "offline":
            # An offline session never reaches the online notes provider, whatever its configuration.
            try:
                notes = await asyncio.to_thread(self.offline_builder, segments)
            except Exception:  # noqa: BLE001
                log.exception("offline notes failed")
                self._complete_status(session_id, notes_status="failed", notes_error="Offline notes could not be created. The transcript is safe.")
                return
            self.repo.update_session(session_id, notes_provider=notes.provider)
            self.repo.save_notes(session_id, notes)
            self._complete_status(session_id, notes_status="ready", notes_error=None)
            self.repo.rebuild_search(session_id)
            return
        if self.provider is None:
            self._complete_status(session_id, notes_status="unavailable",
                                  notes_error="Notes provider is not configured. Add NOTES_API_KEY and NOTES_MODEL to .env.")
            return
        self.repo.update_session(session_id, notes_status="generating", notes_error=None,
                                 notes_provider=self.provider.name)
        self._emit(session_id)
        try:
            if is_speaker_aware(segments, session.speaker_separation):
                notes = await generate_speaker_notes(self.provider, segments)
            else:
                notes = await generate_notes(self.provider, segments)
        except NotesError as exc:
            log.warning("notes failed: %s", exc.code)
            self._complete_status(session_id, notes_status="failed", notes_error=exc.message)
            return
        if self.repo.get_session(session_id) is None:
            return
        self.repo.save_notes(session_id, notes)
        self._complete_status(session_id, notes_status="ready", notes_error=None)
        self.repo.rebuild_search(session_id)
