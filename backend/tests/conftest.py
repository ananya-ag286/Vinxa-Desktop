from __future__ import annotations

import sys
import time
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from app.main import create_app  # noqa: E402
from app.storage.repository import Repository  # noqa: E402
from tests.fakes import FakeDeviceProvider, FakeNotesProvider, ScriptedSttProvider  # noqa: E402

FIXTURES = Path(__file__).resolve().parent / "fixtures"
AUDIO = FIXTURES / "audio"
TOKEN = "t" * 43


@pytest.fixture
def repo(tmp_path):
    r = Repository(tmp_path / "vinxa.db")
    yield r
    r.close()


@pytest.fixture
def auth():
    return {"Authorization": f"Bearer {TOKEN}"}


def wait_for(predicate, timeout=5.0, interval=0.02):
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        value = predicate()
        if value:
            return value
        time.sleep(interval)
    raise AssertionError("condition not met in time")


@pytest.fixture
def harness(tmp_path):
    """Builds an app with fake devices / STT / notes. Returns a factory to allow per-test configuration."""
    from fastapi.testclient import TestClient

    clients = []

    def make(stt=None, notes=None, devices=None, db_name="vinxa.db", speakers=None, offline=None, name_readers=None):
        repo = Repository(tmp_path / db_name)
        devices = devices or FakeDeviceProvider()
        stt = stt if stt is not None else ScriptedSttProvider()
        notes = notes if notes is not None else FakeNotesProvider()
        app = create_app(repo=repo, devices=devices, stt=stt, notes_provider=notes, token=TOKEN,
                         allowed_hosts={"testserver"}, speakers=speakers, offline_stt=offline, name_readers=name_readers)
        client = TestClient(app)
        client.headers.update({"Authorization": f"Bearer {TOKEN}"})
        client.__enter__()
        clients.append((client, repo))
        return client, devices, stt, notes, repo

    yield make
    for client, repo in clients:
        client.__exit__(None, None, None)
        repo.close()
