"""Batch 32 tests: yield-weighted dynamic route budget, grounded model-test exemplars + surgical repair,
auto-blocking live repair ledger + sequential early-stopping strategy lab, AST mypy micro-hints + type sanity,
epoch 32, clean pending jobs. Tmp repos / mocks only."""
from __future__ import annotations

import json
import subprocess
from pathlib import Path

from core.agent import attribution, lint_hints, repair_ledger, route_share, strategy_lab, test_growth


def _git(cwd: Path, *args: str) -> str:
    return subprocess.run(["git", *args], cwd=str(cwd), check=True, capture_output=True, text=True).stdout


def test_batch32_flags_default_off_and_enabled_in_host_defaults(monkeypatch):
    b32_flags = (
        "ETHER_ROUTE_YIELD_BUDGET",
        "ETHER_GROW_MODEL_EXEMPLARS",
        "ETHER_REPAIR_AUTO_BLOCK",
        "ETHER_LAB_SEQUENTIAL",
        "ETHER_TYPE_MICRO_HINTS",
    )
    for f in b32_flags:
        monkeypatch.delenv(f, raising=False)
    assert not route_share.yield_budget_enabled()
    assert not test_growth.model_exemplars_on()
    assert not repair_ledger.auto_block_enabled()
    assert not strategy_lab.sequential_enabled()
    assert not lint_hints.type_micro_enabled()

    hd = json.loads(Path("config/host_defaults.json").read_text(encoding="utf-8"))["defaults"]
    for f in b32_flags:
        assert hd.get(f) == "1", f"missing or off in host_defaults.json: {f}"
        assert f in attribution.TRACKED_FLAGS, f"missing in attribution.TRACKED_FLAGS: {f}"
    assert int(hd["ETHER_CAPABILITY_EPOCH"]) >= 32

    flags_doc = Path("docs/FLAGS.md").read_text(encoding="utf-8")
    for f in b32_flags:
        assert f in flags_doc, f"missing from docs/FLAGS.md: {f}"


def test_yield_weighted_route_budget_caps_low_yield_and_subtracts_harmful(monkeypatch):
    rows = []
    # type_check: 60 attempts, 2 raw keeps (1 of which is harmful -> 1 verified keep = 1.67%)
    for i in range(60):
        k = i in (10, 20)
        rows.append({"via": "type_check", "goal": f"type_g_{i}", "kind": "pass" if k else "fail",
                     "tests_ok": k, "regressions": 0, "secs": 40.0})
    # lint: 40 attempts, 4 verified keeps (10%)
    for i in range(40):
        k = i < 4
        rows.append({"via": "lint", "goal": f"lint_g_{i}", "kind": "pass" if k else "fail",
                     "tests_ok": k, "regressions": 0, "secs": 35.0})
    # test_growth: 20 attempts, 5 verified keeps (25%)
    for i in range(20):
        k = i < 5
        rows.append({"via": "test_growth", "goal": f"grow_g_{i}", "kind": "pass" if k else "fail",
                     "tests_ok": k, "regressions": 0, "secs": 50.0})

    harm = {"type_g_10"}
    monkeypatch.setenv("ETHER_ROUTE_YIELD_BUDGET", "0")
    off = route_share.allocate(rows, routes=["type_check", "lint", "test_growth"], harmful_ids=harm)
    assert off["type_check"]["kept"] == 2
    assert off["type_check"]["harmful"] == 0

    monkeypatch.setenv("ETHER_ROUTE_YIELD_BUDGET", "1")
    monkeypatch.setenv("ETHER_ROUTE_LOW_YIELD_CAP", "0.20")
    on = route_share.allocate(rows, routes=["type_check", "lint", "test_growth"], harmful_ids=harm)
    assert on["type_check"]["kept"] == 1
    assert on["type_check"]["harmful"] == 1
    assert on["type_check"]["target"] <= 0.2001
    assert on["type_check"]["target"] < off["type_check"]["target"]
    assert on["lint"]["target"] + on["test_growth"]["target"] > off["lint"]["target"] + off["test_growth"]["target"]
    assert abs(sum(c["target"] for c in on.values()) - 1.0) < 0.01


def test_grow_model_exemplars_and_surgical_failure_extraction(tmp_path, monkeypatch):
    (tmp_path / "core").mkdir()
    (tmp_path / "core" / "mod.py").write_text("def add_one(x: int) -> int:\n    return x + 1\n", encoding="utf-8")
    grown = tmp_path / "tests" / "grown"
    grown.mkdir(parents=True)
    (grown / "test_grown_sample.py").write_text(
        "from core.other import double\n\n"
        "def test_double_values():\n"
        "    assert double(0) == 0\n"
        "    assert double(3) == 6\n"
        "    assert double(-2) == -4\n",
        encoding="utf-8",
    )
    goal = {"id": "grow_mod_add_one", "file": "core/mod.py", "symbol": "add_one",
            "test_file": "tests/grown/test_grown_mod_add_one.py"}

    monkeypatch.setenv("ETHER_GROW_MODEL_EXEMPLARS", "0")
    assert test_growth.select_exemplar(tmp_path, goal) == ""
    p_off = test_growth.prompt(tmp_path, goal)
    assert "Example verified pytest file" not in p_off

    monkeypatch.setenv("ETHER_GROW_MODEL_EXEMPLARS", "1")
    ex = test_growth.select_exemplar(tmp_path, goal)
    assert "def test_double_values" in ex
    p_on = test_growth.prompt(tmp_path, goal)
    assert "Example verified pytest file" in p_on

    tail = "tests/grown/t.py:4: in test_add\n>       assert add_one(1) == 3\nE       assert 2 == 3\nE        +  where 2 = add_one(1)\nFAILED tests/grown/t.py::test_add\n"
    extracted = test_growth.extract_pytest_failure(tail)
    assert "assert 2 == 3" in extracted
    assert "FAILED" in extracted


def test_repair_auto_block_purges_exemplars_on_disk(tmp_path, monkeypatch):
    _git(tmp_path, "init")
    _git(tmp_path, "config", "user.email", "t@t")
    _git(tmp_path, "config", "user.name", "t")
    (tmp_path / "core").mkdir()
    f = tmp_path / "core" / "worker.py"
    f.write_text(
        "def compute(x, y):\n"
        "    a = x + y\n"
        "    b = a * 2\n"
        "    c = b - 1\n"
        "    if c > 10:\n"
        "        return c + 5\n"
        "    return c\n",
        encoding="utf-8",
    )
    _git(tmp_path, "add", ".")
    _git(tmp_path, "commit", "-m", "init")

    # Harmful edit that empties compute() into a stub
    f.write_text("def compute(x, y):\n    return 0\n", encoding="utf-8")
    _git(tmp_path, "add", ".")
    _git(tmp_path, "commit", "-m", "ether keep: lint_SIM103_worker_compute")

    ex_path = tmp_path / "memory" / "learning" / "exemplars.json"
    ex_path.parent.mkdir(parents=True, exist_ok=True)
    ex_path.write_text(json.dumps([
        {"id": "lint_SIM103_worker_compute", "file": "core/worker.py", "symbol": "compute", "kept": True, "diff": "-a\n+b"},
        {"id": "lint_UP006_other_fn", "file": "core/other.py", "symbol": "fn", "kept": True, "diff": "-x\n+y"},
    ]), encoding="utf-8")

    monkeypatch.setenv("ETHER_REPAIR_LEDGER", "1")
    monkeypatch.setenv("ETHER_REPAIR_AUTO_BLOCK", "1")
    res = repair_ledger.reaudit(tmp_path, k=5)
    assert res["ran"] is True
    assert "lint_SIM103_worker_compute" in res["harmful_new"]
    assert res["auto_blocked"] is True
    assert res["purged_exemplars"] == 1

    # On-disk exemplars.json must have the harmful row removed
    remaining = json.loads(ex_path.read_text(encoding="utf-8"))
    assert len(remaining) == 1 and remaining[0]["id"] == "lint_UP006_other_fn"
    # And config/repair_ledger.json was never touched
    assert not (tmp_path / "config" / "repair_ledger.json").exists()
    assert repair_ledger.blocks(tmp_path, {"id": "lint_SIM108_worker_compute", "file": "core/worker.py", "symbol": "compute", "kind": "lint"})


def test_strategy_lab_sequential_early_stop_and_queue(tmp_path, monkeypatch):
    monkeypatch.setenv("ETHER_STRATEGY_LAB", "1")
    monkeypatch.setenv("ETHER_LAB_MIN_N", "40")
    monkeypatch.setenv("ETHER_LAB_SEQ_MIN_N", "20")
    monkeypatch.setenv("ETHER_LAB_SEQ_P_WIN", "0.985")
    monkeypatch.setenv("ETHER_LAB_SEQ_P_FUTILE", "0.025")

    assert strategy_lab.experiment("grow_model_exemplars") is not None
    assert strategy_lab.experiment("type_micro_hints") is not None
    assert "ETHER_REPAIR_LEDGER" not in strategy_lab.ALLOWED_ENV

    # Start lint_hints experiment
    strategy_lab.evaluate(tmp_path, rows=[])
    # 22 attempts per arm: A=0/22, B=8/22 -> P(B>A) > 0.999
    rows = []
    for i in range(22):
        rows.append({"kind": "fail", "tests_ok": False, "goal": f"a_{i}", "lab": {"exp": "lint_hints", "arm": "A", "epoch": 1}})
        ok = i < 8
        rows.append({"kind": "pass" if ok else "fail", "tests_ok": ok, "goal": f"b_{i}", "lab": {"exp": "lint_hints", "arm": "B", "epoch": 1}})

    monkeypatch.setenv("ETHER_LAB_SEQUENTIAL", "0")
    r_off = strategy_lab.evaluate(tmp_path, rows=rows)
    assert r_off["phase"] == "ab"  # below min_n=40, waits when sequential is off

    monkeypatch.setenv("ETHER_LAB_SEQUENTIAL", "1")
    r_on = strategy_lab.evaluate(tmp_path, rows=rows)
    assert r_on["phase"] == "watch"
    assert any("B_early" in e for e in r_on["events"])
    assert strategy_lab.load(tmp_path)["promoted"]["ETHER_LINT_HINTS"] == "1"


def test_type_micro_hints_and_patch_sanity(tmp_path, monkeypatch):
    (tmp_path / "m.py").write_text(
        "from typing import List, Optional\n"
        "def f(xs: List[int], opt: Optional[str]) -> int:\n"
        "    xs.append('bad')\n"
        "    return len(opt.strip())\n",
        encoding="utf-8",
    )
    goal_li = {
        "id": "type_list_item_m_f",
        "checker": "mypy",
        "file": "m.py",
        "symbol": "f",
        "error": 'm.py:3: error: List item 0 has incompatible type "str"; expected "int"  [list-item]',
    }
    goal_ua = {
        "id": "type_union_attr_m_f",
        "checker": "mypy",
        "file": "m.py",
        "symbol": "f",
        "error": 'm.py:4: error: Item "None" of "Optional[str]" has no attribute "strip"  [union-attr]',
    }

    monkeypatch.setenv("ETHER_TYPE_MICRO_HINTS", "0")
    assert lint_hints.type_micro_hint(tmp_path, goal_li) == ""
    assert lint_hints.check_type_patch_sanity("def f():\n    x = 1\n    return x\n", "def f():  # type: ignore\n    pass\n", goal_li) == []

    monkeypatch.setenv("ETHER_TYPE_MICRO_HINTS", "1")
    h_li = lint_hints.type_micro_hint(tmp_path, goal_li)
    assert "mypy:list-item" in h_li and "Do NOT add '# type: ignore'" in h_li
    h_ua = lint_hints.type_micro_hint(tmp_path, goal_ua)
    assert "mypy:union-attr" in h_ua and ".strip" in h_ua

    bad_ign = lint_hints.check_type_patch_sanity("def f(x):\n    a = x\n    return a\n", "def f(x):\n    a = x  # type: ignore\n    return a\n", goal_li)
    assert any("type: ignore" in r for r in bad_ign)
    bad_stub = lint_hints.check_type_patch_sanity("def f(x):\n    a = x + 1\n    return a\n", "def f(x):\n    pass\n", goal_li)
    assert any("stubs f()" in r for r in bad_stub)
    ok_fix = lint_hints.check_type_patch_sanity("def f(x):\n    a = x + 1\n    return a\n", "def f(x: int) -> int:\n    a = x + 1\n    return a\n", goal_li)
    assert ok_fix == []


def test_pending_jobs_clean_for_batch32():
    pending = Path("artifacts/jobs/pending")
    medics = list(pending.glob("medic_hb_*.json"))
    gems = list(pending.glob("gem_energy_publish_*.json"))
    assert len(medics) == 0, f"stale medic_hb jobs in pending: {medics}"
    assert len(gems) <= 1, f"too many gem_energy_publish jobs in pending: {gems}"
