"""Batch 26 tests: safe dynamic baseline caching, coordinated 2-file type_check edits,
error-code-matched memory sharpening, and 7-day Batch 24-26 learn_stats v2 telemetry."""
from __future__ import annotations

from datetime import datetime, timezone
from pathlib import Path
import json
import os

ROOT = Path(__file__).resolve().parents[1]


def test_dynamic_baseline_cache_safe_and_invalidates_on_change(tmp_path, monkeypatch):
    from core.agent import gate_stages, impact

    (tmp_path / "scripts").mkdir()
    (tmp_path / "tests").mkdir()
    (tmp_path / "scripts" / "tool.py").write_text("X = 1\n", encoding="utf-8")
    # Dynamic script-run test (marked uncertain because of importlib/subprocess)
    (tmp_path / "tests" / "test_dyn.py").write_text(
        "import importlib\n"
        "def test_it(name):\n"
        "    importlib.import_module(name)\n"
        "    p = 'scripts/tool.py'\n"
        "    assert p\n",
        encoding="utf-8",
    )
    # Network test must STAY uncacheable even when ETHER_BASELINE_DYNAMIC_CACHE=1
    (tmp_path / "tests" / "test_net.py").write_text(
        "import importlib, urllib.request\n"
        "def test_net(name):\n"
        "    importlib.import_module(name)\n"
        "    assert 'http://localhost'\n",
        encoding="utf-8",
    )
    g = impact.graph(tmp_path)
    assert "tests/test_dyn.py" in g["uncertain"]
    assert "tests/test_net.py" in g["uncertain"]

    monkeypatch.setenv("ETHER_BASELINE_FILE_CACHE", "1")
    monkeypatch.setenv("ETHER_BASELINE_DYNAMIC_CACHE", "0")
    assert gate_stages.file_key(tmp_path, g, "tests/test_dyn.py", "gh") == ""

    monkeypatch.setenv("ETHER_BASELINE_DYNAMIC_CACHE", "1")
    k1 = gate_stages.file_key(tmp_path, g, "tests/test_dyn.py", "gh")
    assert k1 != ""
    assert gate_stages.file_key(tmp_path, g, "tests/test_net.py", "gh") == ""

    # Modifying referenced script MUST immediately invalidate the cache key (0 false hits!)
    (tmp_path / "scripts" / "tool.py").write_text("X = 222\n", encoding="utf-8")
    k2 = gate_stages.file_key(tmp_path, g, "tests/test_dyn.py", "gh")
    assert k2 != k1


def test_cross_file_type_callee_extract_and_atomic_apply(tmp_path, monkeypatch):
    from core.agent import cross_file_type as cft

    (tmp_path / "core").mkdir()
    (tmp_path / "core" / "helper.py").write_text(
        "def greet(x: int) -> str:\n    return str(x)\n",
        encoding="utf-8",
    )
    (tmp_path / "core" / "caller.py").write_text(
        "from core.helper import greet\n\n"
        "def run(v: str) -> str:\n    return greet(v)\n",
        encoding="utf-8",
    )
    goal = {
        "id": "type_arg_type_caller_run",
        "kind": "lint",
        "checker": "mypy",
        "rule": "mypy:arg-type",
        "file": "core/caller.py",
        "symbol": "run",
        "error": 'Argument 1 to "greet" has incompatible type "str"; expected "int"',
    }
    sec = cft.callee_target(tmp_path, goal)
    assert sec == {"file": "core/helper.py", "symbol": "greet"}
    assert "Optional 2-file edit" in cft.prompt_hint(goal, sec)

    # Backward-compatible single-file reply
    single = cft.extract_two("def run(v: str) -> str:\n    return greet(int(v))\n", goal, sec)
    assert len(single) == 1 and single[0]["file"] == "core/caller.py"

    # Coordinated 2-file reply
    two_reply = (
        "# FILE: core/caller.py\n"
        "def run(v: str) -> str:\n    return greet(v.strip())\n\n"
        "# FILE: core/helper.py\n"
        "def greet(x: str) -> str:\n    return str(x)\n"
    )
    two = cft.extract_two(two_reply, goal, sec)
    assert len(two) == 2
    res = cft.apply_two(tmp_path, two)
    assert res["ok"] and set(res["files"]) == {"core/caller.py", "core/helper.py"}
    assert "x: str" in (tmp_path / "core" / "helper.py").read_text(encoding="utf-8")

    # Atomic rollback if second edit fails (syntax error)
    orig_caller = (tmp_path / "core" / "caller.py").read_text(encoding="utf-8")
    bad = [
        {"file": "core/caller.py", "symbol": "run", "function": "def run(v: str) -> str:\n    return 'ok'\n"},
        {"file": "core/helper.py", "symbol": "greet", "function": "def greet(x: str -> str:\n    pass\n"},
    ]
    r_bad = cft.apply_two(tmp_path, bad)
    assert not r_bad["ok"]
    assert (tmp_path / "core" / "caller.py").read_text(encoding="utf-8") == orig_caller


def test_memory_sharpen_boosts_exact_error_code_and_dedups_avoid(monkeypatch):
    from core.agent import experience

    goal = {
        "id": "type_arg_type_foo",
        "kind": "lint",
        "via": "type_check",
        "rule": "mypy:arg-type",
        "file": "core/a.py",
        "symbol": "foo",
        "error": "incompatible type str expected int",
    }
    r_match = {
        "id": "type_arg_type_bar",
        "kind": "lint",
        "via": "type_check",
        "rule": "mypy:arg-type",
        "file": "core/b.py",
        "tokens": ["incompatible", "type", "str", "expected", "int"],
        "diff": "-x\n+int(x)",
    }
    r_other = {
        "id": "type_attr_defined_bar",
        "kind": "lint",
        "via": "type_check",
        "rule": "mypy:attr-defined",
        "file": "core/b.py",
        "tokens": ["incompatible", "type", "str", "expected", "int"],
        "diff": "-x.a\n+getattr(x, 'a')",
    }
    df = {"incompatible": 1, "type": 1, "str": 1, "expected": 1, "int": 1}
    monkeypatch.setenv("ETHER_MEMORY_SHARPEN", "0")
    assert experience.score(goal, r_match, df, 10) == experience.score(goal, r_other, df, 10)

    monkeypatch.setenv("ETHER_MEMORY_SHARPEN", "1")
    s_match = experience.score(goal, r_match, df, 10)
    s_other = experience.score(goal, r_other, df, 10)
    assert s_match > s_other + 0.2
    assert experience.error_code_of({"id": "type_arg_type_xyz"}) == "arg-type"
    assert experience.error_code_of({"id": "lint_B905_xyz"}) == "b905"

    # Deduplicate redundant repeat/unchanged avoid-rules
    trajs = [
        {"goal": "type_arg_type_foo", "kind": "fail", "note": "duplicate reply"},
        {"goal": "type_arg_type_foo", "kind": "fail", "note": "no edit: no change"},
        {"goal": "type_arg_type_foo", "kind": "fail", "note": "regression"},
    ]
    rules = experience.avoid(goal, trajs)
    assert len(rules) == 2


def test_learn_stats_v2_window_fields(tmp_path, monkeypatch):
    from core.agent import learn_stats

    now = datetime.now(timezone.utc).isoformat()
    rows = [
        {"ts": now, "kind": "fail", "goal_kind": "lint", "dup": True, "pregate_repair": True},
        {"ts": now, "kind": "pass", "goal_kind": "lint", "dup": False, "pregate_repair": True, "tests_ok": True, "regressions": 0},
        {"ts": now, "kind": "pass", "goal_kind": "grow_test", "dup": False, "grow_retried": True, "tests_ok": True, "regressions": 0},
    ]
    monkeypatch.setenv("ETHER_LEARN_STATS_V2", "1")
    v2 = learn_stats.v2_window(tmp_path, rows)
    assert v2["dup_share_7d"] == {"n": 3, "dups": 1, "rate": 0.3333}
    assert v2["pregate_repair_7d"] == {"triggered": 2, "kept": 1}
    assert v2["test_growth_7d"] == {"attempts": 1, "kept": 1, "retried": 1}
    assert isinstance(v2["spec_drift_blocked"], int)


def test_batch26_flags_documented_and_host_enabled():
    flags = (ROOT / "docs" / "FLAGS.md").read_text(encoding="utf-8")
    defaults = json.loads((ROOT / "config" / "host_defaults.json").read_text(encoding="utf-8"))["defaults"]
    for name in (
        "ETHER_BASELINE_DYNAMIC_CACHE",
        "ETHER_CROSS_FILE_TYPE_FIX",
        "ETHER_MEMORY_SHARPEN",
        "ETHER_LEARN_STATS_V2",
    ):
        assert name in flags, f"{name} missing from docs/FLAGS.md"
        assert defaults.get(name) == "1", f"{name} not enabled in config/host_defaults.json"
        assert os.getenv(name, "0") == "0"
