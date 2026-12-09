"""Batch 16: estimate what the staged gate and the baseline cache save on the host's recorded attempts.

Everything here is an ESTIMATE built from committed data; nothing re-runs the 1650.

Inputs
  rows    every row of every committed artifacts/learning_summary.json "recent" window (note + secs kept)
  timing  tests/fixtures/batch16/gate_timing.json: box measurements (python scripts/gate_replay.py --measure N)
          of, per recent host goal, the seconds of (a) the target node alone, (b) the guard core files,
          (c) the full guard suite, on this tree
  trees   the code tree (core/ scripts/ gems/ tests/ config/) origin held at each row's time

Method
  gate_s     = median secs of "tests_failed" rows - median secs of "no_function" rows: both paid the model call and
               the baseline; only tests_failed also paid the after-run. (The recorded rows carry no stage times.)
  staged     tests_failed rows: the target stage rejects, so the after-run costs r_target x gate_s instead of gate_s
             (r_target = box target secs / full secs). Regression rows: by construction the target stage cannot
             tell; the saving is bounded below by -(r_target + r_core) x gate_s (target and core both pass, the
             full run still runs) and above by gate_s x (1 - r_target) (target fails).
  cache      a row hits when the previous attempt on the same goal ran on the same origin code tree within the TTL.
             The host's local keep commits are not on origin, so this is an estimate. A hit saves one baseline,
             taken as gate_s x r_base (r_base = box baseline secs / full after-run secs, 1.0: same suite).

  python scripts/gate_replay.py [--out FILE]        python scripts/gate_replay.py --measure 8
"""
from __future__ import annotations

import argparse
import json
import statistics
import subprocess
import sys
import time
from collections import Counter
from pathlib import Path
from typing import Any, Dict, List, Optional

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

TIMING = ROOT / "tests" / "fixtures" / "batch16" / "gate_timing.json"
CODE_DIRS = ("core", "scripts", "gems", "tests", "config")
TTL_S = 21600.0


def _git(*args: str) -> str:
    return subprocess.run(["git", "-C", str(ROOT), *args], capture_output=True, text=True).stdout


def all_rows(rel: str = "artifacts/learning_summary.json") -> List[Dict[str, Any]]:
    seen: Dict[tuple, Dict[str, Any]] = {}
    for sha in _git("log", "--format=%H", "--", rel).split():
        try:
            data = json.loads(_git("show", f"{sha}:{rel}")) or {}
        except ValueError:
            continue
        for r in data.get("recent") or []:
            seen.setdefault((r.get("ts"), r.get("goal")), r)
    return sorted(seen.values(), key=lambda r: str(r.get("ts") or ""))


def _iso(ts: str) -> str:
    t = str(ts).replace("_", "+", 1)
    return t.split(".")[0] + ("+00:00" if "+" in t else "")


def _epoch(ts: str) -> float:
    from datetime import datetime

    try:
        return datetime.fromisoformat(_iso(ts)).timestamp()
    except ValueError:
        return 0.0


def code_trees(rows: List[Dict[str, Any]]) -> List[str]:
    """Per row: hash of origin's code tree at the row's time ('' when unknown)."""
    log = [ln.split(" ", 1) for ln in _git("log", "--format=%H %ct", "HEAD").splitlines() if " " in ln]
    log = sorted((int(t), h) for h, t in log)
    cache: Dict[str, str] = {}
    out = []
    j = 0
    cur = ""
    for r in rows:
        t = _epoch(r.get("ts") or "")
        while j < len(log) and log[j][0] <= t:
            cur = log[j][1]
            j += 1
        if not cur:
            out.append("")
            continue
        if cur not in cache:
            cache[cur] = _git("rev-parse", *[f"{cur}:{d}" for d in CODE_DIRS]).replace("\n", ",")
        out.append(cache[cur])
    return out


def _median(rows: List[Dict[str, Any]], note: str) -> Optional[float]:
    s = [float(r["secs"]) for r in rows if r.get("note") == note and r.get("secs")]
    return statistics.median(s) if s else None


def estimate(rows: List[Dict[str, Any]], timing: Dict[str, Any]) -> Dict[str, Any]:
    graded = [r for r in rows if r.get("reward01") is not None]
    tf, nf = _median(graded, "tests_failed"), _median(graded, "no_function")
    gate_s = max(0.0, (tf or 0.0) - (nf or 0.0))
    m = [g for g in (timing.get("goals") or []) if g.get("full_s")]
    r_target = statistics.median([g["target_s"] / g["full_s"] for g in m]) if m else None
    r_core = statistics.median([g["core_s"] / g["full_s"] for g in m if g.get("core_s") is not None]) if m else None
    n_tf = sum(1 for r in graded if r.get("note") == "tests_failed")
    n_reg = sum(1 for r in graded if r.get("note") == "regression")
    n_sib = sum(1 for r in graded if r.get("note") == "siblings_failed")
    out: Dict[str, Any] = {"graded_rows": len(graded), "kept": sum(1 for r in graded if r.get("reward01") == 1),
                           "notes": dict(Counter(str(r.get("note")) for r in graded).most_common(8)),
                           "median_secs": {"tests_failed": tf, "no_function": nf,
                                           "regression": _median(graded, "regression")},
                           "gate_after_run_s_est": round(gate_s, 1), "box_ratio_target": r_target,
                           "box_ratio_core": r_core, "box_goals_measured": len(m)}
    if r_target is not None:
        save_tf = n_tf * gate_s * (1 - r_target) + n_sib * gate_s * (1 - r_target)
        out["staged_saving_tests_failed_h"] = round(save_tf / 3600, 1)
        out["staged_regression_rows_h_range"] = [round(-n_reg * gate_s * (r_target + (r_core or 0)) / 3600, 1),
                                                 round(n_reg * gate_s * (1 - r_target) / 3600, 1)]
    trees = code_trees(rows)
    last: Dict[str, tuple] = {}
    hits = attempts = to_avoided = 0
    for r, tree in zip(rows, trees):
        if r.get("kind") == "infra" or r.get("goal_kind") not in ("fix_test", "lint"):
            continue
        attempts += 1
        g, t = r.get("goal"), _epoch(r.get("ts") or "")
        prev = last.get(g)
        if tree and prev and prev[0] == tree and 0 <= t - prev[1] <= TTL_S:
            hits += 1
            if "baseline_timeout" in str(r.get("note") or ""):
                to_avoided += 1  # a cached baseline would have been used instead of the run that timed out
        note = str(r.get("note") or "")
        if "gate_aborted" in note or "sandbox" in note or r.get("note") in ("rejected: places exceed the reply cap",):
            last.pop(g, None)  # no complete baseline was produced: nothing to reuse
        else:
            last[g] = (tree, t)
    out["cache_attempts"] = attempts
    out["cache_hits_est"] = hits
    out["cache_hit_rate_est"] = round(hits / attempts, 3) if attempts else None
    out["cache_saving_h_est"] = round(hits * gate_s / 3600, 1)
    out["baseline_timeouts_cache_would_skip_est"] = to_avoided
    out["baseline_timeouts"] = sum(1 for r in rows if "baseline_timeout" in str(r.get("note")))
    out["baseline_timeouts_since_dec1"] = sum(1 for r in rows if "baseline_timeout" in str(r.get("note"))
                                              and str(r.get("ts")) >= "2026-12-01")
    out["graded_hours"] = round(sum(float(r.get("secs") or 0) for r in graded) / 3600, 1)
    return out


def measure(n: int) -> Dict[str, Any]:
    """Box seconds of target alone / guard core / full guard suite for the n most-attempted recent failing goals."""
    from core.agent import gate_stages
    from core.agent import goal_source as gs

    rows = [r for r in all_rows() if r.get("reward01") is not None and str(r.get("ts")) >= "2026-12-01"
            and r.get("note") in ("regression", "tests_failed")]
    names = [g for g, _ in Counter(r["goal"] for r in rows).most_common(4 * n)]
    out = []
    for gid in names:
        if len(out) >= n:
            break
        name = gid[len("fix_"):]
        hit = _git("grep", "-n", f"def {name}(", "--", "tests").splitlines()
        if not hit:
            continue
        nid = hit[0].split(":", 1)[0] + "::" + name
        res = gs.run_pytest(ROOT, [nid.split("::")[0]], timeout=600)
        if res["status"].get(nid) != "fail":
            continue
        goal, _ = gs.classify_failure(ROOT, nid, res["fail"][nid], None)
        if not goal or not goal.get("file"):
            continue
        suite = gs.guard_suite(ROOT, goal)
        core = gate_stages.core_files(ROOT, goal, suite)
        t0 = time.monotonic()
        gs.run_pytest(ROOT, [nid], timeout=600)
        t_target = time.monotonic() - t0
        t0 = time.monotonic()
        gs.run_pytest(ROOT, core, timeout=900) if core and len(core) < len(suite) else None
        t_core = time.monotonic() - t0 if core and len(core) < len(suite) else None
        t0 = time.monotonic()
        full = gs.run_pytest(ROOT, suite, timeout=900)
        t_full = time.monotonic() - t0
        out.append({"goal": gid, "suite_files": len(suite), "core_files": len(core), "target_s": round(t_target, 1),
                    "core_s": None if t_core is None else round(t_core, 1), "full_s": round(t_full, 1),
                    "full_tests": len(full.get("status") or {})})
        print(json.dumps(out[-1]), flush=True)
    return {"base": _git("rev-parse", "--short=10", "HEAD").strip(), "host": "box (not the 1650)", "goals": out}


def main(argv: Optional[List[str]] = None) -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--out")
    ap.add_argument("--measure", type=int, default=0)
    a = ap.parse_args(argv)
    if a.measure:
        TIMING.parent.mkdir(parents=True, exist_ok=True)
        TIMING.write_text(json.dumps(measure(a.measure), indent=1) + "\n", encoding="utf-8")
        return 0
    timing = json.loads(TIMING.read_text(encoding="utf-8")) if TIMING.is_file() else {}
    rep = estimate(all_rows(), timing)
    print(json.dumps(rep, indent=1))
    if a.out:
        Path(a.out).write_text(json.dumps(rep, indent=1) + "\n", encoding="utf-8")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
