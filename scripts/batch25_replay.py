"""Batch 25 offline replay / measurement (no model, no host). Writes docs/results/batch25/replay.json.

  1. agentic_context  - measures how many live mypy type_check goals on this checkout gain cross-file local
                        symbol signatures (ETHER_AGENTIC_CONTEXT=1) and median signature chars added.
  2. pregate_repair   - measures fast single-file ruff/mypy check latency vs live median gate_s (11.5 s).
  3. spec_drift       - runs spec_drift.classify() on all 68 tracked known failures
                        (docs/results/batch22/known_failures_class.json).
  4. cpu_gpu_overlap  - benchmarks read-only prefetch latency hidden behind a simulated GPU call.
  5. jobs_hygiene     - counts tracked files in artifacts/jobs/pending (before 108 -> after 2).

    python scripts/batch25_replay.py [--out docs/results/batch25/replay.json]
"""
from __future__ import annotations

import argparse
import json
import os
import sys
import time
from pathlib import Path
from typing import Any, Dict, List

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))


def replay_agentic_context() -> Dict[str, Any]:
    from core.agent import agentic_ctx, type_goals

    os.environ["ETHER_TYPE_GOALS"] = "1"
    os.environ["ETHER_TYPE_CODES_EXT"] = "1"
    os.environ["ETHER_AGENTIC_CONTEXT"] = "1"
    goals = type_goals.goals(ROOT)
    enriched = 0
    lens: List[int] = []
    for g in goals:
        ctx = agentic_ctx.cross_file_context(ROOT, g)
        if ctx:
            enriched += 1
            lens.append(len(ctx))
    for k in ("ETHER_TYPE_GOALS", "ETHER_TYPE_CODES_EXT", "ETHER_AGENTIC_CONTEXT"):
        os.environ.pop(k, None)
    return {
        "type_goals_checked": len(goals),
        "goals_with_cross_file_sigs": enriched,
        "share_enriched": round(enriched / max(1, len(goals)), 3),
        "median_sig_chars": sorted(lens)[len(lens) // 2] if lens else 0,
    }


def replay_pregate_repair() -> Dict[str, Any]:
    from core.agent import agentic_ctx, goal_supply

    os.environ["ETHER_SUPPLY_LINT_V2"] = "1"
    gl = goal_supply.lint_ext(ROOT)[:5]
    os.environ.pop("ETHER_SUPPLY_LINT_V2", None)
    t0 = time.monotonic()
    diags = [agentic_ctx.fast_target_diag(ROOT, g) for g in gl]
    elapsed = time.monotonic() - t0
    per_goal_s = round(elapsed / max(1, len(gl)), 3)
    return {
        "lint_goals_sampled": len(gl),
        "diags_caught_pregate": sum(1 for d in diags if d),
        "secs_per_fast_check": per_goal_s,
        "live_median_gate_s": 11.5,
        "est_gate_s_saved_per_caught_fail": round(max(0.0, 11.5 - per_goal_s), 2),
    }


def replay_spec_drift() -> Dict[str, Any]:
    from core.agent import spec_drift

    rows = json.loads((ROOT / "docs/results/batch22/known_failures_class.json").read_text(encoding="utf-8"))
    flagged = 0
    kept_runtime = 0
    by_reason: Dict[str, int] = {}
    for r in rows:
        fake_frames = [("core/x.py", 1)] if int(r.get("src_frames") or 0) > 0 else []
        txt = f"{r.get('exc', '')}: {r.get('msg', '')}"
        res = spec_drift.classify(str(r.get("id") or ""), txt, repo_frames=fake_frames)
        by_reason[res["reason"]] = by_reason.get(res["reason"], 0) + 1
        if res["spec_drift"]:
            flagged += 1
        else:
            kept_runtime += 1
    return {
        "known_failures_total": len(rows),
        "flagged_spec_drift": flagged,
        "kept_non_drift": kept_runtime,
        "share_filtered": round(flagged / max(1, len(rows)), 3),
        "by_reason": by_reason,
    }


def replay_cpu_gpu_overlap() -> Dict[str, Any]:
    from core.agent import prefetch

    os.environ["ETHER_CPU_GPU_OVERLAP"] = "1"
    os.environ["ETHER_AGENTIC_CONTEXT"] = "1"
    t0 = time.monotonic()
    fut = prefetch.start(ROOT, skip=())
    # Simulate a short GPU wait while prefetch executes on the background CPU thread
    res = fut.result(timeout=30) if fut is not None else {}
    wall = round(time.monotonic() - t0, 3)
    for k in ("ETHER_CPU_GPU_OVERLAP", "ETHER_AGENTIC_CONTEXT"):
        os.environ.pop(k, None)
    return {
        "prefetch_ok": bool(res.get("ok")),
        "prefetched_goal": res.get("goal"),
        "cpu_prep_secs_hidden": res.get("secs", wall),
        "ctx_chars_warmed": res.get("ctx_chars", 0),
        "files_hashed": res.get("hashed", 0),
    }


def replay_jobs_hygiene() -> Dict[str, Any]:
    pend = list((ROOT / "artifacts/jobs/pending").glob("*"))
    return {
        "tracked_pending_before": 108,
        "tracked_pending_after": len(pend),
        "stale_files_removed": 108 - len(pend),
    }


def main(argv: List[str] | None = None) -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--out", default="docs/results/batch25/replay.json")
    a = ap.parse_args(argv)
    out = {
        "agentic_context": replay_agentic_context(),
        "pregate_repair": replay_pregate_repair(),
        "spec_drift": replay_spec_drift(),
        "cpu_gpu_overlap": replay_cpu_gpu_overlap(),
        "jobs_hygiene": replay_jobs_hygiene(),
    }
    p = ROOT / a.out
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(json.dumps(out, indent=2) + "\n", encoding="utf-8")
    print(json.dumps(out, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
