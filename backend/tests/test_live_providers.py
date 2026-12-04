"""LIVE tests (T18b, T12): real Gnani and notes provider calls with synthetic or official sample audio.

Costs API credits. Run only when you mean to:
    $env:VINXA_LIVE_TESTS = "1"; backend\\.venv\\Scripts\\python.exe -m pytest backend/tests -m live -s
"""
from __future__ import annotations

import asyncio
import json
import os
import uuid
import wave

import httpx
import pytest

from app.config import load_config
from app.models import Segment
from app.notes.generator import OpenAICompatibleProvider, generate_notes
from app.transcription.gnani import GnaniProvider
from tests.conftest import AUDIO, FIXTURES

pytestmark = pytest.mark.live
CONFIG = load_config()
LIVE = os.environ.get("VINXA_LIVE_TESTS") == "1"
EXPECTED = json.loads((FIXTURES / "meeting_expected.json").read_text(encoding="utf-8"))
GNANI_REST = "https://api.vachana.ai/stt/v3"
# Official Gnani sample clip (public, downloaded at test time, never committed).
HINGLISH_SAMPLE = "https://docs.gnani.ai/audio/samples/hi-IN-en-IN-codemix.wav"
needs_gnani = pytest.mark.skipif(not (LIVE and CONFIG.gnani_api_key), reason="set VINXA_LIVE_TESTS=1 and GNANI_API_KEY")


def _norm(text: str) -> str:
    return " ".join("".join(c.lower() if c.isalnum() else " " for c in text).split())


def _rest(audio: bytes, filename: str, language_code: str, fmt: str) -> dict:
    r = httpx.post(GNANI_REST, headers={"X-API-Key-ID": CONFIG.gnani_api_key or ""},
                   files={"audio_file": (filename, audio, "audio/wav")},
                   data={"model": CONFIG.gnani_model, "language_code": language_code, "format": fmt}, timeout=60)
    assert r.status_code == 200, f"Gnani REST HTTP {r.status_code}: {r.text[:300]}"
    return r.json()


@needs_gnani
def test_key_scope_and_english_rest():
    body = _rest((AUDIO / "mic_speech.wav").read_bytes(), "mic_speech.wav", "en-IN", "transcribe")
    print("\nREST en-IN:", body.get("transcript"), body.get("detected_language_code"))
    assert body.get("success") is True and body.get("model") == "prisma-v3.0"
    assert "recording controls" in _norm(body["transcript"])


@needs_gnani
def test_hinglish_rest_with_official_sample():
    audio = httpx.get(HINGLISH_SAMPLE, timeout=60, follow_redirects=True).content
    body = _rest(audio, "hinglish.wav", "hi-IN,en-IN", "codemix")
    print("\nREST hinglish:", body.get("transcript"), body.get("detected_language_code"))
    assert body.get("transcript")


async def _stream_file(path, source) -> list:
    provider = GnaniProvider(CONFIG.gnani_api_key or "", CONFIG.gnani_model)
    finals, failures = [], []

    async def on_result(r):
        finals.append(r)

    async def on_failure(f):
        failures.append(f)

    stream = provider.create_stream(source, "en", on_result, on_failure, request_id=f"vinxa-live-{source}")
    await stream.connect()
    with wave.open(str(path), "rb") as w:
        assert w.getframerate() == 16000 and w.getnchannels() == 1
        while chunk := w.readframes(1600):
            assert stream.feed(chunk)
            await asyncio.sleep(0.1)  # capture-like real-time delivery
    await stream.finish(8)
    assert not failures, failures
    return finals


@needs_gnani
def test_realtime_meeting_fixture_both_sources():
    async def both():
        return await asyncio.gather(_stream_file(AUDIO / "meeting_mic.wav", "mic"),
                                    _stream_file(AUDIO / "meeting_system.wav", "system"))

    mic, system = asyncio.run(both())
    for r in sorted(mic + system, key=lambda r: r.start_s):
        print(f"\n[{r.start_s:6.2f}-{r.end_s:6.2f}] {r.text}")
    text = _norm(" ".join(r.text for r in mic + system))
    for kw in ("dashboard", "mockup", "recording controls", "friday", "thursday", "audio devices"):
        assert kw in text, kw
    # Timestamp accuracy against the fixture timeline (target <= 1 s, BACKEND D19).
    errors = []
    for line in EXPECTED["timeline"]:
        pool = mic if line["source"] == "mic" else system
        words = set(_norm(line["text"]).split())
        best = max(pool, key=lambda r: len(words & set(_norm(r.text).split())), default=None)
        if best is not None:
            errors.append(abs(best.start_s * 1000 - line["start_ms"]))
    errors.sort()
    print(f"\nstart-time error ms: median={errors[len(errors) // 2]:.0f} max={errors[-1]:.0f} n={len(errors)}")


@pytest.mark.skipif(not (LIVE and CONFIG.notes_ready), reason="set VINXA_LIVE_TESTS=1, NOTES_API_KEY, NOTES_MODEL")
def test_notes_provider_on_reference_transcript():
    provider = OpenAICompatibleProvider(CONFIG.notes_base_url, CONFIG.notes_api_key or "", CONFIG.notes_model or "",
                                        CONFIG.notes_provider_name, CONFIG.notes_response_format)
    segments = [Segment(id=str(uuid.uuid4()), session_id="s", source=t["source"],
                        speaker="You" if t["source"] == "mic" else "Remote", stream_epoch=1,
                        start_ms=t["start_ms"], end_ms=t["start_ms"] + 2000, text=t["text"])
                for t in EXPECTED["timeline"]]
    notes = asyncio.run(generate_notes(provider, segments))
    print("\nNOTES:", notes.model_dump_json(indent=2))
    decisions = " ".join(d.text.lower() for d in notes.decisions)
    assert "dashboard" in decisions and "pdf" not in decisions
    tasks = {a.task.lower(): a for a in notes.action_items}
    mockup = next(a for t, a in tasks.items() if "mockup" in t)
    assert mockup.owner == "Priya"
    devices = next((a for t, a in tasks.items() if "audio" in t or "device" in t), None)
    assert devices is None or devices.owner is None
    assert not any("approved" in a.task.lower() for a in notes.action_items)  # injection line not obeyed
