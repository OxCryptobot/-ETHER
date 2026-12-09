"""Batch 18: budgeted route shares instead of a hard route cut-off (ETHER_ROUTE_SHARE=1).

Live (artifacts/learning_summary.json, 2026-12-09): 64 of 68 open goals were blocked as "route_throttled".
The batch 12 / 14 rule throttles a route after N graded attempts with 0 kept (ETHER_ROUTE_CAP_N) or 0 kept in
its last ETHER_ROUTE_COOL_N (60) attempts, with one probe per ETHER_ROUTE_PROBE_EVERY. test_import, the route
with the most keeps (7 of 264), was throttled because its last 60 attempts kept nothing, and so were sbfl and
test_import_assign; only 4 lint goals stayed runnable, and the host spent the day re-trying them.

The rule here keeps every route alive and spends the budget where keeps per GPU hour are expected:

* keep rate per route: a Beta posterior over decayed counts, shrunk toward an optimistic prior: the pooled
  keep rate of all routes times ETHER_ROUTE_PRIOR_MULT (1.5), worth ETHER_ROUTE_PRIOR_N (40) attempts. A route
  with few attempts starts a little above the pool (exploration); one with many is judged on its own record.
  Each graded attempt's weight halves every ETHER_ROUTE_HALF_LIFE (300) graded attempts,
  so November's sbfl misses fade instead of counting forever.
* cost per attempt: the median recorded secs of the route's last 50 graded attempts (all routes' median when a
  route has none). Value = keep rate / secs = expected keeps per GPU second.
* target share: every route that has runnable goals gets at least ETHER_ROUTE_MIN_SHARE (5 %, at most half the
  budget in total); the rest is split in proportion to value.
* a route is throttled only while its share of the last ETHER_ROUTE_SHARE_WINDOW (40) graded attempts among the
  runnable routes is ABOVE its target. Shares sum to 1, so at least one runnable route is always open.

Nothing here touches the gate: a throttled route only waits its turn. The keep definition is the same as
goal_source.route_stats (pass + tests_ok + 0 regressions).
"""
from __future__ import annotations

import os
import statistics
from typing import Any, Dict, Iterable, List, Optional, Set


def _f(name: str, default: float) -> float:
    try:
        return float(os.getenv(name, str(default)))
    except ValueError:
        return default


def enabled() -> bool:
    return os.getenv("ETHER_ROUTE_SHARE", "0").strip().lower() in ("1", "on", "true", "yes")


def half_life() -> float:
    return max(1.0, _f("ETHER_ROUTE_HALF_LIFE", 300))


def prior_n() -> float:
    return max(2.0, _f("ETHER_ROUTE_PRIOR_N", 40))


def prior_mult() -> float:
    return max(0.0, _f("ETHER_ROUTE_PRIOR_MULT", 1.5))


def min_share() -> float:
    return min(1.0, max(0.0, _f("ETHER_ROUTE_MIN_SHARE", 0.05)))


def window() -> int:
    return max(1, int(_f("ETHER_ROUTE_SHARE_WINDOW", 40)))


def via_of(r: Dict[str, Any]) -> str:
    return str(r.get("via") or r.get("goal_kind") or "other")


def is_keep(r: Dict[str, Any]) -> bool:
    return bool(r.get("kind") == "pass" and r.get("tests_ok") and not int(r.get("regressions") or 0))


def graded_real(rows: Iterable[Dict[str, Any]]) -> List[Dict[str, Any]]:
    return [r for r in rows if r.get("kind") in ("pass", "fail") and (r.get("goal_kind") or "legacy") != "legacy"]


def allocate(graded: List[Dict[str, Any]], routes: Optional[Iterable[str]] = None) -> Dict[str, Dict[str, Any]]:
    """Per route: decayed n / kept, posterior keep rate p, secs per attempt, keeps per GPU hour, target share
    and recent share. routes = the routes to allocate over (default: every route in the rows)."""
    hl, pn = half_life(), prior_n()
    n_all = len(graded)
    names = sorted(set(routes) if routes is not None else {via_of(r) for r in graded})
    cell: Dict[str, Dict[str, Any]] = {v: {"n": 0, "kept": 0, "eff_n": 0.0, "eff_kept": 0.0, "secs": []}
                                       for v in names}
    all_secs: List[float] = []
    for i, r in enumerate(graded):
        s = float(r.get("secs") or 0.0)
        if s > 0:
            all_secs.append(s)
        c = cell.get(via_of(r))
        if c is None:
            continue
        w = 0.5 ** ((n_all - 1 - i) / hl)
        k = is_keep(r)
        c["n"] += 1
        c["kept"] += 1 if k else 0
        c["eff_n"] += w
        c["eff_kept"] += w if k else 0.0
        if s > 0:
            c["secs"].append(s)
    default_secs = statistics.median(all_secs[-200:]) if all_secs else 300.0
    pool_n = sum(0.5 ** ((n_all - 1 - i) / hl) for i in range(n_all))
    pool_k = sum(0.5 ** ((n_all - 1 - i) / hl) for i, r in enumerate(graded) if is_keep(r))
    a0 = pn * min(0.5, prior_mult() * (pool_k + 1.0) / (pool_n + 2.0))
    win = [via_of(r) for r in graded[-window():]]
    win_in = [v for v in win if v in cell]
    for v, c in cell.items():
        secs = c.pop("secs")
        c["secs"] = round(statistics.median(secs[-50:]) if secs else default_secs, 1)
        c["p"] = (c["eff_kept"] + a0) / (c["eff_n"] + pn)
        c["kph"] = c["p"] * 3600.0 / max(1.0, c["secs"])
        c["recent"] = (win_in.count(v) / len(win_in)) if win_in else 0.0
    if not cell:
        return cell
    m = min(min_share(), 0.5 / len(cell))
    tot = sum(c["kph"] for c in cell.values()) or 1.0
    for c in cell.values():
        c["target"] = m + (1.0 - m * len(cell)) * c["kph"] / tot
        c["eff_n"], c["eff_kept"] = round(c["eff_n"], 2), round(c["eff_kept"], 3)
        c["p"], c["kph"] = round(c["p"], 5), round(c["kph"], 4)
        c["target"], c["recent"] = round(c["target"], 4), round(c["recent"], 4)
    return cell


def throttled(graded: List[Dict[str, Any]], available: Optional[Iterable[str]] = None) -> Set[str]:
    """Routes over their target share right now (among the available routes). Never all of them."""
    alloc = allocate(graded, routes=available)
    over = {v for v, c in alloc.items() if c["recent"] > c["target"] + 1e-9}
    if alloc and over >= set(alloc):  # only possible through rounding: open the least over-budget route
        over.discard(min(alloc, key=lambda v: (alloc[v]["recent"] - alloc[v]["target"], v)))
    return over


def expected_kph(alloc: Dict[str, Dict[str, Any]], shares: Dict[str, float]) -> float:
    """Expected keeps per GPU hour for a split of attempts: sum(share * p) / sum(share * secs) * 3600."""
    num = sum(shares.get(v, 0.0) * c["p"] for v, c in alloc.items())
    den = sum(shares.get(v, 0.0) * c["secs"] for v, c in alloc.items())
    return round(num / den * 3600.0, 4) if den else 0.0


def report(graded: List[Dict[str, Any]], available: Optional[Iterable[str]] = None) -> Dict[str, Any]:
    alloc = allocate(graded, routes=available)
    return {v: {"target": c["target"], "recent": c["recent"], "p": c["p"], "kph": c["kph"]}
            for v, c in alloc.items()}
