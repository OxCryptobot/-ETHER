"""Batch 12: a writer pass ends before the supervisor's kill, by itself.

Evidence (origin artifacts, 2026-12-03 .. 12-06): host_main.json stopped at Dec 3 7:35 PM Bogota because
the pass ran into host_supervisor's ETHER_TICK_TIMEOUT_S (1800 s) and was killed: no row, no publish,
no learning summary. Real attempts take 280-420 s each (guard baseline + model + gate) and the gate
timeout had grown to 782 s.

host_main._tick calls start() once. sota.run asks can_start() before every attempt: it starts one only
if the time left (ETHER_PASS_BUDGET_S, default 0.8 x the supervisor timeout) covers the expected
attempt (p75 of the last 20 graded attempts, at least 60 s, 300 s with no history) plus a reserve for
the end of the pass (ETHER_PASS_RESERVE_S, 180 s: learning summary, publish). run_pytest clips its own
timeout to the time left; a run cut by the deadline is not a timing sample and not a goal abort.
Nothing here changes what the honest gate keeps. Without start() (tests, CLI) there is no deadline.
"""
from __future__ import annotations

import os
import time
from pathlib import Path
from typing import Any, Dict, Optional, Tuple

T0: Optional[float] = None
DEFAULT_EST_S = 300.0
MIN_EST_S = 60.0


def _f(name: str, default: float) -> float:
    try:
        return float(os.getenv(name, str(default)))
    except ValueError:
        return default


def start(now: Optional[float] = None) -> float:
    global T0
    T0 = time.time() if now is None else float(now)
    return T0


def stop() -> None:
    global T0
    T0 = None


def budget_s() -> float:
    tick = _f("ETHER_TICK_TIMEOUT_S", 1800.0)
    return max(60.0, _f("ETHER_PASS_BUDGET_S", 0.8 * tick))


def reserve_s() -> float:
    return max(0.0, _f("ETHER_PASS_RESERVE_S", 180.0))


def remaining(now: Optional[float] = None) -> float:
    if T0 is None:
        return float("inf")
    now = time.time() if now is None else now
    return budget_s() - (now - T0)


def est_attempt_s(root: Path, rows: Optional[list] = None) -> float:
    """p75 wall seconds of the last 20 graded attempts (guard runs + model calls)."""
    if rows is None:
        try:
            from core.agent.outcome import trajectories

            rows = trajectories(root)
        except Exception:
            rows = []
    graded = [r for r in rows if r.get("kind") in ("pass", "fail") and float(r.get("secs") or 0.0) > 0]
    secs = sorted(float(r.get("secs") or 0.0) for r in graded[-20:])
    if not secs:
        return DEFAULT_EST_S
    p75 = secs[min(len(secs) - 1, int(0.75 * len(secs)))]
    return max(MIN_EST_S, p75)


def can_start(root: Path, now: Optional[float] = None) -> Tuple[bool, Dict[str, Any]]:
    rem = remaining(now)
    if rem == float("inf"):
        return True, {}
    need = est_attempt_s(root) + reserve_s()
    why = {"remaining_s": round(rem, 1), "need_s": round(need, 1), "budget_s": budget_s()}
    return rem >= need, why


def clip(timeout: float, now: Optional[float] = None) -> Tuple[int, bool]:
    """(timeout, clipped): a test run never outlives the pass budget minus the reserve."""
    rem = remaining(now)
    if rem == float("inf"):
        return int(timeout), False
    allowed = max(30.0, rem - reserve_s())
    if allowed < timeout:
        return int(allowed), True
    return int(timeout), False
