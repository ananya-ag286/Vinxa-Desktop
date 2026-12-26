from __future__ import annotations

import os
from dataclasses import dataclass
from pathlib import Path
from urllib.parse import urlparse

REPO_ROOT = Path(__file__).resolve().parents[2]
GNANI_LLM_HOST = "api.vachana.ai"


def _parse_dotenv(path: Path) -> dict[str, str]:
    values: dict[str, str] = {}
    if not path.is_file():
        return values
    for raw in path.read_text(encoding="utf-8").splitlines():
        line = raw.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, _, value = line.partition("=")
        value = value.strip()
        if len(value) >= 2 and value[0] == value[-1] and value[0] in "\"'":
            value = value[1:-1]
        values[key.strip()] = value
    return values


def _provider_name(base_url: str) -> str:
    host = (urlparse(base_url).hostname or "").lower()
    known = {
        "api.openai.com": "OpenAI",
        "generativelanguage.googleapis.com": "Google Gemini",
        "api.groq.com": "Groq",
        "api.mistral.ai": "Mistral",
        "openrouter.ai": "OpenRouter",
        GNANI_LLM_HOST: "Gnani AI (Evon)",
    }
    return known.get(host, host or "notes provider")


@dataclass(frozen=True)
class Config:
    data_dir: Path
    gnani_api_key: str | None = None
    gnani_model: str = "prisma-v3.0"
    notes_api_key: str | None = None
    notes_base_url: str = "https://api.openai.com/v1"
    notes_model: str | None = None
    notes_response_format: str = "json_schema"
    notes_provider_name: str = "OpenAI"
    notes_reasoning_effort: str | None = None
    log_level: str = "INFO"
    # Developer-only replay sources. Never honored in packaged builds (Electron does not pass them).
    dev_replay_mic: Path | None = None
    dev_replay_system: Path | None = None
    # Developer-only: use a scripted mock speech provider with the replay devices (never real Gnani, never
    # notes). Honored only together with --dev and replay sources, like the replay devices themselves.
    dev_mock_stt: bool = False
    dev_mock_script: Path | None = None   # developer smoke only: phrases the mock speech provider returns, per source

    @property
    def speaker_models_dir(self) -> Path:
        """Where the user-confirmed speaker model download is stored (inside the app data folder)."""
        return self.data_dir / "models" / "speakers"

    @property
    def offline_models_dir(self) -> Path:
        """Where the offline transcription pack (Whisper base + Silero VAD) is stored, inside the app data folder."""
        return self.data_dir / "models" / "offline"
    @property
    def online_ready(self) -> bool:
        return bool(self.gnani_api_key)

    @property
    def notes_ready(self) -> bool:
        return bool(self.notes_api_key and self.notes_model)

    @property
    def replay_enabled(self) -> bool:
        return self.dev_replay_mic is not None and self.dev_replay_system is not None


def _default_data_dir() -> Path:
    base = os.environ.get("LOCALAPPDATA") or str(Path.home())
    return Path(base) / "VinxaDesktop" / "data"


def load_config(data_dir: str | None = None, env: dict[str, str] | None = None,
                dotenv_path: Path | None = None) -> Config:
    merged = _parse_dotenv(dotenv_path or REPO_ROOT / ".env")
    merged.update({k: v for k, v in (env if env is not None else os.environ).items() if v != ""})

    def get(name: str) -> str | None:
        value = merged.get(name, "").strip()
        return value or None

    resolved_dir = Path(data_dir or get("VINXA_DATA_DIR") or _default_data_dir())
    base_url = (get("NOTES_BASE_URL") or "https://api.openai.com/v1").rstrip("/")
    fmt = get("NOTES_RESPONSE_FORMAT") or "json_schema"
    if fmt not in ("json_schema", "json_object"):
        fmt = "json_schema"
    gnani_key = get("GNANI_API_KEY")
    is_gnani_llm = (urlparse(base_url).hostname or "").lower() == GNANI_LLM_HOST
    # Gnani Evon uses the same key as Gnani STT; reuse it instead of copying the secret into a second variable.
    notes_key = get("NOTES_API_KEY") or (gnani_key if is_gnani_llm else None)
    effort = get("NOTES_REASONING_EFFORT") or ("none" if is_gnani_llm else None)
    replay_mic = get("VINXA_DEV_REPLAY_MIC")
    replay_sys = get("VINXA_DEV_REPLAY_SYSTEM")
    return Config(
        data_dir=resolved_dir,
        gnani_api_key=gnani_key,
        gnani_model=get("GNANI_MODEL") or "prisma-v3.0",
        notes_api_key=notes_key,
        notes_reasoning_effort=effort,
        notes_base_url=base_url,
        notes_model=get("NOTES_MODEL"),
        notes_response_format=fmt,
        notes_provider_name=get("NOTES_PROVIDER_NAME") or _provider_name(base_url),
        log_level=(get("VINXA_LOG_LEVEL") or "INFO").upper(),
        dev_replay_mic=Path(replay_mic) if replay_mic else None,
        dev_replay_system=Path(replay_sys) if replay_sys else None,
        dev_mock_stt=get("VINXA_DEV_MOCK_STT") == "1",
        dev_mock_script=Path(get("VINXA_DEV_MOCK_SCRIPT")) if get("VINXA_DEV_MOCK_SCRIPT") else None,
    )
