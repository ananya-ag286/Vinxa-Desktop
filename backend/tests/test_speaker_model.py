"""Phase 1.2 Step B: speaker model download and management, and the app-controlled enable workflow.

No network: the downloader is replaced by a scripted fake, and the 'model' is a small synthetic file with
its own size and SHA-256 (the manager takes both as parameters; production pins the real CAM++ values).
"""
from __future__ import annotations

import contextlib
import hashlib
import os
import threading
import time
from pathlib import Path

import pytest

from app.speakers import ModelError, ModelManager, SpeakerService
from app.speakers.engine import CAMPPLUS_FILE, CAMPPLUS_SHA256, CAMPPLUS_SIZE
from app.speakers.model_manager import ATTRIBUTION, LICENCE, MODEL_URL
from tests.conftest import wait_for
from tests.fakes import FakeSpeakerEngine, ScriptedSttProvider
from tests.test_api import MIC, SYS, state

DATA = (bytes(range(256)) * 400)[:100_000]
SHA = hashlib.sha256(DATA).hexdigest()


class FakeNet:
    """Scripted downloader. `pause_after` chunks flow, then it waits for `release` (or fails/cancels)."""

    def __init__(self, data=DATA, chunk=8192, pause_after=None, declared=None, fail_after=None):
        self.data, self.chunk, self.pause_after = data, chunk, pause_after
        self.declared = len(data) if declared is None else declared
        self.fail_after = fail_after
        self.release = threading.Event()
        self.calls = 0

    @contextlib.contextmanager
    def __call__(self, url):
        self.calls += 1
        assert url.startswith("https://")

        def chunks():
            for n, i in enumerate(range(0, len(self.data), self.chunk)):
                if self.fail_after is not None and n >= self.fail_after:
                    raise OSError("connection reset")
                if self.pause_after is not None and n >= self.pause_after:
                    for _ in range(500):
                        if self.release.is_set():
                            break
                        time.sleep(0.01)
                yield self.data[i:i + self.chunk]
        yield self.declared, chunks()


def manager(tmp_path, net=None, **kw):
    return ModelManager(tmp_path / "models", fetch=net or FakeNet(), size=len(DATA), sha256=SHA, **kw)


def settled(m, timeout=5.0):
    wait_for(lambda: m.status()["state"] not in ("downloading", "verifying"), timeout=timeout)
    return m.status()


def files(m):
    return sorted(p.name for p in m.dir.glob("*")) if m.dir.exists() else []


# ------------------------------------------------------------------ pinned production values
def test_pinned_model_identity_and_licence_info(tmp_path):
    m = ModelManager(tmp_path / "models")
    s = m.status()
    assert (s["size_bytes"], s["sha256"]) == (28_281_165, CAMPPLUS_SHA256) == (CAMPPLUS_SIZE, CAMPPLUS_SHA256)
    assert s["source_url"] == MODEL_URL and MODEL_URL.startswith("https://github.com/k2-fsa/sherpa-onnx/releases/download/")
    assert MODEL_URL.endswith(CAMPPLUS_FILE)
    assert s["licence"] == LICENCE == "Apache-2.0" and "3D-Speaker" in ATTRIBUTION and "sherpa-onnx" in ATTRIBUTION
    assert s["runs_locally"] is True and s["state"] == "not_installed" and s["installed"] is False


# ------------------------------------------------------------------ download lifecycle
def test_download_progress_atomic_promote_and_verification(tmp_path):
    net = FakeNet(pause_after=3)
    m = manager(tmp_path, net)
    assert m.start_download()["state"] == "downloading"
    wait_for(lambda: m.status()["downloaded_bytes"] >= 3 * 8192, timeout=3)
    st = m.status()
    assert st["state"] == "downloading" and 0 < st["downloaded_bytes"] < st["size_bytes"]
    assert files(m) == [CAMPPLUS_FILE + ".part"]            # the final name does not exist before verification
    net.release.set()
    done = settled(m)
    assert done["state"] == "ready" and done["installed"] and done["downloaded_bytes"] == len(DATA)
    assert files(m) == [CAMPPLUS_FILE] and m.path.read_bytes() == DATA   # promoted, no leftovers


def test_cancel_removes_partial_file_and_retry_succeeds(tmp_path):
    net = FakeNet(pause_after=2)
    m = manager(tmp_path, net)
    m.start_download()
    wait_for(lambda: m.status()["downloaded_bytes"] >= 2 * 8192, timeout=3)
    threading.Timer(0.2, net.release.set).start()
    st = m.cancel()
    assert st["state"] == "not_installed" and st["error"] is None and files(m) == []
    net2 = FakeNet()
    m._fetch = net2
    m.start_download()
    assert settled(m)["state"] == "ready" and files(m) == [CAMPPLUS_FILE]


def test_corrupted_download_is_rejected_removed_and_retryable(tmp_path):
    bad = bytearray(DATA); bad[500] ^= 0xFF
    m = manager(tmp_path, FakeNet(data=bytes(bad)))
    m.start_download()
    st = settled(m)
    assert st["state"] == "error" and "verification" in st["error"] and not st["installed"]
    assert files(m) == []                                  # no .part, nothing promoted
    m._fetch = FakeNet()
    m.start_download()
    assert settled(m)["state"] == "ready"


@pytest.mark.parametrize("net,fragment", [
    (FakeNet(declared=len(DATA) + 5), "wrong size"),
    (FakeNet(data=DATA + b"x" * 20_000, declared=len(DATA)), "larger than expected"),
    (FakeNet(fail_after=3), "did not complete"),
    (FakeNet(data=DATA[:-10], declared=len(DATA)), "verification"),   # stream ends early
])
def test_bad_or_broken_downloads_leave_nothing_behind(tmp_path, net, fragment):
    m = manager(tmp_path, net)
    m.start_download()
    st = settled(m)
    assert st["state"] == "error" and fragment in st["error"] and files(m) == []


def test_existing_verified_model_is_reused_without_network(tmp_path):
    net = FakeNet()
    m = manager(tmp_path, net)
    m.dir.mkdir(parents=True)
    m.path.write_bytes(DATA)
    st = m.start_download()
    assert st["state"] == "ready" and net.calls == 0
    assert manager(tmp_path, net).status()["installed"] is True  # a fresh process sees it too


def test_damaged_existing_file_is_replaced(tmp_path):
    m = manager(tmp_path)
    m.dir.mkdir(parents=True)
    m.path.write_bytes(DATA[:-1] + b"?")                   # right size, wrong content
    assert m.status()["state"] == "not_installed"
    m.start_download()
    assert settled(m)["state"] == "ready" and m.path.read_bytes() == DATA


def test_stale_partial_file_from_a_crash_is_removed(tmp_path):
    (tmp_path / "models").mkdir()
    part = tmp_path / "models" / (CAMPPLUS_FILE + ".part")
    part.write_bytes(b"half a model")
    manager(tmp_path)
    assert not part.exists()


# ------------------------------------------------------------------ removal
def test_remove_deletes_model_but_never_while_in_use_or_downloading(tmp_path):
    used = {"v": True}
    released = []
    m = manager(tmp_path, in_use=lambda: used["v"], on_removed=lambda: released.append(1))
    m.start_download(); settled(m)
    with pytest.raises(ModelError) as e:
        m.remove()
    assert e.value.code == "MODEL_IN_USE" and m.path.exists() and not released
    used["v"] = False
    st = m.remove()
    assert st["state"] == "not_installed" and not m.path.exists() and released == [1]
    net = FakeNet(pause_after=1)
    m._fetch = net
    m.start_download()
    with pytest.raises(ModelError) as e:
        m.remove()
    assert e.value.code == "MODEL_BUSY"
    net.release.set(); settled(m)


# ------------------------------------------------------------------ API and the app-controlled enable workflow
def svc_with(tmp_path, net=None, dependency=True):
    mgr = manager(tmp_path, net)
    return SpeakerService(manager=mgr, engine_factory=lambda: FakeSpeakerEngine(), dependency_check=lambda: dependency), mgr


def test_download_needs_explicit_confirmation_and_matching_size(harness, tmp_path):
    svc, mgr = svc_with(tmp_path)
    client, *_ = harness(speakers=svc)
    url = "/api/v1/speakers/model/download"
    r = client.post(url, json={"confirmed": False, "expected_bytes": len(DATA)})
    assert r.status_code == 400 and r.json()["error"]["code"] == "CONFIRMATION_REQUIRED" and files(mgr) == []
    r = client.post(url, json={"confirmed": True, "expected_bytes": len(DATA) + 1})
    assert r.status_code == 409 and r.json()["error"]["code"] == "MODEL_CHANGED" and files(mgr) == []
    r = client.post(url, json={"confirmed": True, "expected_bytes": len(DATA)})
    assert r.status_code == 200 and r.json()["model"]["state"] in ("downloading", "ready")
    settled(mgr)
    info = client.get("/api/v1/speakers").json()
    assert info["model"]["state"] == "ready" and info["available"] is True and info["dependency_installed"] is True
    assert client.get("/api/v1/readiness").json()["speaker_separation"]["model"]["installed"] is True


def test_cancel_endpoint(harness, tmp_path):
    net = FakeNet(pause_after=1)
    svc, mgr = svc_with(tmp_path, net)
    client, *_ = harness(speakers=svc)
    client.post("/api/v1/speakers/model/download", json={"confirmed": True, "expected_bytes": len(DATA)})
    wait_for(lambda: client.get("/api/v1/speakers").json()["model"]["state"] == "downloading")
    threading.Timer(0.2, net.release.set).start()
    r = client.post("/api/v1/speakers/model/cancel", json={})
    assert r.status_code == 200 and r.json()["model"]["state"] == "not_installed" and files(mgr) == []


def test_setting_needs_model_and_component_and_is_off_by_default(harness, tmp_path):
    svc, mgr = svc_with(tmp_path)
    client, *_ = harness(speakers=svc)
    assert client.get("/api/v1/settings").json()["speaker_separation"] is False        # default
    r = client.patch("/api/v1/settings", json={"speaker_separation": True})
    assert r.status_code == 409 and r.json()["error"]["code"] == "SPEAKER_MODEL_MISSING"
    mgr.start_download(); settled(mgr)
    assert client.patch("/api/v1/settings", json={"speaker_separation": True}).json()["speaker_separation"] is True
    assert client.patch("/api/v1/settings", json={"speaker_separation": False}).json()["speaker_separation"] is False


def test_missing_component_is_reported_and_normal_recording_still_works(harness, tmp_path):
    svc, mgr = svc_with(tmp_path, dependency=False)
    stt = ScriptedSttProvider(script={"mic": [("hello", None)], "system": []})
    client, devices, _, _, repo = harness(stt=stt, speakers=svc)
    mgr.start_download(); settled(mgr)
    r = client.patch("/api/v1/settings", json={"speaker_separation": True})
    assert r.status_code == 409 and r.json()["error"]["code"] == "SPEAKER_DEPENDENCY_MISSING"
    info = client.get("/api/v1/speakers").json()
    assert info["dependency_installed"] is False and info["available"] is False and "not installed" in info["unavailable_reason"]
    rid = client.post("/api/v1/consent", json={"accepted": True, "notice_version": "1", "mode": "online",
                                                "mic_device_id": MIC, "system_device_id": SYS}).json()["receipt_id"]
    sid = client.post("/api/v1/recording/start", json={"receipt_id": rid, "mode": "online", "mic_device_id": MIC,
                                                       "system_device_id": SYS, "language": "auto"}).json()["session_id"]
    devices.push_all(0.6)
    wait_for(lambda: len(repo.list_segments(sid)[0]) == 1)
    assert state(client)["state"] == "recording" and repo.get_session(sid).speaker_separation is False
    client.post("/api/v1/recording/stop", json={"session_id": sid})


def test_preference_persists_across_restart_but_not_without_the_model(harness, tmp_path):
    svc, mgr = svc_with(tmp_path)
    client, *_ = harness(speakers=svc, db_name="persist.db")
    mgr.start_download(); settled(mgr)
    client.patch("/api/v1/settings", json={"speaker_separation": True})
    svc2, mgr2 = svc_with(tmp_path)                           # 'restart': new app, same database and model folder
    client2, *_ = harness(speakers=svc2, db_name="persist.db")
    assert client2.get("/api/v1/settings").json()["speaker_separation"] is True
    mgr2.path.unlink()                                        # model deleted behind the app's back
    assert client2.get("/api/v1/settings").json()["speaker_separation"] is False


def test_removing_the_model_turns_the_preference_off_and_is_blocked_during_recording(harness, tmp_path):
    svc, mgr = svc_with(tmp_path)
    client, devices, *_ = harness(speakers=svc, stt=ScriptedSttProvider(script={"mic": [], "system": []}))
    mgr.start_download(); settled(mgr)
    client.patch("/api/v1/settings", json={"speaker_separation": True})
    rid = client.post("/api/v1/consent", json={"accepted": True, "notice_version": "1", "mode": "online", "mic_device_id": MIC,
                                                "system_device_id": SYS, "speaker_separation": True,
                                                "speaker_notice_version": "1"}).json()["receipt_id"]
    sid = client.post("/api/v1/recording/start", json={"receipt_id": rid, "mode": "online", "mic_device_id": MIC,
                                                       "system_device_id": SYS, "language": "auto"}).json()["session_id"]
    r = client.delete("/api/v1/speakers/model")
    assert r.status_code == 409 and r.json()["error"]["code"] == "MODEL_IN_USE" and mgr.path.exists()
    client.post("/api/v1/recording/stop", json={"session_id": sid})
    r = client.delete("/api/v1/speakers/model")
    assert r.status_code == 200 and r.json()["model"]["state"] == "not_installed" and not mgr.path.exists()
    assert client.get("/api/v1/settings").json()["speaker_separation"] is False


def test_no_dev_environment_variables_are_needed():
    """The developer-only activation (env flag, model path override) is gone."""
    from app.config import load_config
    cfg = load_config(env={"VINXA_EXPERIMENTAL_SPEAKERS": "1", "VINXA_SPEAKER_MODEL": "C:/x.onnx"}, dotenv_path=Path("nope"))
    assert not hasattr(cfg, "speakers_experimental") and cfg.speaker_models_dir.name == "speakers"
    assert cfg.speaker_models_dir.parent.name == "models" and cfg.speaker_models_dir.is_relative_to(cfg.data_dir)


@pytest.mark.live
@pytest.mark.skipif(os.environ.get("VINXA_LIVE_TESTS") != "1", reason="downloads the real 28 MB model from GitHub")
def test_real_source_matches_pinned_size_and_checksum(tmp_path):
    """Public GitHub release download; no API key and no credits involved."""
    m = ModelManager(tmp_path / "models")
    m.start_download()
    wait_for(lambda: m.status()["state"] not in ("downloading", "verifying"), timeout=300)
    st = m.status()
    assert st["state"] == "ready", st
    assert m.path.stat().st_size == CAMPPLUS_SIZE
