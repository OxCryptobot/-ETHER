"""Batch 12b item 1: sampling temperature is regression- and keep-aware.

Evidence (origin learning_summary.json by_temp, 2026-12-06 5:07 PM Bogota): temp 0.0 kept 8 of 236 graded
attempts, temp 0.7 kept 0 of 183 (and the swarm, whose second sample is 0.7, made 236 attempts with 0 kept).
config/host_defaults.json sets ETHER_SAMPLE_TEMP=0,0.7, so every retry on a goal was sampled hot.

ETHER_TEMP_POLICY=1 (host default; code default 0 = batch 8-12 schedule untouched) puts a gate behind the
ETHER_SAMPLE_TEMP schedule for fix_test / lint goals:
  * the schedule can ask for T>0, but the attempt runs at T=0.0 unless an exploration draw lets it through;
  * hot share = ETHER_TEMP_PROBE_SHARE (0.10) until ETHER_TEMP_PROBE_N (30) graded hot attempts exist;
  * after that only if hot kept >= ETHER_TEMP_MIN_KEPT (1) and the hot kept/attempt is at least
    ETHER_TEMP_PARITY (0.8) x the T=0 rate: then ETHER_TEMP_HOT_SHARE (0.30);
  * otherwise 0, except one re-probe after ETHER_TEMP_REPROBE_EVERY (100) graded attempts without a hot one.
Swarm: candidate 0 is always T=0.0 (core/agent/swarm.propose); further candidates run hot only when the same
draw allows it, otherwise they are not generated (identical greedy replies are a wasted model call).
Nothing here can pass a goal: it only decides the temperature of a model call. Counts come from the graded
real trajectories (`temp` field), so a keep at T>0 opens the door by itself and the policy is reversible
with ETHER_TEMP_POLICY=0.
"""
from __future__ import annotations

import os
import random
from pathlib import Path
from typing import Any, Dict, Optional

KINDS = ("fix_test", "lint")


def _f(name: str, default: float) -> float:
    try:
        return float(os.getenv(name, str(default)))
    except ValueError:
        return default


def on() -> bool:
    return os.getenv("ETHER_TEMP_POLICY", "0") == "1"


def applies(goal: Optional[Dict[str, Any]]) -> bool:
    return on() and str((goal or {}).get("kind") or "") in KINDS


def stats(root: Path, rows: Optional[list] = None) -> Dict[str, Any]:
    if rows is None:
        try:
            from core.agent.outcome import trajectories

            rows = trajectories(root)
        except Exception:
            rows = []
    graded = [r for r in rows if r.get("kind") in ("pass", "fail") and (r.get("goal_kind") or "legacy") != "legacy"
              and "temp" in r]
    out = {"hot_n": 0, "hot_kept": 0, "cold_n": 0, "cold_kept": 0, "since_hot": len(graded)}
    for i, r in enumerate(graded):
        kept = 1 if int(r.get("reward01") or 0) else 0
        if float(r.get("temp") or 0.0) > 0:
            out["hot_n"] += 1
            out["hot_kept"] += kept
            out["since_hot"] = len(graded) - 1 - i
        else:
            out["cold_n"] += 1
            out["cold_kept"] += kept
    return out


def hot_share(st: Dict[str, Any]) -> float:
    if st["hot_n"] < _f("ETHER_TEMP_PROBE_N", 30):
        return max(0.0, min(1.0, _f("ETHER_TEMP_PROBE_SHARE", 0.10)))
    hot = st["hot_kept"] / st["hot_n"] if st["hot_n"] else 0.0
    cold = st["cold_kept"] / st["cold_n"] if st["cold_n"] else 0.0
    if st["hot_kept"] >= _f("ETHER_TEMP_MIN_KEPT", 1) and hot >= _f("ETHER_TEMP_PARITY", 0.8) * cold:
        return max(0.0, min(1.0, _f("ETHER_TEMP_HOT_SHARE", 0.30)))
    if st["since_hot"] >= _f("ETHER_TEMP_REPROBE_EVERY", 100):
        return 1.0  # one re-probe; the hot attempt resets since_hot
    return 0.0


def allow_hot(root: Path, goal: Optional[Dict[str, Any]], rng: Optional[random.Random] = None,
              st: Optional[Dict[str, Any]] = None) -> bool:
    """May this call run at T>0? True when the policy is off / does not apply (schedule untouched)."""
    if not applies(goal):
        return True
    st = st if st is not None else stats(root)
    share = hot_share(st)
    return share >= 1.0 or (share > 0 and (rng or random).random() < share)


def apply(root: Path, goal: Optional[Dict[str, Any]], scheduled: float, trace: Optional[Dict[str, Any]] = None,
          rng: Optional[random.Random] = None) -> float:
    """The temperature this attempt runs at. scheduled == 0 is never raised."""
    if scheduled <= 0 or not applies(goal):
        return scheduled
    st = stats(root)
    ok = allow_hot(root, goal, rng, st)
    if trace is not None:
        trace["temp_policy"] = {"asked": scheduled, "ran": scheduled if ok else 0.0, "hot_n": st["hot_n"],
                                "hot_kept": st["hot_kept"], "share": round(hot_share(st), 3)}
    return scheduled if ok else 0.0
