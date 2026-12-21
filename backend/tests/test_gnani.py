"""Gnani Realtime adapter against a local fake WebSocket server (protocol-level, no real API). T18a."""
from __future__ import annotations

import asyncio
import json
import time

import pytest
import websockets

from app.errors import ApiError
from app.transcription import gnani as g
from app.transcription.gnani import GnaniProvider

CHUNK = 3200  # 100 ms of 16 kHz mono PCM16, like the capture callback
SPEECH = b"\x10\x00" * (CHUNK // 2)


class FakeGnani:
    """Minimal Gnani Realtime server. `script(conn_index, received_bytes, ws)` runs after each audio frame."""

    def __init__(self, script=None, reject=None, connected=True):
        self.script = script
        self.reject = reject  # conn_index -> HTTP status or ("error", message, close_code) or None
        self.connected = connected
        self.conns: list[dict] = []
        self.server = None
        self.url = ""

    async def __aenter__(self):
        async def process_request(connection, request):
            index = len(self.conns) + 1
            status = self.reject(index) if self.reject else None
            if isinstance(status, int):
                self.conns.append({"rejected": status, "headers": dict(request.headers), "frames": [], "texts": []})
                return connection.respond(status, "nope")
            return None

        self.server = await websockets.serve(self._handler, "127.0.0.1", 0, process_request=process_request)
        self.url = f"ws://127.0.0.1:{self.server.sockets[0].getsockname()[1]}/stt/v3/stream"
        return self

    async def __aexit__(self, *exc):
        self.server.close()
        await self.server.wait_closed()

    async def _handler(self, ws):
        rec = {"headers": dict(ws.request.headers), "frames": [], "texts": [], "ws": ws, "received": 0,
               "t0": time.monotonic(), "times": []}
        self.conns.append(rec)
        index = len(self.conns)
        rule = self.reject(index) if self.reject else None
        if isinstance(rule, tuple):
            _, message, code = rule
            await ws.send(json.dumps({"type": "error", "message": message}))
            await ws.close(code=code)
            return
        await ws.send(json.dumps({"type": "connected", "message": "ready",
                                  "config": {"sample_rate": 16000, "chunk_size": 512,
                                             "language_code": rec["headers"].get("language_code")}}))
        try:
            async for msg in ws:
                if isinstance(msg, bytes):
                    rec["frames"].append(len(msg))
                    rec["times"].append(time.monotonic())
                    rec["received"] += len(msg)
                    if self.script:
                        await self.script(index, rec, ws)
                else:
                    rec["texts"].append(json.loads(msg)["type"])
                    if self.script:
                        await self.script(index, rec, ws, text=json.loads(msg))
        except websockets.exceptions.ConnectionClosed:
            pass


def transcript(text, seg, duration_ms=800, lang="en-IN"):
    return json.dumps({"type": "transcript", "text": text, "audio_duration_ms": duration_ms, "segment_id": seg,
                       "segment_index": 1, "latency": 120, "is_final": True, "detected_language_code": lang,
                       "timestamp": "2026-12-04T10:00:00Z"})


class Recorder:
    def __init__(self):
        self.results, self.failures, self.activity, self.gaps = [], [], [], []

    async def on_result(self, r):
        self.results.append(r)

    async def on_failure(self, f):
        self.failures.append(f)

    async def on_activity(self, a):
        self.activity.append(a)

    async def on_gap(self, s, e, reason):
        self.gaps.append((s, e, reason))


def make_stream(url, rec, source="system", language="hinglish", **provider_kwargs):
    provider = GnaniProvider("secret-key", url=url, **provider_kwargs)
    return provider.create_stream(source, language, rec.on_result, rec.on_failure, rec.on_activity, rec.on_gap,
                                  request_id="sess-system-1")


async def feed_realtime(stream, seconds, data=SPEECH):
    for _ in range(int(seconds * 10)):
        assert stream.feed(data)
        await asyncio.sleep(0.1)


async def test_headers_language_mapping_and_exact_paced_frames():
    async with FakeGnani() as server:
        rec = Recorder()
        stream = make_stream(server.url, rec)
        await stream.connect()
        await feed_realtime(stream, 1.0)
        await stream.finish(1)
    h = server.conns[0]["headers"]
    assert h["x-api-key-id"] == "secret-key" and h["model"] == "prisma-v3.0"
    assert h["language_code"] == "hi-IN" and h["format"] == "codemix"  # Realtime rejects language lists
    assert h["x-sample-rate"] == "16000" and h["x-idle-timeout-sec"] == "900"
    assert h["x-api-request-id"] == "sess-system-1-1" and h["x-min-silence-ms"] == "600"
    frames = server.conns[0]["frames"]
    assert frames and all(n == 1024 for n in frames)
    times = server.conns[0]["times"]
    # ~1 s of audio must take ~1 s to send (real-time cadence, no burst).
    assert times[-1] - times[0] > 0.7
    assert len(frames) <= 34
    assert server.conns[0]["texts"][-1] == "commit"


async def test_sender_keeps_up_with_real_time():
    """Regression: a tick-counted pacer drifted behind real time on Windows (timer overshoot)."""
    async with FakeGnani() as server:
        stream = make_stream(server.url, Recorder())
        await stream.connect()
        await feed_realtime(stream, 3.0)
        backlog = len(stream._buf)
        await stream.abort()
    assert backlog <= CHUNK * 2, f"sender fell behind: {backlog} bytes buffered"
    assert stream.total_sent_bytes >= 32000 * 2.6


@pytest.mark.parametrize("language,code,fmt", [("en", "en-IN", "transcribe"), ("hi", "hi-IN", "transcribe"),
                                              ("auto", "indic-auto", "codemix")])
async def test_other_languages(language, code, fmt):
    async with FakeGnani() as server:
        rec = Recorder()
        stream = make_stream(server.url, rec, source="mic", language=language)
        await stream.connect()
        await stream.abort()
    h = server.conns[0]["headers"]
    assert (h["language_code"], h["format"], h["x-vad-threshold"]) == (code, fmt, "0.5")


async def test_silence_padding_when_device_delivers_nothing():
    async with FakeGnani() as server:
        rec = Recorder()
        stream = make_stream(server.url, rec)
        await stream.connect()
        stream.feed(SPEECH)  # 100 ms, then the device goes silent (WASAPI loopback with nothing playing)
        await asyncio.sleep(0.8)
        await stream.finish(1)
    frames = server.conns[0]["frames"]
    assert len(frames) >= 15 and all(n == 1024 for n in frames)


async def test_transcript_timestamps_activity_and_dedupe():
    async def script(index, rec, ws, text=None):
        if text is not None:
            return
        if rec["received"] == 1024 * 10:
            await ws.send(json.dumps({"type": "speech_start", "utterance_id": "u1"}))
        if rec["received"] == 1024 * 50:  # 1.6 s sent
            await ws.send(json.dumps({"type": "processing"}))
            await ws.send(transcript("We decided to use the blue dashboard.", "r-seg-1", duration_ms=800))
            await ws.send(transcript("We decided to use the blue dashboard.", "r-seg-1", duration_ms=800))
            await ws.send(transcript("", "r-seg-2"))

    async with FakeGnani(script=script) as server:
        rec = Recorder()
        stream = make_stream(server.url, rec)
        await stream.connect()
        await feed_realtime(stream, 2.0)
        await stream.finish(1)
    assert len(rec.results) == 1  # duplicate segment_id and empty text dropped
    r = rec.results[0]
    assert r.is_final and r.result_key == "r-seg-1" and r.language == "en-IN"
    # end = 1.6 s sent - 0.6 s VAD silence = 1.0 s; start = end - 0.8 s.
    assert abs(r.end_s - 1.0) < 0.1 and abs(r.start_s - 0.2) < 0.1
    assert rec.activity[:3] == ["speaking", "transcribing", "idle"]
    assert rec.failures == []


async def test_timestamps_without_processing_message_use_speech_start_and_latency():
    """Prisma v3.0 Realtime (live) sends speech_start and transcript, but no processing message."""
    async def script(index, rec, ws, text=None):
        if text is not None:
            return
        if rec["received"] == 1024 * 20:  # 0.64 s sent
            await ws.send(json.dumps({"type": "speech_start", "utterance_id": "u1"}))
        if rec["received"] == 1024 * 70:  # 2.24 s sent; transcription took 300 ms
            msg = json.loads(transcript("Okay.", "r-seg-1", duration_ms=1500))
            msg.update(latency=300, utterance_id="u1")
            await ws.send(json.dumps(msg))

    async with FakeGnani(script=script) as server:
        rec = Recorder()
        stream = make_stream(server.url, rec)
        await stream.connect()
        await feed_realtime(stream, 2.5)
        await stream.finish(1)
    r = rec.results[0]
    assert abs(r.start_s - (0.64 - 0.1)) < 0.1          # speech_start minus min speech duration
    assert abs(r.end_s - (2.24 - 0.3 - 0.6)) < 0.1      # receipt minus latency minus VAD silence


async def test_finish_commits_and_waits_for_last_transcript():
    async def script(index, rec, ws, text=None):
        if text is None and rec["received"] == 1024 * 5:
            await ws.send(json.dumps({"type": "speech_start"}))
        if text is not None and text["type"] == "commit":
            await asyncio.sleep(0.2)
            await ws.send(transcript("last words", "r-seg-9"))

    async with FakeGnani(script=script) as server:
        rec = Recorder()
        stream = make_stream(server.url, rec)
        await stream.connect()
        await feed_realtime(stream, 0.5)
        await stream.finish(3)
    assert [r.text for r in rec.results] == ["last words"]


@pytest.mark.parametrize("status,code", [(401, "PROVIDER_AUTH_FAILED"), (403, "PROVIDER_FORBIDDEN"),
                                         (400, "PROVIDER_REJECTED")])
async def test_handshake_http_errors(status, code):
    async with FakeGnani(reject=lambda i: status) as server:
        stream = make_stream(server.url, Recorder())
        with pytest.raises(ApiError) as e:
            await stream.connect()
    assert e.value.code == code


async def test_rate_limit_retried_once_then_succeeds():
    async with FakeGnani(reject=lambda i: 429 if i == 1 else None) as server:
        stream = make_stream(server.url, Recorder())
        await stream.connect()
        await stream.abort()
    assert len(server.conns) == 2


async def test_rate_limit_twice_fails_with_quota():
    async with FakeGnani(reject=lambda i: 429) as server:
        stream = make_stream(server.url, Recorder())
        with pytest.raises(ApiError) as e:
            await stream.connect()
    assert e.value.code == "PROVIDER_QUOTA"


@pytest.mark.parametrize("message,close,code", [("language_code missing", 1008, "PROVIDER_REJECTED"),
                                                ("Concurrent session limit reached", 1008, "PROVIDER_QUOTA")])
async def test_error_message_at_connect(message, close, code):
    async with FakeGnani(reject=lambda i: ("error", message, close)) as server:
        stream = make_stream(server.url, Recorder())
        with pytest.raises(ApiError) as e:
            await stream.connect()
    assert e.value.code == code


async def test_unreachable_maps_to_network_error():
    stream = make_stream("ws://127.0.0.1:9/stt/v3/stream", Recorder())
    with pytest.raises(ApiError) as e:
        await stream.connect()
    assert e.value.code == "NETWORK_UNAVAILABLE"


async def test_rotation_before_session_cap_keeps_all_text_once():
    async def script(index, rec, ws, text=None):
        if text is None and rec["received"] == 1024 * 6:
            await ws.send(json.dumps({"type": "speech_start"}))
        if text is not None and text["type"] == "commit":
            await ws.send(transcript(f"utterance on connection {index}", f"c{index}-seg-1"))

    async with FakeGnani(script=script) as server:
        rec = Recorder()
        stream = make_stream(server.url, rec, rotate_after_s=0.4)
        await stream.connect()
        await feed_realtime(stream, 1.5)
        await stream.finish(2)
    assert len(server.conns) >= 2
    assert "commit" in server.conns[0]["texts"]
    keys = [r.result_key for r in rec.results]
    assert len(keys) == len(set(keys)) and "c1-seg-1" in keys
    assert rec.failures == []
    # Times on the second connection continue the stream timeline instead of restarting at zero.
    second = [r for r in rec.results if r.result_key == "c2-seg-1"]
    if second:
        assert second[0].end_s > 0.4


async def test_unexpected_close_reconnects(monkeypatch):
    monkeypatch.setattr(g, "RECONNECT_DELAYS", (0.05, 0.05, 0.05))

    async def script(index, rec, ws, text=None):
        if index == 1 and text is None and rec["received"] == 1024 * 5:
            await ws.close(code=1011)

    async with FakeGnani(script=script) as server:
        rec = Recorder()
        stream = make_stream(server.url, rec)
        await stream.connect()
        await feed_realtime(stream, 1.0)
        await stream.finish(1)
    assert len(server.conns) == 2 and server.conns[1]["frames"]
    assert rec.failures == []


async def test_reconnect_exhausted_reports_failure(monkeypatch):
    monkeypatch.setattr(g, "RECONNECT_DELAYS", (0.05, 0.05, 0.05))

    async def script(index, rec, ws, text=None):
        if text is None and rec["received"] == 1024 * 3:
            await ws.close(code=1011)

    async with FakeGnani(script=script, reject=lambda i: 503 if i > 1 else None) as server:
        rec = Recorder()
        stream = make_stream(server.url, rec)
        await stream.connect()
        await feed_realtime(stream, 0.8)
        await stream.abort()
    assert rec.failures and rec.failures[0].code == "NETWORK_UNAVAILABLE"


async def test_audio_dropped_during_reconnect_is_reported_as_gap(monkeypatch):
    monkeypatch.setattr(g, "RECONNECT_DELAYS", (0.6, 0.05, 0.05))
    monkeypatch.setattr(g, "MAX_BUFFER_BYTES", CHUNK * 4)  # 400 ms buffer; a 0.6 s outage must drop audio

    async def script(index, rec, ws, text=None):
        if index == 1 and text is None and rec["received"] == 1024 * 4:
            await ws.close(code=1011)

    async with FakeGnani(script=script) as server:
        rec = Recorder()
        stream = make_stream(server.url, rec)
        await stream.connect()
        await feed_realtime(stream, 1.5)
        await stream.finish(1)
    assert rec.gaps, "expected a gap for audio dropped while disconnected"
    start, end, reason = rec.gaps[0]
    assert reason == "STT_RECONNECT" and end > start
    assert rec.failures == []


async def test_backlog_without_reconnect_is_reported_as_overflow(monkeypatch):
    monkeypatch.setattr(g, "MAX_BUFFER_BYTES", CHUNK)
    async with FakeGnani() as server:
        stream = make_stream(server.url, Recorder())
        await stream.connect()
        assert stream.feed(SPEECH)
        assert stream.feed(SPEECH) is False
        await stream.abort()
