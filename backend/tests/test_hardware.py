"""HARDWARE tests: opens the real default microphone and playback loopback for 2 seconds.

Only run with your consent:
    $env:VINXA_HARDWARE_TESTS = "1"; backend\\.venv\\Scripts\\python.exe -m pytest backend/tests -m hardware -s
Play some audio (e.g. a YouTube video) and speak during the test.
"""
import os
import time

import pytest

from app.audio.capture import WasapiDeviceProvider

pytestmark = pytest.mark.hardware
ENABLED = os.environ.get("VINXA_HARDWARE_TESTS") == "1"


def test_enumeration_does_not_open_streams():
    devices = WasapiDeviceProvider().list_devices()
    assert any(d.source == "mic" for d in devices) and any(d.source == "system" for d in devices)


@pytest.mark.skipif(not ENABLED, reason="set VINXA_HARDWARE_TESTS=1 (opens real audio devices)")
def test_simultaneous_capture_of_default_devices():
    provider = WasapiDeviceProvider()
    devices = provider.list_devices()
    mic = next(d for d in devices if d.source == "mic" and d.is_default)
    system = next(d for d in devices if d.source == "system" and d.is_default)
    stats = {"mic": [0, 0.0], "system": [0, 0.0]}
    captures = {}
    for src, dev in (("mic", mic), ("system", system)):
        cap = provider.create(src, dev.id)

        def on_frame(pcm, rms, peak, src=src):
            stats[src][0] += len(pcm)
            stats[src][1] = max(stats[src][1], peak)
        cap.open(on_frame)
        captures[src] = cap
    time.sleep(2.0)
    for cap in captures.values():
        cap.close()
    print(f"\nmic={mic.name} {mic.sample_rate}Hz/{mic.channels}ch bytes={stats['mic'][0]} peak={stats['mic'][1]:.3f}")
    print(f"system={system.name} {system.sample_rate}Hz/{system.channels}ch bytes={stats['system'][0]} "
          f"peak={stats['system'][1]:.3f}")
    # Mic always delivers frames. WASAPI loopback only delivers frames while something is playing.
    assert stats["mic"][0] > 32000
