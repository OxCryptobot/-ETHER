"""Batch 24 offline replay / measurement (no model, no host). Writes docs/results/batch24/replay.json.

  1. route_ledger   - simulates MAX_TRAJ=2000 rotation on sbfl (0/495 -> 0/272) and variant (0/301 -> 0/290):
                      window-only retire_report resurrects both; ETHER_ROUTE_LEDGER keeps both retired until a
                      genuine probe keep.
  2. dedup_retry    - measures arm rotation + prior-feedback prompt differentiation + early stuck cooldown on
                      a 3-try T=0.0 retry sequence (live dup_share = 50.9%).
  3. test_growth    - measures referenced module context added to the 31 live candidates on this checkout and
                      side-effect candidate filtering (ETHER_GROW_CONTEXT=1).
  4. lint_ext_v2    - measures function-scoped lint_ext goals on this checkout before vs after ETHER_SUPPLY_LINT_V2=1.

    python scripts/batch24_replay.py [--out docs/results/batch24/replay.json]
"""
from __future__ import annotations

import argparse
import ast
import json
import os
import sys
from pathlib import Path
from typing import Any, Dict, List

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

LIVE = {
    "generated": "2026-12-18T21:39:42-05:00",
    "window_rows": 2000,
    "graded": 1827,
    "kept": 42,
    "kpgh": 0.668,
    "dup_share": 0.509,
    "sbfl_window": [272, 0],
    "variant_window": [301, 0],
    "test_growth": {"n": 31, "kept": 1, "stable_fail": 27, "mutation_fail": 3},
}


def replay_route_ledger() -> Dict[str, Any]:
    from core.agent import goal_source as gs
    from core.agent import route_ledger

    # Pre-rotation: 1204 type_check + 495 sbfl fails + 301 variant fails (both recent, since_last < 200)
    pre = ([{"via": "type_check", "goal_kind": "lint", "kind": "pass" if i < 36 else "fail",
             "tests_ok": i < 36, "regressions": 0} for i in range(1154)]
           + [{"via": "sbfl", "goal_kind": "fix_test", "kind": "fail"} for _ in range(495)]
           + [{"via": "variant", "goal_kind": "fix_test", "kind": "fail"} for _ in range(301)]
           + [{"via": "type_check", "goal_kind": "lint", "kind": "fail"} for _ in range(50)])
    # Post-rotation: 223 sbfl rows + 11 variant rows age out; both stay recent (since_last < 200)
    post = ([{"via": "type_check", "goal_kind": "lint", "kind": "fail"} for _ in range(1388)]
            + [{"via": "variant", "goal_kind": "fix_test", "kind": "fail"} for _ in range(290)]
            + [{"via": "sbfl", "goal_kind": "fix_test", "kind": "fail"} for _ in range(272)]
            + [{"via": "type_check", "goal_kind": "lint", "kind": "fail"} for _ in range(50)])

    win_before = gs.retire_report(pre, n_min=300, probe=200)
    win_after = gs.retire_report(post, n_min=300, probe=200)

    led_state = route_ledger.merge_with_window({"schema": 1, "total_graded": 0, "routes": {}}, pre, n_min=300)
    led_after = route_ledger.report(None, post, n_min=300, probe=200, data=led_state)

    return {
        "window_only_pre": {k: {"n": win_before[k]["n"], "retired": win_before[k]["retired"]} for k in ("sbfl", "variant")},
        "window_only_post_rotation": {k: {"n": win_after[k]["n"], "retired": win_after[k]["retired"]} for k in ("sbfl", "variant")},
        "ledger_post_rotation": {k: {"n": led_after[k]["n"], "retired": led_after[k]["retired"]} for k in ("sbfl", "variant")},
        "resurrections_prevented": sum(1 for k in ("sbfl", "variant") if not win_after[k]["retired"] and led_after[k]["retired"]),
    }


def replay_dedup_retry() -> Dict[str, Any]:
    from core.agent import sampling

    arms = ["default", "minimal", "repair_heavy", "no_context", "repo_map_on"]
    # Simulate 3 retries of a goal that fails with duplicate/no_change at T=0.0
    rows_before: List[Dict[str, Any]] = [
        {"goal": "g1", "kind": "fail", "arm": "minimal", "note": "no edit: no change"},
        {"goal": "g1", "kind": "fail", "arm": "minimal", "note": "duplicate reply"},
    ]
    tried = sampling.prior_arms(rows_before, "g1")
    fresh = [a for a in arms if a not in tried]
    fb = sampling.prior_feedback(rows_before, "g1")
    stuck = sampling.stuck_count(rows_before, "g1")
    return {
        "live_dup_share": LIVE["dup_share"],
        "arms_before_rotation": len(arms),
        "arms_remaining_untried": len(fresh),
        "prior_feedback_chars": len(fb),
        "stuck_count_after_2_dups": stuck,
        "early_cooled_at_n": sampling.stuck_n(),
        "gpu_calls_saved_per_stuck_goal": max(0, 3 - sampling.stuck_n()),
    }


def replay_test_growth() -> Dict[str, Any]:
    from core.agent import test_growth as tg

    os.environ.pop("ETHER_GROW_CONTEXT", None)
    before = tg.candidates(ROOT)
    os.environ["ETHER_GROW_CONTEXT"] = "1"
    after = tg.candidates(ROOT)
    enriched = 0
    ctx_chars = []
    for c in after:
        src = (ROOT / c["file"]).read_text(encoding="utf-8")
        tree = ast.parse(src)
        fn = next(n for n in tree.body if isinstance(n, ast.FunctionDef) and n.name == c["symbol"])
        ctx = tg.referenced_context(src, tree, fn)
        if ctx:
            enriched += 1
            ctx_chars.append(len(ctx))
    os.environ.pop("ETHER_GROW_CONTEXT", None)
    return {
        "candidates_before": len(before),
        "candidates_after_side_effect_filter": len(after),
        "side_effect_filtered": len(before) - len(after),
        "candidates_with_referenced_context": enriched,
        "share_enriched": round(enriched / max(1, len(after)), 3),
        "median_context_chars": sorted(ctx_chars)[len(ctx_chars) // 2] if ctx_chars else 0,
    }


def replay_lint_ext_v2() -> Dict[str, Any]:
    from core.agent import goal_supply

    os.environ.pop("ETHER_SUPPLY_LINT_V2", None)
    os.environ.pop("ETHER_SUPPLY_LINT_RULES", None)
    g1 = goal_supply.lint_ext(ROOT)
    os.environ["ETHER_SUPPLY_LINT_V2"] = "1"
    g2 = goal_supply.lint_ext(ROOT)
    os.environ.pop("ETHER_SUPPLY_LINT_V2", None)
    by_rule: Dict[str, int] = {}
    for g in g2:
        r = str(g.get("rule") or "?")
        by_rule[r] = by_rule.get(r, 0) + 1
    return {
        "goals_before": len(g1),
        "goals_after": len(g2),
        "added_goals": len(g2) - len(g1),
        "by_rule": dict(sorted(by_rule.items(), key=lambda kv: -kv[1])),
    }


def main(argv: List[str] | None = None) -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--out", default="docs/results/batch24/replay.json")
    a = ap.parse_args(argv)
    out = {
        "live": LIVE,
        "route_ledger": replay_route_ledger(),
        "dedup_retry": replay_dedup_retry(),
        "test_growth": replay_test_growth(),
        "lint_ext_v2": replay_lint_ext_v2(),
    }
    p = ROOT / a.out
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(json.dumps(out, indent=2) + "\n", encoding="utf-8")
    print(json.dumps(out, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
