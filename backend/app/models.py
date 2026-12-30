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
    # Experimental speaker separation (Phase 1.2). None/False in normal sessions.
    # speaker_key: "you" | "remote-N" | "unknown" | "remote" (fallback) | "pending" (label not ready yet)
    speaker_key: str | None = None
    speaker_change: bool = False   # this phrase's audio likely holds more than one voice (text not split)
    speaker_locked: bool = False   # assigned by the user; automatic correction never changes it


class SessionSpeaker(BaseModel):
    """A session-scoped speaker reference (no voice data). Names are set only by the user (Step C)."""
    speaker_key: str
    label: str                     # "Remote 1", "Unknown Speaker", ...
    display_name: str | None = None
    name_confirmed: bool = False
    color_index: int
    first_ms: int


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
    speaker_separation: bool = False  # experimental speaker separation was used for this session
    speaker_consent_version: str | None = None  # feature-specific consent notice the user accepted for it
    name_analysis: bool = False  # the user also consented to reading participant names from one meeting window


OwnerStatus = Literal["speaker", "named", "needs_confirmation", "unassigned"]
class EvidenceStatement(BaseModel):
    text: str = Field(min_length=1, max_length=600)
    evidence_segment_ids: list[str] = Field(min_length=1, max_length=20)
    # Speaker-aware notes (Phase 1.2 Step D): stable session speaker keys. `speakers` is the display text,
    # filled in when the notes are read so renames show up without a new provider request.
    speaker_keys: list[str] = Field(default_factory=list, max_length=8)
    speakers: list[str] = Field(default_factory=list, max_length=8)
class ActionItem(BaseModel):
    task: str = Field(min_length=1, max_length=400)
    owner: str | None = Field(default=None, max_length=80)
    due_date_text: str | None = Field(default=None, max_length=80)
    evidence_segment_ids: list[str] = Field(min_length=1, max_length=20)
    # None for notes written before speaker-aware notes existed or for sessions without speaker identification.
    owner_status: OwnerStatus | None = None
    owner_key: str | None = Field(default=None, max_length=20)
class SpeakerContribution(BaseModel):
    speaker_key: str = Field(max_length=20)
    speaker: str = ""                      # display text, filled in when read
    text: str = Field(min_length=1, max_length=600)
    evidence_segment_ids: list[str] = Field(min_length=1, max_length=20)


class Notes(BaseModel):
    schema_version: Literal[1] = 1
    provider: str
    model: str
    generated_at: str
    summary: list[EvidenceStatement]
    decisions: list[EvidenceStatement]
    action_items: list[ActionItem]
    speaker_aware: bool = False
    speaker_contributions: list[SpeakerContribution] = Field(default_factory=list)
    # Set when the speaker assignments changed after the notes were written; the notes may now be wrong.
    review_reason: str | None = None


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

class SpeakerSummary(BaseModel):
    """One speaker of a saved session with how much it spoke. No voice data."""
    speaker_key: str
    label: str
    display_name: str | None = None
    name_confirmed: bool = False
    color_index: int | None = None
    first_ms: int = 0
    segment_count: int = 0
    speech_ms: int = 0
    editable: bool = True          # False for the Unknown Speaker / plain Remote buckets


class OfflineImportRequest(Strict):
    path: str = Field(min_length=1, max_length=1000)
class RegenerateNotesRequest(Strict):
    confirmed: bool
class SuggestionAcceptRequest(Strict):
    name: str | None = Field(default=None, max_length=60)
    # The key of the name the user was shown. Required for meeting-window suggestions: if the suggestion changed or was withdrawn in the
    # meantime the request is refused (409 SUGGESTION_STALE) instead of applying a name the user never saw.
    expected_name_key: str | None = Field(default=None, max_length=80)


class SuggestionDismissRequest(Strict):
    expected_name_key: str | None = Field(default=None, max_length=80)
class ModelDownloadRequest(Strict):
    confirmed: bool
    expected_bytes: int


class SpeakerRenameRequest(Strict):
    display_name: str | None = Field(default=None, max_length=60)


class SpeakerMergeRequest(Strict):
    source_key: str = Field(min_length=1, max_length=20)
    target_key: str = Field(min_length=1, max_length=20)


class SegmentSpeakerRequest(Strict):
    speaker_key: str = Field(min_length=1, max_length=20)


class ConsentRequest(Strict):
    accepted: Literal[True]
    notice_version: str = Field(min_length=1, max_length=16)
    mode: Mode
    mic_device_id: str = Field(min_length=1, max_length=300)
    system_device_id: str = Field(min_length=1, max_length=300)
    # Feature-specific consent for experimental speaker identification, separate from recording consent.
    # `speaker_separation: true` is only valid together with the speaker notice version the user saw.
    speaker_separation: bool = False
    speaker_notice_version: str | None = Field(default=None, max_length=16)
    # Separate, optional consent for meeting-name analysis (needs speaker identification). Never remembered.
    name_analysis: bool = False
    name_notice_version: str | None = Field(default=None, max_length=16)


class NameWindow(Strict):
    """The one meeting window the user chose for name analysis. `id` is opaque; the title is shown, never stored."""
    id: str = Field(min_length=1, max_length=120, pattern=r"^[A-Za-z0-9:_\-.]+$")
    title: str = Field(default="", max_length=200)


class StartRequest(Strict):
    receipt_id: str = Field(min_length=1, max_length=64)
    mode: Mode
    mic_device_id: str = Field(min_length=1, max_length=300)
    system_device_id: str = Field(min_length=1, max_length=300)
    language: Language = "auto"
    title: str | None = Field(default=None, max_length=120)
    name_window: NameWindow | None = None  # the one window chosen for name analysis (only with the separate consent)


class SessionCommand(Strict):
    session_id: str = Field(min_length=1, max_length=64)


class EmptyBody(Strict):
    pass


class SettingsPatch(Strict):
    mic_device_id: str | None = Field(default=None, max_length=300)
    system_device_id: str | None = Field(default=None, max_length=300)
    language: Language | None = None
    language_manual: bool | None = None  # True only when chosen in Settings > Advanced
    default_mode: Literal["online", "offline"] | None = None
    # Experimental speaker separation; accepted only in builds started with VINXA_EXPERIMENTAL_SPEAKERS=1
    # (not exposed to the renderer until the consent UI exists, Phase 1.2 Step C).
    speaker_separation: bool | None = None
    mode_recommendation: bool | None = None  # show a (never automatic) mode suggestion before recording
    offline_interim: bool | None = None  # experimental provisional offline captions
    offline_word_split: bool | None = None  # experimental word-level speaker split (offline, speaker sessions)


class RestartAudioRequest(Strict):
    session_id: str = Field(min_length=1, max_length=64)
    mic_device_id: str | None = Field(default=None, max_length=300)
    system_device_id: str | None = Field(default=None, max_length=300)
    receipt_id: str | None = Field(default=None, max_length=64)


class RenameRequest(Strict):
    title: str = Field(min_length=1, max_length=120)
