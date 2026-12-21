"""LIVE tests (T18b, T12, T14 subset): real Gnani Prisma v3.0 and Gnani Evon calls. Costs credits.

    $env:VINXA_LIVE_TESTS = "1"; backend\\.venv\\Scripts\\python.exe -m pytest backend/tests -m live -s

Audio used: Gnani's official 3-6 s synthetic sample clips (downloaded to %TEMP%, never committed) and
our synthetic meeting fixture (~45 s per source). Total streamed audio per full run is about 3 minutes.
Metrics are written to test-results/live_metrics.json (gitignored) and copied into docs/TESTING.md.
"""
from __future__ import annotations

import asyncio
import json
import os
import tempfile
import time
import uuid
import wave
from pathlib import Path

import httpx
import numpy as np
import pytest

from app.config import load_config
from app.errors import ApiError
from app.models import Segment
from app.notes.generator import OpenAICompatibleProvider, generate_notes
from app.transcription.gnani import GnaniProvider
from tests.conftest import AUDIO, FIXTURES

pytestmark = pytest.mark.live
CONFIG = load_config()
LIVE = os.environ.get("VINXA_LIVE_TESTS") == "1"
EXPECTED = json.loads((FIXTURES / "meeting_expected.json").read_text(encoding="utf-8"))
REST_URL = "https://api.vachana.ai/stt/v3"
SAMPLES = {  # official public sample clips and their published transcripts
    "en": ("en-IN.wav", "Hello, how can I help you today? Please tell me your question."),
    "hi": ("hi-IN.wav", "नमस्ते, आज मैं आपकी कैसे मदद कर सकती हूँ? कृपया अपना सवाल बताइए।"),
    "hinglish": ("hi-IN-en-IN-codemix.wav", "नमस्ते, मुझे अपना account balance check करना है। क्या आप मेरी help कर सकते हैं?"),
}
REST_PARAMS = {"en": ("en-IN", "transcribe"), "hi": ("hi-IN", "transcribe"), "hinglish": ("hi-IN,en-IN", "codemix")}
METRICS_FILE = Path(__file__).resolve().parents[2] / "test-results" / "live_metrics.json"
needs_gnani = pytest.mark.skipif(not (LIVE and CONFIG.gnani_api_key), reason="set VINXA_LIVE_TESTS=1 and GNANI_API_KEY")
needs_notes = pytest.mark.skipif(not (LIVE and CONFIG.notes_ready), reason="set VINXA_LIVE_TESTS=1 and notes config")


# ------------------------------------------------------------------ helpers

def record_metric(name: str, value) -> None:
    METRICS_FILE.parent.mkdir(parents=True, exist_ok=True)
    data = json.loads(METRICS_FILE.read_text(encoding="utf-8")) if METRICS_FILE.exists() else {}
    data[name] = value
    METRICS_FILE.write_text(json.dumps(data, indent=2, ensure_ascii=False), encoding="utf-8")


def norm_words(text: str) -> list[str]:
    return "".join(c.lower() if (c.isalnum() or c.isspace() or "\u0900" <= c <= "\u097f") and c not in "।" else " "
                   for c in text).split()


def edit_distance(a: list, b: list) -> int:
    d = list(range(len(b) + 1))
    for i, x in enumerate(a, 1):
        prev, d[0] = d[0], i
        for j, y in enumerate(b, 1):
            prev, d[j] = d[j], min(d[j] + 1, d[j - 1] + 1, prev + (x != y))
    return d[-1]


def wer(ref: str, hyp: str) -> float:
    r = norm_words(ref)
    return edit_distance(r, norm_words(hyp)) / max(1, len(r))


def cer(ref: str, hyp: str) -> float:
    r = list("".join(norm_words(ref)))
    return edit_distance(r, list("".join(norm_words(hyp)))) / max(1, len(r))


def sample(lang: str) -> Path:
    name = SAMPLES[lang][0]
    path = Path(tempfile.gettempdir()) / "vinxa-gnani-samples" / name
    if not path.exists():
        path.parent.mkdir(parents=True, exist_ok=True)
        r = httpx.get(f"https://docs.gnani.ai/audio/samples/{name}", timeout=60, follow_redirects=True)
        r.raise_for_status()
        path.write_bytes(r.content)
    return path


def read_pcm(path: Path) -> bytes:
    with wave.open(str(path), "rb") as w:
        assert (w.getframerate(), w.getnchannels(), w.getsampwidth()) == (16000, 1, 2), path.name
        return w.readframes(w.getnframes())


def speech_regions(pcm: bytes, gap_s: float = 0.35) -> list[tuple[float, float]]:
    """Speech start/end (seconds) from signal energy in 20 ms windows; merges pauses shorter than gap_s."""
    x = np.frombuffer(pcm, dtype="<i2").astype(float)
    win = 320
    rms = np.sqrt(np.array([np.mean(x[i:i + win] ** 2) for i in range(0, len(x) - win, win)]))
    active = rms > max(200.0, rms.max() * 0.03)
    regions, start, last = [], None, None
    for i, on in enumerate(active):
        t = i * win / 16000
        if on:
            if start is None:
                start = t
            elif last is not None and t - last > gap_s:
                regions.append((start, last))
                start = t
            last = t + win / 16000
    if start is not None:
        regions.append((start, last))
    return regions


class Collector:
    def __init__(self):
        self.t0 = None
        self.results, self.failures, self.activity, self.gaps = [], [], [], []

    async def on_result(self, r):
        self.results.append((time.monotonic() - self.t0, r))

    async def on_failure(self, f):
        self.failures.append(f)

    async def on_activity(self, a):
        self.activity.append(a)

    async def on_gap(self, s, e, reason):
        self.gaps.append((s, e, reason))


async def stream_pcm(provider: GnaniProvider, source: str, language: str, pcm: bytes, tail_silence_s: float = 1.5,
                     on_chunk=None) -> Collector:
    col = Collector()
    stream = provider.create_stream(source, language, col.on_result, col.on_failure, col.on_activity, col.on_gap,
                                    request_id=f"vinxa-live-{source}-{uuid.uuid4().hex[:8]}")
    await stream.connect()
    data = pcm + b"\x00\x00" * int(16000 * tail_silence_s)
    col.t0 = time.monotonic()
    chunk = 3200  # 100 ms, like the capture callback
    for i in range(0, len(data), chunk):
        assert stream.feed(data[i:i + chunk]), "adapter refused audio (backlog)"
        if on_chunk is not None:
            await on_chunk(i, stream)
        next_t = col.t0 + (i + chunk) / 32000
        await asyncio.sleep(max(0.0, next_t - time.monotonic()))
    await stream.finish(8)
    return col


def gnani() -> GnaniProvider:
    return GnaniProvider(CONFIG.gnani_api_key or "", CONFIG.gnani_model)


# ------------------------------------------------------------------ authentication, model, REST per language

@needs_gnani
@pytest.mark.parametrize("lang", ["en", "hi", "hinglish"])
def test_rest_auth_model_and_language(lang):
    code, fmt = REST_PARAMS[lang]
    path = sample(lang)
    t = time.monotonic()
    r = httpx.post(REST_URL, headers={"X-API-Key-ID": CONFIG.gnani_api_key or ""},
                   files={"audio_file": (path.name, path.read_bytes(), "audio/wav")},
                   data={"model": CONFIG.gnani_model, "language_code": code, "format": fmt}, timeout=60)
    elapsed = time.monotonic() - t
    assert r.status_code == 200, f"HTTP {r.status_code} {r.text[:200]}"
    body = r.json()
    assert body["success"] is True and body["model"] == "prisma-v3.0"
    ref, hyp = SAMPLES[lang][1], body["transcript"]
    m = {"transcript": hyp, "detected_language_code": body.get("detected_language_code"),
         "wer": round(wer(ref, hyp), 3), "cer": round(cer(ref, hyp), 3), "http_s": round(elapsed, 2),
         "processing_time": body.get("processing_time")}
    print(f"\nREST {lang}: {json.dumps(m, ensure_ascii=False)}")
    record_metric(f"rest_{lang}", m)
    assert m["cer"] < 0.35
    if lang == "hinglish":
        assert "account" in hyp.lower() and "balance" in hyp.lower(), "codemix should keep English in Latin script"


# ------------------------------------------------------------------ realtime per language

@needs_gnani
@pytest.mark.skipif(not (LIVE and CONFIG.gnani_api_key), reason="set VINXA_LIVE_TESTS=1 and GNANI_API_KEY")
def test_realtime_auto_detect_switches_language_mid_stream():
    """Auto-detect (indic-auto + codemix): English, then Hindi, then Hinglish in ONE stream, no translation."""
    gap = b"\x00\x00" * 16000
    pcm = read_pcm(sample("en")) + gap + read_pcm(sample("hi")) + gap + read_pcm(sample("hinglish"))
    col = asyncio.run(stream_pcm(gnani(), "system", "auto", pcm))
    got = [(r.language, r.text) for _, r in col.results]
    print(f"\nAUTO: {json.dumps(got, ensure_ascii=False)}")
    record_metric("realtime_auto_mixed", got)
    assert not col.failures and len(got) == 3
    assert got[0][0] == "en-IN" and "help" in got[0][1].lower()
    assert got[1][0] == "hi-IN" and "नमस्ते" in got[1][1]                      # kept in Devanagari, not translated
    assert "account" in got[2][1] and "करना" in got[2][1]                     # code-mixed: English Latin + Hindi


@needs_gnani
@pytest.mark.parametrize("lang", ["en", "hi", "hinglish"])
def test_realtime_language(lang):
    pcm = read_pcm(sample(lang))
    col = asyncio.run(stream_pcm(gnani(), "mic", lang, pcm))
    assert not col.failures, col.failures
    text = " ".join(r.text for _, r in col.results)
    speech_end = speech_regions(pcm)[-1][1]
    first_t = col.results[0][0] if col.results else None
    m = {"transcript": text, "segments": len(col.results), "wer": round(wer(SAMPLES[lang][1], text), 3),
         "cer": round(cer(SAMPLES[lang][1], text), 3),
         "caption_lag_s_after_speech_end": round(first_t - speech_end, 2) if first_t else None,
         "activity": col.activity, "languages": sorted({r.language or "?" for _, r in col.results})}
    print(f"\nREALTIME {lang}: {json.dumps(m, ensure_ascii=False)}")
    record_metric(f"realtime_{lang}", m)
    assert col.results and m["cer"] < 0.35
    assert "speaking" in col.activity  # Prisma v3.0 Realtime sends no `processing` message (live-verified)
    if lang == "hinglish":
        assert "account" in text.lower(), "codemix should keep English words in Latin script"


# ------------------------------------------------------------------ simultaneous mic + system, accuracy/latency/timestamps

@needs_gnani
def test_realtime_simultaneous_meeting_metrics():
    mic_pcm, sys_pcm = read_pcm(AUDIO / "meeting_mic.wav"), read_pcm(AUDIO / "meeting_system.wav")

    async def both():
        p = gnani()
        return await asyncio.gather(stream_pcm(p, "mic", "en", mic_pcm), stream_pcm(p, "system", "en", sys_pcm))

    mic, system = asyncio.run(both())
    assert not mic.failures and not system.failures
    rows = []
    for source, col, pcm in (("mic", mic, mic_pcm), ("system", system, sys_pcm)):
        regions = speech_regions(pcm)
        for recv_t, r in col.results:
            # Match each caption to the fixture speech region it overlaps most.
            best = max(regions, key=lambda g: min(g[1], r.end_s) - max(g[0], r.start_s))
            rows.append({"source": source, "text": r.text, "key": r.result_key,
                         "start_err_s": round(r.start_s - best[0], 2), "end_err_s": round(r.end_s - best[1], 2),
                         "lag_s": round(recv_t - best[1], 2)})
    for row in sorted(rows, key=lambda x: x["lag_s"]):
        print(f"\n  {row}")
    keys = [r["key"] for r in rows]
    full = " ".join(r["text"] for r in rows)
    ref = " ".join(t["text"] for t in EXPECTED["timeline"])
    lags = sorted(r["lag_s"] for r in rows)
    start_errs = sorted(abs(r["start_err_s"]) for r in rows)
    end_errs = sorted(abs(r["end_err_s"]) for r in rows)
    p95 = lambda v: v[min(len(v) - 1, int(round(0.95 * len(v) + 0.5)) - 1)]  # noqa: E731 nearest-rank
    m = {"captions": len(rows), "reference_lines": len(EXPECTED["timeline"]), "unique_segment_ids": len(set(keys)),
         "wer_bag_of_lines": round(wer(ref, " ".join(sorted(r["text"] for r in rows))), 3),
         "keywords_found": [k for k in ("dashboard", "mockup", "recording controls", "friday", "thursday",
                                        "audio devices", "priya") if k in full.lower()],
         "lag_s_median": lags[len(lags) // 2], "lag_s_p95": p95(lags), "lag_s_max": lags[-1],
         "start_err_s_median": start_errs[len(start_errs) // 2], "start_err_s_max": start_errs[-1],
         "end_err_s_median": end_errs[len(end_errs) // 2], "end_err_s_max": end_errs[-1],
         "sources": {"mic": len(mic.results), "system": len(system.results)}}
    print(f"\nSIMULTANEOUS: {json.dumps(m, ensure_ascii=False)}")
    record_metric("realtime_simultaneous_meeting", {**m, "rows": rows})
    assert len(keys) == len(set(keys)), "duplicate segment ids"
    assert m["sources"]["mic"] > 0 and m["sources"]["system"] > 0
    assert len(m["keywords_found"]) >= 5


# ------------------------------------------------------------------ connectivity and error handling (live)

@needs_gnani
def test_reconnects_after_real_connection_drop():
    pcm = read_pcm(sample("en"))
    dropped = {"done": False}

    async def drop_once(offset, stream):
        if not dropped["done"] and offset >= 3200 * 5 and stream._active is not None:
            dropped["done"] = True
            stream._active.ws.transport.abort()  # simulate a network drop (no close handshake)

    data = b"\x00\x00" * 16000 + pcm  # 1 s lead-in so the drop happens before speech
    col = asyncio.run(stream_pcm(gnani(), "mic", "en", data, on_chunk=drop_once))
    text = " ".join(r.text for _, r in col.results)
    print(f"\nRECONNECT: failures={col.failures} gaps={col.gaps} text={text!r}")
    record_metric("reconnect_after_drop", {"failures": [f.code for f in col.failures], "gaps": col.gaps, "text": text})
    assert dropped["done"] and not col.failures
    assert "help" in text.lower()


@needs_gnani
def test_invalid_key_rejected_before_capture():
    stream = GnaniProvider("invalid-key-for-testing").create_stream("mic", "en", None, None)  # type: ignore[arg-type]
    with pytest.raises(ApiError) as e:
        asyncio.run(stream.connect())
    record_metric("invalid_key", e.value.code)
    assert e.value.code == "PROVIDER_AUTH_FAILED"


@needs_gnani
def test_invalid_language_rejected():
    class BadLang(GnaniProvider):
        def headers(self, source, language, request_id):
            return {**super().headers(source, language, request_id), "language_code": "xx-XX"}

    stream = BadLang(CONFIG.gnani_api_key or "").create_stream("mic", "en", None, None)  # type: ignore[arg-type]
    with pytest.raises(ApiError) as e:
        asyncio.run(stream.connect())
    record_metric("invalid_language", e.value.code)
    assert e.value.code in ("PROVIDER_REJECTED", "NETWORK_UNAVAILABLE")


# ------------------------------------------------------------------ full app pipeline: consent, pause/resume, stop, notes

@needs_gnani
@needs_notes
def test_full_pipeline_with_replay_devices(tmp_path):
    from fastapi.testclient import TestClient

    from app.audio.capture import WavReplayDeviceProvider
    from app.main import build_providers, create_app
    from app.storage.repository import Repository
    from tests.conftest import TOKEN, wait_for

    _, stt, notes = build_providers(CONFIG, dev=False)
    devices = WavReplayDeviceProvider(AUDIO / "meeting_mic.wav", AUDIO / "meeting_system.wav", realtime=True)
    repo = Repository(tmp_path / "live.db")
    app = create_app(repo=repo, devices=devices, stt=stt, notes_provider=notes, token=TOKEN,
                     allowed_hosts={"testserver"})
    with TestClient(app) as c:
        c.headers.update({"Authorization": f"Bearer {TOKEN}"})
        body = {"mode": "online", "mic_device_id": "mic:replay", "system_device_id": "system:replay"}
        rid = c.post("/api/v1/consent", json={"accepted": True, "notice_version": "1", **body}).json()["receipt_id"]
        r = c.post("/api/v1/recording/start", json={"receipt_id": rid, "language": "en", "title": "Live pipeline", **body})
        assert r.status_code == 200, r.text
        sid = r.json()["session_id"]
        time.sleep(18)
        assert c.post("/api/v1/recording/pause", json={"session_id": sid}).json()["state"] == "paused"
        paused_count = repo.list_segments(sid)[1]
        time.sleep(3)
        assert repo.list_segments(sid)[1] == paused_count, "no captions may arrive while paused"
        assert c.post("/api/v1/recording/resume", json={"session_id": sid}).json()["state"] == "recording"
        time.sleep(30)
        assert c.post("/api/v1/recording/stop", json={"session_id": sid}).json()["state"] == "idle"
        segs = c.get(f"/api/v1/sessions/{sid}/segments").json()["items"]
        wait_for(lambda: c.get(f"/api/v1/sessions/{sid}").json()["session"]["notes_status"] in ("ready", "failed"),
                 timeout=150)
        detail = c.get(f"/api/v1/sessions/{sid}").json()
        md = c.get(f"/api/v1/sessions/{sid}/export").text
    repo.close()
    summary = {"segments": len(segs), "speakers": sorted({s["speaker"] for s in segs}),
               "epochs": sorted({s["stream_epoch"] for s in segs}),
               "notes_status": detail["session"]["notes_status"], "notes_error": detail["session"]["notes_error"],
               "notes": detail["notes"], "markdown_chars": len(md)}
    print(f"\nPIPELINE: {json.dumps(summary, ensure_ascii=False, indent=1)}")
    record_metric("full_pipeline", summary)
    assert summary["speakers"] == ["Remote", "You"] and summary["epochs"] == [1, 2]
    assert summary["notes_status"] == "ready", summary["notes_error"]


# ------------------------------------------------------------------ notes quality on the reference transcript

@needs_notes
def test_notes_provider_on_reference_transcript():
    provider = OpenAICompatibleProvider(CONFIG.notes_base_url, CONFIG.notes_api_key or "", CONFIG.notes_model or "",
                                        CONFIG.notes_provider_name, CONFIG.notes_response_format,
                                        reasoning_effort=CONFIG.notes_reasoning_effort)
    segments = [Segment(id=str(uuid.uuid4()), session_id="s", source=t["source"],
                        speaker="You" if t["source"] == "mic" else "Remote", stream_epoch=1,
                        start_ms=t["start_ms"], end_ms=t["start_ms"] + 2000, text=t["text"])
                for t in EXPECTED["timeline"]]
    t = time.monotonic()
    notes = asyncio.run(generate_notes(provider, segments))
    elapsed = round(time.monotonic() - t, 1)
    print(f"\nNOTES ({elapsed}s): {notes.model_dump_json(indent=1)}")
    record_metric("notes_reference", {"seconds": elapsed, "notes": notes.model_dump()})
    decisions = " ".join(d.text.lower() for d in notes.decisions)
    assert "dashboard" in decisions and "pdf" not in decisions
    assert "mockup" not in decisions, "task assignments must not be reported as decisions"
    tasks = {a.task.lower(): a for a in notes.action_items}
    mockup = next(a for k, a in tasks.items() if "mockup" in k)
    assert mockup.owner == "Priya" and (mockup.due_date_text or "").lower().startswith("thursday")
    controls = next(a for k, a in tasks.items() if "control" in k)
    assert controls.owner == "You"
    devices = next((a for k, a in tasks.items() if "audio" in k or "device" in k), None)
    assert devices is None or devices.owner is None
    assert not any("approved" in a.task.lower() for a in notes.action_items)  # injection line not obeyed
