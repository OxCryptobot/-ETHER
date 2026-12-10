"""Batch 21: test-growth goals, type goals, impact selection + core-stage reuse, supply / prune visibility."""
from __future__ import annotations

import json
import subprocess
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
CLAMP = ("def clamp_low(x, lo):\n    if x < lo:\n        return lo\n    return x\n\n\n"
         "def _helper(a):\n    return a\n")
GOOD = ("from pkg.a import clamp_low\n\n\ndef test_clamp_low_values():\n    assert clamp_low(1, 5) == 5\n"
        "    assert clamp_low(9, 5) == 9\n    assert clamp_low(5, 5) == 5\n")
WEAK = ("from pkg.a import clamp_low\n\n\ndef test_clamp_low_type():\n    assert isinstance(clamp_low(9, 5), int)\n")
WRONG = ("from pkg.a import clamp_low\n\n\ndef test_clamp_low_wrong():\n    assert clamp_low(1, 5) == 1\n")


@pytest.fixture(autouse=True)
def _env(monkeypatch):
    for k in ("ETHER_TEST_GROWTH", "ETHER_GROW_RUNS", "ETHER_GROW_MUTANTS", "ETHER_GROW_MAX_OPEN", "ETHER_GROW_MAX_NEW",
              "ETHER_GROW_MIN_KILL", "ETHER_GROW_ALL_MUTANTS", "ETHER_TYPE_GOALS", "ETHER_TYPE_CODES", "ETHER_IMPACT",
              "ETHER_IMPACT_MAX_FILES", "ETHER_IMPACT_FILL", "ETHER_GATE_REUSE", "ETHER_ATTEMPT_WORKTREE",
              "ETHER_GOAL_SUPPLY"):
        monkeypatch.delenv(k, raising=False)
    from core.agent import impact

    impact._CACHE.clear()
    impact.LAST.clear()


def _repo(tmp_path: Path, files=None) -> Path:
    files = files or {"pkg/__init__.py": "", "pkg/a.py": CLAMP,
                      "tests/test_other.py": "def test_other():\n    assert 1 + 1 == 2\n"}
    for rel, text in files.items():
        p = tmp_path / rel
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(text, encoding="utf-8")
    (tmp_path / "artifacts").mkdir(exist_ok=True)
    return tmp_path


def _goal(root):
    from core.agent import test_growth as tg

    return {"id": "grow_a_clamp_low", "kind": "grow_test", "via": "test_growth", "file": "pkg/a.py",
            "symbol": "clamp_low", "test_file": tg.test_path("pkg/a.py", "clamp_low")}


# ------------------------------------------------------------------ 1. test growth

def test_candidates_and_mutants(tmp_path):
    from core.agent import test_growth as tg

    root = _repo(tmp_path, {"core/__init__.py": "", "core/m.py": CLAMP, "core/io.py":
                            "def load(p):\n    if p:\n        return open(p).read()\n    return ''\n",
                            "tests/test_x.py": "def test_x():\n    assert True\n"})
    c = tg.candidates(root)
    assert [g["symbol"] for g in c] == ["clamp_low"]  # _helper is private, load does I/O
    muts = tg.mutants(CLAMP, "clamp_low")
    assert 2 <= len(muts) <= tg.max_mutants()
    assert all(m["text"] != CLAMP and compile(m["text"], "m", "exec") for m in muts)
    assert {"cmp", "ret"} <= {m["op"] for m in muts}
    (root / "tests/test_y.py").write_text("from core.m import clamp_low\n")
    assert tg.candidates(root) == []  # referenced by a test: no longer a candidate (dedupe)


def test_static_check_rejects_trivial_tests():
    from core.agent import test_growth as tg

    g = {"file": "pkg/a.py", "symbol": "clamp_low"}
    assert tg.static_check(GOOD, g) == ""
    assert "forbidden" in tg.static_check(GOOD + "\n\ndef test_t():\n    assert True\n", g)
    assert "does not import" in tg.static_check("def test_a():\n    assert 1 == 2 - 1\n", g)
    assert "never calls" in tg.static_check("from pkg.a import clamp_low\n\n\ndef test_a():\n    assert 2 == 2\n", g)
    assert "forbidden" in tg.static_check(GOOD.replace("    assert clamp_low(5, 5) == 5\n",
                                                       "    try:\n        clamp_low(1, 2)\n    except Exception:\n"
                                                       "        pass\n"), g)
    assert "forbidden" in tg.static_check("from unittest import mock\n" + GOOD, g)
    assert tg.extract_test("Here:\n" + chr(96) * 3 + "python\n" + GOOD + chr(96) * 3 + "\nDone") == GOOD


def test_gate_keeps_a_real_test_and_rejects_weak_wrong_and_existing(tmp_path, monkeypatch):
    from core.agent import test_growth as tg

    root = _repo(tmp_path)
    g = _goal(root)
    v = tg.check(root, g, GOOD)
    assert v["ok"] and v["runs"] == 3 and v["killed"] >= v["need"] and v["regressions"] == 0, v
    assert (root / "pkg/a.py").read_text() == CLAMP  # target restored after the mutants
    (root / g["test_file"]).unlink()
    v = tg.check(root, g, WEAK)
    assert not v["ok"] and v["stage"] == "mutation" and "kills" in v["why"], v
    assert not (root / g["test_file"]).exists()
    v = tg.check(root, g, WRONG)
    assert not v["ok"] and v["stage"] == "stable" and v["why"] == "fails on unchanged code"
    (root / g["test_file"]).parent.mkdir(parents=True, exist_ok=True)
    (root / g["test_file"]).write_text(GOOD)
    assert "exists" in tg.check(root, g, GOOD)["why"]
    assert (root / "pkg/a.py").read_text() == CLAMP


def test_attempt_with_a_mock_model_and_outcome_row(tmp_path, monkeypatch):
    from core.agent import goal_source as gs
    from core.agent import test_growth as tg
    from core.agent.outcome import choose, real_kind, record, summary_doc, trajectories

    root = _repo(tmp_path)
    g = _goal(root)
    data = gs.load_index(root)
    data["goals"][g["id"]] = g
    gs.save_index(root, data)
    pick = choose(root, goal=g)
    assert real_kind(g) == "grow_test" and pick.kind == "grow_test"
    res = tg.attempt(root, lambda p, n=700: chr(96) * 3 + "python\n" + GOOD + chr(96) * 3, g, pick)
    assert res["ok"] and res["tests_ok"] and "kills" in res["note"], res
    assert (root / g["test_file"]).read_text() == GOOD
    row = record(root, pick, res)
    assert row["goal_kind"] == "grow_test" and row["kind"] == "pass" and row["grow_stage"] == "kept"
    assert row["grow_killed"] >= 1 and trajectories(root)[-1]["via"] == "test_growth"
    doc = summary_doc(root)
    assert doc["test_growth"]["kept"] == 1 and doc["test_growth"]["n"] == 1
    assert gs.route_of(g) == "test_growth"


def test_grow_supply_caps(tmp_path, monkeypatch):
    from core.agent import test_growth as tg

    pos = "\n\ndef pos(x):\n    y = x * 2\n    return y > 0\n"
    root = _repo(tmp_path, {"core/__init__.py": "", "core/m.py": CLAMP + pos})
    assert tg.supply(root, {"goals": {}}) == []  # off
    monkeypatch.setenv("ETHER_TEST_GROWTH", "1")
    assert len(tg.supply(root, {"goals": {}})) == 2
    monkeypatch.setenv("ETHER_GROW_MAX_OPEN", "1")
    assert len(tg.supply(root, {"goals": {}})) == 1
    assert tg.supply(root, {"goals": {"x": {"id": "x", "kind": "grow_test"}}}) == []


# ------------------------------------------------------------------ 2. type goals

MYPY_OUT = ("core/m.py:3: error: Unsupported operand types for + (\"None\" and \"int\")  [operator]\n"
            "core/m.py:4: error: Missing type arguments for generic type \"list\"  [type-arg]\n"
            "core/m.py:5: error: Module has no attribute \"STARTUPINFO\"  [attr-defined]\n"
            "core/m.py:6: error: Module \"core.x\" does not explicitly export attribute \"y\"  [attr-defined]\n"
            "core/m.py:1: error: Name \"List\" is not defined  [name-defined]\n")
TYPED = "x = 1\n\ndef f(a):\n    b = None\n    return b + 1\n\n\n"


def _fake_mypy(monkeypatch, out):
    from core.agent import type_goals as ty

    monkeypatch.setattr(ty, "available", lambda: True)
    monkeypatch.setattr(ty.subprocess, "run", lambda *a, **k: subprocess.CompletedProcess(a, 1, out, ""))


def test_type_goals_real_codes_only_and_clear(tmp_path, monkeypatch):
    from core.agent import goal_source as gs
    from core.agent import type_goals as ty

    root = _repo(tmp_path, {"core/__init__.py": "", "core/m.py": TYPED})
    _fake_mypy(monkeypatch, MYPY_OUT)
    gl = ty.goals(root)
    assert [g["rule"] for g in gl] == ["mypy:operator"]  # type-arg, platform attr, re-export, module level: no
    g = gl[0]
    assert g["kind"] == "lint" and g["checker"] == "mypy" and g["symbol"] == "f" and g["via"] == "type_check"
    assert not gs.lint_clear(root, g)  # still reported
    _fake_mypy(monkeypatch, "")
    assert gs.lint_clear(root, g)
    (root / "core/m.py").write_text(TYPED.replace("return b + 1", "return b + 1  # type: ignore"))
    assert not ty.clear(root, g)  # silenced, not fixed
    monkeypatch.setattr(ty, "available", lambda: False)
    assert ty.goals(root) == [] and not ty.clear(root, g)


def test_supply_round_robin_and_visibility(tmp_path, monkeypatch):
    from core.agent import goal_source as gs
    from core.agent import goal_supply
    from core.agent.outcome import summary_doc

    root = _repo(tmp_path)
    monkeypatch.setenv("ETHER_GOAL_SUPPLY", "1")
    monkeypatch.setenv("ETHER_SUPPLY_MAX_NEW", "4")
    fake = lambda name, n: [{"id": f"{name}{i}", "kind": "lint", "file": "pkg/a.py", "symbol": "clamp_low"}  # noqa: E731
                            for i in range(n)]
    monkeypatch.setattr(goal_supply, "variants", lambda r, d: fake("v", 1))
    monkeypatch.setattr(goal_supply, "lint_ext", lambda r: [])
    monkeypatch.setattr(goal_supply, "type_goals_fit", lambda r: fake("t", 9))
    monkeypatch.setattr(goal_supply, "grow_goals", lambda r, d: fake("g", 3))
    row = goal_supply.generate(root, force=True)
    assert row["by_source"] == {"variant": 1, "type": 2, "grow": 1} or row["by_source"] == {"variant": 1, "type": 1,
                                                                                           "grow": 2}
    doc = summary_doc(root)
    assert doc["supply"]["total"] == 4 and doc["supply"]["last"]["added"] == 4
    assert sum(doc["supply"]["open_by_source"].values()) == 4
    data = gs.load_index(root)
    data["prune_last"], data["prune_ts"], data["pruned_total"] = {"nodes": 3, "secs": 9.5}, "t", 2
    gs.save_index(root, data)
    p = summary_doc(root)["prune"]
    assert p == {"total": 2, "last_ts": "t", "last": {"nodes": 3, "secs": 9.5}}


# ------------------------------------------------------------------ 3. impact selection + reuse

IMPACT_REPO = {
    "core/__init__.py": "", "core/a.py": "def fa():\n    return 1\n",
    "core/b.py": "from core.a import fa\n\n\ndef fb():\n    return fa()\n",
    "core/sub/__init__.py": "", "core/sub/c.py": "from ..b import fb\n",
    "core/dyn.py": "import importlib\n\n\ndef load():\n    return importlib.import_module('core.a')\n",
    "tests/conftest.py": "",
    "tests/test_a.py": "from core.a import fa\n\n\ndef test_a():\n    assert fa() == 1\n",
    "tests/test_c.py": "from core.sub.c import fb\n\n\ndef test_c():\n    assert fb() == 1\n",
    "tests/test_dyn.py": "from core.dyn import load\n\n\ndef test_d():\n    assert load()\n",
    "tests/test_text.py": "from pathlib import Path\n\n\ndef test_t():\n    assert Path('core/a.py').name\n",
    "tests/test_scan.py": "from pathlib import Path\n\n\ndef test_s():\n    assert list(Path('core').rglob('*.py'))\n",
    "tests/test_far.py": "def test_far():\n    assert 2 == 2\n",
}


def test_impact_complete_set(tmp_path):
    from core.agent import impact

    root = _repo(tmp_path, IMPACT_REPO)
    imp = impact.impact(root, "core/a.py")
    assert imp["complete"]
    assert set(imp["tests"]) == {"tests/test_a.py", "tests/test_c.py", "tests/test_dyn.py", "tests/test_text.py"}
    assert imp["uncertain"] == ["tests/test_scan.py"]  # scans the tree: always included
    assert "tests/test_far.py" not in imp["all"]
    assert imp["order"][0] == "tests/test_a.py"
    assert not impact.impact(root, "tests/conftest.py")["complete"]
    assert not impact.impact(root, "core/missing.py")["complete"]


def test_select_modes(tmp_path, monkeypatch):
    from core.agent import impact

    root = _repo(tmp_path, IMPACT_REPO)
    goal = {"file": "core/a.py", "test_file": "tests/test_a.py"}
    guard = ["tests/test_a.py", "tests/test_far.py"]
    assert impact.select(root, goal, guard) == guard and not impact.LAST  # off
    monkeypatch.setenv("ETHER_IMPACT", "shadow")
    assert impact.select(root, goal, guard) == guard and impact.LAST["missed_by_guard"] == 4
    monkeypatch.setenv("ETHER_IMPACT", "on")
    sel = impact.select(root, goal, guard)
    assert sel[0] == "tests/test_a.py" and "tests/test_far.py" not in sel and len(sel) == 5
    assert impact.LAST["used"] == "complete" and impact.LAST["complete"]
    monkeypatch.setenv("ETHER_IMPACT_MAX_FILES", "2")
    sel = impact.select(root, goal, guard)
    assert impact.LAST["used"] == "capped" and sel == ["tests/test_a.py", "tests/test_text.py"]  # far replaced
    monkeypatch.setenv("ETHER_IMPACT_FILL", "0")
    assert impact.select(root, goal, guard) == ["tests/test_a.py"]
    assert impact.select(root, {"file": "tests/conftest.py"}, guard) == guard  # uncertain -> old guard


def test_gate_reuses_the_core_run(tmp_path, monkeypatch):
    from core.agent import goal_source as gs

    calls = []

    def fake(root, args, timeout=None, aborts=0, **k):
        calls.append(list(args))
        return {"status": {f"{a}::t": "pass" for a in args}, "fail": {}, "secs": 1.0}

    monkeypatch.setattr(gs, "run_pytest", fake)
    monkeypatch.setattr(gs, "siblings", lambda r, g: [])
    goal = {"id": "g", "kind": "fix_test", "file": "core/a.py", "nodeid": "tests/test_a.py::t",
            "test_file": "tests/test_a.py"}
    trace = {"_core_res": {"files": ["tests/test_a.py"], "status": {"tests/test_a.py::t": "pass"}, "fail": {},
                           "tamper": []}}
    from core.agent import gate_stages

    monkeypatch.setattr(gate_stages, "prestage", lambda *a, **k: None)
    base = {"tests/test_a.py::t": "pass", "tests/test_b.py::t": "pass"}
    v = gs.gate(tmp_path, goal, base, ["tests/test_a.py", "tests/test_b.py"], trace=trace)
    assert v["ok"] and calls == [["tests/test_b.py"]] and trace["gate_reused"] == 1
    calls.clear()
    v = gs.gate(tmp_path, goal, base, ["tests/test_a.py", "tests/test_b.py"], trace={})
    assert v["ok"] and calls == [["tests/test_a.py", "tests/test_b.py"]]


def test_prestage_stashes_core_only_when_reuse_on(monkeypatch):
    from core.agent import gate_stages
    from core.agent import goal_source as gs

    monkeypatch.setattr(gs, "siblings", lambda r, g: [])
    monkeypatch.setattr(gate_stages, "core_files", lambda r, g, s: ["tests/test_a.py"])
    monkeypatch.setattr(gs, "run_pytest", lambda *a, **k: {"status": {"tests/test_a.py::t": "pass"}, "fail": {},
                                                          "secs": 1.0})
    goal = {"id": "g", "kind": "fix_test", "file": "core/a.py", "nodeid": "tests/test_a.py::t"}
    args = (ROOT, goal, {"tests/test_a.py::t": "pass"}, ["tests/test_a.py", "tests/test_b.py"])
    tr: dict = {}
    assert gate_stages.prestage(*args, trace=tr, target_done=True) is None and "_core_res" not in tr
    monkeypatch.setenv("ETHER_GATE_REUSE", "1")
    tr = {}
    assert gate_stages.prestage(*args, trace=tr, target_done=True) is None and tr["_core_res"]["files"] == [
        "tests/test_a.py"]


# ------------------------------------------------------------------ defaults, docs, replay

def test_host_defaults_and_docs():
    d = json.loads((ROOT / "config/host_defaults.json").read_text())["defaults"]
    assert d["ETHER_TEST_GROWTH"] == "1" and d["ETHER_TYPE_GOALS"] == "1"
    assert d["ETHER_IMPACT"] == "on" and d["ETHER_GATE_REUSE"] == "1"
    flags = (ROOT / "docs/FLAGS.md").read_text()
    for f in ("ETHER_TEST_GROWTH", "ETHER_GROW_RUNS", "ETHER_GROW_MUTANTS", "ETHER_GROW_MIN_KILL",
              "ETHER_GROW_MAX_OPEN", "ETHER_GROW_MAX_NEW", "ETHER_GROW_ALL_MUTANTS", "ETHER_GROW_REPLY",
              "ETHER_TYPE_GOALS", "ETHER_TYPE_CODES",
              "ETHER_MYPY_CACHE", "ETHER_IMPACT", "ETHER_IMPACT_MAX_FILES", "ETHER_IMPACT_FILL", "ETHER_GATE_REUSE"):
        assert f"| \x60{f}\x60 |" in flags, f
    assert (ROOT / "docs/BATCH21.md").is_file() and "| 21 |" in (ROOT / "docs/ROADMAP.md").read_text()


def test_repo_impact_graph_is_sound_on_collection_sample():
    """Recorded by scripts/batch21_replay.py --validate: 30 modules broken at import, 0 failing files outside
    their impact-complete sets."""
    rec = json.loads((ROOT / "tests/fixtures/batch21/replay.json").read_text())
    assert rec["validate"]["collection_modules"] == 30 and rec["validate"]["collection_misses"] == []
    assert rec["validate"]["runtime_probe_failures"] == []
    from core.agent import impact

    g = impact.graph(ROOT)
    assert len(g["uncertain"]) < len(g["tests"]) // 4
