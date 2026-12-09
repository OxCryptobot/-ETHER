#!/usr/bin/env python3
"""Batch 19 replay on recorded host data (tests/fixtures/batch19, copied from origin's artifacts history of 12-09).

1. pass breakdown: per published host pass, seconds in the scan shard, the batch 18 prune, the graded attempts
   (recent rows inside the pass window) and the rest. Measured from the artifacts.
2. lazy baseline for every goal: rows that paid an eager baseline (cache stored / off / miss, no lazy skip) and ended
   before the target could pass (no function, no change, syntax, structure / swarm blocked, target reject). With
   ETHER_LAZY_BASELINE_ALL the baseline would not have run for them. Rows without t_baseline_s (pre batch 17) get
   secs - median model secs as their baseline (ESTIMATE).
3. prune policy: batch 18 = every open node every 1800 s (host: 70 nodes in 518 s); batch 19 = once per code tree,
   at most ETHER_PRUNE_MAX_NODES per run. ESTIMATE per day from the recorded node cost and the code changes per day.

usage: python scripts/batch19_replay.py [--fixtures tests/fixtures/batch19]
"""
from __future__ import annotations

import argparse
import json
import statistics
from datetime import datetime
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
FIX = ROOT / "tests" / "fixtures" / "batch19"
PRE_TARGET = ("no_function", "no_edit", "structure_blocked", "swarm_blocked", "duplicate_reply", "rejected")


def _t(ts: str) -> float:
    return datetime.fromisoformat(str(ts).replace("_00:00", "+00:00")).timestamp()


def pass_breakdown(passes, rows):
    out = []
    for p in passes:
        if not p.get("ts") or not p.get("pass_s"):
            continue
        t0, t1 = _t(p["ts"]), _t(p["ts"]) + float(p["pass_s"])
        att = [r for r in rows if r.get("ts") and t0 <= _t(r["ts"]) <= t1 + 5]
        a = round(sum(float(r.get("secs") or 0) for r in att), 1)
        scan = float(p.get("scan_s") or 0)
        prune = float((p.get("prune") or {}).get("secs") or 0)
        out.append({"ts": p["ts"][:16], "pass_s": p["pass_s"], "scan_s": scan, "prune_s": prune,
                    "attempt_rows": len(att), "attempt_s": a,
                    "other_s": round(float(p["pass_s"]) - scan - prune - a, 1)})
    covered = [x for x in out if x["attempt_rows"]]
    tot = sum(x["pass_s"] for x in covered) or 1.0
    share = {k: round(sum(x[k] for x in covered) / tot, 3) for k in ("scan_s", "prune_s", "attempt_s", "other_s")}
    return {"passes": out, "covered_passes": len(covered), "share_of_pass_time": share}


def lazy_all(rows):
    models = [float(r["t_model_s"]) for r in rows if r.get("t_model_s")]
    med_model = statistics.median(models) if models else 40.0
    hit = []
    for r in rows:
        note = str(r.get("note") or "")
        if r.get("baseline_cache") not in ("stored", "off", "miss"):
            continue
        if not note.startswith(PRE_TARGET):
            continue
        base = r.get("t_baseline_s")
        est = base is None
        base = float(base) if base is not None else max(0.0, float(r.get("secs") or 0) - med_model)
        hit.append({"ts": str(r.get("ts"))[:16], "goal_kind": r.get("goal_kind"), "note": note[:30],
                    "secs": r.get("secs"), "baseline_s": round(base, 1), "estimated": est})
    # batch 19's own target: rows recorded with batch 17 telemetry (t_model_s) that still paid an eager baseline,
    # i.e. the goals batch 17 left baseline-first (lint, abort on record, whole-suite guard). Measured, no estimate.
    post = [r for r in rows if r.get("t_model_s") is not None]
    p_hit = [r for r in post if r.get("baseline_cache") in ("stored", "off", "miss") and r.get("t_baseline_s")
             and (str(r.get("note") or "").startswith(PRE_TARGET) or "baseline_timeout" in str(r.get("note") or ""))]
    p_all = sum(float(r.get("secs") or 0) + (float(r.get("t_baseline_s") or 0) if not r.get("secs") else 0)
                for r in post)
    p_saved = sum(float(r["t_baseline_s"]) for r in p_hit)
    post17 = {"rows": len(post), "eager_rows": len(p_hit), "baseline_s_saved": round(p_saved, 1),
              "attempt_s": round(p_all, 1), "share_saved": round(p_saved / p_all, 3) if p_all else 0.0,
              "detail": [{"ts": str(r.get("ts"))[:16], "goal_kind": r.get("goal_kind"), "note": str(r.get("note"))[:30],
                          "t_baseline_s": r.get("t_baseline_s")} for r in p_hit]}
    before = sum(float(h["secs"] or 0) for h in hit)
    saved = sum(h["baseline_s"] for h in hit)
    all_s = sum(float(r.get("secs") or 0) for r in rows)
    return {"rows": len(rows), "eager_pre_target_rows": len(hit), "secs_before": round(before, 1),
            "secs_after": round(before - saved, 1), "baseline_s_saved": round(saved, 1),
            "share_of_all_attempt_secs": round(saved / all_s, 3) if all_s else 0.0,
            "median_model_s": round(med_model, 1), "post_batch17": post17, "detail": hit}


def prune(passes, max_nodes=16, every_s=1800.0, code_changes_per_day=3):
    rec = [p["prune"] for p in passes if p.get("prune") and p["prune"].get("nodes")]
    if not rec:
        return {}
    per_node = sum(float(r["secs"]) for r in rec) / sum(int(r["nodes"]) for r in rec)
    nodes = int(rec[-1]["nodes"])
    runs_day = 86400.0 / every_s
    before = runs_day * nodes * per_node
    after = code_changes_per_day * nodes * per_node  # every node once per code tree, spread over runs
    per_run_cap = max_nodes * per_node
    return {"recorded_runs": len(rec), "secs_per_node": round(per_node, 2), "open_nodes": nodes,
            "before_s_per_day": round(before), "after_s_per_day": round(after),
            "after_max_s_per_run": round(per_run_cap), "before_s_per_run": round(nodes * per_node),
            "assumed_code_changes_per_day": code_changes_per_day,
            "note": "ESTIMATE: node cost from the host's recorded prune run(s); the host commits no code between "
                    "batches (0 keeps on 12-09), so the code tree changes only when a batch lands."}


def main(argv=None) -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--fixtures", default=str(FIX))
    a = ap.parse_args(argv)
    fx = Path(a.fixtures)
    passes = json.loads((fx / "host_passes.json").read_text(encoding="utf-8"))
    rows = json.loads((fx / "recent_rows.json").read_text(encoding="utf-8"))
    out = {"pass_breakdown": pass_breakdown(passes, rows), "lazy_all": lazy_all(rows), "prune": prune(passes)}
    print(json.dumps(out, indent=1))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
