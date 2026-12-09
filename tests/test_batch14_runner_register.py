"""Batch 14: runner_register.register() does real work again (the 0d08f1522e host keep stubbed it to a constant)."""
from __future__ import annotations

import json
import subprocess

import pytest

from scripts import runner_register as rr


@pytest.fixture
def win(tmp_path, monkeypatch):
    monkeypatch.setattr(rr, "_windows", lambda: True)
    monkeypatch.setenv("ETHER_RUNNER_DIR", str(tmp_path / "runner"))
    (tmp_path / "runner").mkdir()
    return tmp_path / "runner"


def test_offbox_reports_the_real_runner_count(monkeypatch):
    monkeypatch.setattr(rr, "_windows", lambda: False)
    monkeypatch.setattr(rr, "_count", lambda: 3)
    row = rr.register()
    assert row == {"ok": True, "note": "observe_only", "runners": 3, "alive_writer": "1650_only"}


def test_windows_already_registered_is_a_no_op(win, monkeypatch):
    (win / ".runner").write_text("{}")
    monkeypatch.setattr(rr, "_count", lambda: 1)
    monkeypatch.setattr(rr.subprocess, "run", lambda *a, **k: pytest.fail("must not run config.cmd"))
    assert rr.register() == {"ok": True, "note": "already_registered", "runners": 1}


def test_windows_zero_listeners_without_config_is_an_honest_failure(win, monkeypatch):
    monkeypatch.setattr(rr, "_count", lambda: 0)
    row = rr.register()
    assert row["ok"] is False and row["error"] == "no_config_cmd"


def test_windows_zero_listeners_registers_and_redacts_the_token(win, monkeypatch):
    (win / "config.cmd").write_text("@echo off")
    monkeypatch.setattr(rr, "_count", lambda: 0)
    monkeypatch.setattr(rr, "_gh", lambda: "gh")
    monkeypatch.setattr(rr, "_token", lambda gh: "REGTOKEN123")
    seen = {}

    def run(argv, **kw):
        seen["argv"] = argv
        return subprocess.CompletedProcess(argv, 0, stdout="used REGTOKEN123 ok", stderr="")

    monkeypatch.setattr(rr.subprocess, "run", run)
    row = rr.register()
    assert row["ok"] is True and row["rc"] == 0 and row["runners"] == 0
    assert "--unattended" in seen["argv"] and "ETHER-1650" in seen["argv"]
    assert seen["argv"][seen["argv"].index("--token") + 1] == "REGTOKEN123"
    assert "REGTOKEN123" not in json.dumps(row) and "***" in row["stderr"]


def test_windows_missing_gh_or_token_fails(win, monkeypatch):
    (win / "config.cmd").write_text("@echo off")
    monkeypatch.setattr(rr, "_count", lambda: 0)
    monkeypatch.setattr(rr, "_gh", lambda: None)
    assert rr.register()["error"] == "no_gh"
    monkeypatch.setattr(rr, "_gh", lambda: "gh")
    monkeypatch.setattr(rr, "_token", lambda gh: "")
    assert rr.register()["error"] == "no_token"
