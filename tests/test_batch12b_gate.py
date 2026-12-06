"""Batch 12b item 2: the swarm shadow verdict becomes a gate once it has never rejected a kept edit.

Live evidence: swarm_shadow 80 shadowed, 37 would reject, 0 of those would have been kept.
"""
from __future__ import annotations

import json
import random
from pathlib import Path

import pytest

from core.agent import goal_source as gs
from core.agent import outcome, sota, swarm

GOAL = {"id": "fix_a", "kind": "fix_test", "file": "pkg/m.py", "symbol": "f", "nodeid": "tests/test_m.py::t",
        "test_file": "tests/test_m.py", "via": "test_import", "error_kind": "AssertionError", "error": "assert 1 == 2"}


@pytest.fixture(autouse=True)
def _env(monkeypatch):
    import os

    for k in list(os.environ):
        if k.startswith(("ETHER_SWARM", "ETHER_TEMP_", "ETHER_SAMPLE_TEMP")):
            monkeypatch.delenv(k, raising=False)


def _rows(rejected: int, kept_of_rejected: int = 0, skipped: int = 0) -> list:
    rows = [{"kind": "pass" if i < kept_of_rejected else "fail", "reward01": 1 if i < kept_of_rejected else 0,
             "shadow_would_reject": True} for i in range(rejected)]
    rows += [{"kind": "fail", "reward01": 0, "shadow_would_reject": True, "shadow_gate_skipped": True}
             for _ in range(skipped)]
    rows += [{"kind": "pass", "reward01": 1, "shadow_would_reject": False} for _ in range(8)]
    return rows


def test_evidence_ignores_skipped_replies():
    ev = swarm.gate_evidence(Path("."), rows=_rows(37, 0, skipped=50))
    assert ev == {"rejected_gated": 37, "rejected_kept": 0, "skipped": 50}


def test_gate_off_by_default_and_without_evidence(monkeypatch):
    assert not swarm.gate_on()
    monkeypatch.setenv("ETHER_SWARM_GATE", "1")
    d = swarm.gate_decision(Path("."), "ast: f is a stub", rows=_rows(10))
    assert d["skipped"] is False and d["reason"] == "not enough evidence"


def test_gate_skips_when_the_critic_never_rejected_a_kept_edit():
    rng = random.Random(5)
    out = [swarm.gate_decision(Path("."), "lint: F821", rng=rng, rows=_rows(37)) for _ in range(400)]
    skipped = sum(d["skipped"] for d in out)
    audits = [d for d in out if d.get("audit")]
    assert 320 < skipped < 400 and 20 < len(audits) < 60 and all(not d["skipped"] for d in audits)
    assert out[0]["rejected_gated"] == 37 and out[0]["rejected_kept"] == 0


def test_one_wrongly_rejected_keep_turns_the_gate_off():
    d = swarm.gate_decision(Path("."), "x", rng=random.Random(1), rows=_rows(40, kept_of_rejected=1))
    assert d["skipped"] is False and d["reason"] == "critic wrongly rejected a kept edit"
    import os

    os.environ["ETHER_SWARM_GATE_MAX_KEPT"] = "1"
    try:
        assert swarm.gate_decision(Path("."), "x", rng=random.Random(1), rows=_rows(40, 1, 0))["reason"] != \
            "critic wrongly rejected a kept edit"
    finally:
        del os.environ["ETHER_SWARM_GATE_MAX_KEPT"]


def test_swarm_gate_helper_reads_shadow_and_swarm_traces(tmp_path, monkeypatch):
    monkeypatch.setenv("ETHER_SWARM_GATE", "1")
    monkeypatch.setenv("ETHER_SWARM_GATE_AUDIT", "0")
    p = outcome.traj_path(tmp_path)
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text("".join(json.dumps(r) + "\n" for r in _rows(37)), encoding="utf-8")
    t = {"swarm_shadow": {"would_reject": True, "why": "ast: f is a stub"}}
    g = sota._swarm_gate(tmp_path, GOAL, t)
    assert g["skipped"] and t["swarm_gate"]["why"] == "ast: f is a stub"
    assert sota._swarm_gate(tmp_path, GOAL, {"swarm_shadow": {"would_reject": False, "why": ""}}) == {}
    t = {"swarm": {"k": 2, "valid": 0, "picked": 1, "why": ["no edit", "lint: F821"]}}  # mode 1: nothing valid
    assert sota._swarm_gate(tmp_path, GOAL, t)["why"] == "lint: F821"
    assert sota._swarm_gate(tmp_path, GOAL, {"swarm": {"k": 2, "valid": 1, "picked": 0, "why": ["", ""]}}) == {}
    monkeypatch.setenv("ETHER_SWARM_GATE", "0")  # reversible
    assert sota._swarm_gate(tmp_path, GOAL, {"swarm_shadow": {"would_reject": True, "why": "x"}}) == {}


def _repo(tmp_path: Path) -> Path:
    for rel, text in {"pkg/__init__.py": "", "pkg/m.py": "def f():\n    return 1\n",
                      "tests/test_m.py": "from pkg.m import f\n\ndef test_f():\n    assert f() == 2\n"}.items():
        p = tmp_path / rel
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(text, encoding="utf-8")
    (tmp_path / "artifacts").mkdir(exist_ok=True)
    return tmp_path


STUB = "def f():\n    pass\n"


def _attempt(root, monkeypatch, runs):
    monkeypatch.setattr(gs, "guard_suite", lambda r, g: ["tests/test_m.py"])
    nid = GOAL["nodeid"]

    def fake(r, args, **k):
        runs.append(1)
        return {"ok": False, "rc": 1, "status": {nid: "fail"}, "fail": {}, "secs": 1.0}

    monkeypatch.setattr(gs, "run_pytest", fake)
    monkeypatch.setattr(gs, "gate", lambda *a, **k: runs.append("GATE") or {
        "ok": False, "regressions": [], "n_regressions": 0, "tail": "x", "suite_n": 1, "siblings_failing": []})
    pick = outcome.Pick(arm="minimal", propensity=1.0, reason="t", context={}, bucket="b", kind="fix_test")
    return sota._attempt_real(root, lambda p, **k: "def f():\n    pass\n", dict(GOAL), pick, {}), pick


def test_attempt_skips_the_test_gate_and_logs_it(tmp_path, monkeypatch):
    root = _repo(tmp_path)
    monkeypatch.setenv("ETHER_SWARM", "record")
    monkeypatch.setenv("ETHER_SWARM_GATE", "1")
    monkeypatch.setenv("ETHER_SWARM_GATE_AUDIT", "0")
    p = outcome.traj_path(root)
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text("".join(json.dumps(r) + "\n" for r in _rows(37)), encoding="utf-8")
    runs: list = []
    res, pick = _attempt(root, monkeypatch, runs)
    assert "GATE" not in runs and res["note"].startswith("swarm blocked: ast: f is a stub")
    assert pick.trace["swarm_gate"]["skipped"] and (root / "pkg/m.py").read_text() == "def f():\n    return 1\n"
    row = outcome.record(root, pick, res)
    assert row["shadow_gate_skipped"] is True and row["swarm_gate"].startswith("critic never")
    # the skipped row is not evidence: rejected_gated stays 37
    assert swarm.gate_evidence(root)["rejected_gated"] == 37 and swarm.gate_evidence(root)["skipped"] == 1


def test_attempt_runs_the_gate_when_the_flag_is_off_or_evidence_missing(tmp_path, monkeypatch):
    root = _repo(tmp_path)
    monkeypatch.setenv("ETHER_SWARM", "record")
    runs: list = []
    _, pick = _attempt(root, monkeypatch, runs)  # ETHER_SWARM_GATE unset
    assert "GATE" in runs and "swarm_gate" not in pick.trace
    monkeypatch.setenv("ETHER_SWARM_GATE", "1")  # on, but no evidence yet
    runs2: list = []
    _, pick2 = _attempt(root, monkeypatch, runs2)
    assert "GATE" in runs2 and pick2.trace["swarm_gate"]["reason"] == "not enough evidence"


def test_batch12b_flags_are_documented():
    import re

    root = Path(__file__).resolve().parents[1]
    table = (root / "docs/FLAGS.md").read_text(encoding="utf-8")
    flags = set()
    for rel in ("core/agent/temp_policy.py", "core/agent/swarm.py"):
        flags |= set(re.findall(r"\"(ETHER_(?:TEMP|SWARM_GATE)[A-Z0-9_]*)\"", (root / rel).read_text(encoding="utf-8")))
    flags |= {"ETHER_ROUTE_CAP_MAP", "ETHER_TEMP_POLICY", "ETHER_SWARM_GATE"}
    assert not sorted(f for f in flags if f not in table)
    assert (root / "docs/BATCH12B.md").is_file()
