"""Wire types. Mirrors electron/shared/contract.ts. Keep both in sync (see docs/API_CONTRACT.md)."""
from __future__ import annotations

from typing import Literal

from pydantic import BaseModel, ConfigDict, Field

Mode = Literal["online", "offline"]
Source = Literal["mic", "system"]
RecordingState = Literal["idle", "starting", "recording", "pausing", "paused", "stopping", "error"]
SessionStatus = Literal["recording", "paused", "processing", "completed", "partial", "failed"]
NotesStatus = Literal["pending", "generating", "ready", "failed", "unavailable"]
Language = Literal["auto", "en", "hi", "hinglish"]


class Strict(BaseModel):
    model_config = ConfigDict(extra="forbid")


class Device(BaseModel):
    id: str
    name: str
    source: Source
    is_default: bool
    sample_rate: int
    channels: int
    available: bool = True


class Segment(BaseModel):
    id: str
    session_id: str
    source: Source
    speaker: str
    stream_epoch: int
    start_ms: int
    end_ms: int
    text: str
    confidence: float | None = None
    language_detected: str | None = None


class Interim(BaseModel):
    utterance_id: str
    session_id: str
    source: Source
    speaker: str
    stream_epoch: int
    start_ms: int
    end_ms: int
    text: str


class Session(BaseModel):
    id: str
    title: str
    mode: Mode
    language: str
    created_at: str
    ended_at: str | None
    elapsed_ms: int
    active_duration_ms: int
    status: SessionStatus
    notes_status: NotesStatus
    notes_error: str | None
    partial_reason: str | None
    mic_name: str
    system_name: str
    stt_provider: str
    notes_provider: str | None
    segment_count: int = 0


class EvidenceStatement(BaseModel):
    text: str = Field(min_length=1, max_length=600)
    evidence_segment_ids: list[str] = Field(min_length=1, max_length=20)


class ActionItem(BaseModel):
    task: str = Field(min_length=1, max_length=400)
    owner: str | None = Field(default=None, max_length=80)
    due_date_text: str | None = Field(default=None, max_length=80)
    evidence_segment_ids: list[str] = Field(min_length=1, max_length=20)


class Notes(BaseModel):
    schema_version: Literal[1] = 1
    provider: str
    model: str
    generated_at: str
    summary: list[EvidenceStatement]
    decisions: list[EvidenceStatement]
    action_items: list[ActionItem]


class ApiErrorDetail(BaseModel):
    code: str
    message: str
    retryable: bool
    request_id: str | None = None


class Snapshot(BaseModel):
    backend_instance_id: str
    last_seq: int
    state: RecordingState
    active_session: Session | None
    capture_active: bool
    elapsed_ms: int
    active_duration_ms: int
    interims: list[Interim]
    error: ApiErrorDetail | None
    replay_mode: bool


# ---- request bodies ----

class ConsentRequest(Strict):
    accepted: Literal[True]
    notice_version: str = Field(min_length=1, max_length=16)
    mode: Mode
    mic_device_id: str = Field(min_length=1, max_length=300)
    system_device_id: str = Field(min_length=1, max_length=300)


class StartRequest(Strict):
    receipt_id: str = Field(min_length=1, max_length=64)
    mode: Mode
    mic_device_id: str = Field(min_length=1, max_length=300)
    system_device_id: str = Field(min_length=1, max_length=300)
    language: Language = "auto"
    title: str | None = Field(default=None, max_length=120)


class SessionCommand(Strict):
    session_id: str = Field(min_length=1, max_length=64)


class EmptyBody(Strict):
    pass


class SettingsPatch(Strict):
    mic_device_id: str | None = Field(default=None, max_length=300)
    system_device_id: str | None = Field(default=None, max_length=300)
    language: Language | None = None
    language_manual: bool | None = None  # True only when chosen in Settings > Advanced
    default_mode: Literal["online"] | None = None


class RestartAudioRequest(Strict):
    session_id: str = Field(min_length=1, max_length=64)
    mic_device_id: str | None = Field(default=None, max_length=300)
    system_device_id: str | None = Field(default=None, max_length=300)
    receipt_id: str | None = Field(default=None, max_length=64)


class RenameRequest(Strict):
    title: str = Field(min_length=1, max_length=120)
