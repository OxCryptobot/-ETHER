"""Batch 22: small, exact statistics the learner acts on (CPU only, no model call).

* p_better(k1, n1, k2, n2): P(rate1 > rate2) under independent Beta(1 + k, 1 + n - k) posteriors, by a seeded
  Monte Carlo (deterministic for the same counts). memory_ab used to print two keep rates (mem 2/51, ctl 2/68)
  with no way to tell noise from a win; the adaptive split (experience.mem_share, ETHER_MEMORY_AB_ADAPT) and
  learning_summary "learn_stats" read this number.
* filler_window(rows, days): filler share of keeps and of attempts in the last N days. The lifetime
  metrics.filler_rate (0.7288 live) counts legacy describe_* keeps from November; they are never selected again
  (sota.run retires them), so the windowed number is the one that says what the host spends time on now.
* report(root, rows): the learning_summary "learn_stats" section (ETHER_LEARN_STATS=1; code default off).
"""
from __future__ import annotations

import os
import random
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Dict, List, Optional


def enabled() -> bool:
    return os.getenv("ETHER_LEARN_STATS", "0").strip().lower() in ("1", "on", "true", "yes")


def p_better(k1: int, n1: int, k2: int, n2: int, draws: int = 20000, seed: int = 22) -> Optional[float]:
    if n1 <= 0 or n2 <= 0:
        return None
    rng = random.Random(f"{seed}:{k1}:{n1}:{k2}:{n2}")
    a1, b1 = 1 + max(0, k1), 1 + max(0, n1 - k1)
    a2, b2 = 1 + max(0, k2), 1 + max(0, n2 - k2)
    wins = sum(1 for _ in range(draws) if rng.betavariate(a1, b1) > rng.betavariate(a2, b2))
    return round(wins / draws, 4)


def _ts(r: Dict[str, Any]) -> Optional[datetime]:
    try:
        t = datetime.fromisoformat(str(r.get("ts") or "").replace("Z", "+00:00"))
    except ValueError:
        return None
    return t if t.tzinfo else t.replace(tzinfo=timezone.utc)


def filler_window(rows: List[Dict[str, Any]], days: float = 7.0, now: Optional[datetime] = None) -> Dict[str, Any]:
    from core.agent.goal_quality import filler_id

    now = now or datetime.now(timezone.utc)
    lo = now - timedelta(days=days)
    win = [r for r in rows if (_ts(r) or lo - timedelta(seconds=1)) >= lo]
    att = [r for r in win if r.get("kind") in ("pass", "fail")]
    kept = [r for r in win if r.get("kind") == "pass"]
    fill_att = sum(1 for r in att if filler_id(str(r.get("goal") or "")))
    fill_kept = sum(1 for r in kept if filler_id(str(r.get("goal") or "")))
    return {"days": days, "attempts": len(att), "filler_attempts": fill_att,
            "filler_attempt_rate": round(fill_att / len(att), 4) if att else 0.0,
            "kept": len(kept), "filler_kept": fill_kept,
            "filler_rate": round(fill_kept / len(kept), 4) if kept else 0.0}


def temp_window(rows: List[Dict[str, Any]], days: float = 7.0, now: Optional[datetime] = None) -> Dict[str, Any]:
    """Batch 23: graded real attempts and keeps by sampling temperature in the last N days. The lifetime by_temp
    (T=0.7 1/415) is mostly 12-07..12-08 history; this says what the policy spends GPU on now."""
    now = now or datetime.now(timezone.utc)
    lo = now - timedelta(days=days)
    out: Dict[str, Any] = {}
    for r in rows:
        if r.get("kind") not in ("pass", "fail") or "temp" not in r or (r.get("goal_kind") or "legacy") == "legacy":
            continue
        if (_ts(r) or lo - timedelta(seconds=1)) < lo:
            continue
        cell = out.setdefault(str(r.get("temp")), {"attempts": 0, "kept": 0})
        cell["attempts"] += 1
        cell["kept"] += 1 if r.get("kind") == "pass" and r.get("tests_ok") and not int(r.get("regressions") or 0) else 0
    return out


def report(root: Path, rows: List[Dict[str, Any]]) -> Dict[str, Any]:
    from core.agent import experience, goal_source, route_share

    out: Dict[str, Any] = {"filler_7d": filler_window(rows), "by_temp_7d": temp_window(rows)}
    ab = experience.summary(rows)
    if ab.get("mem") and ab.get("ctl"):
        out["memory_ab_p_mem_better"] = p_better(ab["mem"]["kept"], ab["mem"]["n"], ab["ctl"]["kept"], ab["ctl"]["n"])
        out["memory_ab_mem_share"] = experience.mem_share(rows)
    from core.agent import route_ledger

    graded = route_share.graded_real(rows)
    rep = route_ledger.report(root, graded) if route_ledger.enabled() else goal_source.retire_report(graded)
    out["routes"] = {v: c for v, c in sorted(rep.items()) if c["n"] >= 20 or c["retired"]}
    out["retire_on"] = goal_source.retire_on()
    if route_ledger.enabled():
        out["route_ledger"] = True
    return out
