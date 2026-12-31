"""Batch 31: refactor guard calibration, repair ledger, grow supply / provenance / synthesis, rule hints,
duplicate-reply escalation, closed-loop strategy lab, epoch 31, clean pending jobs. Tmp repos / mocks only."""
from __future__ import annotations

import ast
import json
import os
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]

B31_FLAGS = ("ETHER_REPAIR_LEDGER", "ETHER_GROW_SUPPLY_V2", "ETHER_GROW_ORACLE_PROVENANCE",
             "ETHER_GROW_ORACLE_SYNTH", "ETHER_LINT_HINTS", "ETHER_DEDUP_ESCALATE", "ETHER_STRATEGY_LAB")


@pytest.fixture(autouse=True)
def _env(monkeypatch):
    for k in B31_FLAGS + ("ETHER_DUP_ESCALATE_MAX", "ETHER_DUP_ESCALATE_STEP", "ETHER_DUP_ESCAPE_TEMP",
                          "ETHER_LAB_MIN_N", "ETHER_LAB_P", "ETHER_LAB_MAX_N"):
        monkeypatch.delenv(k, raising=False)


def _check(before: str, after: str, gid: str, rel: str = "core/x.py"):
    from core.agent import refactor_guard

    return refactor_guard.check(ast.parse(before), ast.parse(after), {"id": gid}, rel=rel)


# ---------------------------------------------------------------- refactor guard calibration

def test_guard_accepts_canonical_ruff_fixes_it_used_to_reject():
    sim103 = "def f(r):\n    if not r:\n        return False\n    if r.get('t') is False:\n        return False\n    return True\n"
    fixed = "def f(r):\n    if not r:\n        return False\n    return r.get('t') is not False\n"
    assert _check(sim103, fixed, "lint_SIM103_x_f") == []
    pred = "def g(t):\n    if 'a' not in t:\n        return False\n    if not ok(t):\n        return False\n    return True\n"
    pred_fixed = "def g(t):\n    if 'a' not in t:\n        return False\n    return ok(t)\n"
    assert _check(pred, pred_fixed, "lint_SIM103_x_g") == []
    assert _check("def h(y):\n    return set(x for x in y)\n", "def h(y):\n    return {x for x in y}\n",
                  "lint_C401_x_h") == []
    assert _check("def k(v):\n    return int(round(v))\n", "def k(v):\n    return round(v)\n", "lint_RUF046_x_k") == []


def test_guard_still_rejects_the_harmful_edits():
    # the live PIE810 keep that dropped the severity rules, and a SIM103 that inverts the predicate
    before = ("def sev(code):\n    c = code.upper()\n    if c.startswith('E9') or c.startswith('F8'):\n"
              "        return 'error'\n    return 'warning'\n")
    after = "def sev(code):\n    return 'error'\n"
    assert _check(before, after, "lint_PIE810_x_sev")
    inv = "def p(a):\n    if a > 1:\n        return False\n    return True\n"
    assert _check(inv, "def p(a):\n    return a > 1\n", "lint_SIM103_x_p")
    assert _check("def k(v):\n    return int(v) + len(v)\n", "def k(v):\n    return v\n", "lint_RUF046_x_k")
    assert _check("def v(x):\n    return x\n", "def v(x):\n    return x\n", "lint_C420_verifier_v",
                  rel="core/verifier.py")


# ---------------------------------------------------------------- repair ledger

def test_repair_ledger_lists_the_restored_functions_and_they_are_repaired():
    data = json.loads((ROOT / "config/repair_ledger.json").read_text(encoding="utf-8"))
    fns = {f for e in data["entries"] + data["collateral"] for f in e["functions"]}
    assert len(data["entries"]) >= 14
    for f in ("core/verifier.py::_empty_variant", "core/tool_runtime.py::_default_rose_call",
              "core/pep8_reviewer.py::_severity_for_code", "core/shadow_tag.py::compute"):
        assert f in fns
    src = (ROOT / "core/tool_runtime.py").read_text(encoding="utf-8")
    fn = next(n for n in ast.parse(src).body if isinstance(n, ast.FunctionDef) and n.name == "_default_rose_call")
    assert "reg.execute" in ast.unparse(fn)  # the default model call calls the model again


def test_repair_ledger_blocks_cleanups_not_fixes_and_filters_memory(monkeypatch, tmp_path):
    from core.agent import repair_ledger

    (tmp_path / "config").mkdir()
    (tmp_path / "config/repair_ledger.json").write_text(json.dumps({"entries": [
        {"sha": "abc", "goal": "lint_PIE810_m_f", "functions": ["core/m.py::f"]}]}), encoding="utf-8")
    lint = {"id": "lint_SIM102_m_f", "kind": "lint", "rule": "SIM102", "file": "core/m.py", "symbol": "f"}
    fix = {"id": "fix_m_f", "kind": "fix_test", "file": "core/m.py", "symbol": "f"}
    assert repair_ledger.blocks(tmp_path, lint) is False  # flag off: no behaviour change
    monkeypatch.setenv("ETHER_REPAIR_LEDGER", "1")
    assert repair_ledger.blocks(tmp_path, lint) is True
    assert repair_ledger.blocks(tmp_path, fix) is False
    assert repair_ledger.blocks(tmp_path, {**lint, "symbol": "g"}) is False
    rows = [{"id": "lint_PIE810_m_f", "file": "core/m.py", "symbol": "f", "rule": "PIE810"},
            {"id": "lint_SIM102_m_g", "file": "core/m.py", "symbol": "g", "rule": "SIM102"}]
    assert [r["id"] for r in repair_ledger.filter_exemplars(tmp_path, rows)] == ["lint_SIM102_m_g"]


def test_goal_source_reports_repair_protected_and_refresh_skips(monkeypatch, tmp_path):
    from core.agent import goal_source as gs

    monkeypatch.setenv("ETHER_REPAIR_LEDGER", "1")
    monkeypatch.setenv("ETHER_QUEUE_EPOCH_REFRESH", "1")
    monkeypatch.setenv("ETHER_CAPABILITY_EPOCH", "31")
    (tmp_path / "config").mkdir()
    (tmp_path / "core").mkdir()
    (tmp_path / "core/m.py").write_text("def f():\n    return 1\n", encoding="utf-8")
    (tmp_path / "config/repair_ledger.json").write_text(json.dumps({"entries": [
        {"sha": "abc", "goal": "lint_PIE810_m_f", "functions": ["core/m.py::f"]}]}), encoding="utf-8")
    g = {"id": "lint_SIM102_m_f", "kind": "lint", "via": "lint", "rule": "SIM102", "file": "core/m.py",
         "symbol": "f"}
    data = {"goals": {g["id"]: g}, "done": [], "dropped": {}, "tries": {g["id"]: gs.MAX_TRIES}}
    gs.save_index(tmp_path, data)
    assert gs._blocked(tmp_path, g, gs.load_index(tmp_path), 0.0, thr=set()) == "repair_protected"
    assert gs.epoch_refresh(tmp_path) == []


# ---------------------------------------------------------------- test growth

def test_grow_supply_v2_is_not_blocked_by_exhausted_goals(monkeypatch):
    from core.agent import goal_source as gs
    from core.agent import test_growth as tg

    monkeypatch.setenv("ETHER_TEST_GROWTH", "1")
    cands = tg.candidates(ROOT)
    assert len(cands) >= 5
    first = cands[:3]
    data = {"goals": {g["id"]: g for g in first}, "done": [], "dropped": {},
            "tries": {g["id"]: gs.MAX_TRIES for g in first}}
    assert tg.supply(ROOT, data) == []  # the live bug: exhausted goals fill max_open, known ids come back
    monkeypatch.setenv("ETHER_GROW_SUPPLY_V2", "1")
    got = tg.supply(ROOT, data)
    assert got and all(g["id"] not in data["goals"] for g in got)


def test_provenance_probes_hit_both_module_dicts_of_hinted_arms(monkeypatch):
    from core.agent import test_growth as tg

    src = (ROOT / "core/learning.py").read_text(encoding="utf-8")
    tree = ast.parse(src)
    fn = next(n for n in tree.body if isinstance(n, ast.FunctionDef) and n.name == "hinted_arms")
    monkeypatch.setenv("ETHER_GROW_ORACLE_PROVENANCE", "1")
    probes = [p[0] for p in tg.provenance_inputs(fn, tree)]
    assert "repair_syntax|complex" in probes and "repair_logic|complex" in probes
    monkeypatch.setenv("ETHER_GROW_ORACLE_V2", "1")
    rows = tg.probe_rows(ROOT, {"file": "core/learning.py", "symbol": "hinted_arms"})
    assert len({r["res"] for r in rows if not r.get("exc")}) >= 4


def test_synth_test_is_a_static_clean_characterization_test(monkeypatch):
    from core.agent import test_growth as tg

    monkeypatch.setenv("ETHER_GROW_ORACLE_V2", "1")
    monkeypatch.setenv("ETHER_GROW_ORACLE_PROVENANCE", "1")
    goal = {"file": "core/learning.py", "symbol": "hinted_arms", "test_file": "tests/grown/test_x.py"}
    text = tg.synth_test(ROOT, goal)
    assert text.startswith("from core.learning import hinted_arms")
    assert tg.static_check(text, goal) == ""
    ns: dict = {}
    exec(compile(text, "<synth>", "exec"), ns)  # noqa: S102 - the asserts hold on the current code
    ns["test_hinted_arms_observed_behaviour"]()
    assert tg.synth_on() is False


# ---------------------------------------------------------------- hints + duplicate escalation

def test_lint_hints(monkeypatch):
    from core.agent import lint_hints

    g = {"id": "lint_PIE810_x_f", "rule": "PIE810"}
    assert lint_hints.hint(g) == ""
    monkeypatch.setenv("ETHER_LINT_HINTS", "1")
    h = lint_hints.hint(g)
    assert "PIE810" in h and "Change nothing else" in h
    assert lint_hints.rule_of({"id": "type_union_attr_m_f", "checker": "mypy"}) == "mypy:union-attr"
    assert lint_hints.hint({"id": "lint_ZZZ1_x", "rule": "ZZZ1"}) == ""


def test_escalation_helpers(monkeypatch):
    from core.agent import sampling as s

    assert s.dedup_escalate_on() is False
    assert s.escalate_temp([]) == 0.0
    assert s.escalate_temp([0.0]) == 0.25
    assert s.escalate_temp([0.0, 0.25]) == 0.35
    assert s.escalate_temp([0.45]) == 0.45  # capped
    ph = s.prompt_hash("p")
    rows = [{"goal": "g", "kind": "fail", "temp": 0.0, "prompt_hash": ph}]
    assert s.prompt_failed_cold(rows, "g", ph) and not s.prompt_failed_cold(rows, "g", s.prompt_hash("q"))
    assert not s.prompt_failed_cold([{**rows[0], "temp": 0.3}], "g", ph)


def test_dedup_escalation_turns_a_wasted_duplicate_into_a_keep(tmp_path, monkeypatch):
    from tests.test_batch7_exemplars import B_GOOD, B_WRONG, _repo, _run_until

    for k in ("ETHER_SAMPLE_TEMP", "ETHER_EXEMPLARS", "ETHER_BANDIT", "ETHER_SOTA_EXPLORE", "ETHER_REFACTOR",
              "ETHER_MULTI_EDIT", "ETHER_NEURO_ES", "ETHER_BANDIT_FACTORED", "ETHER_TEMP_POLICY"):
        monkeypatch.delenv(k, raising=False)
    monkeypatch.setenv("ETHER_REAL_PER_TICK", "1")
    monkeypatch.setenv("ETHER_BANDIT_ARMS", "default")
    monkeypatch.setenv("ETHER_DEDUP_REPLY", "1")
    calls = []

    def ask(prompt, n=240, temperature=0.0):
        calls.append(temperature)
        return B_GOOD if temperature > 0 else B_WRONG

    root = _repo(tmp_path)
    off = _run_until(root, ask, "floor_at", n=2)
    assert [r.get("note") for r in off] == ["tests failed", "duplicate reply"]  # the wasted call, before
    assert all(t == 0.0 for t in calls)

    root2 = _repo(tmp_path / "on")
    monkeypatch.setenv("ETHER_DEDUP_ESCALATE", "1")
    calls.clear()
    rows = _run_until(root2, ask, "floor_at", n=2)
    assert rows[0].get("note") == "tests failed" and rows[1].get("ok") is True
    assert max(calls) == 0.25


# ---------------------------------------------------------------- strategy lab

def _rows(exp, epoch, arm, n, kept, goal="g"):
    return [{"goal": f"{goal}{arm}{i}", "kind": "pass" if i < kept else "fail", "tests_ok": i < kept,
             "lab": {"exp": exp, "arm": arm, "epoch": epoch}} for i in range(n)]


def test_strategy_lab_off_by_default_and_applies_only_allowlisted_knobs(monkeypatch, tmp_path):
    from core.agent import strategy_lab as lab

    assert lab.enabled() is False and lab.assign(tmp_path, {"id": "x", "kind": "lint", "via": "lint"}) == {}
    assert lab.ALLOWED_ENV and not any(("GATE" in e or "GUARD" in e) for e in lab.ALLOWED_ENV)
    monkeypatch.setenv("ETHER_STRATEGY_LAB", "1")
    assert lab.evaluate(tmp_path, rows=[])["events"] == ["start:lint_hints"]
    seen = set()
    trace: dict = {}
    for i in range(40):
        g = {"id": f"lint_SIM102_m_{i}", "kind": "lint", "via": "lint", "rule": "SIM102"}
        a = lab.assign(tmp_path, g)
        seen.add(a["lab"]["arm"])
        assert a["env"]["ETHER_LINT_HINTS"] == ("0" if a["lab"]["arm"] == "A" else "1")
    assert seen == {"A", "B"}
    monkeypatch.delenv("ETHER_LINT_HINTS", raising=False)
    with lab.applied(tmp_path, {"id": "lint_SIM102_m_1", "kind": "lint", "via": "lint"}, trace):
        assert os.environ.get("ETHER_LINT_HINTS") in ("0", "1")
    assert "ETHER_LINT_HINTS" not in os.environ and trace["lab"]["exp"] == "lint_hints"


def test_strategy_lab_promotes_watches_rolls_back_and_counts_harmful_keeps(monkeypatch, tmp_path):
    from core.agent import strategy_lab as lab

    monkeypatch.setenv("ETHER_STRATEGY_LAB", "1")
    monkeypatch.setenv("ETHER_LAB_MIN_N", "20")
    lab.evaluate(tmp_path, rows=[])
    rows = _rows("lint_hints", 1, "A", 40, 6) + _rows("lint_hints", 1, "B", 40, 20)
    ev = lab.evaluate(tmp_path, rows=rows)
    st = lab.load(tmp_path)
    assert any(e.startswith("decide:lint_hints=1") for e in ev["events"])
    assert st["promoted"]["ETHER_LINT_HINTS"] == "1" and st["active"]["phase"] == "watch"
    # the promoted value degrades in the watch window: rolled back, next experiment starts
    rows += _rows("lint_hints", 1, "watch", 30, 0, goal="w")
    ev = lab.evaluate(tmp_path, rows=rows)
    st = lab.load(tmp_path)
    assert any(e.startswith("rollback:lint_hints") for e in ev["events"])
    assert "ETHER_LINT_HINTS" not in st["promoted"] and st["active"]["name"] == "dedup_escalate"
    assert st["history"][-1]["rolled_back"] is True
    # keeps later found harmful by the repair ledger count as failures
    (tmp_path / "config").mkdir()
    (tmp_path / "config/repair_ledger.json").write_text(json.dumps({"entries": [
        {"goal": "gB0"}, {"goal": "gB1"}]}), encoding="utf-8")
    monkeypatch.setenv("ETHER_REPAIR_LEDGER", "1")
    from core.agent import repair_ledger

    st = lab.stats(_rows("x", 1, "B", 5, 3), repair_ledger.harmful_ids(tmp_path))
    assert st["B"]["kept"] == 1 and st["B"]["harmful"] == 2


def test_attribution_separates_lab_arms():
    from core.agent import attribution

    rows = [{"kind": "pass", "goal": "lint_SIM102_a", "lab": {"exp": "lint_hints", "arm": "B", "v": "1"}},
            {"kind": "fail", "goal": "lint_SIM102_b", "lab": {"exp": "lint_hints", "arm": "A", "v": "0"}}]
    roll = attribution.rollup(rows)
    assert roll["by_lab"]["lint_hints:B=1"]["kept"] == 1 and roll["by_lab"]["lint_hints:A=0"]["kept"] == 0


# ---------------------------------------------------------------- config, docs, pending jobs

def test_batch31_host_defaults_docs_and_pending_clean():
    cfg = json.loads((ROOT / "config/host_defaults.json").read_text(encoding="utf-8"))["defaults"]
    assert int(cfg["ETHER_CAPABILITY_EPOCH"]) >= 31
    flags_doc = (ROOT / "docs/FLAGS.md").read_text(encoding="utf-8")
    for f in B31_FLAGS:
        assert cfg[f] == "1"
        assert f"`{f}`" in flags_doc
    assert (ROOT / "docs/BATCH31.md").is_file()
    pending = ROOT / "artifacts" / "jobs" / "pending"
    names = [p.name for p in pending.glob("*.json")] if pending.is_dir() else []
    assert not [n for n in names if n.startswith("medic_hb_")]
    assert len([n for n in names if n.startswith("gem_energy_publish_")]) <= 1
