"""Batch 32 offline replay benchmark: measures all four pillars and writes docs/results/batch32/replay.json."""
from __future__ import annotations

import json
import os
import random
import sys
from pathlib import Path
from typing import Any, Dict, List

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))


def _bench_route_yield() -> Dict[str, Any]:
    from core.agent import repair_ledger, route_share

    ls = json.loads((ROOT / "artifacts" / "learning_summary.json").read_text(encoding="utf-8"))
    by_via = (ls.get("metrics") or {}).get("by_via") or {}
    # Reconstruct proportional graded stream matching live 1650 learning_summary.json counts
    rows: List[Dict[str, Any]] = []
    harm_ids = set()
    # Live counts: type_check 12/596 (with 5 harmful in ledger), lint 22/315 (with 6 harmful), test_growth 7/28 (0 harmful)
    spec = [
        ("type_check", int(by_via.get("type_check", {}).get("attempts", 596)), int(by_via.get("type_check", {}).get("kept", 12)), 45.0, 5),
        ("lint", int(by_via.get("lint", {}).get("attempts", 315)), int(by_via.get("lint", {}).get("kept", 22)), 40.0, 6),
        ("test_growth", int(by_via.get("test_growth", {}).get("attempts", 28)), int(by_via.get("test_growth", {}).get("kept", 7)), 55.0, 0),
    ]
    for via, n, kept, secs, n_harm in spec:
        for i in range(n):
            k = i < kept
            gid = f"{via}_sim_{i}"
            if k and i < n_harm:
                harm_ids.add(gid)
            rows.append({"via": via, "goal": gid, "kind": "pass" if k else "fail",
                         "tests_ok": k, "regressions": 0, "secs": secs})
    rng = random.Random(32)
    rng.shuffle(rows)
    routes = ["type_check", "lint", "test_growth"]

    os.environ["ETHER_ROUTE_YIELD_BUDGET"] = "0"
    off = route_share.allocate(rows, routes=routes, harmful_ids=harm_ids)
    os.environ["ETHER_ROUTE_YIELD_BUDGET"] = "1"
    on = route_share.allocate(rows, routes=routes, harmful_ids=harm_ids)
    os.environ.pop("ETHER_ROUTE_YIELD_BUDGET", None)

    off_kph = route_share.expected_kph(on, {v: off[v]["target"] for v in routes})
    on_kph = route_share.expected_kph(on, {v: on[v]["target"] for v in routes})
    return {
        "routes": routes,
        "harmful_subtracted": len(harm_ids),
        "live_ledger_entries": len(repair_ledger.entries(ROOT)),
        "off_targets": {v: off[v]["target"] for v in routes},
        "on_targets": {v: on[v]["target"] for v in routes},
        "on_capped": {v: on[v]["capped"] for v in routes},
        "expected_verified_kph_off": off_kph,
        "expected_verified_kph_on": on_kph,
        "expected_kph_lift_pct": round((on_kph - off_kph) / off_kph * 100.0, 2) if off_kph else 0.0,
    }


def _bench_grow_exemplars() -> Dict[str, Any]:
    from core.agent import test_growth

    grown_files = sorted((ROOT / "tests" / "grown").glob("test_grown_*.py"))
    os.environ["ETHER_GROW_MODEL_EXEMPLARS"] = "1"
    hits = 0
    ex_lens = []
    for p in grown_files[:10]:
        goal = {"id": p.stem, "symbol": p.stem.replace("test_grown_", ""), "test_file": p.relative_to(ROOT).as_posix()}
        ex = test_growth.select_exemplar(ROOT, goal)
        if ex:
            hits += 1
            ex_lens.append(len(ex))
    os.environ.pop("ETHER_GROW_MODEL_EXEMPLARS", None)
    sample_tail = "tests/grown/t.py:9: in test_fn\n>       assert fn('a') == 'b'\nE       AssertionError: assert 'c' == 'b'\nFAILED tests/grown/t.py::test_fn\n"
    extracted = test_growth.extract_pytest_failure(sample_tail)
    return {
        "grown_files_available": len(grown_files),
        "targets_tested": min(10, len(grown_files)),
        "exemplar_hits": hits,
        "avg_exemplar_chars": round(sum(ex_lens) / len(ex_lens), 1) if ex_lens else 0.0,
        "surgical_failure_extracted": "AssertionError" in extracted and "FAILED" in extracted,
    }


def _bench_lab_sequential() -> Dict[str, Any]:
    from functools import lru_cache
    from core.agent import learn_stats

    @lru_cache(maxsize=None)
    def _pb(kb: int, nb: int, ka: int, na: int) -> float:
        return float(learn_stats.p_better(kb, nb, ka, na, draws=2000))

    def _sim(p_a: float, p_b: float, trials: int = 200, sequential: bool = True) -> Dict[str, Any]:
        rng = random.Random(3200)
        b_wins, a_wins, inconc = 0, 0, 0
        total_n = 0
        for _ in range(trials):
            ka = kb = 0
            decided = False
            for n in range(1, 121):  # up to 120 per arm = 240 total
                ka += 1 if rng.random() < p_a else 0
                kb += 1 if rng.random() < p_b else 0
                if sequential and n >= 20 and n < 40 and n % 10 == 0:
                    p = _pb(kb, n, ka, n)
                    if p >= 0.985:
                        b_wins += 1
                        total_n += 2 * n
                        decided = True
                        break
                    if p <= 0.025:
                        a_wins += 1
                        total_n += 2 * n
                        decided = True
                        break
                elif n >= 40 and n % 10 == 0:
                    p = _pb(kb, n, ka, n)
                    if p >= 0.95:
                        b_wins += 1
                        total_n += 2 * n
                        decided = True
                        break
                    if p <= 0.05:
                        a_wins += 1
                        total_n += 2 * n
                        decided = True
                        break
            if not decided:
                inconc += 1
                total_n += 240
        return {
            "trials": trials,
            "b_win_rate": round(b_wins / trials, 4),
            "a_win_rate": round(a_wins / trials, 4),
            "inconclusive_rate": round(inconc / trials, 4),
            "avg_total_attempts": round(total_n / trials, 1),
        }

    null_off = _sim(0.04, 0.04, trials=200, sequential=False)
    null_on = _sim(0.04, 0.04, trials=200, sequential=True)
    lift_off = _sim(0.04, 0.10, trials=200, sequential=False)
    lift_on = _sim(0.04, 0.10, trials=200, sequential=True)
    strong_off = _sim(0.04, 0.20, trials=200, sequential=False)
    strong_on = _sim(0.04, 0.20, trials=200, sequential=True)
    speedup = round((lift_off["avg_total_attempts"] - lift_on["avg_total_attempts"]) / lift_off["avg_total_attempts"] * 100.0, 2)
    strong_speedup = round((strong_off["avg_total_attempts"] - strong_on["avg_total_attempts"]) / strong_off["avg_total_attempts"] * 100.0, 2)
    return {
        "null_4pct_vs_4pct": {"fixed": null_off, "sequential": null_on},
        "lift_4pct_to_10pct": {"fixed": lift_off, "sequential": lift_on, "attempts_reduction_pct": speedup},
        "strong_lift_4pct_to_20pct": {"fixed": strong_off, "sequential": strong_on, "attempts_reduction_pct": strong_speedup},
    }


def _bench_type_micro_hints() -> Dict[str, Any]:
    from core.agent import lint_hints

    cases = [
        {"id": "type_list_item_a", "checker": "mypy", "file": "core/agent/route_share.py", "symbol": "allocate",
         "error": 'core/agent/route_share.py:10: error: List item 0 has incompatible type "str"; expected "int"  [list-item]'},
        {"id": "type_dict_item_a", "checker": "mypy", "file": "core/agent/route_share.py", "symbol": "allocate",
         "error": 'core/agent/route_share.py:10: error: Dict entry 0 has incompatible type "str": "int"; expected "str": "str"  [dict-item]'},
        {"id": "type_union_attr_a", "checker": "mypy", "file": "core/agent/route_share.py", "symbol": "allocate",
         "error": 'core/agent/route_share.py:10: error: Item "None" of "Optional[str]" has no attribute "strip"  [union-attr]'},
        {"id": "type_assignment_a", "checker": "mypy", "file": "core/agent/route_share.py", "symbol": "allocate",
         "error": 'core/agent/route_share.py:10: error: Incompatible types in assignment (expression has type "float", variable has type "int")  [assignment]'},
        {"id": "type_no_redef_a", "checker": "mypy", "file": "core/agent/route_share.py", "symbol": "allocate",
         "error": 'core/agent/route_share.py:10: error: Name "x" already defined on line 4  [no-redef]'},
    ]
    os.environ["ETHER_TYPE_MICRO_HINTS"] = "1"
    hints_hit = sum(1 for c in cases if lint_hints.type_micro_hint(ROOT, c))
    sanity_catches = 0
    if lint_hints.check_type_patch_sanity("def f(x):\n    a = x\n    return a\n", "def f(x):\n    a = x  # type: ignore\n    return a\n", cases[0]):
        sanity_catches += 1
    if lint_hints.check_type_patch_sanity("def allocate(x):\n    a = x\n    return a\n", "def allocate(x):\n    pass\n", cases[0]):
        sanity_catches += 1
    clean_ok = not lint_hints.check_type_patch_sanity("def f(x):\n    a = x\n    return a\n", "def f(x: int) -> int:\n    a = x\n    return a\n", cases[0])
    os.environ.pop("ETHER_TYPE_MICRO_HINTS", None)
    return {
        "cases": len(cases),
        "micro_hints_generated": hints_hit,
        "sanity_catches": f"{sanity_catches}/2",
        "clean_patch_allowed": clean_ok,
    }


def main() -> None:
    out_dir = ROOT / "docs" / "results" / "batch32"
    out_dir.mkdir(parents=True, exist_ok=True)
    result = {
        "batch": 32,
        "pillar1_route_yield_budget": _bench_route_yield(),
        "pillar2_grow_model_exemplars": _bench_grow_exemplars(),
        "pillar3_strategy_lab_sequential": _bench_lab_sequential(),
        "pillar4_type_micro_hints": _bench_type_micro_hints(),
    }
    out_path = out_dir / "replay.json"
    out_path.write_text(json.dumps(result, indent=2) + "\n", encoding="utf-8")
    print(json.dumps(result, indent=2))


if __name__ == "__main__":
    main()
