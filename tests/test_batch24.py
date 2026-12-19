"""Batch 24: durable lifetime route ledger, T=0.0 duplicate-reply breaker, test_growth context + repair retry,
and static-bug lint_ext v2 supply (docs/BATCH24.md)."""
from __future__ import annotations

import ast
import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from core.agent import bandit, goal_source, goal_supply, learn_stats, route_ledger, sampling, test_growth  # noqa: E402


# ---------------------------------------------------------------- Pillar 1: route_ledger

def test_route_ledger_survives_trajectory_rotation(monkeypatch, tmp_path):
    monkeypatch.setenv("ETHER_ROUTE_LEDGER", "1")
    monkeypatch.setenv("ETHER_ROUTE_RETIRE", "1")
    # Record 300 sbfl fails + 50 type_check fails directly into the ledger
    for _ in range(300):
        route_ledger.observe(tmp_path, {"via": "sbfl", "goal_kind": "fix_test", "kind": "fail"})
    for _ in range(50):
        route_ledger.observe(tmp_path, {"via": "type_check", "goal_kind": "lint", "kind": "fail"})
    # Now simulate trajectory rotation: window only has 100 sbfl rows left (< 300!)
    rotated = ([{"via": "sbfl", "goal_kind": "fix_test", "kind": "fail"} for _ in range(100)]
               + [{"via": "type_check", "goal_kind": "lint", "kind": "fail"} for _ in range(50)])
    # Window-only retire_report would un-retire sbfl
    assert goal_source.retire_report(rotated, n_min=300, probe=200)["sbfl"]["retired"] is False
    # Durable ledger keeps sbfl retired with its cumulative count 300
    rep = route_ledger.report(tmp_path, rotated, n_min=300, probe=200)
    assert rep["sbfl"]["n"] == 300 and rep["sbfl"]["retired"] is True and rep["sbfl"]["probe_due"] is False


def test_route_ledger_probes_and_lifts_only_on_real_keep(monkeypatch, tmp_path):
    monkeypatch.setenv("ETHER_ROUTE_LEDGER", "1")
    for _ in range(300):
        route_ledger.observe(tmp_path, {"via": "variant", "goal_kind": "fix_test", "kind": "fail"})
    for _ in range(200):
        route_ledger.observe(tmp_path, {"via": "type_check", "goal_kind": "lint", "kind": "fail"})
    rep = route_ledger.report(tmp_path, [], n_min=300, probe=200)
    assert rep["variant"]["probe_due"] is True and rep["variant"]["retired"] is False
    # Probe fails -> stays retired
    route_ledger.observe(tmp_path, {"via": "variant", "goal_kind": "fix_test", "kind": "fail"})
    rep2 = route_ledger.report(tmp_path, [], n_min=300, probe=200)
    assert rep2["variant"]["retired"] is True and rep2["variant"]["n"] == 301
    # Probe keeps -> retirement lifted permanently
    route_ledger.observe(tmp_path, {"via": "variant", "goal_kind": "fix_test", "kind": "pass",
                                    "tests_ok": True, "regressions": 0})
    rep3 = route_ledger.report(tmp_path, [], n_min=300, probe=200)
    assert rep3["variant"]["retired"] is False and rep3["variant"]["kept"] == 1


def test_retired_routes_and_learn_stats_use_ledger_when_enabled(monkeypatch, tmp_path):
    monkeypatch.setenv("ETHER_ROUTE_LEDGER", "1")
    monkeypatch.setenv("ETHER_ROUTE_RETIRE", "1")
    for _ in range(300):
        route_ledger.observe(tmp_path, {"via": "sbfl", "goal_kind": "fix_test", "kind": "fail"})
    route_ledger.observe(tmp_path, {"via": "type_check", "goal_kind": "lint", "kind": "fail"})
    monkeypatch.setattr(goal_source, "_graded_rows", lambda r: [])
    goal_source._ROUTE_CACHE.clear()
    assert "sbfl" in goal_source.retired_routes(tmp_path)
    ls = learn_stats.report(tmp_path, [])
    assert ls["route_ledger"] is True and ls["routes"]["sbfl"]["retired"] is True


# ---------------------------------------------------------------- Pillar 2: dedup_retry

def test_prior_arms_feedback_and_stuck_count():
    rows = [
        {"goal": "g1", "kind": "fail", "arm": "minimal", "note": "tests failed"},
        {"goal": "g1", "kind": "fail", "arm": "default", "note": "no edit: no change"},
        {"goal": "g1", "kind": "fail", "arm": "default", "note": "duplicate reply"},
    ]
    assert sampling.prior_arms(rows, "g1") == ["minimal", "default"]
    fb = sampling.prior_feedback(rows, "g1")
    assert "duplicate reply" in fb and "no edit: no change" in fb and "DIFFERENT" in fb
    assert sampling.stuck_count(rows, "g1") == 2
    assert sampling.stuck_count(rows, "g1", current_note="tests failed") == 0
    assert sampling.stuck_count(rows, "g1", current_note="duplicate reply") == 3


def test_bandit_rotates_away_from_tried_arms_on_retry(monkeypatch, tmp_path):
    monkeypatch.setenv("ETHER_DEDUP_RETRY", "1")
    from core.agent import outcome

    rows = [{"goal": "g_rot", "kind": "fail", "arm": a, "note": "no edit: no change"}
            for a in ("default", "minimal", "repair_heavy", "no_context")]
    monkeypatch.setattr(outcome, "trajectories", lambda root: rows)
    arm, _, _, trace = bandit.choose(tmp_path, "fix_test", "gen|simple", goal={"id": "g_rot"}, tries=1)
    assert arm == "repo_map_on"
    assert trace.get("arm_rotated") is True and len(trace.get("tried_arms") or []) == 4


def test_bandit_does_not_rotate_when_flag_off(monkeypatch, tmp_path):
    monkeypatch.delenv("ETHER_DEDUP_RETRY", raising=False)
    arm, _, _, trace = bandit.choose(tmp_path, "fix_test", "gen|simple", goal={"id": "g_rot"}, tries=1)
    assert arm in bandit.arms() and "arm_rotated" not in trace


def test_mark_exhausted_advances_tries_to_max(tmp_path):
    (tmp_path / "artifacts").mkdir()
    (tmp_path / "artifacts" / "goal_index.json").write_text(json.dumps({
        "goals": {"g1": {"id": "g1", "kind": "lint", "file": "core/x.py"}},
        "done": [], "dropped": {}, "tries": {"g1": 1},
    }))
    goal_source.mark_exhausted(tmp_path, "g1")
    data = goal_source.load_index(tmp_path)
    assert data["tries"]["g1"] >= goal_source.MAX_TRIES and "g1" in data["tries_ts"]


# ---------------------------------------------------------------- Pillar 3: test_growth

def test_referenced_context_extracts_module_constants_and_helpers():
    src = (
        "TABLE = {'a': 1, 'b': 2}\n"
        "UNUSED = 999\n"
        "def _helper(x):\n"
        "    return x + 1\n"
        "def target(k):\n"
        "    if k in TABLE:\n"
        "        return _helper(TABLE[k])\n"
        "    return 0\n"
    )
    tree = ast.parse(src)
    fn = next(n for n in tree.body if isinstance(n, ast.FunctionDef) and n.name == "target")
    ctx = test_growth.referenced_context(src, tree, fn, max_chars=500)
    assert "TABLE = " in ctx and "def _helper" in ctx and "UNUSED" not in ctx


def test_test_growth_filters_side_effect_calls_only_with_flag(monkeypatch):
    seg = "def f(x):\n    if not x:\n        return None\n    return chat_post(x)\n"
    fn = ast.parse(seg).body[0]
    assert isinstance(fn, ast.FunctionDef)
    monkeypatch.delenv("ETHER_GROW_CONTEXT", raising=False)
    assert test_growth._eligible(fn, seg) is True
    monkeypatch.setenv("ETHER_GROW_CONTEXT", "1")
    assert test_growth._eligible(fn, seg) is False


def test_test_growth_prompt_includes_context_and_feedback(monkeypatch, tmp_path):
    (tmp_path / "core").mkdir()
    (tmp_path / "core" / "m.py").write_text(
        "LIMIT = 5\ndef clamp(x):\n    return LIMIT if x > LIMIT else x\n"
    )
    goal = {"id": "grow_m_clamp", "file": "core/m.py", "symbol": "clamp"}
    monkeypatch.delenv("ETHER_GROW_CONTEXT", raising=False)
    p0 = test_growth.prompt(tmp_path, goal)
    assert "LIMIT = 5" not in p0
    monkeypatch.setenv("ETHER_GROW_CONTEXT", "1")
    p1 = test_growth.prompt(tmp_path, goal, feedback="AssertionError: assert 5 == 4")
    assert "LIMIT = 5" in p1 and "AssertionError: assert 5 == 4" in p1


def test_test_growth_attempt_retries_once_on_stable_failure(monkeypatch, tmp_path):
    monkeypatch.setenv("ETHER_GROW_RETRY", "1")
    monkeypatch.setenv("ETHER_GROW_CONTEXT", "1")
    (tmp_path / "core").mkdir()
    (tmp_path / "core" / "m.py").write_text("def add1(x):\n    return x + 1\n")
    (tmp_path / "artifacts").mkdir()
    (tmp_path / "artifacts" / "goal_index.json").write_text(json.dumps({"goals": {}, "done": [], "dropped": {}}))

    from contextlib import contextmanager
    from core.agent import attempt_tree

    @contextmanager
    def fake_scratch(root, trace):
        yield root

    monkeypatch.setattr(attempt_tree, "scratch", fake_scratch)
    monkeypatch.setattr(attempt_tree, "promote", lambda root, croot, files, gid: {"ok": True})

    prompts = []
    replies = [
        "from core.m import add1\ndef test_a():\n    assert add1(1) == 999\n",
        "from core.m import add1\ndef test_a():\n    assert add1(1) == 2\n",
    ]

    def fake_ask(p, n=700):
        prompts.append(p)
        return replies[len(prompts) - 1]

    calls = {"n": 0}

    def fake_check(croot, goal, src, live_root=None):
        calls["n"] += 1
        if calls["n"] == 1:
            return {"ok": False, "stage": "stable", "runs": 0, "mutants": 0, "killed": 0,
                    "regressions": 0, "why": "fails on unchanged code", "tail": "AssertionError: assert 2 == 999"}
        return {"ok": True, "stage": "kept", "runs": 3, "mutants": 2, "killed": 2, "regressions": 0}

    monkeypatch.setattr(test_growth, "check", fake_check)
    goal = {"id": "grow_m_add1", "file": "core/m.py", "symbol": "add1",
            "test_file": "tests/grown/test_grown_m_add1.py", "via": "test_growth"}
    res = test_growth.attempt(tmp_path, fake_ask, goal)
    assert res["ok"] is True and len(prompts) == 2 and "assert 2 == 999" in prompts[1]


# ---------------------------------------------------------------- Pillar 4: lint_ext v2

def test_lint_ext_v2_appends_static_bug_rules(monkeypatch):
    monkeypatch.delenv("ETHER_SUPPLY_LINT_RULES", raising=False)
    monkeypatch.delenv("ETHER_SUPPLY_LINT_V2", raising=False)
    r0 = goal_supply.lint_rules()
    assert "B905" not in r0 and "B023" not in r0
    monkeypatch.setenv("ETHER_SUPPLY_LINT_V2", "1")
    r1 = goal_supply.lint_rules()
    assert all(code in r1 for code in ("B007", "B018", "B023", "B904", "B905", "F541"))


def test_host_defaults_turn_batch24_on_and_flags_are_documented():
    d = json.loads((ROOT / "config" / "host_defaults.json").read_text())["defaults"]
    flags = (ROOT / "docs" / "FLAGS.md").read_text()
    for k in ("ETHER_ROUTE_LEDGER", "ETHER_DEDUP_RETRY", "ETHER_GROW_CONTEXT",
              "ETHER_GROW_RETRY", "ETHER_SUPPLY_LINT_V2"):
        assert d.get(k) == "1" and f"| `{k}` |" in flags
    for k in ("ETHER_DEDUP_STUCK_N", "ETHER_GROW_CONTEXT_CHARS"):
        assert f"| `{k}` |" in flags
    assert (ROOT / "docs" / "BATCH24.md").is_file() and "Batch 24" in (ROOT / "docs" / "ROADMAP.md").read_text()
