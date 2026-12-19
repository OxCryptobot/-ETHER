"""Offline Batch 26 benchmark / replay: measures all 4 Batch 26 pillars on the live repo."""
from __future__ import annotations

import json
import os
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))


def main() -> None:
    from core.agent import cross_file_type, exemplars, experience, gate_stages, impact, learn_stats, outcome

    # 1. Pillar 1: Safe Dynamic Baseline Caching coverage on all tests/test_*.py
    g = impact.graph(ROOT)
    all_tests = sorted(f for f in g["files"] if f.startswith("tests/test_"))
    uncertain = [t for t in all_tests if t in g["uncertain"]]
    os.environ["ETHER_BASELINE_FILE_CACHE"] = "1"
    os.environ["ETHER_BASELINE_DYNAMIC_CACHE"] = "0"
    cacheable_before = sum(1 for t in all_tests if gate_stages.file_key(ROOT, g, t, "g"))
    os.environ["ETHER_BASELINE_DYNAMIC_CACHE"] = "1"
    newly_cacheable = [t for t in uncertain if gate_stages.file_key(ROOT, g, t, "g")]
    still_uncacheable = [t for t in uncertain if t not in newly_cacheable]
    cacheable_after = cacheable_before + len(newly_cacheable)

    # 2. Pillar 2: Coordinated 2-file type_check eligibility on live mypy scan of core/agent
    from core.agent import type_goals

    os.environ["ETHER_SUPPLY_TYPE_EXT"] = "1"
    tc_goals = type_goals.goals(ROOT, dirs=("core",))
    cross_eligible = [
        {"goal": row["id"], "primary": row["file"], "secondary": sec["file"] + ":" + sec["symbol"]}
        for row in tc_goals
        for sec in [cross_file_type.callee_target(ROOT, row)]
        if sec is not None
    ]

    # 3. Pillar 3: Error-code match precision on live exemplar library (or deterministic mypy/ruff benchmark if empty)
    ex_rows = exemplars.load(ROOT)
    if not ex_rows:
        ex_rows = [
            {"id": f"type_{c.replace('-', '_')}_{i}", "kind": "lint", "via": "type_check",
             "rule": f"mypy:{c}", "file": f"core/m{i}.py",
             "tokens": ["core", "agent", "type", "error", "value", "return", "dict"], "diff": f"-a\n+b_{c}_{i}"}
            for c in ("arg-type", "attr-defined", "call-arg", "union-attr", "assignment")
            for i in (1, 2)
        ] + [
            {"id": f"lint_{c}_{i}", "kind": "lint", "via": "lint",
             "rule": c, "file": f"core/l{i}.py",
             "tokens": ["core", "agent", "lint", "check", "value", "loop"], "diff": f"-x\n+y_{c}_{i}"}
            for c in ("B905", "F841", "B006")
            for i in (1, 2)
        ]
    coded_rows = [r for r in ex_rows if experience.error_code_of(r)]
    exact_before = 0
    exact_after = 0
    eval_n = 0
    for target in coded_rows:
        code = experience.error_code_of(target)
        peers = [r for r in ex_rows if r.get("id") != target.get("id")]
        if not any(experience.error_code_of(r) == code for r in peers):
            continue
        eval_n += 1
        df: dict = {}
        for r in peers:
            for tok in set(r.get("tokens") or []):
                df[tok] = df.get(tok, 0) + 1
        os.environ["ETHER_MEMORY_SHARPEN"] = "0"
        s0 = sorted(((experience.score(target, r, df, len(peers)), r) for r in peers), key=lambda x: x[0], reverse=True)
        if s0 and s0[0][0] > 0 and experience.error_code_of(s0[0][1]) == code:
            exact_before += 1
        os.environ["ETHER_MEMORY_SHARPEN"] = "1"
        s1 = sorted(((experience.score(target, r, df, len(peers)), r) for r in peers), key=lambda x: x[0], reverse=True)
        if s1 and s1[0][0] > 0 and experience.error_code_of(s1[0][1]) == code:
            exact_after += 1

    # 4. Pillar 4: Learn stats v2 7-day telemetry snapshot
    os.environ["ETHER_LEARN_STATS_V2"] = "1"
    v2 = learn_stats.v2_window(ROOT, outcome.trajectories(ROOT))

    out = {
        "pillar1_dynamic_cache": {
            "total_test_files": len(all_tests),
            "uncertain_before": len(uncertain),
            "cacheable_before": cacheable_before,
            "cacheable_after": cacheable_after,
            "newly_cacheable_n": len(newly_cacheable),
            "newly_cacheable": newly_cacheable,
            "still_uncacheable_n": len(still_uncacheable),
            "still_uncacheable": still_uncacheable,
            "coverage_before_pct": round(100.0 * cacheable_before / max(1, len(all_tests)), 1),
            "coverage_after_pct": round(100.0 * cacheable_after / max(1, len(all_tests)), 1),
        },
        "pillar2_cross_file_type": {
            "queue_type_check_goals": len(tc_goals),
            "cross_file_eligible_n": len(cross_eligible),
            "sample_eligible": cross_eligible[:8],
        },
        "pillar3_memory_sharpen": {
            "exemplars_total": len(ex_rows),
            "exemplars_with_code": len(coded_rows),
            "eval_queries": eval_n,
            "top1_exact_code_before": exact_before,
            "top1_exact_code_after": exact_after,
            "top1_precision_before_pct": round(100.0 * exact_before / max(1, eval_n), 1) if eval_n else 0.0,
            "top1_precision_after_pct": round(100.0 * exact_after / max(1, eval_n), 1) if eval_n else 0.0,
        },
        "pillar4_learn_stats_v2": v2,
    }
    out_path = ROOT / "docs" / "results" / "batch26" / "replay.json"
    out_path.parent.mkdir(parents=True, exist_ok=True)
    out_path.write_text(json.dumps(out, indent=2) + "\n", encoding="utf-8")
    print(json.dumps(out, indent=2))


if __name__ == "__main__":
    main()
