"""Developer helper: builds a synthetic multi-speaker meeting for the credit-free desktop smoke test.

The audio is generated locally with Windows' built-in text-to-speech voices (no recordings, no downloads, no licence
issue) and written to test-results/fixtures/ (git-ignored; nothing is committed). Two replay streams are produced:
  ms_system.wav  three different remote voices (and one phrase where two voices run together) with realistic gaps
  ms_mic.wav     one local voice, partly at the same time as the remote voices (simultaneous streams)
ms_script.json lists the phrases in the order the speech stretches occur; the developer mock speech provider returns
them, so the smoke test needs no Gnani credits. The same text is spoken, so what you hear matches what is shown.

Run with the backend virtual environment:  backend\\.venv\\Scripts\\python.exe scripts\\make_multispeaker_fixture.py
"""
from __future__ import annotations
import json
import subprocess
import sys
import tempfile
import wave
from pathlib import Path
import numpy as np

SR = 16000
ROOT = Path(__file__).resolve().parent.parent
OUT = ROOT / "test-results" / "fixtures"
GAP_S = 1.6            # silence between phrases (longer than the 400 ms phrase-end window used for speaker sessions)
MAX_INNER_S = 0.25     # pauses inside a phrase are shortened so one sentence is one speech stretch
SILENCE_RMS = 0.006

# Remote voices: Zira = Priya (first to speak, so Remote 1), David = Rahul, Hazel = Ananya.
SYSTEM = [
    {"voice": "Zira", "text": "Hi everyone, I'm Priya from the design team and I'm glad to join this call"},
    {"voice": "David", "text": "Hello, my name is Rahul and I handle the engineering work for this launch"},
    {"voice": "Hazel", "text": "Good morning, main Ananya hoon and I look after the marketing plan"},
    {"voice": "Zira", "text": "I will prepare the design mockup by Thursday so the team can review it"},
    {"voice": "David", "text": "We decided to use the blue dashboard design for the first release"},
    {"voice": "Hazel", "text": "Someone should check the audio devices before the next customer demo"},
    # A long quiet stretch here: the smoke test pauses and resumes the recording, and speakers return afterwards.
    {"voice": "David", "text": "I will fix the recording controls by Friday and share a short update", "gap": 9.0},
    {"voice": "Zira", "text": "That works for me and I think the plan is clear now"},
    {"voice": "Hazel", "text": "Rahul will write the release notes by Monday and send them to everyone"},
    {"voice": "Zira", "text": "Thanks Rahul, good to see you on this call today"},
    {"voice": "Hazel", "text": "I think we should also review the budget before we commit to the date"},
    {"voice": "David", "text": "Agreed, let us revisit the budget next week and then close this item"},
    # Two voices back to back with no pause: one phrase that holds two speakers (should be flagged, never split).
    {"mix": [{"voice": "Zira", "text": "Sounds good to me"}, {"voice": "David", "text": "Same from my side"}],
     "text": "Sounds good to me, same from my side"},
]
MIC = [
    {"voice": "Zira", "text": "Welcome everyone, let's start with the launch plan and the schedule", "gap": 0.0},
    {"voice": "Zira", "text": "I will share the meeting notes after the call by tomorrow", "gap": 22.0},
    {"voice": "Zira", "text": "Can someone confirm the budget numbers before we finish", "gap": 30.0},
]


def synth(jobs: list[dict]) -> None:
    with tempfile.TemporaryDirectory() as tmp:
        spec = Path(tmp) / "jobs.json"
        spec.write_text(json.dumps(jobs), encoding="utf-8")
        r = subprocess.run(["powershell", "-NoProfile", "-ExecutionPolicy", "Bypass", "-File", str(ROOT / "scripts" / "synth-sapi.ps1"),
                            "-JobsFile", str(spec)], capture_output=True, text=True, timeout=300)
    if r.returncode != 0:
        sys.exit(f"speech synthesis failed: {r.stderr.strip() or r.stdout.strip()}")


def load(path: Path) -> np.ndarray:
    with wave.open(str(path), "rb") as w:
        assert w.getframerate() == SR and w.getsampwidth() == 2 and w.getnchannels() == 1
        return np.frombuffer(w.readframes(w.getnframes()), dtype=np.int16).astype(np.float32) / 32768


def tidy(x: np.ndarray) -> np.ndarray:
    """Trim the edges and shorten long pauses inside the clip, so one clip is one continuous speech stretch."""
    win = int(0.02 * SR)
    n = len(x) // win
    voiced = np.array([np.sqrt(np.mean(x[i * win:(i + 1) * win] ** 2)) >= SILENCE_RMS for i in range(n)])
    if not voiced.any():
        raise SystemExit("a synthesized clip was silent")
    first, last = np.argmax(voiced), n - 1 - np.argmax(voiced[::-1])
    out: list[np.ndarray] = []
    quiet = 0
    for i in range(first, last + 1):
        chunk = x[i * win:(i + 1) * win]
        quiet = 0 if voiced[i] else quiet + 1
        if quiet * 0.02 <= MAX_INNER_S:
            out.append(chunk)
    return np.concatenate(out)


def build(items: list[dict], clips: dict[int, np.ndarray]) -> tuple[np.ndarray, list[str]]:
    parts: list[np.ndarray] = []
    texts: list[str] = []
    for i, item in enumerate(items):
        parts.append(np.zeros(int(item.get("gap", GAP_S if i else 0.0) * SR), dtype=np.float32))
        parts.append(clips[i])
        texts.append(item["text"])
    return np.concatenate(parts), texts


def write(path: Path, x: np.ndarray) -> None:
    pcm = (np.clip(x, -1, 1) * 32767).astype(np.int16)
    with wave.open(str(path), "wb") as w:
        w.setnchannels(1)
        w.setsampwidth(2)
        w.setframerate(SR)
        w.writeframes(pcm.tobytes())


def main() -> None:
    OUT.mkdir(parents=True, exist_ok=True)
    jobs, index = [], {}
    for stream, items in (("system", SYSTEM), ("mic", MIC)):
        for i, item in enumerate(items):
            for j, piece in enumerate(item.get("mix", [item])):
                out = OUT / f"clip_{stream}_{i}_{j}.wav"
                jobs.append({"voice": piece["voice"], "text": piece["text"], "out": str(out)})
                index[(stream, i, j)] = out
    synth(jobs)
    streams, script = {}, {}
    for stream, items in (("system", SYSTEM), ("mic", MIC)):
        clips = {i: np.concatenate([tidy(load(index[(stream, i, j)])) for j in range(len(item.get("mix", [item])))])
                 for i, item in enumerate(items)}
        streams[stream], script[stream] = build(items, clips)
    length = max(len(v) for v in streams.values()) + int(3 * SR)
    for name, audio in streams.items():
        write(OUT / f"ms_{name}.wav", np.pad(audio, (0, length - len(audio))))
    for p in OUT.glob("clip_*.wav"):
        p.unlink()
    (OUT / "ms_script.json").write_text(json.dumps(script, indent=1), encoding="utf-8")
    meta = [{"voice": (item.get("mix", [item])[0])["voice"], "text": item["text"], "mixed": "mix" in item} for item in SYSTEM]
    (OUT / "ms_system_truth.json").write_text(json.dumps(meta, indent=1), encoding="utf-8")
    print(f"wrote {OUT} ({length / SR:.0f} s; system {len(SYSTEM)} phrases, mic {len(MIC)} phrases)")


if __name__ == "__main__":
    main()
