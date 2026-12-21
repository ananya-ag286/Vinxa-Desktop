"""WASAPI device enumeration, runnable as a fresh process.

PortAudio scans devices only when it is first initialized in a process. While capture streams are
open, a new PyAudio() in the same process reuses the stale list, so plugged/unplugged devices would be
missed. Running enumeration in a short-lived subprocess always sees the current devices.

    python -m app.audio.enumerate   -> JSON list on stdout
"""
from __future__ import annotations

import json
import sys


def enumerate_devices() -> list[dict]:
    import pyaudiowpatch as pyaudio

    pa = pyaudio.PyAudio()
    try:
        try:
            wasapi = pa.get_host_api_info_by_type(pyaudio.paWASAPI)
        except OSError:
            return []
        default_in = wasapi.get("defaultInputDevice", -1)
        default_out = wasapi.get("defaultOutputDevice", -1)
        loopbacks = {d["name"]: d for d in pa.get_loopback_device_info_generator()}
        out: list[dict] = []
        for i in range(pa.get_device_count()):
            d = pa.get_device_info_by_index(i)
            if d["hostApi"] != wasapi["index"] or d.get("isLoopbackDevice"):
                continue
            if d["maxInputChannels"] > 0:
                out.append({"id": f"mic:{d['name']}", "name": d["name"], "source": "mic", "is_default": i == default_in,
                            "sample_rate": int(d["defaultSampleRate"]), "channels": int(d["maxInputChannels"])})
            elif d["maxOutputChannels"] > 0:
                lb = loopbacks.get(f"{d['name']} [Loopback]")
                if lb is None:
                    continue
                out.append({"id": f"system:{d['name']}", "name": d["name"], "source": "system",
                            "is_default": i == default_out, "sample_rate": int(lb["defaultSampleRate"]),
                            "channels": int(lb["maxInputChannels"])})
        return out
    finally:
        pa.terminate()


if __name__ == "__main__":
    sys.stdout.write(json.dumps(enumerate_devices()))
