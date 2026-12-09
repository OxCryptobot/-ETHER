"""Batch 14: ether_app.spawn_writer() starts the one supervisor again (host keep db94d13d9a stubbed it)."""
from __future__ import annotations

import json
import os
import types

from scripts import ether_app as ea


def _nt(monkeypatch, tmp_path):
    monkeypatch.setattr(ea, "os", types.SimpleNamespace(name="nt", environ=dict(os.environ)))
    monkeypatch.setattr(ea, "ROOT", tmp_path)
    monkeypatch.setattr(ea, "_venv_python", lambda: tmp_path / "py.exe")


def test_offbox_is_observe_only():
    assert ea.spawn_writer() == {"ok": True, "note": "observe_only"}


def test_1650_without_supervisor_script_is_an_honest_failure(tmp_path, monkeypatch):
    _nt(monkeypatch, tmp_path)
    assert ea.spawn_writer() == {"ok": False, "error": "no_keepalive"}


def test_1650_spawns_the_supervisor_detached_and_records_it(tmp_path, monkeypatch):
    _nt(monkeypatch, tmp_path)
    (tmp_path / "scripts").mkdir()
    (tmp_path / "scripts" / "host_supervisor.py").write_text("")
    seen = {}

    def popen(argv, **kw):
        seen.update(argv=argv, **kw)
        return object()

    monkeypatch.setattr(ea.subprocess, "Popen", popen)
    row = ea.spawn_writer()
    assert row == {"ok": True, "spawned": True}
    assert seen["argv"] == [str(tmp_path / "py.exe"), str(tmp_path / "scripts" / "host_supervisor.py")]
    assert seen["creationflags"] == ea.DETACH and seen["env"]["ETHER_ROOT"] == str(tmp_path)
    assert json.loads((tmp_path / "artifacts" / "exe_writer.json").read_text()) == row


def test_1650_spawn_error_is_reported(tmp_path, monkeypatch):
    _nt(monkeypatch, tmp_path)
    (tmp_path / "scripts").mkdir()
    (tmp_path / "scripts" / "host_supervisor.py").write_text("")

    def boom(*a, **k):
        raise OSError("denied")

    monkeypatch.setattr(ea.subprocess, "Popen", boom)
    assert ea.spawn_writer() == {"ok": False, "error": "OSError"}
