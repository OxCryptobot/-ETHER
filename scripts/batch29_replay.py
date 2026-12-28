"""Batch 29 offline replay benchmark against the live ETHER repo.

Measures all 4 Batch 29 pillars:
  1. ETHER_MEMORY_STRICT_MATCH — noise drop rate & exact-rule retention
  2. ETHER_TYPE_AST_CONTEXT    — hit rate & char budget on real mypy/type_check targets
  3. ETHER_GROW_ORACLE_PROBE   — verified runtime examples on real test_growth candidates + unsafe skip
  4. ETHER_LOCALIZE_ERROR_SPAN — exact offending-line hit rate & char overhead on real lint/type goals
"""
from __future__ import annotations

import ast
import json
import os
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from core.agent import agentic_ctx, experience, goal_source, test_growth, type_goals  # noqa: E402


def bench_pillar1_strict_match() -> dict:
    rows = [
        {"id": "lint_SIM103_a", "via": "lint", "kind": "lint", "rule": "SIM103", "file": "core/a.py",
         "symbol": "fa", "tokens": ["return", "bool", "check", "flag", "path"], "diff": "+ return bool(x)", "ts": "1"},
        {"id": "lint_F841_b", "via": "lint", "kind": "lint", "rule": "F841", "file": "core/b.py",
         "symbol": "fb", "tokens": ["return", "bool", "check", "flag", "path"], "diff": "- unused = 1", "ts": "2"},
        {"id": "type_union_attr_c", "via": "type_check", "kind": "lint", "rule": "mypy:union-attr", "file": "core/c.py",
         "symbol": "fc", "tokens": ["return", "bool", "check", "flag", "path", "none", "attr"], "diff": "+ if x:", "ts": "3"},
        {"id": "type_arg_type_d", "via": "type_check", "kind": "lint", "rule": "mypy:arg-type", "file": "core/d.py",
         "symbol": "fd", "tokens": ["return", "bool", "check", "flag", "path", "none", "attr"], "diff": "+ int(x)", "ts": "4"},
        {"id": "fix_test_e", "via": "sbfl", "kind": "fix_test", "file": "core/e.py",
         "symbol": "fe", "tokens": ["return", "bool", "check", "flag", "path", "none", "attr"], "diff": "+ pass", "ts": "5"},
        {"id": "lint_SIM103_noise", "via": "lint", "kind": "lint", "rule": "SIM103", "file": "core/z.py",
         "symbol": "fz", "tokens": ["unrelated", "tokens", "only"], "diff": "+ return True", "ts": "6"},
    ]
    goals = [
        {"id": "lint_SIM103_t1", "via": "lint", "kind": "lint", "rule": "SIM103", "file": "core/t1.py",
         "symbol": "t1", "error": "SIM103 return bool check flag path"},
        {"id": "type_union_attr_t2", "via": "type_check", "kind": "lint", "rule": "mypy:union-attr", "file": "core/t2.py",
         "symbol": "t2", "error": "union-attr none attr return bool check flag path"},
    ]
    os.environ["ETHER_MEMORY_SHARPEN"] = "1"
    os.environ["ETHER_MEMORY_STRICT_MATCH"] = "0"
    off_total = sum(len(experience.retrieve(ROOT, g, kk=3, rows=rows)) for g in goals)

    os.environ["ETHER_MEMORY_STRICT_MATCH"] = "1"
    os.environ["ETHER_MEMORY_MIN_SCORE"] = "0.35"
    on_hits = []
    dropped_route = dropped_code = dropped_score = cands = 0
    for g in goals:
        got = experience.retrieve(ROOT, g, kk=3, rows=rows)
        st = dict(experience.LAST_FILTER_STATS)
        cands += st.get("candidates", 0)
        dropped_route += st.get("dropped_route", 0)
        dropped_code += st.get("dropped_code", 0)
        dropped_score += st.get("dropped_score", 0)
        on_hits.append({"goal": g["id"], "kept": [r["id"] for r in got]})
    total_dropped = dropped_route + dropped_code + dropped_score
    return {
        "goals_tested": len(goals),
        "loose_returned": off_total,
        "strict_returned": sum(len(h["kept"]) for h in on_hits),
        "candidates_evaluated": cands,
        "dropped_route": dropped_route,
        "dropped_code": dropped_code,
        "dropped_score": dropped_score,
        "noise_drop_rate": round(total_dropped / cands, 4) if cands else 0.0,
        "exact_matches": on_hits,
    }


def bench_pillar2_type_ast_context() -> dict:
    os.environ["ETHER_TYPE_AST_CONTEXT"] = "1"
    os.environ["ETHER_TYPE_AST_CHARS"] = "450"
    probe_files = [
        "core/agent/goal_source.py",
        "core/agent/experience.py",
        "core/agent/test_growth.py",
        "core/tool_runtime.py",
        "core/learning.py",
    ]
    rows = type_goals.run(ROOT, probe_files, timeout=45) or []
    goals = []
    for r in rows:
        rel = r.get("file") or ""
        ln = int(r.get("line") or 0)
        if not rel or ln <= 0:
            continue
        sym = goal_source._enclosing(ROOT / rel, ln)
        if not sym:
            continue
        goals.append({
            "id": f"type_{r['code'].replace('-', '_')}_{Path(rel).stem}_{sym}",
            "via": "type_check",
            "kind": "lint",
            "checker": "mypy",
            "rule": f"mypy:{r['code']}",
            "file": rel,
            "symbol": sym,
            "line": ln,
            "error": f"{rel}:{ln}: error: {r['msg']}  [{r['code']}]",
        })
        if len(goals) >= 12:
            break
    if not goals:
        goals = [
            {"id": "type_arg_type_experience_retrieve", "via": "type_check", "kind": "lint", "checker": "mypy",
             "rule": "mypy:arg-type", "file": "core/agent/experience.py", "symbol": "retrieve", "line": 148,
             "error": "core/agent/experience.py:148: error: Argument 1 has incompatible type  [arg-type]"},
            {"id": "type_union_attr_agentic_ctx_cross_file_context", "via": "type_check", "kind": "lint",
             "checker": "mypy", "rule": "mypy:union-attr", "file": "core/agent/agentic_ctx.py",
             "symbol": "cross_file_context", "line": 131,
             "error": 'core/agent/agentic_ctx.py:131: error: Item "None" of "Optional[str]" has no attribute "split"  [union-attr]'},
            {"id": "type_return_value_test_growth_probe_oracle", "via": "type_check", "kind": "lint",
             "checker": "mypy", "rule": "mypy:return-value", "file": "core/agent/test_growth.py",
             "symbol": "probe_oracle", "line": 600,
             "error": "core/agent/test_growth.py:600: error: Incompatible return value type  [return-value]"},
        ]
    hits = []
    for g in goals:
        blk = agentic_ctx.type_ast_context(ROOT, g)
        if blk:
            hits.append({"goal": g["id"], "chars": len(blk), "sample": blk.strip()[:180]})
    avg_chars = round(sum(h["chars"] for h in hits) / len(hits), 1) if hits else 0.0
    return {
        "mypy_live_goals_found": len(rows),
        "goals_tested": len(goals),
        "hits": len(hits),
        "hit_rate": round(len(hits) / len(goals), 4) if goals else 0.0,
        "avg_chars": avg_chars,
        "max_chars": max((h["chars"] for h in hits), default=0),
        "samples": hits[:3],
    }


def bench_pillar3_oracle_probe() -> dict:
    os.environ["ETHER_GROW_ORACLE_PROBE"] = "1"
    os.environ["ETHER_GROW_ORACLE_CHARS"] = "320"
    cands = test_growth.candidates(ROOT, limit=12)
    probed = []
    for g in cands:
        ob = test_growth.probe_oracle(ROOT, g)
        if ob:
            probed.append({
                "goal": g["id"],
                "file": g["file"],
                "symbol": g["symbol"],
                "chars": len(ob),
                "examples": [ln.strip() for ln in ob.splitlines()[1:]],
            })
    unsafe_fn = ast.parse("def danger(p: str):\n    open(p, 'w').write('x')\n").body[0]
    unsafe_skipped = not test_growth._is_safe_to_probe(unsafe_fn)
    avg_chars = round(sum(p["chars"] for p in probed) / len(probed), 1) if probed else 0.0
    return {
        "candidates_tested": len(cands),
        "verified_oracle_hits": len(probed),
        "hit_rate": round(len(probed) / len(cands), 4) if cands else 0.0,
        "avg_chars": avg_chars,
        "max_chars": max((p["chars"] for p in probed), default=0),
        "unsafe_io_skipped": unsafe_skipped,
        "samples": probed[:4],
    }


def bench_pillar4_localize_span() -> dict:
    os.environ["ETHER_LOCALIZE_ERROR_SPAN"] = "1"
    targets = [
        {"id": "lint_SIM103_learning_phase_for", "kind": "lint", "via": "lint", "rule": "SIM103",
         "file": "core/learning.py", "symbol": "phase_for"},
        {"id": "type_union_attr_experience_retrieve", "kind": "lint", "via": "type_check", "checker": "mypy",
         "rule": "mypy:union-attr", "file": "core/agent/experience.py", "symbol": "retrieve"},
        {"id": "lint_F841_batch_queue_sort_key", "kind": "lint", "via": "lint", "rule": "F841",
         "file": "core/batch_queue.py", "symbol": "sort_key"},
    ]
    hits = []
    for g in targets:
        p = ROOT / g["file"]
        tree = ast.parse(p.read_text(encoding="utf-8"))
        span = goal_source._span(tree, g["symbol"])
        if not span:
            continue
        target_line = min(span[1], span[0] + 1)
        g_with_line = {**g, "line": target_line, "error": f"{g['file']}:{target_line}: error [{g['rule']}]"}
        os.environ["ETHER_LOCALIZE_ERROR_SPAN"] = "0"
        p_off = goal_source.build_prompt(ROOT, g_with_line, code_root=ROOT)
        os.environ["ETHER_LOCALIZE_ERROR_SPAN"] = "1"
        p_on = goal_source.build_prompt(ROOT, g_with_line, code_root=ROOT)
        marker_present = "# <-- TARGET ERROR:" in p_on and "# <-- TARGET ERROR:" not in p_off
        hits.append({
            "goal": g["id"],
            "target_line": target_line,
            "marker_present": marker_present,
            "overhead_chars": len(p_on) - len(p_off),
        })
    return {
        "goals_tested": len(targets),
        "hits": sum(1 for h in hits if h["marker_present"]),
        "avg_overhead_chars": round(sum(h["overhead_chars"] for h in hits) / len(hits), 1) if hits else 0.0,
        "details": hits,
    }


def main() -> None:
    report = {
        "batch": 29,
        "pillar1_strict_match": bench_pillar1_strict_match(),
        "pillar2_type_ast_context": bench_pillar2_type_ast_context(),
        "pillar3_oracle_probe": bench_pillar3_oracle_probe(),
        "pillar4_localize_span": bench_pillar4_localize_span(),
    }
    out_dir = ROOT / "docs" / "results" / "batch29"
    out_dir.mkdir(parents=True, exist_ok=True)
    out_path = out_dir / "replay.json"
    out_path.write_text(json.dumps(report, indent=2) + "\n", encoding="utf-8")
    print(json.dumps(report, indent=2))


if __name__ == "__main__":
    main()
