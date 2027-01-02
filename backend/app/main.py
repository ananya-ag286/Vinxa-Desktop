"""FastAPI app factory, local auth and the process entrypoint used by Electron main.

Startup protocol (Electron main <-> backend child):
  1. Electron spawns `python -m app.main --data-dir <dir> [--dev]` with piped stdio, no shell.
  2. Electron writes the per-launch bearer token as the first stdin line. It never reaches the renderer.
  3. Backend binds 127.0.0.1 on an OS-assigned port and prints `VINXA_READY {"port": N}` on stdout.
  4. When stdin closes (Electron exited or crashed), the backend stops recording and exits.
"""
from __future__ import annotations

import argparse
import asyncio
import hmac
import json
import logging
import logging.handlers
import re
import socket
import sys
import threading
from contextlib import asynccontextmanager
from typing import Any

from fastapi import Body, FastAPI, Query, Request, WebSocket, WebSocketDisconnect
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse, PlainTextResponse, Response

from . import CONTRACT_VERSION
from .audio.capture import DeviceProvider, WasapiDeviceProvider, WavReplayDeviceProvider
from .config import Config, load_config
from .errors import ApiError, not_found
from .events import EventHub
from .models import (ConsentRequest, EmptyBody, ModelDownloadRequest, RenameRequest, RestartAudioRequest,
                     SegmentSpeakerRequest, SessionCommand, SettingsPatch, SpeakerMergeRequest, SpeakerRenameRequest,
                     StartRequest, OfflineImportRequest, RegenerateNotesRequest, SuggestionAcceptRequest, SuggestionDismissRequest)
from .speakers.introductions import suggest as suggest_names
from .notes.generator import NotesProvider, OpenAICompatibleProvider
from .notes.service import NotesService
from .recording.orchestrator import NAME_NOTICE_VERSION, NOTICE_VERSION, Orchestrator
from .names.reader import ReaderRegistry
from .services.export import suggested_filename, to_markdown
from .devmock import MockNotesProvider, MockSttProvider
from .speakers import ModelError, ModelManager, SpeakerService
from .storage.repository import Repository, utc_now
from .notes.offline import build_offline_notes
from .transcription.base import SttProvider
from .transcription.local_whisper import LocalWhisperProvider
from .transcription.offline_models import OfflineModels
from .transcription.gnani import LANGUAGES, GnaniProvider

log = logging.getLogger("vinxa")

GNANI_HOST = "api.vachana.ai"


def _tcp_reachable(host: str, port: int, timeout: float) -> bool:
    import socket
    try:
        with socket.create_connection((host, port), timeout=timeout):
            return True
    except OSError:
        return False


DEFAULT_SETTINGS = {"mic_device_id": None, "system_device_id": None, "language": "auto", "default_mode": "online",
                    "speaker_separation": False, "mode_recommendation": False, "offline_interim": False,
                    "offline_word_split": False}


class LocalAuthMiddleware:
    """Bearer token on every HTTP request and WebSocket upgrade; loopback Host only; no browser Origin."""

    def __init__(self, app, token: str, allowed_hosts: set[str]) -> None:
        self.app = app
        self.expected = f"Bearer {token}".encode()
        self.allowed_hosts = allowed_hosts

    async def __call__(self, scope, receive, send):
        if scope["type"] not in ("http", "websocket"):
            return await self.app(scope, receive, send)
        headers = dict(scope.get("headers") or [])
        host = headers.get(b"host", b"").decode("latin-1").rsplit(":", 1)[0].strip("[]")
        ok = (host in self.allowed_hosts and b"origin" not in headers
              and hmac.compare_digest(headers.get(b"authorization", b""), self.expected))
        if ok:
            return await self.app(scope, receive, send)
        if scope["type"] == "websocket":
            await send({"type": "websocket.close", "code": 1008})
            return
        body = json.dumps({"error": {"code": "LOCAL_AUTH_FAILED", "message": "Unauthorized.", "retryable": False,
                                     "request_id": None}}).encode()
        await send({"type": "http.response.start", "status": 401,
                    "headers": [(b"content-type", b"application/json"), (b"content-length", str(len(body)).encode())]})
        await send({"type": "http.response.body", "body": body})


def build_providers(config: Config, dev: bool) -> tuple[DeviceProvider, SttProvider | None, NotesProvider | None]:
    if dev and config.replay_enabled:
        assert config.dev_replay_mic and config.dev_replay_system
        devices: DeviceProvider = WavReplayDeviceProvider(config.dev_replay_mic, config.dev_replay_system)
    else:
        devices = WasapiDeviceProvider()
    if dev and config.replay_enabled and config.dev_mock_stt:
        # Developer UI smoke runs: scripted phrases and rule-based notes, no Gnani and no Evon, so no credits.
        script = json.loads(config.dev_mock_script.read_text(encoding="utf-8")) if config.dev_mock_script else None
        return devices, MockSttProvider(script), MockNotesProvider()
    stt = GnaniProvider(config.gnani_api_key, config.gnani_model) if config.gnani_api_key else None
    notes = (OpenAICompatibleProvider(config.notes_base_url, config.notes_api_key, config.notes_model,
                                      config.notes_provider_name, config.notes_response_format,
                                      reasoning_effort=config.notes_reasoning_effort)
             if config.notes_ready and config.notes_api_key and config.notes_model else None)
    return devices, stt, notes


def create_app(*, repo: Repository, devices: DeviceProvider, stt: SttProvider | None,
               notes_provider: NotesProvider | None, token: str,
               allowed_hosts: set[str] | None = None, speakers: SpeakerService | None = None,
               offline_stt: LocalWhisperProvider | None = None, name_readers: ReaderRegistry | None = None) -> FastAPI:
    hub = EventHub()
    notes = NotesService(repo, hub, notes_provider, offline_builder=build_offline_notes)
    orch = Orchestrator(repo, hub, devices, stt, on_session_saved=notes.enqueue,
                        notes_provider_name=notes_provider.name if notes_provider else None, speakers=speakers,
                        offline_stt=offline_stt, name_readers=name_readers)
    def name_readiness() -> dict:
        """Meeting-name analysis is only offered when a reader exists. None ships for real meeting applications yet."""
        regs = orch.name_readers
        return {"available": regs.available(), "notice_version": NAME_NOTICE_VERSION,
                "readers": [{"reader_id": c.reader_id, "label": c.label, "kind": c.kind, "platforms": list(c.platforms),
                             "verified": c.verified} for c in regs.capabilities()],
                "reason": None if regs.available() else "No meeting-window reader has been verified yet, so name detection is not available."}
    offline_models = offline_stt.models if offline_stt is not None else None
    if offline_models is not None:  # the offline model can never be removed while an offline recording uses it
        offline_models.bind(in_use=lambda: offline_stt.in_use() or bool(orch.active and orch.active.provider is offline_stt))
    def offline_status() -> dict:
        problem = offline_stt.unavailable() if offline_stt else ("OFFLINE_UNAVAILABLE", "Offline mode is not available in this build.")
        return {"supported": offline_stt is not None, "dependency_installed": bool(offline_stt and offline_stt.dependency_installed()),
                "model": offline_models.status() if offline_models is not None else None, "available": problem is None,
                "unavailable_code": problem[0] if problem else None, "unavailable_reason": problem[1] if problem else None,
                "languages": ["en"], "provider": offline_stt.name if offline_stt else None, "notes": "Basic offline notes (rules, not AI)"}
    manager = speakers.manager if speakers else None
    if manager is not None:  # the model can never be removed while a recording is using it
        manager.bind(in_use=orch.speakers_in_use, on_removed=speakers.reset_engine)

    def speakers_available() -> bool:
        return bool(speakers and speakers.available)

    def speakers_status() -> dict:
        """Everything the UI needs to show: the optional component, the model download, the saved preference."""
        problem = speakers.unavailable() if speakers else ("SPEAKERS_UNAVAILABLE", "Speaker identification is not available in this version.")
        model = manager.status() if manager is not None else None
        return {
            "experimental": True,
            "supported": bool(speakers and speakers.experimental),
            "dependency_installed": bool(speakers and speakers.dependency_installed),
            "model": model,
            "available": problem is None,
            "unavailable_code": problem[0] if problem else None,
            "unavailable_reason": problem[1] if problem else None,
            "enabled": bool(repo.get_settings().get("speaker_separation")) and problem is None,
        }

    def speakers_problem() -> tuple[str, str]:
        return speakers.unavailable() if speakers and speakers.unavailable() else (
            "SPEAKERS_UNAVAILABLE", "Speaker identification is not available in this version.")

    def recover() -> None:
        for s in repo.sessions_with_status(("recording", "paused")):
            segs, count = repo.list_segments(s.id)
            last_ms = max((g.end_ms for g in segs), default=0)  # best known duration after a hard kill
            repo.update_session(s.id, status="partial" if count else "failed",
                                elapsed_ms=max(s.elapsed_ms, last_ms), active_duration_ms=max(s.active_duration_ms, last_ms),
                                partial_reason="The app closed unexpectedly while recording." if count else None,
                                notes_status="failed" if count else "unavailable",
                                notes_error="Notes were not generated. Retry to generate them." if count else
                                "No speech was transcribed.")
            repo.rebuild_search(s.id)
        for s in repo.sessions_with_notes_status(("pending", "generating")):
            repo.update_session(s.id, status="completed" if s.status == "processing" else s.status,
                                notes_status="failed", notes_error="Notes generation was interrupted. Try again.")

    @asynccontextmanager
    async def lifespan(_app: FastAPI):
        recover()
        notes.start()
        yield
        await orch.shutdown()
        await notes.stop()

    app = FastAPI(title="Vinxa Desktop local API", version=str(CONTRACT_VERSION), lifespan=lifespan,
                  docs_url=None, redoc_url=None, openapi_url=None)
    app.state.orch, app.state.notes, app.state.repo, app.state.hub = orch, notes, repo, hub
    app.add_middleware(LocalAuthMiddleware, token=token, allowed_hosts=allowed_hosts or {"127.0.0.1", "localhost"})

    @app.exception_handler(ApiError)
    async def api_error(_req: Request, exc: ApiError):
        return JSONResponse(status_code=exc.status, content={"error": exc.detail()})

    @app.exception_handler(RequestValidationError)
    async def validation_error(_req: Request, exc: RequestValidationError):
        fields = sorted({".".join(str(p) for p in e.get("loc", [])[1:]) for e in exc.errors()})
        message = "Invalid request" + (f": {', '.join(f for f in fields if f)}" if fields else ".")
        return JSONResponse(status_code=422, content={"error": {"code": "INVALID_REQUEST", "message": message[:200],
                                                                "retryable": False, "request_id": None}})

    @app.exception_handler(Exception)
    async def unexpected(_req: Request, exc: Exception):
        log.error("unhandled error: %s", type(exc).__name__)
        return JSONResponse(status_code=500, content={"error": {"code": "INTERNAL_ERROR", "message": "Something went wrong.",
                                                                "retryable": True, "request_id": None}})

    api = "/api/v1"

    @app.get(f"{api}/health")
    async def health():
        return {"status": "ok", "contract_version": CONTRACT_VERSION, "backend_instance_id": hub.instance_id}

    def _offline_reason() -> dict | None:
        if offline_stt is None:
            return {"code": "OFFLINE_DEPENDENCY_MISSING", "message": "Offline transcription is not available in this build."}
        problem = offline_stt.unavailable()
        return {"code": problem[0], "message": problem[1]} if problem else None

    @app.get(f"{api}/mode/recommendation")
    async def mode_recommendation():
        """Advice only; never changes the mode. One TCP handshake to the online provider host (no data is sent)
        and only when the user enabled the suggestion setting."""
        if not repo.get_settings().get("mode_recommendation"):
            return {"enabled": False, "recommended": None, "reason": "Mode suggestions are turned off."}
        off_ok = bool(offline_stt and offline_stt.available)
        reachable = False
        if stt is not None:
            reachable = await asyncio.to_thread(_tcp_reachable, GNANI_HOST, 443, 1.5)
        if stt is not None and reachable:
            rec, why = "online", "Online transcription is reachable. It supports Hindi and Hinglish."
        elif off_ok:
            why = ("Online transcription is not configured." if stt is None else "Online transcription is not reachable right now.")
            rec, why = "offline", why + " Offline works without internet (English only)."
        else:
            rec, why = None, "Neither mode is ready. Check the connection or set up the offline model."
        return {"enabled": True, "recommended": rec, "reason": why, "online_configured": stt is not None,
                "online_reachable": reachable, "offline_available": off_ok}

    @app.get(f"{api}/readiness")
    async def readiness():
        issues = []
        if stt is None:
            issues.append({"code": "PROVIDER_NOT_CONFIGURED",
                           "message": "Online transcription is not configured. Add GNANI_API_KEY to .env."})
        if notes_provider is None:
            issues.append({"code": "NOTES_PROVIDER_NOT_CONFIGURED",
                           "message": "Meeting notes are not configured. Add NOTES_API_KEY and NOTES_MODEL to .env."})
        caps = stt.capabilities if stt else None
        return {"online_ready": stt is not None, "offline_ready": bool(offline_stt and offline_stt.available),
                "offline_unavailable_reason": _offline_reason(), "notes_ready": notes_provider is not None,
                "stt_provider": stt.name if stt else None, "stt_model": stt.model if stt else None,
                "languages": list(LANGUAGES),
                "capabilities": {"interim_results": bool(caps and caps.interim_results),
                                 "diarization": bool(caps and caps.diarization),
                                 "word_timestamps": bool(caps and caps.word_timestamps)},
                "notes_provider": notes_provider.name if notes_provider else None,
                "notice_version": NOTICE_VERSION, "replay_mode": devices.is_replay, "issues": issues,
                "speaker_separation": speakers_status(), "name_analysis": name_readiness()}

    @app.get(f"{api}/devices")
    async def list_devices():
        try:
            found = await asyncio.to_thread(devices.list_devices)
        except Exception:
            raise ApiError(503, "DEVICE_UNAVAILABLE", "Audio devices could not be listed.", True) from None
        try:
            volume = await asyncio.to_thread(devices.output_volume)
        except Exception:
            volume = None
        return {"devices": [d.model_dump() for d in found], "output_volume": volume, "scanned_at": utc_now()}

    def settings_view() -> dict:
        s = {**DEFAULT_SETTINGS, **repo.get_settings()}
        # Auto-detect unless a language was explicitly chosen in Settings > Advanced (older saved values migrate).
        if not s.get("language_manual"):
            s["language"] = "auto"
        s["language_manual"] = bool(s.get("language_manual"))
        # The saved preference is only effective while the component and the verified model are present.
        s["speaker_separation"] = bool(s.get("speaker_separation")) and speakers_available()
        return s

    @app.get(f"{api}/settings")
    async def get_settings():
        return settings_view()

    @app.patch(f"{api}/settings")
    async def patch_settings(body: SettingsPatch):
        patch = body.model_dump(exclude_unset=True)
        devices_only = set(patch) <= {"mic_device_id", "system_device_id"}
        if orch.state not in ("idle", "error") and not devices_only:
            raise ApiError(409, "RECORDING_ACTIVE", "Settings cannot change while recording.")
        if patch.get("language") == "auto":
            patch["language_manual"] = False
        if patch.get("speaker_separation") and not speakers_available():
            code, message = speakers_problem()
            raise ApiError(409, code, message)  # can only be turned on after the component and the model are verified
        repo.set_settings(patch)
        return settings_view()

    @app.post(f"{api}/consent", status_code=201)
    async def consent(body: ConsentRequest):
        receipt = orch.create_consent(body)
        return {"receipt_id": receipt.id, "expires_at": orch.receipt_expiry_iso(receipt)}

    @app.get(f"{api}/recording")
    async def recording():
        return orch.snapshot().model_dump()

    @app.post(f"{api}/recording/start")
    async def start(body: StartRequest):
        session_id = await orch.start(body)
        return {"session_id": session_id, "state": orch.state}

    @app.post(f"{api}/recording/pause")
    async def pause(body: SessionCommand):
        await orch.pause(body.session_id)
        return {"session_id": body.session_id, "state": orch.state}

    @app.post(f"{api}/recording/resume")
    async def resume(body: SessionCommand):
        await orch.resume(body.session_id)
        return {"session_id": body.session_id, "state": orch.state}

    @app.post(f"{api}/recording/stop")
    async def stop(body: SessionCommand):
        await orch.stop(body.session_id)
        return {"session_id": body.session_id, "state": orch.state}

    # ---- optional meeting-name analysis: status and the user's two independent controls ----
    def _active_names():
        n = orch.active.names if orch.active is not None else None
        if n is None:
            raise ApiError(409, "NAMES_NOT_ACTIVE", "Name detection is not running.")
        return n

    @app.get(f"{api}/recording/names")
    async def names_state():
        n = orch.active.names if orch.active is not None else None
        return n.status() if n is not None else {"state": "off", "reader": None, "window_title": "", "message": "",
                                                 "suggestions": 0, "dropped": 0, "reading": False}

    @app.post(f"{api}/recording/names/stop")
    async def names_stop(_body: EmptyBody = Body(default_factory=EmptyBody)):
        """Stop reading the meeting window now. Aggregated suggestions so far stay for review; raw evidence is discarded."""
        n = _active_names()
        await n.stop()
        return n.status()

    @app.post(f"{api}/recording/names/revoke")
    async def names_revoke(_body: EmptyBody = Body(default_factory=EmptyBody)):
        """Withdraw consent: stop reading, discard all evidence and every suggestion that was not accepted. Recording continues."""
        n = _active_names()
        await n.revoke()
        return n.status()

    @app.post(f"{api}/recording/restart-audio")
    async def restart_audio(body: RestartAudioRequest):
        await orch.restart_audio(body.session_id, body.mic_device_id, body.system_device_id, body.receipt_id)
        return {"session_id": body.session_id, "state": orch.state}

    @app.post(f"{api}/recording/acknowledge-error")
    async def acknowledge(_body: EmptyBody = Body(default_factory=EmptyBody)):
        await orch.acknowledge_error()
        return orch.snapshot().model_dump()

    @app.get(f"{api}/sessions")
    async def sessions(q: str | None = Query(default=None, max_length=200), limit: int = Query(30, ge=1, le=100),
                       offset: int = Query(0, ge=0)):
        items, total = repo.list_sessions(q.strip() if q else None, limit, offset)
        return {"items": [{"session": s.model_dump(), "snippet": snip} for s, snip in items],
                "total": total, "limit": limit, "offset": offset}

    def _session_or_404(session_id: str):
        s = repo.get_session(session_id)
        if s is None:
            raise not_found()
        return s

    @app.get(f"{api}/sessions/{{session_id}}")
    async def session_detail(session_id: str):
        s = _session_or_404(session_id)
        notes_obj = repo.get_notes_view(session_id)
        return {"session": s.model_dump(), "notes": notes_obj.model_dump() if notes_obj else None}

    @app.get(f"{api}/sessions/{{session_id}}/segments")
    async def session_segments(session_id: str, limit: int = Query(500, ge=1, le=2000), offset: int = Query(0, ge=0)):
        _session_or_404(session_id)
        items, total = repo.list_segments(session_id, limit, offset)
        return {"items": [i.model_dump() for i in items], "total": total, "limit": limit, "offset": offset}

    def _require_saved(session_id: str):
        s = _session_or_404(session_id)
        if orch.active is not None and orch.active.id == session_id:
            raise ApiError(409, "RECORDING_ACTIVE", "Stop the recording first.")
        return s

    @app.patch(f"{api}/sessions/{{session_id}}")
    async def rename(session_id: str, body: RenameRequest):
        _require_saved(session_id)
        title = " ".join(body.title.split())
        if not title:
            raise ApiError(422, "INVALID_REQUEST", "Title cannot be empty.")
        repo.update_session(session_id, title=title)
        repo.rebuild_search(session_id)
        s = repo.get_session(session_id)
        assert s is not None
        hub.emit("session.updated", session_id, {"session": s.model_dump()})
        return s.model_dump()

    @app.post(f"{api}/sessions/{{session_id}}/notes/retry", status_code=202)
    async def retry_notes(session_id: str, _body: EmptyBody = Body(default_factory=EmptyBody)):
        s = _require_saved(session_id)
        if session_id in notes.busy or s.notes_status in ("pending", "generating"):
            raise ApiError(409, "NOTES_BUSY", "Notes are already being generated.")
        if s.notes_status not in ("failed", "unavailable"):
            raise ApiError(409, "INVALID_STATE", "Notes are already available.")
        notes.enqueue(session_id)
        return {"session_id": session_id, "notes_status": "pending"}

    @app.post(f"{api}/sessions/{{session_id}}/notes/regenerate", status_code=202)
    async def regenerate_notes(session_id: str, body: RegenerateNotesRequest):
        """Write the notes again. This sends the transcript text to the notes provider again, so it needs confirmation."""
        s = _require_saved(session_id)
        offline_session = s.mode == "offline"       # rebuilt on this PC from the saved transcript: no provider, no credits, no request
        if not body.confirmed and not offline_session:
            raise ApiError(400, "CONFIRMATION_REQUIRED", "Confirm that the transcript may be sent to the notes provider again.")
        if session_id in notes.busy or s.notes_status in ("pending", "generating"):
            raise ApiError(409, "NOTES_BUSY", "Notes are already being generated.")
        if notes_provider is None and not offline_session:
            raise ApiError(409, "NOTES_PROVIDER_NOT_CONFIGURED", "Notes provider is not configured.")
        notes.enqueue(session_id)
        return {"session_id": session_id, "notes_status": "pending"}
    @app.get(f"{api}/sessions/{{session_id}}/export")
    async def export(session_id: str, format: str = Query("markdown", pattern="^markdown$")):
        s = _require_saved(session_id)
        segs, _ = repo.list_segments(session_id)
        body = to_markdown(s, repo.get_notes_view(session_id), segs)
        return PlainTextResponse(body, media_type="text/markdown; charset=utf-8",
                                 headers={"X-Suggested-Filename": suggested_filename(s).encode("ascii", "ignore").decode()})

    @app.delete(f"{api}/sessions/{{session_id}}", status_code=204)
    async def delete(session_id: str):
        _require_saved(session_id)
        if session_id in notes.busy:
            raise ApiError(409, "NOTES_BUSY", "Wait for notes to finish before deleting this session.")
        await asyncio.to_thread(repo.delete_session, session_id)
        hub.emit("session.deleted", session_id, {"id": session_id})
        return Response(status_code=204)

    # ---- offline transcription (Phase 2): model pack management ----
    def _need_offline():
        if offline_models is None:
            raise ApiError(404, "OFFLINE_UNAVAILABLE", "Offline mode is not available in this build.")
        return offline_models
    @app.get(f"{api}/offline")
    async def offline_info():
        return await asyncio.to_thread(offline_status)
    @app.post(f"{api}/offline/model/download")
    async def offline_model_download(body: ModelDownloadRequest):
        m = _need_offline()
        if not body.confirmed:
            raise ApiError(400, "CONFIRMATION_REQUIRED", "Confirm the download first.")
        if body.expected_bytes != m.size:
            raise ApiError(409, "MODEL_CHANGED", "The download size changed. Review the download details again.")
        await asyncio.to_thread(m.start_download)
        return await asyncio.to_thread(offline_status)
    @app.post(f"{api}/offline/model/cancel")
    async def offline_model_cancel(_body: EmptyBody = Body(default_factory=EmptyBody)):
        await asyncio.to_thread(_need_offline().cancel)
        return await asyncio.to_thread(offline_status)
    @app.post(f"{api}/offline/model/import")
    async def offline_model_import(body: OfflineImportRequest):
        await asyncio.to_thread(_need_offline().import_from, body.path)
        return await asyncio.to_thread(offline_status)
    @app.delete(f"{api}/offline/model")
    async def offline_model_remove():
        await asyncio.to_thread(_need_offline().remove)
        return await asyncio.to_thread(offline_status)
    # ---- experimental speaker identification: model management (Step B) ----
    def _need_manager():
        if manager is None:
            raise ApiError(409, "SPEAKERS_UNAVAILABLE", "Speaker identification is not available in this version.")
        return manager

    def _model_error(exc: ModelError) -> ApiError:
        return ApiError(exc.status, exc.code, exc.message)

    @app.get(f"{api}/speakers")
    async def speakers_info():
        return speakers_status()

    @app.post(f"{api}/speakers/model/download")
    async def speaker_model_download(body: ModelDownloadRequest):
        m = _need_manager()
        if not body.confirmed:
            raise ApiError(400, "CONFIRMATION_REQUIRED", "Confirm the download first.")
        if body.expected_bytes != m.size:
            raise ApiError(409, "MODEL_CHANGED", "The model size changed. Review the download details again.")
        await asyncio.to_thread(m.start_download)
        return speakers_status()

    @app.post(f"{api}/speakers/model/cancel")
    async def speaker_model_cancel(_body: EmptyBody = Body(default_factory=EmptyBody)):
        await asyncio.to_thread(_need_manager().cancel)
        return speakers_status()

    @app.delete(f"{api}/speakers/model")
    async def speaker_model_remove():
        m = _need_manager()
        try:
            await asyncio.to_thread(m.remove)
        except ModelError as exc:
            raise _model_error(exc) from None
        repo.set_settings({"speaker_separation": False})  # nothing to run without the model
        return speakers_status()

    # ---- speaker management (Step C) and name suggestions (Step E, meeting window since Phase 3.1) ----
    # Renaming, accepting or dismissing a name, and undoing a rename, also work while the session is still recording;
    # merging and moving lines stay saved-session only.
    def _is_live(session_id: str) -> bool:
        return orch.active is not None and orch.active.id == session_id

    def _speaker_payload(session_id: str) -> dict:
        return {"items": [s.model_dump() for s in repo.speaker_summaries(session_id)],
                "undo": {"available": repo.last_speaker_edit(session_id) is not None,
                         "summary": repo.last_speaker_edit(session_id)}}

    def _shown_names(session_id: str) -> dict[str, tuple[str, str | None]]:
        """speaker key -> (text shown in captions and notes, the user's confirmed name or None)."""
        return {s.speaker_key: (s.display_name if s.name_confirmed and s.display_name else s.label,
                                s.display_name if s.name_confirmed else None) for s in repo.list_speakers(session_id)}

    def _after_speaker_edit(session_id: str, summary: str | None = None, before: dict | None = None) -> dict:
        if not _is_live(session_id):
            repo.rebuild_search(session_id)  # search and exports use the current names
            s = repo.get_session(session_id)
            if s is not None:
                hub.emit("session.updated", session_id, {"session": s.model_dump()})
        if before is not None and orch.active and orch.active.id == session_id and orch.active.names:
            orch.active.names.speaker_context_changed()
        if before is not None:  # live captions, notes and exports resolve names by speaker key: tell the UI what changed
            for key, (shown, confirmed) in _shown_names(session_id).items():
                if before.get(key, (None, None))[0] != shown:
                    hub.emit("speaker.renamed", session_id, {"speaker_key": key, "speaker": shown, "display_name": confirmed})
        return {**_speaker_payload(session_id), "summary": summary}

    def _suggestions(session_id: str) -> list:
        segs, _ = repo.list_segments(session_id)
        return suggest_names(segs, repo.list_speakers(session_id), repo.dismissed_suggestions(session_id))

    def _mw_suggestions(session_id: str) -> list[dict]:
        """Suggestions from the optional meeting-window analysis: aggregates only, never applied without the user."""
        rows = repo.list_name_suggestions(session_id)
        if not rows:
            return []
        speakers = {s.speaker_key: s for s in repo.list_speakers(session_id)}
        dismissed = repo.dismissed_suggestions(session_id)
        out = []
        for r in rows:
            sp = speakers.get(r["speaker_key"])
            if sp is None or sp.name_confirmed or (f"mw:{r['speaker_key']}", r["name_key"]) in dismissed:
                continue                                    # confirmed names are never touched; dismissed stays dismissed
            ev = r["evidence"]
            out.append({"segment_id": f"mw:{r['speaker_key']}", "speaker_key": r["speaker_key"], "speaker": sp.label, "name": r["name"],
                        "name_key": r["name_key"], "phrase": "", "start_ms": sp.first_ms, "status": r["status"],
                        "names": ev.get("names") or ([r["name"]] if r["name"] else []), "source": "meeting_window",
                        "evidence": {k: ev.get(k) for k in ("tier", "confidence", "units", "seconds", "groups", "kinds", "revision") if k in ev}})
        return out

    def _suggestion_payload(session_id: str) -> dict:
        return {"items": [{**x.public(), "source": "introduction"} for x in _suggestions(session_id)] + _mw_suggestions(session_id)}

    def _announce_suggestions(session_id: str) -> None:
        if _is_live(session_id):
            hub.emit("speaker.suggestions", session_id, {"count": len(_suggestion_payload(session_id)["items"])})

    @app.get(f"{api}/sessions/{{session_id}}/speakers/suggestions")
    async def speaker_suggestions(session_id: str):
        _session_or_404(session_id)
        return _suggestion_payload(session_id)

    async def _fresh_mw(session_id: str, segment_id: str, body: SuggestionDismissRequest | SuggestionAcceptRequest) -> dict:
        """The meeting-window suggestion the user acted on, only if it is still exactly the one they were shown."""
        expected = body.expected_name_key
        if (not re.fullmatch(r"mw:remote-[1-9][0-9]{0,2}", segment_id) or body.expected_revision is None
                or not expected or not re.fullmatch(r"~conflict|[\w\u0900-\u097f]+(?: [\w\u0900-\u097f]+)*", expected)):
            raise ApiError(422, "INVALID_REQUEST", "Supply the meeting suggestion ID, shown name key and revision.")
        active = orch.active
        if active and active.id == session_id and active.names and not await active.names.ready_for_action():
            raise ApiError(409, "SUGGESTION_STALE", "Meeting evidence changed. Review the list again.")
        # From this point both handlers validate and write without yielding to another session mutation.
        if _is_live(session_id) and orch.state == "stopping":
            raise ApiError(409, "SUGGESTION_STALE", "Speaker labels are being finalized. Review the list after stopping.")
        mw = next((x for x in _mw_suggestions(session_id) if x["segment_id"] == segment_id), None)
        if mw is None:
            raise ApiError(409, "SUGGESTION_STALE", "That suggestion was withdrawn because newer evidence disagreed. Review the list again.")
        if mw["name_key"] != expected or mw["evidence"].get("revision") != body.expected_revision:
            raise ApiError(409, "SUGGESTION_STALE", "That suggestion changed while you were looking at it. Review the new one.")
        return mw

    @app.post(f"{api}/sessions/{{session_id}}/speakers/suggestions/{{segment_id}}/accept")
    async def accept_suggestion(session_id: str, segment_id: str, body: SuggestionAcceptRequest):
        _session_or_404(session_id)
        if segment_id.startswith("mw:") or body.expected_name_key is not None or body.expected_revision is not None:
            mw = await _fresh_mw(session_id, segment_id, body)
            if mw["status"] != "suggested":
                raise ApiError(409, "SUGGESTION_CONFLICT", "The meeting showed different names for this speaker. Rename it yourself.")
            before = _shown_names(session_id)
            summary = repo.rename_speaker(session_id, mw["speaker_key"], (body.name or mw["name"]).strip())
        else:
            item = next((x for x in _suggestions(session_id) if x.segment_id == segment_id), None)
            if item is None:
                raise ApiError(404, "SUGGESTION_NOT_FOUND", "That suggestion is no longer available.")
            if item.status != "suggested":
                raise ApiError(409, "SUGGESTION_CONFLICT", "Different names were heard for this speaker. Rename it yourself.")
            before = _shown_names(session_id)
            summary = repo.rename_speaker(session_id, item.speaker_key, (body.name or item.name).strip())
        result = _after_speaker_edit(session_id, summary, before)
        _announce_suggestions(session_id)
        return {**result, "suggestions": _suggestion_payload(session_id)["items"]}

    @app.post(f"{api}/sessions/{{session_id}}/speakers/suggestions/{{segment_id}}/dismiss")
    async def dismiss_suggestion(session_id: str, segment_id: str, body: SuggestionDismissRequest = Body(default_factory=SuggestionDismissRequest)):
        _session_or_404(session_id)
        if segment_id.startswith("mw:") or body.expected_name_key is not None or body.expected_revision is not None:
            mw = await _fresh_mw(session_id, segment_id, body)
            repo.dismiss_suggestion(session_id, segment_id, mw["name_key"])
        else:
            item = next((x for x in _suggestions(session_id) if x.segment_id == segment_id), None)
            if item is None:
                raise ApiError(404, "SUGGESTION_NOT_FOUND", "That suggestion is no longer available.")
            for seg_id, key in item.candidates:
                repo.dismiss_suggestion(session_id, seg_id, key)
        _announce_suggestions(session_id)
        return _suggestion_payload(session_id)

    @app.get(f"{api}/sessions/{{session_id}}/speakers")
    async def session_speakers(session_id: str):
        _session_or_404(session_id)
        return _speaker_payload(session_id)

    @app.patch(f"{api}/sessions/{{session_id}}/speakers/{{speaker_key}}")
    async def rename_speaker(session_id: str, speaker_key: str, body: SpeakerRenameRequest):
        _session_or_404(session_id)
        before = _shown_names(session_id)
        summary = repo.rename_speaker(session_id, speaker_key, body.display_name)
        result = _after_speaker_edit(session_id, summary, before)
        _announce_suggestions(session_id)
        return result

    @app.post(f"{api}/sessions/{{session_id}}/speakers/merge")
    async def merge_speakers(session_id: str, body: SpeakerMergeRequest):
        _require_saved(session_id)
        return _after_speaker_edit(session_id, repo.merge_speakers(session_id, body.source_key, body.target_key))

    @app.post(f"{api}/sessions/{{session_id}}/speakers/undo")
    async def undo_speaker(session_id: str, _body: EmptyBody = Body(default_factory=EmptyBody)):
        _session_or_404(session_id)
        before = _shown_names(session_id)
        if _is_live(session_id):  # only a rename can be undone while recording, and only that speaker's name changes
            summary = repo.undo_speaker_rename(session_id)
        else:
            summary = repo.undo_speaker_edit(session_id)
        result = _after_speaker_edit(session_id, summary, before)
        _announce_suggestions(session_id)
        return result

    @app.post(f"{api}/sessions/{{session_id}}/segments/{{segment_id}}/speaker")
    async def reassign_segment(session_id: str, segment_id: str, body: SegmentSpeakerRequest):
        _require_saved(session_id)
        return _after_speaker_edit(session_id, repo.reassign_segment(session_id, segment_id, body.speaker_key))

    @app.websocket(f"{api}/events")
    async def events(ws: WebSocket):
        await ws.accept()
        q = hub.subscribe()
        try:
            await ws.send_json(hub.envelope("snapshot", orch.active.id if orch.active else None,
                                            orch.snapshot().model_dump()))
            while True:
                event = await q.get()
                if event is None:
                    await ws.close(code=1013)
                    return
                await ws.send_json(event)
        except (WebSocketDisconnect, RuntimeError):
            pass
        finally:
            hub.unsubscribe(q)

    return app


# --------------------------------------------------------------------------- entrypoint

def _setup_logging(config: Config) -> None:
    root = logging.getLogger("vinxa")
    root.setLevel(config.log_level if config.log_level in ("DEBUG", "INFO", "WARNING", "ERROR") else "INFO")
    fmt = logging.Formatter('{"t":"%(asctime)s","lvl":"%(levelname)s","log":"%(name)s","msg":"%(message)s"}')
    stderr = logging.StreamHandler(sys.stderr)
    stderr.setFormatter(fmt)
    root.addHandler(stderr)
    try:
        log_dir = config.data_dir.parent / "logs"
        log_dir.mkdir(parents=True, exist_ok=True)
        fh = logging.handlers.RotatingFileHandler(log_dir / "backend.log", maxBytes=1_000_000, backupCount=2,
                                                  encoding="utf-8")
        fh.setFormatter(fmt)
        root.addHandler(fh)
    except OSError:
        pass


def _acquire_instance_lock(data_dir):
    """Exclusive OS lock on <data_dir>/backend.lock, held for the process lifetime (released on exit/crash)."""
    data_dir.mkdir(parents=True, exist_ok=True)
    handle = open(data_dir / "backend.lock", "a+b")
    try:
        if sys.platform == "win32":
            import msvcrt
            handle.seek(0)
            msvcrt.locking(handle.fileno(), msvcrt.LK_NBLCK, 1)
        else:
            import fcntl
            fcntl.flock(handle.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
    except OSError:
        handle.close()
        return None
    return handle


def main(argv: list[str] | None = None) -> None:
    import uvicorn

    parser = argparse.ArgumentParser(description="Vinxa Desktop local backend (started by Electron).")
    parser.add_argument("--data-dir", default=None)
    parser.add_argument("--dev", action="store_true", help="development build: allows developer replay sources")
    args = parser.parse_args(argv)

    token = sys.stdin.readline().strip()
    if len(token) < 32:
        print("VINXA_FATAL token missing", flush=True)
        sys.exit(2)
    config = load_config(args.data_dir)
    _setup_logging(config)
    lock = _acquire_instance_lock(config.data_dir)
    if lock is None:
        # Another backend owns this database; its startup recovery must not touch a live session.
        print("VINXA_FATAL another Vinxa backend is already running", flush=True)
        sys.exit(3)
    devices, stt, notes_provider = build_providers(config, args.dev)
    repo = Repository(config.data_dir / "vinxa.db")
    speakers = SpeakerService(manager=ModelManager(config.speaker_models_dir))
    app = create_app(repo=repo, devices=devices, stt=stt, notes_provider=notes_provider, token=token,
                     speakers=speakers, offline_stt=LocalWhisperProvider(OfflineModels(config.offline_models_dir)))

    sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    sock.bind(("127.0.0.1", 0))
    port = sock.getsockname()[1]
    server = uvicorn.Server(uvicorn.Config(app, log_level="warning", access_log=False, ws_max_size=1 << 20,
                                           lifespan="on"))

    def watch_parent() -> None:
        while sys.stdin.readline():
            pass
        server.should_exit = True

    threading.Thread(target=watch_parent, name="parent-watch", daemon=True).start()

    original_startup = server.startup

    async def startup(sockets: Any = None) -> None:
        await original_startup(sockets=sockets)
        print(f"VINXA_READY {json.dumps({'port': port})}", flush=True)

    server.startup = startup  # type: ignore[method-assign]
    log.info("backend starting (replay=%s, online_ready=%s, notes_ready=%s)", devices.is_replay, stt is not None,
             notes_provider is not None)
    try:
        server.run(sockets=[sock])
    finally:
        repo.close()


if __name__ == "__main__":
    main()
