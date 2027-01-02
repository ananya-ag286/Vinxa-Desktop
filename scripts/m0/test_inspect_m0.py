"""Synthetic tests. No live window picking, UIA hit-testing, capture or provider calls."""
import json
from pathlib import Path

import pytest

import inspect_m0 as ui
from findings import Findings, LIMIT, QUESTIONS, save
from windows_probe import Probe, Stop

SECRET = "NeverStore-unique-test-marker"
TOKEN = "a" * 43 + "="


def row(**changes):
    return dict({"roles": [50020, 50026], "flags": ["scroll"], "shape": "mixed-digits",
                 "ms": 15, "mib": 100, "cpu": 3, "hasText": True}, **changes)


def authorized():
    f = Findings()
    f.bound = True
    f.answers = dict.fromkeys(QUESTIONS, "y")
    f.minimized = f.restored = True
    return f


def test_consent_before_picker(monkeypatch):
    monkeypatch.setattr("builtins.input", lambda _: "no")
    monkeypatch.setattr(ui, "Picker", lambda: pytest.fail("no consent"))
    assert not ui.supervise(Findings())


def test_missing_evidence():
    f = authorized()
    f.sample("roster", row(hasText=False, flags=["virtualizeditem"]))
    assert f.verdict()[0] == "NO-GO"
    assert "virtualizeditem" in f.markdown()
    assert "duplicates=None" in f.markdown()


def test_incomplete_roster_never_proves_uniqueness():
    f = authorized()
    f.sample("speaker", row())
    f.sample("caption", row(changed=True, separate=True, sameParent=True, pairedText=True))
    f.sample("first", row())
    f.sample("second", row(sameText=True, separate=True, distinctIds=True))
    for key in ("complete", "stable", "twins", "binding"):
        f.answers[key] = "u"
        assert f.verdict()[0] == "PARTIAL"
        assert "duplicates=None" in f.markdown()
        f.answers[key] = "y"
    assert f.verdict()[0] == "GO"
    assert "duplicates=None" in f.markdown()
    f.failed = True
    assert f.verdict()[0] == "NO-GO"


def test_sanitized_output_and_non_overwriting(tmp_path):
    f = authorized()
    f.answers["binding"] = SECRET
    f.app = SECRET
    f.sample("caption", row(name=SECRET, title=SECRET, handle=SECRET, url=SECRET, caption=SECRET,
                            id=SECRET, raw_tree=SECRET))
    a, b = save(tmp_path, f), save(tmp_path, f)
    assert a != b and a.parent == tmp_path / "test-results" / "m0"
    assert SECRET not in a.read_text(encoding="utf8")
    assert "Group > Text" in f.markdown() and "Unverified" in f.markdown()


@pytest.mark.parametrize("invalid", [dict(shape=SECRET), dict(flags=[SECRET]), dict(roles=[SECRET]),
                                     dict(cpu=SECRET), dict(ms=-1), dict(roles=[50020] * 33)])
def test_unknown_report_fields_rejected(invalid):
    f = authorized()
    with pytest.raises(ValueError):
        f.sample("caption", row(**invalid))
    assert not f.cost and SECRET not in f.markdown()


def test_sample_cap():
    f = authorized()
    for _ in range(LIMIT):
        f.sample("indicator", row())
    with pytest.raises(ValueError):
        f.sample("indicator", row())


def test_powershell_fixture_and_replacement():
    probe = Probe(synthetic=True)
    f = authorized()
    try:
        binding = probe.request("bind", owner=77, hwnd=42, node=4, salt="demo")
        assert len(binding["binding"]) == 44
        for kind, node, label in [("first", 10, SECRET), ("second", 11, SECRET), ("speaker", 12, SECRET),
                                  ("caption", 13, SECRET), ("caption", 13, "next"), ("caption", 14, "updated"),
                                  ("self", 16, "You"), ("indicator", 17, "silent"), ("indicator", 17, "talking")]:
            r = probe.request(kind, node=node, label=label, id=f"{SECRET}-{node}", status=label,
                              continuation=bool(f.counts[kind]))
            assert SECRET not in json.dumps(r)
            f.sample(kind, r)
        assert f.counts["matches"] == f.counts["distinct_ids"] == 1
        assert f.counts["updated"] == f.counts["new_node"] == 1
        assert f.counts["status"] == f.counts["self_hint"] == 1
        assert f.counts["siblings"] == 3
        fresh = probe.request("caption", node=20, label="new region", continuation=False)
        assert not fresh["changed"] and not fresh["replaced"]
        assert not probe.request("indicator", node=21, status="silent", continuation=False)["statusChanged"]
        assert SECRET not in f.markdown() and binding["binding"] not in f.markdown()
        with pytest.raises(Stop, match="changed"):
            probe.request("caption", replaced=True, node=13, label=SECRET)
        assert probe.process.poll() is not None
    finally:
        probe.close()


def test_continuous_sampling_stops_when_region_moves():
    p = Probe(True)
    try:
        p.request("bind", owner=77, hwnd=42, node=4)
        p.request("caption", node=12, label=SECRET)
        with pytest.raises(Stop, match="scope"):
            p.request("caption", node=13, moved=True, continuation=True, label=SECRET)
        assert p.process.poll() is not None
    finally:
        p.close()


def test_protected_element_ends_worker():
    p = Probe(True)
    try:
        p.request("bind", owner=77, hwnd=42, node=4)
        with pytest.raises(Stop):
            p.request("caption", node=5, password=True, label=SECRET)
        assert p.process.poll() is not None
    finally:
        p.close()


def test_deadline_stops_worker(monkeypatch):
    p = Probe(True)
    try:
        monkeypatch.setattr(p, "_wait", lambda _: (_ for _ in ()).throw(Stop()))
        with pytest.raises(Stop):
            p.request("bind", owner=77, hwnd=42, node=4)
        assert p.process.poll() is not None
    finally:
        p.close()


class FakePicker:
    def point(self):
        return 1, 2

    def at(self, point):
        return 42

    def pick(self, point):
        from app.names.uia_contract import Selection
        return Selection(42, 77, 11, "pending", "pending"), "Chrome"


class Dummy:
    def __init__(self, token=TOKEN):
        self.commands = []
        self.closed = False
        self.token = token

    def request(self, kind, **kwargs):
        assert not self.closed
        self.commands.append(kind)
        return {"binding": self.token} if kind == "bind" else row()

    def close(self):
        self.closed = True


def scenario(monkeypatch, commands, workers):
    commands = iter(commands)
    workers = iter(workers)
    monkeypatch.setattr("builtins.input", lambda _: next(commands))
    monkeypatch.setattr(ui, "Probe", lambda: next(workers))
    monkeypatch.setattr(ui, "SelectedWindow", lambda _: None)
    monkeypatch.setattr(ui.Inspection, "state", lambda _: "ready")
    monkeypatch.setattr(ui, "controls", lambda: None)
    monkeypatch.setattr(ui, "countdown", lambda _: None)
    return ui.Inspection(FakePicker(), Findings())


def test_pause_rebind_and_stop(monkeypatch):
    a, b = Dummy(), Dummy()
    session = scenario(monkeypatch, ["START", "1", "p", "r", "START", "3", "s"], [a, b])
    session.run()
    assert a.commands == ["bind", "speaker"] and b.commands == ["bind", "first"]
    assert a.closed and b.closed and session.worker is None


def test_replacement_on_resume(monkeypatch):
    a, b = Dummy(), Dummy("b" * 43 + "=")
    session = scenario(monkeypatch, ["START", "p", "r", "START"], [a, b])
    with pytest.raises(Stop):
        session.run()
    assert a.closed and b.closed and b.commands == ["bind"]


def test_point_moving_outside_selection(monkeypatch):
    w = Dummy()
    session = scenario(monkeypatch, ["START", "3"], [w])
    checks = iter([42, 42, 42, 11])
    session.picker.at = lambda _: next(checks)
    with pytest.raises(Stop):
        session.run()
    assert w.closed and w.commands == ["bind"]


def test_minimize_and_revalidate(monkeypatch):
    w = Dummy()
    session = scenario(monkeypatch, ["START", "8", "s"], [w])
    states = iter(["ready"] * 3 + ["minimized", "ready", "ready"])
    session.state = lambda: next(states)
    session.run()
    assert session.findings.restored and w.commands == ["bind", "check"]


def test_no_global_queries_or_output_in_worker():
    script = Path(__file__).with_name("probe.ps1").read_text()
    for forbidden in ("RootElement", "FindAll", "FocusedElement", "GetWindowText", "Invoke-WebRequest",
                      "Invoke-RestMethod", "Start-Process", "Out-File", "Write-Host", "Set-Content", "Get-Process"):
        assert forbidden.lower() not in script.lower()
