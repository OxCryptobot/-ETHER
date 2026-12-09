"""Batch 17: lazy baseline (target stage first, baseline only when it passes), code-only baseline cache key,
per-phase seconds + live gate telemetry, refused_code reports only changed paths, and the replay script.

Real pytest runs in tmp repos with a scripted mock model (the batch 7 harness) for the end-to-end cases."""
from __future__ import annotations

import json
import subprocess
from pathlib import Path

import pytest

from core.agent import gate_stages as G
from core.agent import goal_source as gs
from tests.test_batch7_exemplars import B_BUG, B_GOOD, B_WRONG, _goal, _repo, _run_until

ROOT = Path(__file__).resolve().parents[1]
# passes test_b (floor_at(1, 5) == 5, floor_at(9, 5) == 9) but returns 9 for floor_at(2, 0)
B_CHEAT = "def floor_at(value, floor):\n    return 5 if value < floor else 9\n"
TEST_C = "from pkg.b import floor_at\n\n\ndef test_floor_keeps_values_above():\n    assert floor_at(2, 0) == 2\n"


@pytest.fixture(autouse=True)
def _env(monkeypatch, tmp_path_factory):
    for k in ("ETHER_SAMPLE_TEMP", "ETHER_DEDUP_REPLY", "ETHER_EXEMPLARS", "ETHER_BANDIT", "ETHER_SOTA_EXPLORE",
              "ETHER_REFACTOR", "ETHER_MULTI_EDIT", "ETHER_NEURO_ES", "ETHER_BANDIT_FACTORED", "ETHER_GUARD_SUITE",
              "ETHER_GATE_SANDBOX", "ETHER_GUARD_TRANSITIVE", "ETHER_LAZY_BASELINE", "ETHER_BASELINE_CODE_KEY",
              "ETHER_GATE_STAGED", "ETHER_BASELINE_CACHE", "ETHER_REGRESSION_RETRY"):
        monkeypatch.delenv(k, raising=False)
    monkeypatch.setenv("ETHER_REAL_PER_TICK", "1")
    monkeypatch.setenv("ETHER_BANDIT_ARMS", "default")
    monkeypatch.setenv("ETHER_GATE_SANDBOX_DIR", str(tmp_path_factory.mktemp("gate")))


def _count_runs(monkeypatch):
    real = gs.run_pytest
    calls = []

    def run(root, args, **kw):
        calls.append(list(args))
        return real(root, args, **kw)

    monkeypatch.setattr(gs, "run_pytest", run)
    return calls


def _last_traj(root, gid):
    from core.agent.outcome import trajectories

    return [t for t in trajectories(root) if t.get("goal") == gid][-1]


def _is_node(a):
    return all("::" in x for x in a)


def test_a_target_failure_never_runs_the_baseline(tmp_path, monkeypatch):
    root = _repo(tmp_path)
    gid = _goal(root, "floor_at")["id"]
    calls = _count_runs(monkeypatch)
    rows = _run_until(root, lambda p, n=240: B_WRONG, "floor_at", n=1)
    assert rows[-1]["ok"] is False and rows[-1]["note"] == "tests failed", rows
    assert calls and all(_is_node(a) for a in calls), calls  # target node only: no guard-suite run at all
    t = _last_traj(root, gid)
    assert t["baseline_cache"] == "lazy_skip" and "t_baseline_s" not in t and t["t_model_s"] >= 0
    assert t.get("regressions_unknown") is True  # still never counted as 0 regressions
    assert (root / "pkg/b.py").read_text(encoding="utf-8") == B_BUG


def test_a_good_edit_is_kept_against_a_baseline_of_the_pre_edit_code(tmp_path, monkeypatch):
    root = _repo(tmp_path)
    gid = _goal(root, "floor_at")["id"]
    calls = _count_runs(monkeypatch)
    rows = _run_until(root, lambda p, n=240: B_GOOD, "floor_at", n=1)
    assert rows[-1]["ok"] is True, rows
    t = _last_traj(root, gid)
    assert t["baseline_cache"] in ("stored", "miss", "off") and t["t_baseline_s"] >= 0 and t["t_gate_s"] >= 0
    assert any(not _is_node(a) for a in calls)  # the full guard suite still decides the keep
    assert (root / "pkg/b.py").read_text(encoding="utf-8") == B_GOOD


def test_a_regression_is_caught_because_the_baseline_saw_the_original_code(tmp_path, monkeypatch):
    (tmp_path / "tests").mkdir(parents=True)
    (tmp_path / "tests" / "test_c.py").write_text(TEST_C, encoding="utf-8")
    root = _repo(tmp_path)
    monkeypatch.setenv("ETHER_REGRESSION_RETRY", "0")
    monkeypatch.setattr(gs, "guard_suite", lambda r, g: ["tests/test_b.py", "tests/test_c.py"])
    rows = _run_until(root, lambda p, n=240: B_CHEAT, "floor_at", n=1)
    # if the baseline had run on the edited code, test_c would fail there too and the cheat would be "kept"
    assert rows[-1]["ok"] is False and rows[-1]["note"] == "regression", rows
    assert (root / "pkg/b.py").read_text(encoding="utf-8") == B_BUG


def test_an_already_passing_target_is_still_found_after_the_model_call(tmp_path, monkeypatch):
    root = _repo(tmp_path)
    gid = _goal(root, "floor_at")["id"]
    (root / "pkg/b.py").write_text(B_GOOD, encoding="utf-8")  # fixed outside the loop; the goal is stale
    other = "def floor_at(value, floor):\n    return max(floor, value)\n"
    rows = _run_until(root, lambda p, n=240: other, "floor_at", n=1)
    assert rows[-1]["ok"] is True and rows[-1]["note"] == "already present", rows
    assert (root / "pkg/b.py").read_text(encoding="utf-8") == B_GOOD  # the model's edit was not kept
    assert gid in gs.load_index(root)["done"]


def test_a_lazy_baseline_timeout_aborts_reverts_and_makes_the_goal_eager(tmp_path, monkeypatch):
    root = _repo(tmp_path)
    gid = _goal(root, "floor_at")["id"]
    real = gs.run_pytest

    def run(r, args, **kw):
        if _is_node(args):
            return real(r, args, **kw)
        return {"ok": False, "rc": -9, "status": {}, "fail": {}, "secs": 180.0, "timeout": True}

    monkeypatch.setattr(gs, "run_pytest", run)
    rows = _run_until(root, lambda p, n=240: B_GOOD, "floor_at", n=1)
    assert rows[-1]["ok"] is False and rows[-1]["note"] == "gate aborted: baseline timeout", rows
    assert (root / "pkg/b.py").read_text(encoding="utf-8") == B_BUG
    assert gs.aborts_of(root, gid) == 1
    goal = _goal(root, "floor_at")
    assert G.lazy_applies(goal, ["tests/test_b.py"], gs.aborts_of(root, gid)) is False  # backoff path next time
    assert G.lazy_applies(goal, ["tests/test_b.py"], 0) is True


def test_lazy_applies_only_on_the_staged_fix_test_path(monkeypatch):
    goal = {"kind": "fix_test", "nodeid": "tests/t.py::test_x"}
    assert G.lazy_applies(goal, ["tests/t.py"]) is True
    assert G.lazy_applies(goal, ["tests"]) is False
    assert G.lazy_applies({"kind": "lint"}, ["tests/t.py"]) is False
    monkeypatch.setenv("ETHER_GATE_STAGED", "0")
    assert G.lazy_applies(goal, ["tests/t.py"]) is False
    monkeypatch.delenv("ETHER_GATE_STAGED")
    monkeypatch.setenv("ETHER_LAZY_BASELINE", "0")
    assert G.lazy_applies(goal, ["tests/t.py"]) is False


def test_lazy_off_runs_the_baseline_before_the_model(tmp_path, monkeypatch):
    monkeypatch.setenv("ETHER_LAZY_BASELINE", "0")
    root = _repo(tmp_path)
    calls = _count_runs(monkeypatch)
    seen = []
    rows = _run_until(root, lambda p, n=240: seen.append(len(calls)) or B_WRONG, "floor_at", n=1)
    assert rows[-1]["ok"] is False and seen and seen[0] >= 1 and not _is_node(calls[0])


def test_lazy_get_restores_exact_bytes_and_runs_once(tmp_path, monkeypatch):
    p = tmp_path / "pkg" / "m.py"
    p.parent.mkdir(parents=True)
    original = b"def f():\r\n    return 1\r\n"  # CRLF: bytes, not text, go back
    p.write_bytes(original)
    lb = G.LazyBaseline(tmp_path, tmp_path, ["tests/t.py"], trace={})
    lb.snapshot(["pkg/m.py"])
    p.write_bytes(b"def f():\n    return 2\n")
    edited_mtime = p.stat().st_mtime_ns
    seen = []
    monkeypatch.setattr(gs, "run_pytest", lambda r, a, **k: seen.append(p.read_bytes()) or {
        "ok": True, "rc": 0, "status": {"tests/t.py::test_x": "fail"}, "fail": {}, "secs": 2.0})
    res = lb.get()
    assert seen == [original] and res["status"] == {"tests/t.py::test_x": "fail"}
    assert p.read_bytes() == b"def f():\n    return 2\n" and p.stat().st_mtime_ns != edited_mtime
    lb.get()
    assert len(seen) == 1 and lb.trace["baseline_lazy"] is True and "t_baseline_s" in lb.trace


def test_write_distinct_always_moves_the_mtime(tmp_path):
    p = tmp_path / "x.py"
    p.write_bytes(b"A = 1\n")
    import os

    st = p.stat()
    os.utime(p, ns=(st.st_atime_ns, st.st_mtime_ns + 10**12))  # a timestamp the next write cannot pass
    m0 = p.stat().st_mtime_ns
    G._write_distinct(p, b"A = 2\n")  # same size
    assert p.read_bytes() == b"A = 2\n" and p.stat().st_mtime_ns != m0


def _git_repo(tmp_path: Path) -> Path:
    for rel, text in {"pkg/m.py": "def f():\n    return 1\n", "tests/test_m.py": "def test_f():\n    pass\n",
                      "artifacts/x.json": "{}\n", "memory/y.json": "{}\n"}.items():
        (tmp_path / rel).parent.mkdir(parents=True, exist_ok=True)
        (tmp_path / rel).write_text(text, encoding="utf-8")
    _commit(tmp_path)
    return tmp_path


def _commit(root):
    for args in (["init", "-q"], ["add", "-A"], ["-c", "user.email=t@t", "-c", "user.name=t", "commit", "-qm", "c"]):
        subprocess.run(["git", *args], cwd=root, check=True, capture_output=True)


def test_cache_key_survives_host_telemetry_commits_but_not_code_commits(tmp_path, monkeypatch):
    root = _git_repo(tmp_path)
    k1 = G.tree_key(root)
    (root / "artifacts" / "x.json").write_text('{"tick": 2}\n', encoding="utf-8")
    (root / "memory" / "y.json").write_text('{"m": 1}\n', encoding="utf-8")
    _commit(root)  # what the host does every cycle
    assert G.tree_key(root) == k1
    monkeypatch.setenv("ETHER_BASELINE_CODE_KEY", "0")  # the batch 16 key: HEAD's whole tree
    old = G.tree_key(root)
    (root / "artifacts" / "x.json").write_text('{"tick": 3}\n', encoding="utf-8")
    _commit(root)
    assert G.tree_key(root) != old
    monkeypatch.delenv("ETHER_BASELINE_CODE_KEY")
    (root / "pkg" / "m.py").write_text("def f():\n    return 2\n", encoding="utf-8")
    _commit(root)
    assert G.tree_key(root) != k1


def test_gate_metrics_counts_cache_stages_retries_and_phase_seconds():
    from core.agent import outcome

    rows = [{"ts": "2026-12-10T01:00:00", "note": "tests failed", "kind": "fail", "secs": 100.0, "gate_stage": "target",
             "baseline_cache": "lazy_skip", "t_model_s": 80.0, "t_gate_s": 15.0},
            {"ts": "2026-12-10T01:10:00", "note": "regression", "kind": "fail", "secs": 300.0, "gate_stage": "full",
             "baseline_cache": "hit", "regression_retry": True, "t_model_s": 90.0, "t_baseline_s": 1.0,
             "t_gate_s": 200.0},
            {"ts": "2026-12-10T01:20:00", "note": "", "kind": "pass", "secs": 400.0, "baseline_cache": "stored",
             "regression_retry": True, "t_model_s": 100.0, "t_baseline_s": 120.0, "t_gate_s": 250.0},
            {"ts": "old", "note": "tests failed", "kind": "fail", "secs": 9.0}]
    g = outcome.gate_metrics(rows)
    assert g["n"] == 3 and g["baseline_cache"] == {"lazy_skip": 1, "hit": 1, "stored": 1}
    assert g["reject_stage"] == {"target": 1, "full": 1}
    assert g["retry"] == {"n": 2, "kept": 1, "still_regression": 1, "other": 0}
    assert g["timed"]["baseline_runs"] == 2 and g["timed"]["model_median"] == 90.0
    assert g["timed"]["baseline_median"] == 60.5 and len(g["last"]) == 3
    assert outcome.gate_metrics([{"note": "x"}]) == {}


def test_phase_seconds_are_published_fields():
    from core.agent import outcome

    for f in ("t_baseline_s", "t_model_s", "t_gate_s"):
        assert f in outcome._SAFE_FIELDS


def test_refused_code_reports_only_paths_that_differ_from_head():
    from scripts import origin_publish as op

    class P:
        returncode = 0
        stdout = " M core/a.py\n?? core/new.py\n"

    seen = []
    out = op.refused_changed(["core/a.py", "core/b.py", "core/new.py"], lambda argv: seen.append(argv) or P(), "git")
    assert out == ["core/a.py", "core/new.py"] and seen[0][:3] == ["git", "status", "--porcelain"]

    class Bad:
        returncode = 128
        stdout = ""

    assert op.refused_changed(["core/a.py"], lambda argv: Bad()) == ["core/a.py"]  # never hides a leak on error
    assert op.refused_changed([], lambda argv: Bad()) == []


def test_replay_on_the_recorded_fixture():
    from scripts import lazy_baseline_replay as R

    rows = json.loads((ROOT / "tests" / "fixtures" / "batch17" / "rows.json").read_text(encoding="utf-8"))
    out = R.replay(rows)
    assert out["rows"] == sum(1 for r in rows if r.get("note") is not None) and out["baseline_s_model"] > 0
    assert out["secs_per_attempt_after"] < out["secs_per_attempt_before"]
    assert out["baseline_runs_after"] < out["baseline_runs_before"]
    assert R.classify({"note": "tests_failed", "kind": "fail"}) == "skip"
    assert R.classify({"note": "regression", "kind": "fail"}) == "need"
    assert R.classify({"note": "already_present", "kind": "no_attempt"}) == "present"
    assert R.classify({"note": "gate_aborted:_baseline_timeout"}) == "abort"
    assert R.classify({"note": "", "kind": "pass"}) == "keep"
    small = R.replay([{"note": "already_present", "secs": 100.0}, {"note": "no_function", "secs": 180.0},
                      {"note": "tests_failed", "secs": 300.0}])
    assert small["baseline_s_model"] == 100.0 and small["model_s_model"] == 80.0
    assert small["secs_per_attempt_before"] == pytest.approx(580 / 3, abs=0.1)
    assert small["secs_per_attempt_after"] == pytest.approx((180 + 80 + 200) / 3, abs=0.1)


def test_batch17_docs_and_flags():
    doc = (ROOT / "docs" / "BATCH17.md").read_text(encoding="utf-8")
    flags = (ROOT / "docs" / "FLAGS.md").read_text(encoding="utf-8")
    for f in ("ETHER_LAZY_BASELINE", "ETHER_BASELINE_CODE_KEY"):
        assert f in doc and f in flags
    assert "estimate" in doc.lower() and "lazy_baseline_replay.py" in doc
