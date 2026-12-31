"""Batch 18: budgeted route shares instead of a hard route cut-off (ETHER_ROUTE_SHARE=1).
Batch 32: yield-weighted dynamic route budget (ETHER_ROUTE_YIELD_BUDGET=1, code default off, host on).

Live (artifacts/learning_summary.json, 2026-12-30): type_check consumed 58.7% (596/1015) of attempts at ~2.0% raw
(and ~1.7% verified non-harmful) yield, while lint yielded 7.0% and test_growth yielded 25.0%.

When ETHER_ROUTE_YIELD_BUDGET=1:
* Verified keeps subtract any goal id present in the repair ledger (harmful_ids), so a route cannot earn budget
  from edits that later proved harmful.
* Uses a tighter shrinkage prior (min(prior_n, 20)) so high-attempt routes are judged sharply on their own yield.
* Caps any proven low-yield route (n >= ETHER_ROUTE_LOW_YIELD_MIN_N (40) and verified p < ETHER_ROUTE_LOW_YIELD_RATE
  (0.03)) at ETHER_ROUTE_LOW_YIELD_CAP (0.35) whenever another runnable route has higher expected keeps/GPU-hour,
  redistributing the excess proportionally to higher-yield routes while preserving the ETHER_ROUTE_MIN_SHARE floor.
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


def yield_budget_enabled() -> bool:
    return os.getenv("ETHER_ROUTE_YIELD_BUDGET", "0").strip().lower() in ("1", "on", "true", "yes")


def low_yield_cap() -> float:
    return min(0.8, max(0.05, _f("ETHER_ROUTE_LOW_YIELD_CAP", 0.35)))


def low_yield_min_n() -> int:
    return max(5, int(_f("ETHER_ROUTE_LOW_YIELD_MIN_N", 40)))


def low_yield_rate() -> float:
    return min(0.5, max(0.001, _f("ETHER_ROUTE_LOW_YIELD_RATE", 0.03)))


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


def is_keep(r: Dict[str, Any], harmful_ids: Optional[Set[str]] = None) -> bool:
    if not (r.get("kind") == "pass" and r.get("tests_ok") and not int(r.get("regressions") or 0)):
        return False
    if harmful_ids and str(r.get("goal") or "") in harmful_ids:
        return False
    return True


def graded_real(rows: Iterable[Dict[str, Any]]) -> List[Dict[str, Any]]:
    return [r for r in rows if r.get("kind") in ("pass", "fail") and (r.get("goal_kind") or "legacy") != "legacy"]


def allocate(graded: List[Dict[str, Any]], routes: Optional[Iterable[str]] = None,
             harmful_ids: Optional[Set[str]] = None) -> Dict[str, Dict[str, Any]]:
    """Per route: decayed n / kept, posterior keep rate p, secs per attempt, keeps per GPU hour, target share
    and recent share. routes = the routes to allocate over (default: every route in the rows)."""
    yb = yield_budget_enabled()
    harm = set(harmful_ids) if (yb and harmful_ids) else set()
    hl = half_life()
    pn = min(prior_n(), 20.0) if yb else prior_n()
    n_all = len(graded)
    names = sorted(set(routes) if routes is not None else {via_of(r) for r in graded})
    cell: Dict[str, Dict[str, Any]] = {
        v: {"n": 0, "kept": 0, "harmful": 0, "eff_n": 0.0, "eff_kept": 0.0, "secs": []}
        for v in names
    }
    all_secs: List[float] = []
    for i, r in enumerate(graded):
        s = float(r.get("secs") or 0.0)
        if s > 0:
            all_secs.append(s)
        c = cell.get(via_of(r))
        if c is None:
            continue
        w = 0.5 ** ((n_all - 1 - i) / hl)
        raw_k = is_keep(r)
        k = is_keep(r, harm) if yb else raw_k
        c["n"] += 1
        c["kept"] += 1 if k else 0
        if yb and raw_k and not k:
            c["harmful"] += 1
        c["eff_n"] += w
        c["eff_kept"] += w if k else 0.0
        if s > 0:
            c["secs"].append(s)
    default_secs = statistics.median(all_secs[-200:]) if all_secs else 300.0
    pool_n = sum(0.5 ** ((n_all - 1 - i) / hl) for i in range(n_all))
    pool_k = sum(0.5 ** ((n_all - 1 - i) / hl) for i, r in enumerate(graded) if (is_keep(r, harm) if yb else is_keep(r)))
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
        c["capped"] = False
    if yb and len(cell) > 1:
        cap = max(m, low_yield_cap())
        min_n = low_yield_min_n()
        rate = low_yield_rate()
        max_kph = max(c["kph"] for c in cell.values())
        excess = 0.0
        beneficiaries: List[str] = []
        for v, c in cell.items():
            if c["n"] >= min_n and c["p"] < rate and c["kph"] < max_kph and c["target"] > cap:
                excess += c["target"] - cap
                c["target"] = cap
                c["capped"] = True
            else:
                beneficiaries.append(v)
        if excess > 0.0 and beneficiaries:
            ben_tot = sum(cell[v]["kph"] for v in beneficiaries) or float(len(beneficiaries))
            for v in beneficiaries:
                w_b = cell[v]["kph"] / ben_tot if sum(cell[x]["kph"] for x in beneficiaries) > 0 else 1.0 / len(beneficiaries)
                cell[v]["target"] += excess * w_b
    for c in cell.values():
        c["eff_n"], c["eff_kept"] = round(c["eff_n"], 2), round(c["eff_kept"], 3)
        c["p"], c["kph"] = round(c["p"], 5), round(c["kph"], 4)
        c["target"], c["recent"] = round(c["target"], 4), round(c["recent"], 4)
    return cell


def throttled(graded: List[Dict[str, Any]], available: Optional[Iterable[str]] = None,
              harmful_ids: Optional[Set[str]] = None) -> Set[str]:
    """Routes over their target share right now (among the available routes). Never all of them."""
    alloc = allocate(graded, routes=available, harmful_ids=harmful_ids)
    over = {v for v, c in alloc.items() if c["recent"] > c["target"] + 1e-9}
    if alloc and over >= set(alloc):  # only possible through rounding: open the least over-budget route
        over.discard(min(alloc, key=lambda v: (alloc[v]["recent"] - alloc[v]["target"], v)))
    return over


def expected_kph(alloc: Dict[str, Dict[str, Any]], shares: Dict[str, float]) -> float:
    """Expected keeps per GPU hour for a split of attempts: sum(share * p) / sum(share * secs) * 3600."""
    num = sum(shares.get(v, 0.0) * c["p"] for v, c in alloc.items())
    den = sum(shares.get(v, 0.0) * c["secs"] for v, c in alloc.items())
    return round(num / den * 3600.0, 4) if den else 0.0


def report(graded: List[Dict[str, Any]], available: Optional[Iterable[str]] = None,
           harmful_ids: Optional[Set[str]] = None) -> Dict[str, Any]:
    alloc = allocate(graded, routes=available, harmful_ids=harmful_ids)
    yb = yield_budget_enabled()
    out: Dict[str, Any] = {}
    for v, c in alloc.items():
        row: Dict[str, Any] = {"target": c["target"], "recent": c["recent"], "p": c["p"], "kph": c["kph"]}
        if yb:
            row["harmful"] = c["harmful"]
            row["capped"] = c["capped"]
        out[v] = row
    return out
