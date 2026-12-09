"""Batch 13 (a): real-goal attempts edit and gate a scratch worktree; only a keep reaches the live tree."""
from __future__ import annotations

import json
import os
import subprocess
from pathlib import Path

import pytest

from core.agent import attempt_tree, outcome, sota
from core.agent import goal_source as gs

BODY = "def f():\n    a = 1\n    b = a + 1\n    c = b * 2\n    return c\n"
FIX = "```python\ndef f():\n    a = 2\n    b = a + 1\n    c = b + 2\n    return c\n```\n"
GOAL = {"id": "fix_test_m", "kind": "fix_test", "file": "pkg/m.py", "symbol": "f", "symbol_kind": "function",
        "test_file": "tests/test_m.py", "nodeid": "tests/test_m.py::test_f"}


def _g(cwd, *a):
    p = subprocess.run(["git", "-c", "user.email=t@t", "-c", "user.name=t", *a], cwd=str(cwd), capture_output=True, text=True)
    assert p.returncode == 0, (a, p.stderr)
    return p.stdout.strip()


@pytest.fixture
def live(tmp_path, monkeypatch):
    root = tmp_path / "live"
    for rel, text in {"pkg/__init__.py": "", "pkg/m.py": BODY, ".gitignore": "artifacts/\nmemory/\n__pycache__/\n",
                      "tests/test_m.py": "from pkg.m import f\n\ndef test_f():\n    assert f() == 5\n"}.items():
        p = root / rel
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(text, encoding="utf-8")
    (root / "artifacts").mkdir()
    _g(root, "init", "-q", "-b", "main")
    _g(root, "add", "-A")
    _g(root, "commit", "-qm", "base")
    monkeypatch.setenv("ETHER_ATTEMPT_WORKTREE", "1")
    monkeypatch.setenv("ETHER_ATTEMPT_DIR", str(tmp_path / "scratch"))
    return root


def _attempt(root, monkeypatch, gate_ok=True, boom=False):
    seen = {}

    def gate(r, *a, **k):
        seen["gate_root"] = Path(r)
        seen["file_at_gate"] = (Path(r) / "pkg/m.py").read_text()
        seen["live_at_gate"] = (root / "pkg/m.py").read_text()
        if boom:
            raise KeyboardInterrupt("killed mid-gate")
        return {"ok": gate_ok, "target_ok": gate_ok, "regressions": [], "n_regressions": 0, "tail": "",
                "suite_n": 1, "siblings_failing": []}

    def fake_pytest(r, a, **k):
        seen.setdefault("pytest_root", Path(r))
        return {"ok": False, "rc": 1, "status": {GOAL["nodeid"]: "fail"}, "fail": {}, "secs": 1.0}

    monkeypatch.setattr(gs, "guard_suite", lambda r, g: ["tests/test_m.py"])
    monkeypatch.setattr(gs, "run_pytest", fake_pytest)
    monkeypatch.setattr(gs, "gate", gate)
    pick = outcome.Pick(arm="minimal", propensity=1.0, reason="t", context={}, bucket="b", kind="fix_test")
    res = sota._attempt_real(root, lambda p, **k: FIX, dict(GOAL), pick, {})
    return res, pick, seen


def test_edit_and_gate_happen_in_the_scratch_tree_and_a_keep_is_one_host_commit(live, monkeypatch):
    monkeypatch.setenv("ETHER_LAZY_BASELINE", "0")  # batch 17: this pins the eager-baseline contract
    res, pick, seen = _attempt(live, monkeypatch)
    wt = attempt_tree.tree_path(live)
    assert res["ok"] is True and pick.trace["attempt_tree"] == "worktree"
    assert seen["gate_root"].resolve() == wt.resolve() and seen["pytest_root"].resolve() == wt.resolve()
    assert "a = 2" in seen["file_at_gate"] and seen["live_at_gate"] == BODY  # live untouched while gating
    assert "a = 2" in (live / "pkg/m.py").read_text()
    assert _g(live, "log", "--format=%s", "-1") == "ether keep: fix_test_m"
    assert _g(live, "status", "--porcelain") == ""
    assert pick.trace["promote"]["commit"] and attempt_tree.host_owned(live, "pkg/m.py")
    assert (wt / "pkg/m.py").read_text() == BODY  # the scratch tree is back at its HEAD (clean)
    assert sota.load(live)["goals"] == ["fix_test_m"]  # host state stays in the live root


def test_a_rejected_or_killed_attempt_leaves_the_live_tree_clean(live, monkeypatch):
    res, _, _ = _attempt(live, monkeypatch, gate_ok=False)
    assert res["ok"] is False and (live / "pkg/m.py").read_text() == BODY
    with pytest.raises(KeyboardInterrupt):
        _attempt(live, monkeypatch, boom=True)
    assert (live / "pkg/m.py").read_text() == BODY and _g(live, "status", "--porcelain") == ""
    assert _g(live, "log", "--format=%s", "-1") == "base"


def test_cleanup_resets_a_dirty_scratch_tree_and_removes_stale_ones(live):
    wt = attempt_tree.prepare(live)
    (wt / "pkg/m.py").write_text("junk = 1\n")  # what a SIGKILL mid-attempt leaves behind
    (wt / "pkg/extra.py").write_text("x = 1\n")
    stale = attempt_tree.base_dir() / "deadbeef00"
    _g(live, "worktree", "add", "-q", "--detach", str(stale), "HEAD")
    orphan = attempt_tree.base_dir() / "orphan1234"
    orphan.mkdir(parents=True)
    row = attempt_tree.cleanup(live)
    assert row["reset"] is True and str(stale.resolve()) in row["removed"]
    assert (wt / "pkg/m.py").read_text() == BODY and not (wt / "pkg/extra.py").exists()
    assert not stale.exists()
    assert str(stale) not in _g(live, "worktree", "list", "--porcelain")
    assert _g(live, "status", "--porcelain") == ""


def test_scratch_tree_carries_uncommitted_live_code(live):
    (live / "pkg/m.py").write_text(BODY + "\nY = 2\n")  # an old dirty keep in the live tree
    (live / "pkg/new_mod.py").write_text("Z = 3\n")
    with attempt_tree.scratch(live) as wt:
        assert (wt / "pkg/m.py").read_text().endswith("Y = 2\n") and (wt / "pkg/new_mod.py").read_text() == "Z = 3\n"
        assert attempt_tree.live_root(wt) == live
    assert attempt_tree.live_root(wt) == wt
    assert not (wt / "pkg/new_mod.py").exists()


def test_timings_from_the_scratch_tree_land_in_the_live_root(live):
    with attempt_tree.scratch(live) as wt:
        gs.record_timing(wt, 2, 10.0)
    assert json.loads((live / gs.TIMING).read_text())["secs_per_file"] == 5.0
    assert not (Path(wt) / gs.TIMING).exists()


def test_off_by_default_and_no_git_means_in_place(tmp_path, monkeypatch):
    monkeypatch.delenv("ETHER_ATTEMPT_WORKTREE", raising=False)
    with attempt_tree.scratch(tmp_path) as r:
        assert r == tmp_path
    monkeypatch.setenv("ETHER_ATTEMPT_WORKTREE", "1")
    monkeypatch.setenv("GIT_CEILING_DIRECTORIES", str(tmp_path.parent))
    trace = {}
    with attempt_tree.scratch(tmp_path, trace) as r:
        assert r == tmp_path and trace["attempt_tree"].startswith("unavailable")


def test_host_defaults_turn_batch13_on():
    root = Path(__file__).resolve().parents[1]
    d = json.loads((root / "config/host_defaults.json").read_text())["defaults"]
    assert d["ETHER_ATTEMPT_WORKTREE"] == "1" and d["ETHER_PULL_RECONCILE"] == "1"
    assert "artifacts/recovered/" in (root / ".gitignore").read_text()
    assert os.path.isfile(root / "docs/BATCH13.md")
    table = (root / "docs/FLAGS.md").read_text()
    for flag in ("ETHER_ATTEMPT_WORKTREE", "ETHER_ATTEMPT_DIR", "ETHER_PULL_RECONCILE", "ETHER_PULL_PUSH",
                 "ETHER_CANARY", "ETHER_CANARY_TESTS", "ETHER_CANARY_TIMEOUT_S"):
        assert flag in table, flag
