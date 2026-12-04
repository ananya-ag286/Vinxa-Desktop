"""Audio sources. Callbacks run on capture threads and must only normalize and hand off frames.

`CaptureSource.open(on_frame)` delivers 16 kHz mono PCM16 bytes plus chunk RMS/peak.
"""
from __future__ import annotations

import threading
import time
import wave
from pathlib import Path
from typing import Callable, Protocol

from ..errors import ApiError
from ..models import Device, Source
from .dsp import Normalizer

FrameCallback = Callable[[bytes, float, float], None]
CHUNK_SECONDS = 0.1


class CaptureSource(Protocol):
    name: str

    def open(self, on_frame: FrameCallback) -> None: ...
    def close(self) -> None: ...
    def is_alive(self) -> bool: ...


class DeviceProvider(Protocol):
    def list_devices(self) -> list[Device]: ...
    def create(self, source: Source, device_id: str) -> CaptureSource: ...
    @property
    def is_replay(self) -> bool: ...


def _unavailable(kind: str) -> ApiError:
    return ApiError(503, "DEVICE_UNAVAILABLE", f"The selected {kind} is not available. Refresh devices and try again.", True)


# --------------------------------------------------------------------------- WASAPI (production)

class WasapiDeviceProvider:
    """Enumerates and opens Windows WASAPI microphone and render-endpoint loopback devices.

    Device IDs are `mic:<name>` / `system:<render endpoint name>`. Names are re-resolved at open
    time because PortAudio indices change when devices are plugged or unplugged.
    """

    is_replay = False

    def _pa(self):  # imported lazily so tests and non-Windows tooling don't need the wheel loaded
        import pyaudiowpatch as pyaudio
        return pyaudio

    def list_devices(self) -> list[Device]:
        pyaudio = self._pa()
        pa = pyaudio.PyAudio()
        try:
            try:
                wasapi = pa.get_host_api_info_by_type(pyaudio.paWASAPI)
            except OSError:
                return []
            default_in = wasapi.get("defaultInputDevice", -1)
            default_out = wasapi.get("defaultOutputDevice", -1)
            devices: list[Device] = []
            loopbacks = {d["name"]: d for d in pa.get_loopback_device_info_generator()}
            for i in range(pa.get_device_count()):
                d = pa.get_device_info_by_index(i)
                if d["hostApi"] != wasapi["index"] or d.get("isLoopbackDevice"):
                    continue
                if d["maxInputChannels"] > 0:
                    devices.append(Device(id=f"mic:{d['name']}", name=d["name"], source="mic",
                                          is_default=i == default_in, sample_rate=int(d["defaultSampleRate"]),
                                          channels=int(d["maxInputChannels"])))
                elif d["maxOutputChannels"] > 0:
                    lb = loopbacks.get(f"{d['name']} [Loopback]")
                    if lb is None:
                        continue
                    devices.append(Device(id=f"system:{d['name']}", name=d["name"], source="system",
                                          is_default=i == default_out, sample_rate=int(lb["defaultSampleRate"]),
                                          channels=int(lb["maxInputChannels"])))
            return devices
        finally:
            pa.terminate()

    def create(self, source: Source, device_id: str) -> CaptureSource:
        prefix = f"{source}:"
        if not device_id.startswith(prefix):
            raise ApiError(422, "INVALID_DEVICE", "Device does not match the requested source.")
        return WasapiCapture(self._pa(), source, device_id[len(prefix):])


class WasapiCapture:
    def __init__(self, pyaudio_module, source: Source, endpoint_name: str) -> None:
        self._pyaudio = pyaudio_module
        self.source = source
        self.name = endpoint_name
        self._pa = None
        self._stream = None

    def _resolve(self, pa) -> dict:
        wasapi = pa.get_host_api_info_by_type(self._pyaudio.paWASAPI)
        if self.source == "system":
            for d in pa.get_loopback_device_info_generator():
                if d["name"] == f"{self.name} [Loopback]":
                    return d
            raise _unavailable("playback device")
        for i in range(pa.get_device_count()):
            d = pa.get_device_info_by_index(i)
            if d["hostApi"] == wasapi["index"] and d["maxInputChannels"] > 0 and not d.get("isLoopbackDevice") \
                    and d["name"] == self.name:
                return d
        raise _unavailable("microphone")

    def open(self, on_frame: FrameCallback) -> None:
        pa = self._pyaudio.PyAudio()
        try:
            info = self._resolve(pa)
            rate = int(info["defaultSampleRate"])
            channels = max(1, int(info["maxInputChannels"]))
            normalizer = Normalizer(rate, channels)
            continue_flag = self._pyaudio.paContinue

            def callback(in_data, frame_count, time_info, status):
                pcm, rms, peak = normalizer.process(in_data)
                on_frame(pcm, rms, peak)
                return (None, continue_flag)

            self._stream = pa.open(format=self._pyaudio.paInt16, channels=channels, rate=rate, input=True,
                                   input_device_index=info["index"], frames_per_buffer=int(rate * CHUNK_SECONDS),
                                   stream_callback=callback)
            self._pa = pa
        except ApiError:
            pa.terminate()
            raise
        except Exception as exc:  # PortAudio errors: permission denied, format unsupported, device busy
            pa.terminate()
            kind = "microphone" if self.source == "mic" else "playback device"
            raise ApiError(503, "DEVICE_UNAVAILABLE",
                           f"Could not open the {kind}. Check Windows privacy settings and that it is not in exclusive use.",
                           True) from exc

    def is_alive(self) -> bool:
        try:
            return self._stream is not None and self._stream.is_active()
        except Exception:
            return False

    def close(self) -> None:
        stream, pa = self._stream, self._pa
        self._stream, self._pa = None, None
        try:
            if stream is not None:
                stream.stop_stream()
                stream.close()
        finally:
            if pa is not None:
                pa.terminate()


# --------------------------------------------------------------------------- WAV replay (developer only)

class WavReplayDeviceProvider:
    """DEVELOPER-ONLY: feeds prerecorded WAV files into the real pipeline instead of devices.

    Enabled only when Electron runs unpackaged and VINXA_DEV_REPLAY_MIC / _SYSTEM are set.
    The UI shows a persistent "Developer replay" banner while this provider is active.
    """

    is_replay = True

    def __init__(self, mic_path: Path, system_path: Path, realtime: bool = True) -> None:
        self.paths = {"mic": mic_path, "system": system_path}
        self.realtime = realtime
        self._positions: dict[str, int] = {}

    def list_devices(self) -> list[Device]:
        out: list[Device] = []
        for source, path in self.paths.items():
            if not path.is_file():
                continue
            with wave.open(str(path), "rb") as w:
                out.append(Device(id=f"{source}:replay", name=f"Replay file: {path.name}", source=source,  # type: ignore[arg-type]
                                  is_default=True, sample_rate=w.getframerate(), channels=w.getnchannels()))
        return out

    def create(self, source: Source, device_id: str) -> CaptureSource:
        if device_id != f"{source}:replay" or not self.paths[source].is_file():
            raise _unavailable("replay file")
        return WavReplayCapture(self, source)


class WavReplayCapture:
    def __init__(self, provider: WavReplayDeviceProvider, source: Source) -> None:
        self.provider = provider
        self.source = source
        self.path = provider.paths[source]
        self.name = f"Replay file: {self.path.name}"
        self._stop = threading.Event()
        self._thread: threading.Thread | None = None

    def open(self, on_frame: FrameCallback) -> None:
        w = wave.open(str(self.path), "rb")
        if w.getsampwidth() != 2:
            w.close()
            raise ApiError(422, "INVALID_DEVICE", "Replay WAV must be 16-bit PCM.")
        rate, channels = w.getframerate(), w.getnchannels()
        w.setpos(min(self.provider._positions.get(self.source, 0), w.getnframes()))
        normalizer = Normalizer(rate, channels)
        chunk = int(rate * CHUNK_SECONDS)
        self._stop.clear()

        def run() -> None:
            next_at = time.monotonic()
            try:
                while not self._stop.is_set():
                    data = w.readframes(chunk)
                    if not data:  # end of file: behave like a silent device
                        data = b"\x00\x00" * chunk * channels
                    else:
                        self.provider._positions[self.source] = w.tell()
                    pcm, rms, peak = normalizer.process(data)
                    on_frame(pcm, rms, peak)
                    if self.provider.realtime:
                        next_at += CHUNK_SECONDS
                        delay = next_at - time.monotonic()
                        if delay > 0:
                            self._stop.wait(delay)
            finally:
                w.close()

        self._thread = threading.Thread(target=run, name=f"replay-{self.source}", daemon=True)
        self._thread.start()

    def is_alive(self) -> bool:
        return self._thread is not None and self._thread.is_alive()

    def close(self) -> None:
        self._stop.set()
        if self._thread is not None:
            self._thread.join(timeout=2)
            self._thread = None
