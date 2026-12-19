"""Batch 25: cross-file agentic context, fast pre-gate static self-repair, spec-drift triage,
read-only CPU/GPU overlap prefetch, and pending-job hygiene (docs/BATCH25.md)."""
from __future__ import annotations

import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from core.agent import agentic_ctx, goal_source, prefetch, spec_drift  # noqa: E402


# ---------------------------------------------------------------- Pillar 1: agentic_ctx + pregate_repair

def test_cross_file_context_extracts_imported_local_signatures(tmp_path):
    (tmp_path / "core").mkdir()
    (tmp_path / "core" / "__init__.py").write_text("")
    (tmp_path / "core" / "helper.py").write_text(
        "class Config:\n"
        "    limit: int\n"
        "    def load(self, path: str) -> dict:\n"
        "        return {}\n\n"
        "def compute(x: int, y: str='a') -> bool:\n"
        "    return True\n\n"
        "def unused_fn(z: int) -> int:\n"
        "    return z\n"
    )
    (tmp_path / "core" / "main.py").write_text(
        "from core.helper import Config, compute\n\n"
        "def run(cfg: Config) -> bool:\n"
        "    return compute(cfg.limit)\n"
    )
    goal = {"file": "core/main.py", "symbol": "run", "error": "arg-type on compute"}
    ctx = agentic_ctx.cross_file_context(tmp_path, goal, max_chars=900)
    assert "class Config:" in ctx and "def compute(x: int, y: str='a') -> bool" in ctx
    assert "unused_fn" not in ctx


def test_build_prompt_includes_cross_file_context_only_with_flag(monkeypatch, tmp_path):
    (tmp_path / "core").mkdir()
    (tmp_path / "core" / "__init__.py").write_text("")
    (tmp_path / "core" / "dep.py").write_text("def fmt(v: int) -> str:\n    return str(v)\n")
    (tmp_path / "core" / "app.py").write_text(
        "from core.dep import fmt\n\ndef work(x: int) -> str:\n    return fmt(x)\n"
    )
    goal = {"id": "type_app_work", "kind": "lint", "rule": "mypy:arg-type", "file": "core/app.py",
            "symbol": "work", "error_kind": "TypeError", "error": "line 4: arg-type"}
    monkeypatch.delenv("ETHER_AGENTIC_CONTEXT", raising=False)
    p0 = goal_source.build_prompt(tmp_path, goal)
    assert "Referenced local signatures:" not in p0
    monkeypatch.setenv("ETHER_AGENTIC_CONTEXT", "1")
    p1 = goal_source.build_prompt(tmp_path, goal)
    assert "Referenced local signatures:" in p1 and "def fmt(v: int) -> str" in p1


def test_fast_target_diag_catches_mypy_error_and_silencer(monkeypatch, tmp_path):
    (tmp_path / "core").mkdir()
    (tmp_path / "core" / "x.py").write_text("def f(a: int) -> int:\n    return a  # type: ignore\n")
    from core.agent import type_goals

    monkeypatch.setattr(type_goals, "run", lambda root, targets, timeout=60, want_codes=None: [
        {"file": "core/x.py", "line": 2, "code": "arg-type", "msg": "Incompatible type"}
    ])
    goal = {"kind": "lint", "checker": "mypy", "rule": "mypy:arg-type", "file": "core/x.py",
            "symbol": "f", "silencers": 0}
    d1 = agentic_ctx.fast_target_diag(tmp_path, goal)
    assert "type: ignore" in d1
    goal["silencers"] = 1
    d2 = agentic_ctx.fast_target_diag(tmp_path, goal)
    assert "Incompatible type" in d2
    monkeypatch.setattr(type_goals, "run", lambda root, targets, timeout=60, want_codes=None: [])
    assert agentic_ctx.fast_target_diag(tmp_path, goal) == ""


# ---------------------------------------------------------------- Pillar 2: spec_drift

def test_spec_drift_classifies_zero_frame_assertions_and_preserves_runtime_crashes():
    # Stale design assertion with 0 source frames -> spec_drift
    r1 = spec_drift.classify(
        "tests/test_bandit_design.py::test_arm_set",
        "AssertionError: assert 7 <= 6\n + where 7 = len(['a','b'])",
        repo_frames=[],
    )
    assert r1["spec_drift"] is True and r1["reason"] == "test_body_spec_drift"
    # Failure WITH a repo source frame -> NOT spec_drift
    r2 = spec_drift.classify("tests/test_foo.py::test_x", "AssertionError: assert 1 == 2",
                             repo_frames=[("core/foo.py", 12)])
    assert r2["spec_drift"] is False and r2["reason"] == "has_source_frame"
    # Genuine runtime crash with 0 source frames -> NOT spec_drift
    r3 = spec_drift.classify("tests/test_foo.py::test_y", "TypeError: unsupported operand type(s)", repo_frames=[])
    assert r3["spec_drift"] is False and r3["reason"] == "runtime_crash"


def test_classify_failure_and_blocked_filter_spec_drift_with_flag(monkeypatch, tmp_path):
    (tmp_path / "core").mkdir()
    (tmp_path / "tests").mkdir()
    (tmp_path / "core" / "x.py").write_text("def f():\n    return 1\n")
    (tmp_path / "tests" / "test_x.py").write_text("from core.x import f\ndef test_x():\n    assert f() == 2\n")
    nid = "tests/test_x.py::test_x"
    err = "AssertionError: assert 1 == 2"
    monkeypatch.delenv("ETHER_SPEC_DRIFT_TRIAGE", raising=False)
    g0, r0 = goal_source.classify_failure(tmp_path, nid, err)
    assert r0 == "goal" and g0 is not None and g0["via"] == "test_import"
    monkeypatch.setenv("ETHER_SPEC_DRIFT_TRIAGE", "1")
    g1, r1 = goal_source.classify_failure(tmp_path, nid, err)
    assert g1 is None and r1 == "spec_drift"
    # Existing open test_import spec_drift goal is also blocked immediately
    monkeypatch.setenv("ETHER_ROUTE_CAP_N", "0")
    assert goal_source._blocked(tmp_path, g0, {"tries": {}, "aborts": {}, "goals": {}}, 0.0, thr=set()) == "spec_drift"


# ---------------------------------------------------------------- Pillar 3: prefetch

def test_prefetch_warms_next_goal_read_only(monkeypatch, tmp_path):
    (tmp_path / "core").mkdir()
    (tmp_path / "core" / "x.py").write_text("def f():\n    return 1\n")
    monkeypatch.delenv("ETHER_CPU_GPU_OVERLAP", raising=False)
    assert prefetch.start(tmp_path) is None
    monkeypatch.setenv("ETHER_CPU_GPU_OVERLAP", "1")
    monkeypatch.setenv("ETHER_AGENTIC_CONTEXT", "1")
    monkeypatch.setattr(goal_source, "next_real", lambda r, skip=(): {"id": "g_next", "file": "core/x.py", "symbol": "f"})
    fut = prefetch.start(tmp_path, skip=("g_cur",))
    assert fut is not None
    res = fut.result(timeout=10)
    assert res["ok"] is True and res["goal"] == "g_next" and res["hashed"] == 1


# ---------------------------------------------------------------- Pillar 4: pending-job hygiene & docs/defaults

def test_pending_jobs_cleaned_and_batch25_flags_documented():
    pend = sorted(p.name for p in (ROOT / "artifacts/jobs/pending").glob("*"))
    assert not any(n.startswith("medic_hb_") for n in pend)
    assert sum(1 for n in pend if n.startswith("gem_energy_publish_")) <= 1
    d = json.loads((ROOT / "config" / "host_defaults.json").read_text())["defaults"]
    flags = (ROOT / "docs" / "FLAGS.md").read_text()
    for k in ("ETHER_AGENTIC_CONTEXT", "ETHER_PREGATE_REPAIR", "ETHER_SPEC_DRIFT_TRIAGE", "ETHER_CPU_GPU_OVERLAP"):
        assert d.get(k) == "1" and f"| `{k}` |" in flags
    assert "| `ETHER_AGENTIC_CONTEXT_CHARS` |" in flags
    assert (ROOT / "docs" / "BATCH25.md").is_file() and "Batch 25" in (ROOT / "docs" / "ROADMAP.md").read_text()
