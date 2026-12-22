"""Live Gnani phrase-boundary experiment (runs in the BACKEND venv, uses the real Vinxa adapter).

    backend\\.venv\\Scripts\\python.exe bench\\diarization\\gnani_live.py <min_silence_ms>

Streams the fixed material (AMI excerpt + 2 s silence + Hindi conversation) once, in real time,
through app.transcription.gnani.GnaniStream with the system-source settings and language "auto".
Only x-min-silence-ms is overridden, in this process's memory (the module constant is patched;
the source file and production settings are not changed).

Hard budget guard: refuses to start if the ledger plus this stream would exceed 570 s
(owner limit: 10 billable minutes). Results: bench/results/gnani/silence_<ms>.json.
The API key is read by load_config() from .env and never printed or written.
"""
from __future__ import annotations

import asyncio
import json
import sys
import time
import wave
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "backend"))

from app.config import load_config  # noqa: E402
from app.transcription import gnani  # noqa: E402

DATA = ROOT / "bench" / "data" / "gnani_live"
OUT = ROOT / "bench" / "results" / "gnani"
LEDGER = OUT / "budget_ledger.json"
BUDGET_S = 570.0
CLIPS = ["ami_TS3003a_1335_1438", "hi_cv_3spk"]
GAP_S = 2.0
TAIL_S = 1.5


def read_pcm(name: str) -> bytes:
    with wave.open(str(DATA / f"{name}.wav"), "rb") as w:
        assert w.getframerate() == 16000 and w.getnchannels() == 1 and w.getsampwidth() == 2
        return w.readframes(w.getnframes())


def material() -> tuple[bytes, dict]:
    pcm, ref, offset = b"", {"turns": [], "words": [], "clips": []}, 0.0
    for i, name in enumerate(CLIPS):
        meta = json.loads((DATA / f"{name}.json").read_text(encoding="utf-8"))
        if i:
            pcm += b"\x00\x00" * int(GAP_S * 16000)
            offset += GAP_S
        clip = read_pcm(name)
        ref["clips"].append({"name": name, "start": offset, "end": offset + len(clip) / 32000,
                             "language": meta["language"], "source": meta["source"]})
        ref["turns"] += [(s + offset, e + offset, spk) for s, e, spk in meta["turns"]]
        ref["words"] += [(s + offset, e + offset, spk, t) for s, e, spk, t in meta["words"]]
        pcm += clip
        offset += len(clip) / 32000
    pcm += b"\x00\x00" * int(TAIL_S * 16000)
    return pcm, ref


async def run(silence_ms: int) -> None:
    OUT.mkdir(parents=True, exist_ok=True)
    pcm, ref = material()
    planned = len(pcm) / 32000
    ledger = json.loads(LEDGER.read_text()) if LEDGER.exists() else {"runs": [], "total_s": 0.0}
    if ledger["total_s"] + planned > BUDGET_S:
        raise SystemExit(f"budget guard: {ledger['total_s']:.0f} s used + {planned:.0f} s planned > {BUDGET_S:.0f} s")
    cfg = load_config()
    if not cfg.gnani_api_key:
        raise SystemExit("GNANI_API_KEY missing")
    gnani.MIN_SILENCE_MS = silence_ms  # experiment-only override, this process only
    provider = gnani.GnaniProvider(cfg.gnani_api_key, cfg.gnani_model)
    t0 = None
    results, activity, failures = [], [], []

    def now() -> float:
        return time.monotonic() - t0 if t0 is not None else 0.0

    async def on_result(r):
        results.append({"text": r.text, "start_s": r.start_s, "end_s": r.end_s, "received_s": now(),
                        "language": r.language, "key": r.result_key})

    async def on_failure(f):
        failures.append({"code": f.code, "message": f.message, "at": now()})

    async def on_activity(a):
        activity.append((now(), a))

    stream = provider.create_stream("system", "auto", on_result, on_failure, on_activity,
                                    request_id=f"vinxa-bench-sil{silence_ms}-{int(time.time())}")
    headers = provider.headers("system", "auto", "x")
    headers.pop("x-api-key-id")
    await stream.connect()
    t_conn = time.monotonic()
    chunk = 3200  # 100 ms, like the capture path
    t0 = time.monotonic()
    for i in range(0, len(pcm), chunk):
        target = t0 + (i + chunk) / 32000
        if not stream.feed(pcm[i:i + chunk]):
            failures.append({"code": "FEED_OVERFLOW", "at": now()})
        d = target - time.monotonic()
        if d > 0:
            await asyncio.sleep(d)
    await stream.finish(10.0)
    t_end = time.monotonic()
    sent_s = stream.total_sent_bytes / 32000
    ledger["runs"].append({"silence_ms": silence_ms, "audio_s": planned, "sent_s": sent_s,
                           "connection_s": t_end - t_conn, "at": time.strftime("%Y-%m-%dT%H:%M:%S%z")})
    ledger["total_s"] += max(planned, sent_s)
    LEDGER.write_text(json.dumps(ledger, indent=1))
    out = {"silence_ms": silence_ms, "headers": headers, "audio_s": planned, "sent_s": sent_s,
           "connection_s": t_end - t_conn, "results": results, "activity": activity, "failures": failures,
           "reference": ref}
    (OUT / f"silence_{silence_ms}.json").write_text(json.dumps(out, ensure_ascii=False, indent=1), encoding="utf-8")
    print(f"silence {silence_ms} ms: {len(results)} phrases, sent {sent_s:.1f} s, connection {t_end - t_conn:.1f} s, "
          f"failures {len(failures)}; ledger total {ledger['total_s']:.1f} s of {BUDGET_S:.0f} s")


if __name__ == "__main__":
    asyncio.run(run(int(sys.argv[1])))
