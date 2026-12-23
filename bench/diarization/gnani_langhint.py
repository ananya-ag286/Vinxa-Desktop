"""Language-list hint experiment (owner-authorized 2026-12-23, max 4 billable minutes, free credits).

    bench\\.venv\\Scripts\\python.exe bench\\diarization\\gnani_langhint.py build      (offline)
    backend\\.venv\\Scripts\\python.exe bench\\diarization\\gnani_langhint.py handshake (0 audio)
    backend\\.venv\\Scripts\\python.exe bench\\diarization\\gnani_langhint.py run <H_hint|B_auto>

H_hint: language_code "en-IN,hi-IN", format codemix, VAD 0.6, 600 ms (system source settings).
B_auto: production auto (indic-auto + codemix) on the Hindi + samples part only; the AMI part's
auto and fixed-English baselines are runs A_baseline and D_en_fixed (identical boosted AMI audio).
All audio passes Vinxa's production LevelNormalizer. Guard 230 s, ledger results/gnani/langhint/ledger.json.
"""
from __future__ import annotations

import asyncio
import json
import sys
import time
import wave
from pathlib import Path

import numpy as np

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "backend"))
DATA = ROOT / "bench" / "data" / "gnani_live"
OUT = ROOT / "bench" / "results" / "gnani" / "langhint"
LEDGER = OUT / "ledger.json"
BUDGET_S = 230.0
SR = 16000
HINT = "en-IN,hi-IN"


def read16(path: Path) -> np.ndarray:
    with wave.open(str(path), "rb") as w:
        assert w.getnchannels() == 1 and w.getsampwidth() == 2 and w.getframerate() == SR, path
        return np.frombuffer(w.readframes(w.getnframes()), dtype="<i2").astype(np.float64)


def write16(path: Path, x: np.ndarray) -> None:
    with wave.open(str(path), "wb") as w:
        w.setnchannels(1); w.setsampwidth(2); w.setframerate(SR)
        w.writeframes(np.clip(np.round(x), -32768, 32767).astype("<i2").tobytes())


def build() -> None:
    sys.path.insert(0, str(ROOT / "bench" / "diarization"))
    from audio import load  # bench venv: resampling of the official samples
    from app.audio.dsp import LevelNormalizer
    gap = np.zeros(int(1.5 * SR))
    hi = read16(DATA / "hi_cv_3spk.wav")[: int(39.8 * SR)]  # first 9 turns, cut in a pause
    samples_dir = Path(__import__("tempfile").gettempdir()) / "vinxa-gnani-samples"
    parts, ref, pos = [], [], 0.0
    meta_hi = json.loads((DATA / "hi_cv_3spk.json").read_text(encoding="utf-8"))
    parts.append(hi); ref += [{"lang": "hi", "start": s, "end": e, "text": t} for s, e, _, t in meta_hi["words"] if e <= 39.8]
    pos = len(hi) / SR
    published = {"en-IN.wav": ("en", "Hello, how can I help you today? Please tell me your question."),
                 "hi-IN.wav": ("hi", "नमस्ते, आज मैं आपकी कैसे मदद कर सकती हूँ? कृपया अपना सवाल बताइए।"),
                 "hi-IN-en-IN-codemix.wav": ("hinglish", "नमस्ते, मुझे अपना account balance check करना है। क्या आप मेरी help कर सकते हैं?")}
    for name, (lang, text) in published.items():
        x = load(samples_dir / name) * 32768
        parts += [gap, x]; pos += 1.5
        ref.append({"lang": lang, "start": pos, "end": pos + len(x) / SR, "text": text}); pos += len(x) / SR
    mix = np.concatenate(parts)
    norm = LevelNormalizer(); out = np.empty_like(mix)
    for i in range(0, len(mix), 1600):
        out[i:i + 1600] = norm.process(mix[i:i + 1600])
    write16(DATA / "langmix.prodgain.wav", out)
    (DATA / "langmix.json").write_text(json.dumps({"refs": ref, "duration_s": len(out) / SR}, ensure_ascii=False, indent=1), encoding="utf-8")
    print(f"langmix: {len(out) / SR:.1f} s, peak {20 * np.log10(np.abs(out).max() / 32768):.1f} dBFS, final gain {norm.gain_db} dB")


def material(variant: str) -> tuple[bytes, list]:
    gap = b"\x00\x00" * int(1.5 * SR)
    lm = (DATA / "langmix.prodgain.wav")
    with wave.open(str(lm), "rb") as w:
        lang_pcm = w.readframes(w.getnframes())
    if variant == "H_hint":
        with wave.open(str(DATA / "ami_TS3003a_1335_1438.prodgain.wav"), "rb") as w:
            ami = w.readframes(w.getnframes())
        return ami + gap + lang_pcm + gap, [("ami", 0.0, len(ami) / 32000), ("langmix", len(ami) / 32000 + 1.5, None)]
    return lang_pcm + gap, [("langmix", 0.0, None)]


def provider(language_code: str | None):
    from app.config import load_config
    from app.transcription import gnani

    class P(gnani.GnaniProvider):
        def headers(self, source, language, request_id):
            h = super().headers(source, language, request_id)
            if language_code:
                h["language_code"] = language_code
                h["format"] = "codemix"
            return h
    cfg = load_config()
    if not cfg.gnani_api_key:
        raise SystemExit("GNANI_API_KEY missing")
    return P(cfg.gnani_api_key, cfg.gnani_model)


async def raw_handshake(language_code: str) -> dict:
    """Zero-audio handshake that records Gnani's own first message (no audio sent, nothing billable)."""
    import websockets
    p = provider(language_code)
    h = p.headers("system", "auto", f"vinxa-bench-hint-raw-{int(time.time())}")
    async with websockets.connect(p.url, additional_headers=h, open_timeout=10) as ws:
        first = json.loads(await asyncio.wait_for(ws.recv(), timeout=10))
    return {"language_code": h["language_code"], "type": first.get("type"),
            "message": first.get("message"), "echo": (first.get("config") or {}).get("language_code")}


async def handshake() -> None:
    """Open and close a stream with the list hint, sending no audio (nothing billable)."""
    from app.errors import ApiError
    OUT.mkdir(parents=True, exist_ok=True)
    detail = {}
    for code in (HINT, "indic-auto"):
        try:
            detail[code] = await raw_handshake(code)
        except Exception as exc:  # noqa: BLE001 - record and continue
            detail[code] = {"error": type(exc).__name__}
        await asyncio.sleep(1.2)  # 1 request/s limit
    (OUT / "handshake_detail.json").write_text(json.dumps(detail, ensure_ascii=False, indent=1))
    print(detail)
    p = provider(HINT)

    async def nop(*_):
        return None
    s = p.create_stream("system", "auto", nop, nop, request_id=f"vinxa-bench-hint-hs-{int(time.time())}")
    try:
        conn = await s._handshake(f"vinxa-bench-hint-hs-{int(time.time())}", 0)
    except ApiError as e:
        rec = {"accepted": False, "code": e.code, "message": e.message}
    else:
        rec = {"accepted": True}
        await s._close_conn(conn)
    (OUT / "handshake.json").write_text(json.dumps(rec, indent=1))
    print(rec)


async def run(variant: str) -> None:
    OUT.mkdir(parents=True, exist_ok=True)
    hs = json.loads((OUT / "handshake.json").read_text())
    if not hs.get("accepted"):
        raise SystemExit("list hint was rejected at handshake: experiment stopped")
    pcm, layout = material(variant)
    pcm += b"\x00\x00" * int(1.5 * SR)
    planned = len(pcm) / 32000
    ledger = json.loads(LEDGER.read_text()) if LEDGER.exists() else {"runs": [], "total_s": 0.0}
    if ledger["total_s"] + planned > BUDGET_S:
        raise SystemExit(f"budget guard: {ledger['total_s']:.0f} + {planned:.0f} > {BUDGET_S:.0f} s")
    p = provider(HINT if variant == "H_hint" else None)
    results, activity, failures = [], [], []
    t0 = None

    async def on_result(r):
        results.append({"text": r.text, "start_s": r.start_s, "end_s": r.end_s, "received_s": time.monotonic() - t0, "language": r.language})

    async def on_failure(f):
        failures.append({"code": f.code, "message": f.message})

    async def on_activity(a):
        activity.append((time.monotonic() - t0 if t0 else 0.0, a))
    s = p.create_stream("system", "auto", on_result, on_failure, on_activity, request_id=f"vinxa-bench-{variant}-{int(time.time())}")
    headers = p.headers("system", "auto", "x"); headers.pop("x-api-key-id")
    await s.connect()
    t_conn = time.monotonic(); t0 = time.monotonic()
    for i in range(0, len(pcm), 3200):
        s.feed(pcm[i:i + 3200])
        d = t0 + (i + 3200) / 32000 - time.monotonic()
        if d > 0:
            await asyncio.sleep(d)
    await s.finish(10.0)
    sent = s.total_sent_bytes / 32000
    ledger["runs"].append({"variant": variant, "audio_s": planned, "sent_s": sent, "connection_s": time.monotonic() - t_conn,
                           "at": time.strftime("%Y-%m-%dT%H:%M:%S%z")})
    ledger["total_s"] += max(planned, sent)
    LEDGER.write_text(json.dumps(ledger, indent=1))
    (OUT / f"{variant}.json").write_text(json.dumps({"variant": variant, "headers": headers, "layout": layout, "results": results,
                                                      "activity": activity, "failures": failures, "sent_s": sent},
                                                     ensure_ascii=False, indent=1), encoding="utf-8")
    print(f"{variant}: {len(results)} phrases, sent {sent:.1f} s, failures {len(failures)}; ledger {ledger['total_s']:.1f}/{BUDGET_S:.0f} s")


if __name__ == "__main__":
    cmd = sys.argv[1]
    if cmd == "build":
        build()
    elif cmd == "handshake":
        asyncio.run(handshake())
    elif cmd == "plan":
        for v in ("H_hint", "B_auto"):
            pcm, _ = material(v)
            print(f"{v}: {len(pcm) / 32000 + 1.5:.1f} s")
    else:
        asyncio.run(run(sys.argv[2]))
