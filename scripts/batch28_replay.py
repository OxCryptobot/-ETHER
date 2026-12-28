"""Batch 28 replay & measurement harness -> docs/results/batch28/replay.json."""
from __future__ import annotations

import ast
import json
import os
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from core.agent import (  # noqa: E402
    attempt_tree,
    goal_supply,
    keep_guard,
    sampling,
    test_growth,
)


def _git_show(rev: str, path: str) -> str:
    return subprocess.check_output(["git", "show", f"{rev}:{path}"], cwd=str(ROOT), text=True)


def run_replay() -> dict:
    out: dict = {"batch": 28, "pillars": {}}

    # Pillar 1: Structural Gate V2 against exact historical burst.py bugs
    orig = _git_show("6963d4239c", "gems/rose_quartz/burst.py")
    bad1 = _git_show("f6a3e64f6a", "gems/rose_quartz/burst.py")
    bad2 = _git_show("03704c46bd", "gems/rose_quartz/burst.py")
    os.environ["ETHER_STRUCT_GATE_V2"] = "0"
    v1_bad1 = keep_guard.structural(orig, bad1, rel="gems/rose_quartz/burst.py")
    v1_bad2 = keep_guard.structural(bad1, bad2, rel="gems/rose_quartz/burst.py")
    os.environ["ETHER_STRUCT_GATE_V2"] = "1"
    v2_bad1 = keep_guard.structural(orig, bad1, rel="gems/rose_quartz/burst.py")
    v2_bad2 = keep_guard.structural(bad1, bad2, rel="gems/rose_quartz/burst.py")
    out["pillars"]["struct_gate_v2"] = {
        "f6a3e64f6a_v1_ok": v1_bad1["ok"],
        "f6a3e64f6a_v2_ok": v2_bad1["ok"],
        "f6a3e64f6a_v2_reasons": v2_bad1["reasons"],
        "03704c46bd_v1_ok": v1_bad2["ok"],
        "03704c46bd_v2_ok": v2_bad2["ok"],
        "03704c46bd_v2_reasons": v2_bad2["reasons"],
    }

    # Pillar 2: Autonomous supply growth on live repo
    os.environ["ETHER_SUPPLY_LINT_V2"] = "1"
    os.environ["ETHER_SUPPLY_AUTOGROW"] = "0"
    g_before = goal_supply.lint_ext(ROOT)
    os.environ["ETHER_SUPPLY_AUTOGROW"] = "1"
    g_after = goal_supply.lint_ext(ROOT)
    by_rule: dict[str, int] = {}
    for g in g_after:
        r = str(g.get("rule") or "?")
        by_rule[r] = by_rule.get(r, 0) + 1
    out["pillars"]["supply_autogrow"] = {
        "lint_ext_v2_only": len(g_before),
        "lint_ext_autogrow": len(g_after),
        "net_new_selectable": len(g_after) - len(g_before),
        "top_rules": dict(sorted(by_rule.items(), key=lambda kv: -kv[1])[:12]),
    }

    # Pillar 3: test_growth mutant & fair context fix
    os.environ["ETHER_GROW_CONTEXT"] = "1"
    os.environ["ETHER_GROW_MUTANT_FIX"] = "1"
    cands = test_growth.candidates(ROOT, limit=15)
    src_l = (ROOT / "core" / "learning.py").read_text(encoding="utf-8")
    tree_l = ast.parse(src_l)
    fn_l = next(n for n in tree_l.body if isinstance(n, ast.FunctionDef) and n.name == "hinted_arms")
    ctx_l = test_growth.referenced_context(src_l, tree_l, fn_l)
    goal = next(c for c in cands if c["symbol"] == "phase_for")
    test_src = (
        "from core.learning import phase_for, PHASE_GEN, PHASE_REPAIR_SYNTAX, PHASE_REPAIR_LOGIC\n\n"
        "def test_phase_for_cases():\n"
        "    assert phase_for('') == PHASE_GEN\n"
        "    assert phase_for('  ') == PHASE_GEN\n"
        "    assert phase_for('SyntaxError') == PHASE_REPAIR_SYNTAX\n"
        "    assert phase_for('ImportError') == PHASE_REPAIR_SYNTAX\n"
        "    assert phase_for('AssertionError') == PHASE_REPAIR_LOGIC\n"
    )
    trace: dict = {}
    with attempt_tree.scratch(ROOT, trace) as croot:
        v = test_growth.check(Path(croot), goal, test_src, live_root=ROOT)
    out["pillars"]["test_growth_mutant_fix"] = {
        "viable_candidates_ge2_mutants": len(test_growth.candidates(ROOT)),
        "hinted_arms_all_3_constants_present": all(k in ctx_l for k in ("STRATEGY_BEHAVIOUR", "CONTEXT_HINTS", "SCOPE_HINTS")),
        "phase_for_check": {k: v.get(k) for k in ("ok", "runs", "mutants", "killed", "need", "regressions", "stage")},
    }

    # Pillar 4: Prompt-level failed-diff avoidance budget & clarity
    os.environ["ETHER_DUP_AVOID_DIFF"] = "1"
    os.environ["ETHER_DUP_AVOID_CHARS"] = "350"
    sample_rows = [
        {"goal": "type_call_arg_demo", "kind": "fail", "note": "tests failed",
         "failed_diff": "-return _budget_ok() | +return _budget_ok('self', 'budget', 'cost')"},
        {"goal": "type_call_arg_demo", "kind": "fail", "note": "structure blocked: stub",
         "failed_diff": "-calls = int(st.get('calls', 0)) | +return cost <= budget"},
    ]
    blk = sampling.failed_diff_block(sample_rows, "type_call_arg_demo")
    out["pillars"]["dup_avoid_diff"] = {
        "block_chars": len(blk),
        "budget_chars": sampling.dup_avoid_chars(),
        "within_budget": len(blk) <= sampling.dup_avoid_chars(),
        "preview": blk,
    }

    # Pillar 5: Memory A/B statistical snapshot from live artifacts
    ls_path = ROOT / "artifacts" / "learning_summary.json"
    ls = json.loads(ls_path.read_text(encoding="utf-8")) if ls_path.exists() else {}
    out["pillars"]["memory_ab_snapshot"] = ls.get("memory_ab") or {}
    return out


def main() -> None:
    res = run_replay()
    dest = ROOT / "docs" / "results" / "batch28" / "replay.json"
    dest.parent.mkdir(parents=True, exist_ok=True)
    dest.write_text(json.dumps(res, indent=2) + "\n", encoding="utf-8")
    print(json.dumps(res, indent=2))


if __name__ == "__main__":
    main()
