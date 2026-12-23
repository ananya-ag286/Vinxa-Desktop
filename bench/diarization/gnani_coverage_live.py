"""Live Gnani quiet-speech coverage experiment (BACKEND venv, real Vinxa adapter). PAID CREDITS.

    backend\\.venv\\Scripts\\python.exe bench\\diarization\\gnani_coverage_live.py --dry-run
    backend\\.venv\\Scripts\\python.exe bench\\diarization\\gnani_coverage_live.py <variant>

Only run after the owner has confirmed the free credit balance. Budget guard: 570 s for this
investigation (owner limit 10 billable minutes), ledger results/gnani/coverage_ledger.json.
Header overrides are applied in this process only (subclass of GnaniProvider); production
settings and source files are not changed. Audio: the AMI clip after Vinxa's production
LevelNormalizer ("prodgain", built by offline_gain_check.py), so Gnani receives what Vinxa would send.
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
OUT = ROOT / "bench" / "results" / "gnani" / "coverage"
LEDGER = OUT / "coverage_ledger.json"
BUDGET_S = 570.0
TAIL_S = 1.5

# Every override below is an officially documented Realtime header (docs.gnani.ai stt-websocket,
# "VAD tuning headers", checked 2026-12-23): x-vad-threshold 0-1 (default 0.7),
# x-min-energy-threshold 0-1 (default 0.012), x-min-silence-ms 100-2000.
VARIANTS = {
    "A_baseline": {"clip": "ami_TS3003a_1335_1438.prodgain", "headers": {}},
    "B_vad05": {"clip": "ami_TS3003a_1335_1438.prodgain", "headers": {"x-vad-threshold": "0.5"}},
    "C_vad05_energy005": {"clip": "ami_TS3003a_1335_1438.prodgain",
                          "headers": {"x-vad-threshold": "0.5", "x-min-energy-threshold": "0.005"}},
    "D_en_fixed": {"clip": "ami_TS3003a_1335_1438.prodgain", "headers": {}, "language": "en"},
    "E_noise_best": {"clip": "noise_only_30s", "headers": "BEST"},
    "F_hindi_best": {"clip": "hi_cv_3spk", "headers": "BEST"},
    # Correction: E/F above were sent without the production gain. E2 repeats the noise check with it.
    "E2_noise_prodgain_best": {"clip": "noise_only_30s.prodgain", "headers": "BEST"},
}


class BenchProvider(gnani.GnaniProvider):
    def __init__(self, *a, overrides: dict[str, str], **kw):
        super().__init__(*a, **kw)
        self._overrides = overrides

    def headers(self, source, language, request_id):
        h = super().headers(source, language, request_id)
        h.update(self._overrides)
        return h


def read_pcm(name: str) -> bytes:
    with wave.open(str(DATA / f"{name}.wav"), "rb") as w:
        assert w.getframerate() == 16000 and w.getnchannels() == 1 and w.getsampwidth() == 2
        return w.readframes(w.getnframes())


def planned_s(variant: str) -> float:
    return len(read_pcm(VARIANTS[variant]["clip"])) / 32000 + TAIL_S


async def run(variant: str) -> None:
    OUT.mkdir(parents=True, exist_ok=True)
    spec = VARIANTS[variant]
    overrides = spec["headers"]
    if overrides == "BEST":
        best = OUT / "best_headers.json"
        if not best.exists():
            raise SystemExit("run A-D and write best_headers.json first")
        overrides = json.loads(best.read_text())
    pcm = read_pcm(spec["clip"]) + b"\x00\x00" * int(TAIL_S * 16000)
    planned = len(pcm) / 32000
    ledger = json.loads(LEDGER.read_text()) if LEDGER.exists() else {"runs": [], "total_s": 0.0}
    if ledger["total_s"] + planned > BUDGET_S:
        raise SystemExit(f"budget guard: {ledger['total_s']:.0f} + {planned:.0f} s > {BUDGET_S:.0f} s")
    cfg = load_config()
    if not cfg.gnani_api_key:
        raise SystemExit("GNANI_API_KEY missing")
    provider = BenchProvider(cfg.gnani_api_key, cfg.gnani_model, overrides=overrides)
    language = spec.get("language", "auto")
    results, activity, failures = [], [], []
    t0 = None

    def now():
        return time.monotonic() - t0 if t0 else 0.0

    async def on_result(r):
        results.append({"text": r.text, "start_s": r.start_s, "end_s": r.end_s, "received_s": now(), "language": r.language})

    async def on_failure(f):
        failures.append({"code": f.code, "message": f.message, "at": now()})

    async def on_activity(a):
        activity.append((now(), a))

    stream = provider.create_stream("system", language, on_result, on_failure, on_activity,
                                    request_id=f"vinxa-bench-cov-{variant}-{int(time.time())}")
    headers = provider.headers("system", language, "x"); headers.pop("x-api-key-id")
    await stream.connect()
    t_conn = time.monotonic(); t0 = time.monotonic()
    for i in range(0, len(pcm), 3200):
        stream.feed(pcm[i:i + 3200])
        d = t0 + (i + 3200) / 32000 - time.monotonic()
        if d > 0:
            await asyncio.sleep(d)
    await stream.finish(10.0)
    sent = stream.total_sent_bytes / 32000
    ledger["runs"].append({"variant": variant, "audio_s": planned, "sent_s": sent, "connection_s": time.monotonic() - t_conn,
                           "at": time.strftime("%Y-%m-%dT%H:%M:%S%z")})
    ledger["total_s"] += max(planned, sent)
    LEDGER.write_text(json.dumps(ledger, indent=1))
    (OUT / f"{variant}.json").write_text(json.dumps({"variant": variant, "clip": spec["clip"], "language": language,
                                                      "headers": headers, "results": results, "activity": activity,
                                                      "failures": failures, "sent_s": sent}, ensure_ascii=False, indent=1),
                                          encoding="utf-8")
    print(f"{variant}: {len(results)} phrases, sent {sent:.1f} s, failures {len(failures)}; ledger {ledger['total_s']:.1f}/{BUDGET_S:.0f} s")


if __name__ == "__main__":
    if sys.argv[1] == "--dry-run":
        tot = 0.0
        for v in VARIANTS:
            try:
                s = planned_s(v)
            except FileNotFoundError:
                s = float("nan")
            tot += s
            print(f"{v:20s} {s:6.1f} s")
        print(f"total planned {tot:.1f} s = {tot / 60:.2f} min; list price ₹{tot / 3600 * 20:.2f} + GST")
    else:
        asyncio.run(run(sys.argv[1]))
