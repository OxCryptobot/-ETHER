"""Batch 30 tests: automatic typing import injection, branch-covering test_growth oracle V2,
per-epoch & per-flag live attribution rollup, and self-healing medic_hb/gem_energy job auto-prune."""
from __future__ import annotations

import ast
import json
from datetime import datetime, timedelta, timezone
from pathlib import Path

from core.agent import attribution, jobs_prune, keep_guard, outcome, test_growth, typing_imports

ROOT = Path(__file__).resolve().parents[1]


# ---------------------------------------------------------------- Pillar 1: ETHER_TYPING_IMPORT_AUTO

def test_typing_imports_off_by_default_and_inserts_cleanly(monkeypatch, tmp_path):
    monkeypatch.delenv("ETHER_TYPING_IMPORT_AUTO", raising=False)
    assert not typing_imports.enabled()
    f = tmp_path / "mod.py"
    f.write_text('"""Doc."""\nfrom __future__ import annotations\n\ndef f(x: Optional[Mapping[str, int]]) -> Union[int, None]:\n    return x.get("a") if x else None\n')
    assert typing_imports.apply_to_files(tmp_path, ["mod.py"]) == {}

    monkeypatch.setenv("ETHER_TYPING_IMPORT_AUTO", "1")
    assert typing_imports.enabled()
    added = typing_imports.apply_to_files(tmp_path, ["mod.py"])
    assert added == {"mod.py": ["Mapping", "Optional", "Union"]}
    after = f.read_text()
    assert "from typing import Mapping, Optional, Union" in after
    assert after.index("from __future__ import annotations") < after.index("from typing import Mapping, Optional, Union")
    assert typing_imports.missing_typing_names(after) == []
    ast.parse(after)


def test_typing_imports_extends_existing_and_respects_local_bindings():
    src = (
        "from typing import Any, Dict\n\n"
        "def f(x: Optional[List[str]]) -> Dict[str, Any]:\n"
        "    return {'x': x}\n"
    )
    new_src, added = typing_imports.ensure_typing_imports(src)
    assert added == ["List", "Optional"]
    assert "from typing import Any, Dict, List, Optional" in new_src
    assert new_src.count("from typing import") == 1

    # Non-allowlisted undefined names are NOT touched; locally bound names are NOT imported
    src2 = "def g(Optional: int) -> FooBar:\n    return Optional + 1\n"
    new_src2, added2 = typing_imports.ensure_typing_imports(src2)
    assert added2 == [] and new_src2 == src2


def test_typing_imports_passes_keep_guard_structural():
    orig = "def f(x):\n    return x if x else 0\n"
    edited = "def f(x: Optional[int]) -> Optional[int]:\n    return x if x else 0\n"
    fixed, added = typing_imports.ensure_typing_imports(edited)
    assert added == ["Optional"]
    res = keep_guard.structural(orig, fixed, {"file": "core/x.py", "symbol": "f"}, rel="core/x.py")
    assert res["ok"] is True


# ---------------------------------------------------------------- Pillar 2: ETHER_GROW_ORACLE_V2

def test_oracle_v2_mines_module_constants_boundaries_and_distinct_outputs(monkeypatch, tmp_path):
    monkeypatch.delenv("ETHER_GROW_ORACLE_V2", raising=False)
    assert not test_growth.oracle_v2_on()

    mod_dir = tmp_path / "pkg"
    mod_dir.mkdir()
    (mod_dir / "__init__.py").write_text("")
    src = (
        "SCOPE = {'simple': ('a',), 'wide': ('b', 'c')}\n"
        "CTX = {'lint': ('l1',), 'type': ('t1',)}\n\n"
        "def pick_hints(key: str) -> tuple:\n"
        "    c, _, s = key.partition('|')\n"
        "    return CTX.get(c, ()) + SCOPE.get(s, ())\n\n"
        "def tier(n: int) -> str:\n"
        "    if n < 5:\n"
        "        return 'low'\n"
        "    if n == 5:\n"
        "        return 'mid'\n"
        "    return 'high'\n"
    )
    (mod_dir / "sample.py").write_text(src)
    tree = ast.parse(src)
    fn_hints = next(n for n in tree.body if isinstance(n, ast.FunctionDef) and n.name == "pick_hints")
    fn_tier = next(n for n in tree.body if isinstance(n, ast.FunctionDef) and n.name == "tier")

    in_v1 = test_growth._synthesize_inputs(fn_hints, limit=6, tree=tree, v2=False)
    in_v2 = test_growth._synthesize_inputs(fn_hints, limit=10, tree=tree, v2=True)
    assert not any("|" in str(a[0]) for a in in_v1)
    assert any("|" in str(a[0]) for a in in_v2)

    tier_v2 = [a[0] for a in test_growth._synthesize_inputs(fn_tier, limit=10, tree=tree, v2=True)]
    assert 4 in tier_v2 and 5 in tier_v2 and 6 in tier_v2

    monkeypatch.setenv("ETHER_GROW_ORACLE_V2", "1")
    out_hints = test_growth.probe_oracle(tmp_path, {"file": "pkg/sample.py", "symbol": "pick_hints"}, max_chars=400)
    assert "Observed runtime examples" in out_hints
    assert "'l1'" in out_hints or "'t1'" in out_hints

    out_tier = test_growth.probe_oracle(tmp_path, {"file": "pkg/sample.py", "symbol": "tier"}, max_chars=400)
    assert "'low'" in out_tier and "'mid'" in out_tier and "'high'" in out_tier


# ---------------------------------------------------------------- Pillar 3: ETHER_FLAG_ATTRIBUTION

def test_flag_attribution_off_by_default_and_rollup(monkeypatch, tmp_path):
    monkeypatch.delenv("ETHER_FLAG_ATTRIBUTION", raising=False)
    assert not attribution.enabled()
    assert attribution.rule_family("lint_SIM103_burst_policy_should_force_burst") == "lint:SIM"
    assert attribution.rule_family("lint_C416_chat_bus_summary") == "lint:C4"
    assert attribution.rule_family("type_arg_type_burst_chat") == "mypy:arg-type"
    assert attribution.rule_family("grow_learning_phase_for", via="test_growth") == "test_growth"

    monkeypatch.setenv("ETHER_FLAG_ATTRIBUTION", "1")
    monkeypatch.setenv("ETHER_CAPABILITY_EPOCH", "30")
    monkeypatch.setenv("ETHER_TYPING_IMPORT_AUTO", "1")
    monkeypatch.setenv("ETHER_GROW_ORACLE_V2", "1")

    pick = outcome.Pick(arm="default", propensity=1.0, reason="exploit", context={}, bucket="gen|simple",
                        addon="", kind="lint", trace={"goal": {"via": "lint"}, "t_gate_s": 2.1})
    row = outcome.record(tmp_path, pick, {"goal": "lint_SIM103_foo", "kind": "lint", "ok": True,
                                          "tests_ok": True, "regressions": 0, "note": "kept"})
    assert row["caps"]["epoch"] == 30
    assert row["caps"]["rule_family"] == "lint:SIM"
    assert "ETHER_TYPING_IMPORT_AUTO" in row["caps"]["flags"]

    rows = [
        row,
        {"kind": "fail", "goal": "type_arg_type_bar", "via": "type_check", "note": "tests failed", "t_gate_s": 3.0},
        {"kind": "fail", "goal": "lint_SIM103_baz", "via": "lint", "note": "no edit: no change",
         "caps": {"epoch": 30, "flags": ["ETHER_TYPING_IMPORT_AUTO"], "rule_family": "lint:SIM"}},
    ]
    roll = attribution.rollup(rows)
    assert roll["by_epoch"]["30"] == {"attempts": 2, "kept": 1, "keep_rate": 0.5, "gate_reached": 1}
    assert roll["by_epoch"]["pre_b30"] == {"attempts": 1, "kept": 0, "keep_rate": 0.0, "gate_reached": 1}
    assert roll["by_rule_family"]["lint:SIM"]["kept"] == 1
    assert roll["by_flag"]["ETHER_TYPING_IMPORT_AUTO"]["attempts"] == 2

    doc = outcome.summary_doc(tmp_path)
    assert "attribution" in doc and "30" in doc["attribution"]["by_epoch"]


# ---------------------------------------------------------------- Pillar 4: ETHER_JOBS_PRUNE_MEDIC

def test_jobs_prune_medic_age_and_fresh_alive(monkeypatch, tmp_path):
    pend = tmp_path / "artifacts" / "jobs" / "pending"
    done = tmp_path / "artifacts" / "jobs" / "done"
    pend.mkdir(parents=True)
    now = datetime(2026, 12, 28, 23, 30, 0, tzinfo=timezone.utc)

    # Old medic_hb (15 min old) + fresh medic_hb (1 min old) + 2 gem_energy_publish jobs
    (pend / "medic_hb_20261228_231500.json").write_text(json.dumps({"id": "hb_old", "class": "fast"}))
    (pend / "medic_hb_20261228_232900.json").write_text(json.dumps({"id": "hb_new", "class": "fast"}))
    (pend / "gem_energy_publish_20261227.json").write_text(json.dumps({"id": "ge1", "class": "fast"}))
    (pend / "gem_energy_publish_20261228.json").write_text(json.dumps({"id": "ge2", "class": "fast"}))

    # Flag off + alive=False: medic_hb stays, older gem_energy_publish still superseded
    monkeypatch.delenv("ETHER_JOBS_PRUNE_MEDIC", raising=False)
    monkeypatch.delenv("ETHER_JOBS_PRUNE", raising=False)
    assert not jobs_prune.enabled()
    res0 = jobs_prune.prune(tmp_path, alive=False, now=now)
    assert res0["moved"].get("medic_hb", 0) == 0
    assert res0["moved"].get("gem_energy_publish") == 1

    # Flag on + alive=False: old medic_hb (>=300s) is archived, 1-min-old stays until app_alive is fresh
    monkeypatch.setenv("ETHER_JOBS_PRUNE_MEDIC", "1")
    assert jobs_prune.enabled()
    res1 = jobs_prune.prune(tmp_path, alive=False, now=now)
    assert res1["medic_pruned"] == 1
    assert (done / "medic_hb_20261228_231500.json").is_file()
    assert (pend / "medic_hb_20261228_232900.json").is_file()

    # Fresh app_alive.json archives even the 1-min-old medic_hb
    (tmp_path / "artifacts" / "app_alive.json").write_text(
        json.dumps({"alive": True, "ts": (now - timedelta(seconds=60)).isoformat()})
    )
    res2 = jobs_prune.prune(tmp_path, alive=False, now=now)
    assert res2["medic_pruned"] == 1
    assert not list(pend.glob("medic_hb_*.json"))
    assert len(list(pend.glob("gem_energy_publish_*.json"))) == 1


def test_batch30_flags_documented_and_pending_clean():
    flags_md = (ROOT / "docs" / "FLAGS.md").read_text(encoding="utf-8")
    defaults = json.loads((ROOT / "config" / "host_defaults.json").read_text(encoding="utf-8"))["defaults"]
    for flag in (
        "ETHER_TYPING_IMPORT_AUTO",
        "ETHER_GROW_ORACLE_V2",
        "ETHER_FLAG_ATTRIBUTION",
        "ETHER_JOBS_PRUNE_MEDIC",
    ):
        assert defaults.get(flag) == "1", flag
        assert f"| `{flag}` |" in flags_md, flag
    assert int(defaults.get("ETHER_CAPABILITY_EPOCH") or 0) >= 30  # monotonic: batch 31 bumped it to 31
    assert not list((ROOT / "artifacts" / "jobs" / "pending").glob("medic_hb_*.json"))
