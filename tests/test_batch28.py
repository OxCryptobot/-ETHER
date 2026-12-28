"""Batch 28: burst.py restore + structural gate v2, autonomous supply & capability-epoch refresh,
test_growth mutant/context fix, prompt-level failed-diff avoidance, and memory A/B boilerplate dedup."""
from __future__ import annotations

import ast
import json
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from core.agent import (  # noqa: E402
    experience,
    goal_source,
    goal_supply,
    keep_guard,
    refill,
    sampling,
    scouts,
    test_growth,
)
from gems.rose_quartz import burst  # noqa: E402


# ---------------------------------------------------------------- Pillar 1: burst.py + ETHER_STRUCT_GATE_V2

def test_burst_budget_ok_enforces_daily_limit(monkeypatch, tmp_path):
    state_file = tmp_path / "burst_state.json"
    monkeypatch.setattr(burst, "STATE", state_file)
    monkeypatch.setenv("ETHER_BURST_MAX_CALLS", "2")
    assert burst._budget_ok() is True
    assert burst._budget_ok() is True
    assert burst._budget_ok() is False
    data = json.loads(state_file.read_text(encoding="utf-8"))
    assert data["calls"] == 2


def test_burst_chat_returns_budget_exhausted_when_limit_zero(monkeypatch, tmp_path):
    state_file = tmp_path / "burst_state.json"
    monkeypatch.setattr(burst, "STATE", state_file)
    monkeypatch.setenv("ETHER_BURST_MAX_CALLS", "0")
    res = burst.chat([{"role": "user", "content": "hi"}])
    assert res["ok"] is False
    assert "budget" in res["error"].lower()


def test_struct_gate_v2_rejects_burst_historical_bugs(monkeypatch):
    def _show(rev: str) -> str:
        return subprocess.check_output(
            ["git", "show", f"{rev}:gems/rose_quartz/burst.py"], cwd=str(ROOT), text=True
        )

    orig = _show("6963d4239c")
    bad1 = _show("f6a3e64f6a")
    bad2 = _show("03704c46bd")

    monkeypatch.setenv("ETHER_STRUCT_GATE_V2", "0")
    assert keep_guard.structural(orig, bad1, rel="gems/rose_quartz/burst.py")["ok"] is True
    assert keep_guard.structural(bad1, bad2, rel="gems/rose_quartz/burst.py")["ok"] is True

    monkeypatch.setenv("ETHER_STRUCT_GATE_V2", "1")
    r1 = keep_guard.structural(orig, bad1, rel="gems/rose_quartz/burst.py")
    r2 = keep_guard.structural(bad1, bad2, rel="gems/rose_quartz/burst.py")
    assert r1["ok"] is False
    assert any("self" in r or "stateful" in r for r in r1["reasons"])
    assert r2["ok"] is False
    assert any("dummy parameter-name string literals" in r for r in r2["reasons"])


def test_struct_gate_v2_allows_legitimate_type_fix(monkeypatch):
    before = (
        "from typing import Any, Dict\n"
        "def load_cfg(path: str) -> Dict[str, Any]:\n"
        "    data: dict[str, int] = {'day': 'today', 'calls': 0}\n"
        "    return data\n"
    )
    after = (
        "from typing import Any, Dict\n"
        "def load_cfg(path: str) -> Dict[str, Any]:\n"
        "    data: Dict[str, Any] = {'day': 'today', 'calls': 0}\n"
        "    return data\n"
    )
    monkeypatch.setenv("ETHER_STRUCT_GATE_V2", "1")
    res = keep_guard.structural(before, after, rel="core/sample.py")
    assert res["ok"] is True


# ---------------------------------------------------------------- Pillar 2: autogrow + epoch refresh

def test_supply_autogrow_expands_lint_rules_only_when_enabled(monkeypatch):
    monkeypatch.delenv("ETHER_SUPPLY_LINT_RULES", raising=False)
    monkeypatch.setenv("ETHER_SUPPLY_LINT_V2", "1")
    monkeypatch.setenv("ETHER_SUPPLY_AUTOGROW", "0")
    r0 = goal_supply.lint_rules()
    assert "SIM103" not in r0 and "PIE810" not in r0

    monkeypatch.setenv("ETHER_SUPPLY_AUTOGROW", "1")
    r1 = goal_supply.lint_rules()
    assert "SIM103" in r1 and "PIE810" in r1 and "C420" in r1


def test_scouts_starvation_bypass_respects_flag_and_min_cooldown(monkeypatch, tmp_path):
    now = 1_800_000_000.0
    # Seed index with 0 selectable and scout_ts 400s ago with dry=3 (normal backoff 600*8=4800s)
    from datetime import datetime, timezone

    data = goal_source.load_index(tmp_path)
    data["scout_ts"] = datetime.fromtimestamp(now - 400.0, timezone.utc).isoformat()
    data["scout_dry"] = 3
    goal_source.save_index(tmp_path, data)

    monkeypatch.setenv("ETHER_SCOUT_BACKOFF", "1")
    monkeypatch.setenv("ETHER_SCOUT_EVERY_S", "600")
    monkeypatch.setenv("ETHER_SUPPLY_AUTOGROW", "0")
    res0 = scouts.refill(tmp_path, now=now)
    assert res0["ran"] is False and res0["why"] == "cooldown"

    monkeypatch.setenv("ETHER_SUPPLY_AUTOGROW", "1")
    monkeypatch.setenv("ETHER_SCOUT_STARVE_COOLDOWN_S", "300")
    monkeypatch.setattr(goal_source, "scan", lambda root, n_files=16: {"files": 0, "failing": 0, "added": 0, "goals": 0, "secs": 0.0})
    monkeypatch.setattr(goal_source, "lint_goals", lambda root, rules=None: [])
    res1 = scouts.refill(tmp_path, now=now)
    assert res1["ran"] is True


def test_epoch_refresh_reopens_bounded_old_epoch_goals_once(monkeypatch, tmp_path):
    f = tmp_path / "core" / "mod.py"
    f.parent.mkdir(parents=True)
    f.write_text("def fn(x):\n    return x\n", encoding="utf-8")

    data = goal_source.load_index(tmp_path)
    data.setdefault("tries", {})
    data.setdefault("rounds", {})
    for idx in range(5):
        gid = f"lint_SIM103_mod_fn_{idx}"
        data["goals"][gid] = {"id": gid, "kind": "lint", "via": "lint", "file": "core/mod.py", "symbol": "fn"}
        data["tries"][gid] = goal_source.MAX_TRIES
        data["rounds"][gid] = 2
        data["exhausted_epoch"] = {**data.get("exhausted_epoch", {}), gid: 27}
    # Add a retired/non-lint goal that must NOT be reopened
    data["goals"]["sbfl_mod_fn"] = {"id": "sbfl_mod_fn", "kind": "fix_test", "via": "sbfl", "file": "core/mod.py", "symbol": "fn"}
    data["tries"]["sbfl_mod_fn"] = goal_source.MAX_TRIES
    goal_source.save_index(tmp_path, data)

    monkeypatch.setenv("ETHER_QUEUE_EPOCH_REFRESH", "0")
    assert goal_source.epoch_refresh(tmp_path, limit=3) == []

    monkeypatch.setenv("ETHER_QUEUE_EPOCH_REFRESH", "1")
    monkeypatch.setenv("ETHER_CAPABILITY_EPOCH", "28")
    reopened = goal_source.epoch_refresh(tmp_path, limit=3)
    assert len(reopened) == 3
    assert "sbfl_mod_fn" not in reopened
    # Calling again in the same epoch does NOT re-reopen the same 3 goals; only the remaining 2
    reopened2 = goal_source.epoch_refresh(tmp_path, limit=3)
    assert len(reopened2) == 2
    assert set(reopened).isdisjoint(set(reopened2))
    # Third call in the same epoch reopens 0 (zero infinite thrashing)
    assert goal_source.epoch_refresh(tmp_path, limit=3) == []


def test_refill_keep_floor_invokes_epoch_refresh_when_starved(monkeypatch, tmp_path):
    f = tmp_path / "core" / "mod.py"
    f.parent.mkdir(parents=True)
    f.write_text("def fn(x):\n    return x\n", encoding="utf-8")
    data = goal_source.load_index(tmp_path)
    data.setdefault("tries", {})
    data.setdefault("rounds", {})
    data["goals"]["lint_PIE810_mod_fn"] = {"id": "lint_PIE810_mod_fn", "kind": "lint", "via": "lint", "file": "core/mod.py", "symbol": "fn"}
    data["tries"]["lint_PIE810_mod_fn"] = goal_source.MAX_TRIES
    data["rounds"]["lint_PIE810_mod_fn"] = 2
    goal_source.save_index(tmp_path, data)

    monkeypatch.setenv("ETHER_GOAL_SUPPLY", "0")
    monkeypatch.setenv("ETHER_QUEUE_FLOOR", "1")
    monkeypatch.setenv("ETHER_QUEUE_EPOCH_REFRESH", "1")
    monkeypatch.setenv("ETHER_CAPABILITY_EPOCH", "28")
    out = refill.keep_floor(tmp_path, now=1_800_000_000.0, sel=0)
    assert out.get("epoch_refresh") == 1
    assert out["selectable"] >= 1


# ---------------------------------------------------------------- Pillar 3: test_growth mutant & context fix

def test_grow_mutant_fix_fair_context_slicing(monkeypatch):
    src = (
        "BIG = " + repr({f"k{i}": "x" * 60 for i in range(18)}) + "\n\n"
        "SMALL = {'a': 1, 'b': 2}\n\n"
        "def pick(k: str) -> int:\n"
        "    if k in BIG:\n"
        "        return 1\n"
        "    return SMALL.get(k, 0)\n"
    )
    tree = ast.parse(src)
    fn = next(n for n in tree.body if isinstance(n, ast.FunctionDef) and n.name == "pick")

    monkeypatch.setenv("ETHER_GROW_MUTANT_FIX", "0")
    ctx0 = test_growth.referenced_context(src, tree, fn, max_chars=500)
    assert "BIG" in ctx0 and "SMALL" not in ctx0

    monkeypatch.setenv("ETHER_GROW_MUTANT_FIX", "1")
    ctx1 = test_growth.referenced_context(src, tree, fn, max_chars=500)
    assert "BIG" in ctx1 and "SMALL" in ctx1


def test_grow_mutant_fix_filters_and_sorts_candidates(monkeypatch, tmp_path):
    (tmp_path / "core").mkdir()
    (tmp_path / "tests").mkdir()
    (tmp_path / "core" / "pure.py").write_text(
        "def clamp(x: int, lo: int, hi: int) -> int:\n"
        "    if x < lo:\n"
        "        return lo\n"
        "    if x > hi:\n"
        "        return hi\n"
        "    return x\n",
        encoding="utf-8",
    )
    monkeypatch.setenv("ETHER_GROW_MUTANT_FIX", "1")
    cands = test_growth.candidates(tmp_path)
    assert len(cands) == 1
    assert cands[0]["symbol"] == "clamp"
    assert cands[0]["compiled_mutants"] >= 2


# ---------------------------------------------------------------- Pillar 4 & 5: failed-diff avoidance + avoid dedup

def test_dup_avoid_diff_block_respects_budget_and_dedups(monkeypatch):
    monkeypatch.setenv("ETHER_DUP_AVOID_DIFF", "1")
    monkeypatch.setenv("ETHER_DUP_AVOID_CHARS", "260")
    d = sampling.compact_diff("def f(x):\n    return x + 1\n", "def f(x):\n    return x + 2\n")
    assert "-return x + 1" in d and "+return x + 2" in d

    rows = [
        {"goal": "g1", "kind": "fail", "note": "tests failed", "failed_diff": d},
        {"goal": "g1", "kind": "fail", "note": "structure blocked", "failed_diff": "-return x + 1 | +return 0"},
    ]
    blk = sampling.failed_diff_block(rows, "g1")
    assert blk.startswith("PREVIOUS FAILED ATTEMPTS (DO NOT REPEAT):")
    assert len(blk) <= 260
    assert "structure blocked" in blk and "tests failed" in blk

    # Pillar 5: generic boilerplate avoid lines skipped when concrete failed_diff is present
    av = experience.avoid({"id": "g1"}, rows)
    assert not any("earlier fix did not make the test pass" in r for r in av)
    assert any("deleted or stubbed" in r for r in av)


def test_batch28_flags_documented_and_pending_medic_hb_cleaned():
    flags_md = (ROOT / "docs" / "FLAGS.md").read_text(encoding="utf-8")
    defaults = json.loads((ROOT / "config" / "host_defaults.json").read_text(encoding="utf-8"))["defaults"]
    for flag in (
        "ETHER_STRUCT_GATE_V2",
        "ETHER_SUPPLY_AUTOGROW",
        "ETHER_QUEUE_EPOCH_REFRESH",
        "ETHER_CAPABILITY_EPOCH",
        "ETHER_GROW_MUTANT_FIX",
        "ETHER_DUP_AVOID_DIFF",
    ):
        assert flag in flags_md, flag
        assert flag in defaults, flag
    pending = list((ROOT / "artifacts" / "jobs" / "pending").glob("medic_hb_*.json"))
    assert pending == []
