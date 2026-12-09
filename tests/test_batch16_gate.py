"""Batch 16: staged honest gate (reject-only stages), baseline cache per code tree, regression feedback + one
bounded retry, per-file gate timeouts, unknown regression counts kept out of the route rates, and the publish
guard that refuses code paths the keep journal does not vouch for."""
from __future__ import annotations

import json
import subprocess
import time
from pathlib import Path

import pytest

from core.agent import bandit
from core.agent import gate_stages as G
from core.agent import goal_source as gs
from core.agent import outcome, sota

GOAL = {"id": "fix_test_m", "kind": "fix_test", "file": "pkg/m.py", "symbol": "f", "test_file": "tests/test_m.py",
        "nodeid": "tests/test_m.py::test_f"}
SUITE = ["tests/test_m.py", "tests/test_far.py", "tests/test_smoke.py"]
BASE = {"tests/test_m.py::test_f": "fail", "tests/test_m.py::test_g": "pass", "tests/test_far.py::test_x": "pass",
        "tests/test_smoke.py::test_s": "pass"}


@pytest.fixture(autouse=True)
def _env(monkeypatch):
    for k in ("ETHER_GATE_STAGED", "ETHER_BASELINE_CACHE", "ETHER_BASELINE_CACHE_TTL_S", "ETHER_REGRESSION_RETRY",
              "ETHER_FEEDBACK_CHARS", "ETHER_GATE_TIMEOUT_PER_FILE", "ETHER_PUBLISH_JOURNAL_ONLY"):
        monkeypatch.delenv(k, raising=False)


def _runner(monkeypatch, results):
    """Fake run_pytest: results(args) -> status dict (or a full result dict). Records every call."""
    calls = []

    def run(root, args, **kw):
        calls.append(list(args))
        out = results(list(args))
        if "status" in out:
            return {"secs": 1.0, "fail": {}, "rc": 0, **out}
        return {"ok": True, "rc": 0, "status": out, "fail": {k: f"E   assert broke {k}\nline2" for k, v in out.items()
                                                            if v == "fail"}, "secs": 1.0}
    monkeypatch.setattr(gs, "run_pytest", run)
    monkeypatch.setattr(gs, "siblings", lambda r, g: [])
    monkeypatch.setattr(gs, "affected_tests", lambda r, rel, limit=0: ["tests/test_m.py"])
    return calls


def test_target_failure_rejects_before_the_full_run(monkeypatch, tmp_path):
    calls = _runner(monkeypatch, lambda a: {GOAL["nodeid"]: "fail"})
    v = gs.gate(tmp_path, GOAL, BASE, SUITE)
    assert v["ok"] is False and v["stage"] == "target" and v["regressions_unknown"] is True
    assert calls == [[GOAL["nodeid"]]]  # one cheap run, no guard suite
    assert "assert broke" in v["tail"]


def test_core_regression_rejects_before_the_full_run_with_names_and_tails(monkeypatch, tmp_path):
    def res(a):
        if a == [GOAL["nodeid"]]:
            return {GOAL["nodeid"]: "pass"}
        return {GOAL["nodeid"]: "pass", "tests/test_m.py::test_g": "fail"}
    calls = _runner(monkeypatch, res)
    v = gs.gate(tmp_path, GOAL, BASE, SUITE)
    assert v["ok"] is False and v["stage"] == "core" and v["regressions"] == ["tests/test_m.py::test_g"]
    assert calls == [[GOAL["nodeid"]], ["tests/test_m.py"]]
    assert "assert broke tests/test_m.py::test_g" in v["regression_tails"]["tests/test_m.py::test_g"]


def test_accept_still_needs_the_full_suite_in_one_run(monkeypatch, tmp_path):
    full = {GOAL["nodeid"]: "pass", "tests/test_m.py::test_g": "pass", "tests/test_far.py::test_x": "fail",
            "tests/test_smoke.py::test_s": "pass"}
    calls = _runner(monkeypatch, lambda a: full if a == SUITE else {k: v for k, v in full.items()
                                                                     if k.split("::")[0] in a or k in a})
    v = gs.gate(tmp_path, GOAL, BASE, SUITE)
    assert calls[-1] == SUITE and v["stage"] == "full"
    assert v["ok"] is False and v["regressions"] == ["tests/test_far.py::test_x"]  # far regression caught
    full["tests/test_far.py::test_x"] = "pass"
    calls.clear()
    v = gs.gate(tmp_path, GOAL, BASE, SUITE)
    assert v["ok"] is True and calls[-1] == SUITE and len(calls) == 3


def test_stage_infra_failure_never_rejects(monkeypatch, tmp_path):
    full = {GOAL["nodeid"]: "pass", "tests/test_m.py::test_g": "pass", "tests/test_far.py::test_x": "pass",
            "tests/test_smoke.py::test_s": "pass"}
    calls = _runner(monkeypatch, lambda a: full if a == SUITE else {"status": {}, "timeout": True, "rc": -9})
    v = gs.gate(tmp_path, GOAL, BASE, SUITE)
    assert v["ok"] is True and calls[-1] == SUITE


def test_staging_off_runs_only_the_full_suite(monkeypatch, tmp_path):
    monkeypatch.setenv("ETHER_GATE_STAGED", "0")
    calls = _runner(monkeypatch, lambda a: {GOAL["nodeid"]: "fail"})
    v = gs.gate(tmp_path, GOAL, BASE, SUITE)
    assert calls == [SUITE] and v["ok"] is False and "regressions_unknown" not in v


def test_regression_feedback_names_the_broken_tests():
    v = {"regressions": ["a::t1", "b::t2", "c::t3", "d::t4"], "n_regressions": 4,
         "regression_tails": {"a::t1": "x\nE   assert 1 == 2\ntests/a.py:3: AssertionError"}}
    fb = G.regression_feedback(v)
    assert "broke 4 test(s)" in fb and "- a::t1" in fb and "assert 1 == 2" in fb and "and 1 more" in fb
    assert len(G.regression_feedback(v, cap=60)) <= 60
    assert G.regression_feedback({"regressions": []}) == ""


def _git_repo(tmp_path: Path) -> Path:
    for rel, text in {"pkg/m.py": "def f():\n    return 1\n", "tests/test_m.py": "def test_f():\n    pass\n",
                      "artifacts/x.json": "{}\n"}.items():
        (tmp_path / rel).parent.mkdir(parents=True, exist_ok=True)
        (tmp_path / rel).write_text(text, encoding="utf-8")
    for args in (["init", "-q"], ["add", "-A"], ["-c", "user.email=t@t", "-c", "user.name=t", "commit", "-qm", "i"]):
        subprocess.run(["git", *args], cwd=tmp_path, check=True, capture_output=True)
    return tmp_path


def test_baseline_cache_hits_only_for_the_same_code_and_suite(monkeypatch, tmp_path):
    root = _git_repo(tmp_path)
    calls = []
    monkeypatch.setattr(gs, "run_pytest", lambda r, a, **k: calls.append(a) or {
        "ok": True, "rc": 0, "status": {"tests/test_m.py::test_f": "pass"}, "fail": {}, "secs": 9.0})
    tr = {}
    b1 = G.baseline(root, root, ["tests/test_m.py"], trace=tr)
    assert tr["baseline_cache"] == "stored" and len(calls) == 1 and not b1.get("cached")
    (root / "artifacts" / "x.json").write_text('{"tick": 2}\n', encoding="utf-8")  # host telemetry: ignored
    tr = {}
    b2 = G.baseline(root, root, ["tests/test_m.py"], trace=tr)
    assert tr["baseline_cache"] == "hit" and b2["cached"] and b2["status"] == b1["status"] and len(calls) == 1
    G.baseline(root, root, ["tests/test_m.py", "tests/test_x.py"])  # other suite: miss
    assert len(calls) == 2
    (root / "pkg" / "m.py").write_text("def f():\n    return 2\n", encoding="utf-8")  # code changed: miss
    G.baseline(root, root, ["tests/test_m.py"])
    assert len(calls) == 3
    (root / "pkg" / "new.py").write_text("X = 1\n", encoding="utf-8")  # untracked code counts too
    G.baseline(root, root, ["tests/test_m.py"])
    assert len(calls) == 4
    assert (root / ".git" / G.CACHE).is_file()
    assert "ether_baseline_cache" not in subprocess.run(["git", "status", "--porcelain"], cwd=root,
                                                        capture_output=True, text=True).stdout


def test_incomplete_baselines_are_never_cached_and_ttl_expires(monkeypatch, tmp_path):
    root = _git_repo(tmp_path)
    res = {"ok": False, "rc": -9, "status": {}, "fail": {}, "secs": 600.0, "timeout": True}
    monkeypatch.setattr(gs, "run_pytest", lambda r, a, **k: dict(res))
    assert G.cache_put(root, G.cache_key(root, ["t"]), res) is False
    ok = {"ok": True, "rc": 0, "status": {"a": "pass"}, "fail": {}, "secs": 1.0}
    key = G.cache_key(root, ["t"])
    assert G.cache_put(root, key, ok) and G.cache_get(root, key)["status"] == {"a": "pass"}
    monkeypatch.setenv("ETHER_BASELINE_CACHE_TTL_S", "0")
    time.sleep(0.01)
    assert G.cache_get(root, key) is None
    monkeypatch.setenv("ETHER_BASELINE_CACHE", "0")
    assert G.cache_key(root, ["t"]) and G.cache_get(root, key) is None


def test_unknown_regressions_stay_out_of_the_route_rate():
    route = {}
    for _ in range(25):
        bandit.route_update(route, "a", 0, None)
    for _ in range(25):
        bandit.route_update(route, "b", 0, 2)
    c = route["arms"]["a"]
    assert c["n"] == 25 and c["n_unk"] == 25 and c["reg"] == 0.0
    assert bandit.route_suspended(route["arms"], ["a", "b"], min_n=20, rate=1.0) == ["b"]


def test_outcome_passes_unknown_regressions_as_none(monkeypatch, tmp_path):
    (tmp_path / "artifacts").mkdir()
    seen = {}
    monkeypatch.setattr(bandit, "record", lambda *a, **k: seen.update(k) or {})
    pick = outcome.Pick(arm="minimal", propensity=1.0, reason="t", context={}, bucket="b", kind="fix_test")
    outcome.record(tmp_path, pick, {"kind": "fix_test", "ok": False, "honest": False, "note": "tests failed",
                                    "regressions": 0, "regressions_unknown": True, "gate_stage": "target"})
    assert seen["regressions"] is None


def test_gate_timeout_uses_measured_per_file_times(monkeypatch, tmp_path):
    monkeypatch.setattr(gs, "load_timing", lambda r: {"secs_per_file": 10.0, "overhead_s": 20.0,
                                                      "files": {"tests/test_slow.py": 300.0}})
    monkeypatch.setenv("ETHER_GATE_TIMEOUT_MAX_S", "5000")
    old = gs.gate_timeout(tmp_path, 2)
    new = gs.gate_timeout(tmp_path, 2, files=["tests/test_slow.py", "tests/test_other.py"])
    assert old == max(gs.GATE_TIMEOUT_S, 40) and new == int(2.0 * (20 + 300 + 10))
    monkeypatch.setenv("ETHER_GATE_TIMEOUT_PER_FILE", "0")
    assert gs.gate_timeout(tmp_path, 2, files=["tests/test_slow.py"]) == old


def test_record_timing_keeps_per_file_times_and_overhead(tmp_path):
    (tmp_path / "artifacts").mkdir()
    d = gs.record_timing(tmp_path, 2, 30.0, file_secs={"tests/a.py": 20.0, "tests/b.py": 4.0})
    assert d["files"] == {"tests/a.py": 20.0, "tests/b.py": 4.0} and d["overhead_s"] == 6.0
    d = gs.record_timing(tmp_path, 1, 10.0, file_secs={"tests/a.py": 10.0})
    assert d["files"]["tests/a.py"] == 17.0


GOAL2 = {"id": "fix_test_m", "kind": "fix_test", "file": "pkg/m.py", "symbol": "f", "symbol_kind": "function",
         "test_file": "tests/test_m.py", "nodeid": "tests/test_m.py::test_f"}
BODY = "def f():\n    a = 1\n    b = a + 1\n    c = b * 2\n    return c\n"


def _attempt(tmp_path, monkeypatch, verdicts):
    for rel, text in {"pkg/__init__.py": "", "pkg/m.py": BODY,
                      "tests/test_m.py": "from pkg.m import f\n\ndef test_f():\n    assert f() == 5\n"}.items():
        (tmp_path / rel).parent.mkdir(parents=True, exist_ok=True)
        (tmp_path / rel).write_text(text, encoding="utf-8")
    (tmp_path / "artifacts").mkdir(exist_ok=True)
    for k in ("ETHER_KEEP_STRUCT", "ETHER_KEEP_GUARD", "ETHER_KEEP_AUDIT", "ETHER_SWARM"):
        monkeypatch.setenv(k, "0")
    monkeypatch.setattr(gs, "guard_suite", lambda r, g: ["tests/test_m.py"])
    monkeypatch.setattr(gs, "run_pytest", lambda r, a, **k: {"ok": False, "rc": 1, "status": {GOAL2["nodeid"]: "fail"},
                                                             "fail": {}, "secs": 1.0})
    it = iter(verdicts)
    monkeypatch.setattr(gs, "gate", lambda *a, **k: next(it))
    prompts = []
    replies = iter(["def f():\n    a = 2\n    b = a + 1\n    c = b * 2\n    return c\n",
                    "def f():\n    a = 1\n    b = a + 2\n    c = b + 2\n    return c\n",
                    "def f():\n    return 5 + 0 * 1\n"])
    pick = outcome.Pick(arm="minimal", propensity=1.0, reason="t", context={}, bucket="b", kind="fix_test")
    res = sota._attempt_real(tmp_path, lambda p, **k: prompts.append(p) or next(replies), dict(GOAL2), pick, {})
    return res, prompts, pick


REG = {"ok": False, "target_ok": True, "regressions": ["tests/test_o.py::test_keep"], "n_regressions": 1,
       "regression_tails": {"tests/test_o.py::test_keep": "E   assert keep() == 3"}, "tail": "", "suite_n": 3,
       "siblings_failing": [], "target_pass": True, "stage": "full"}
FAILV = {"ok": False, "target_ok": False, "regressions": [], "n_regressions": 0, "tail": "E   assert 6 == 5",
         "suite_n": 1, "siblings_failing": [], "target_pass": False, "stage": "target", "regressions_unknown": True}


def test_a_regression_buys_one_retry_that_names_the_broken_test(tmp_path, monkeypatch):
    res, prompts, pick = _attempt(tmp_path, monkeypatch, [REG, REG, REG])
    assert len(prompts) == 2  # minimal arm: 1 try + 1 bounded regression retry, never more
    assert "tests/test_o.py::test_keep" in prompts[1] and "assert keep() == 3" in prompts[1]
    assert res["note"] == "regression" and pick.trace.get("regression_retry") is True


def test_retry_off_and_target_rejects_do_not_retry(tmp_path, monkeypatch):
    monkeypatch.setenv("ETHER_REGRESSION_RETRY", "0")
    res, prompts, _ = _attempt(tmp_path, monkeypatch, [REG])
    assert len(prompts) == 1
    monkeypatch.delenv("ETHER_REGRESSION_RETRY")
    res, prompts, _ = _attempt(tmp_path / "b", monkeypatch, [FAILV])
    assert len(prompts) == 1 and res["regressions_unknown"] is True and res["gate_stage"] == "target"


def _pub_repo(tmp_path: Path) -> Path:
    root = _git_repo(tmp_path)
    (root / "artifacts" / "sota.json").write_text(json.dumps({"files": ["pkg/m.py"], "last": {}}), encoding="utf-8")
    (root / "artifacts" / "host_main.json").write_text("{}\n", encoding="utf-8")
    return root


def test_publish_refuses_code_not_in_the_keep_journal(tmp_path, monkeypatch):
    from core.agent import attempt_tree
    from scripts import origin_publish as op

    root = _pub_repo(tmp_path)
    (root / "pkg" / "m.py").write_text("def f():\n    return 'leaked, never kept'\n", encoding="utf-8")
    refused = []
    paths = op.existing_paths(root, refused)
    assert "pkg/m.py" not in paths and refused == ["pkg/m.py"] and "artifacts/host_main.json" in paths
    attempt_tree.journal_add(root, "fix_test_m", ["pkg/m.py"])  # a gated keep wrote exactly this content
    assert "pkg/m.py" in op.existing_paths(root)
    (root / "pkg" / "m.py").write_text("def f():\n    return 'edited after the keep'\n", encoding="utf-8")
    assert "pkg/m.py" not in op.existing_paths(root)
    monkeypatch.setenv("ETHER_PUBLISH_JOURNAL_ONLY", "0")
    assert "pkg/m.py" in op.existing_paths(root)


def test_publish_commit_is_limited_to_the_listed_paths():
    src = (Path(__file__).resolve().parents[1] / "scripts" / "origin_publish.py").read_text(encoding="utf-8")
    assert '"commit", "-m", message,\n                                  "--", *paths]' in src


def test_gate_replay_estimate_on_synthetic_rows():
    from scripts import gate_replay as gr

    rows = [{"ts": f"2026-12-0{i}T10:00:00.0_00:00", "goal": "g", "goal_kind": "fix_test", "kind": "fail",
             "reward01": 0, "note": n, "secs": s} for i, (n, s) in
            enumerate([("tests_failed", 400.0), ("no_function", 200.0), ("regression", 350.0)], start=1)]
    rep = gr.estimate(rows, {"goals": [{"target_s": 1.0, "core_s": 2.0, "full_s": 10.0}]})
    assert rep["gate_after_run_s_est"] == 200.0 and rep["box_ratio_target"] == 0.1
    assert rep["staged_saving_tests_failed_h"] == round(200 * 0.9 / 3600, 1)
