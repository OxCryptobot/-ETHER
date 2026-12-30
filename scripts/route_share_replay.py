"""Batch 18: replay the recorded attempts under the old route throttle and the budgeted route shares.

Data: every learning_summary "recent" row ever committed (git history, de-duplicated by ts), or --rows.
Graded real rows (pass / fail, not legacy) are replayed in order. Open goals per route: --goals (a JSON
{route: count}); the default fixture is a full scan of origin's test suite on the box (53 open goals; the host
showed 68 open, 64 of them route_throttled and 4 selectable, which matches the 4 lint goals here).

Old rule (host flags, config/host_defaults.json): ETHER_ROUTE_CAP_N=250, ETHER_ROUTE_CAP_MAP=frame=40,
test_import_assign=7, ETHER_ROUTE_PROBE_EVERY=25, ETHER_ROUTE_COOL_N=60, release-the-oldest when every known
route is throttled. New rule: core/agent/route_share.py with its defaults.

Outputs (ESTIMATES: posterior keep rates and median secs from the same recorded rows):
* which routes are throttled at the end of the record, and runnable goals under each rule;
* the steady split of attempts each rule gives (old: a throttled route gets one probe per 25 attempts
  elsewhere; new: the target shares) and the expected keeps per GPU hour of that split.
"""
from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path
from typing import Any, Dict, List, Optional

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from core.agent import route_share as RS  # noqa: E402

GOALS_FIXTURE = ROOT / "tests" / "fixtures" / "batch18" / "open_goals_by_route.json"
LIVE_FIXTURE = ROOT / "tests" / "fixtures" / "batch18" / "live_queue.json"
CAP_N, CAP_MAP, PROBE, COOL = 250, {"frame": 40, "test_import_assign": 7}, 25, 60


def old_throttled(graded: List[Dict[str, Any]]) -> set:
    stats: Dict[str, Dict[str, Any]] = {}
    for i, r in enumerate(graded):
        v = RS.via_of(r)
        c = stats.setdefault(v, {"n": 0, "kept": 0, "last": -1, "tail": []})
        k = 1 if RS.is_keep(r) else 0
        c["n"] += 1
        c["kept"] += k
        c["last"] = i
        c["tail"].append(k)
    out = set()
    for v, c in stats.items():
        since = len(graded) - 1 - c["last"]
        if since >= PROBE:
            continue
        tail = c["tail"][-COOL:]
        if c["n"] >= CAP_MAP.get(v, CAP_N) and c["kept"] == 0:
            out.add(v)
        elif len(tail) >= COOL and sum(tail) == 0:
            out.add(v)
    if out and out >= set(stats):
        out.discard(max(out, key=lambda v: (len(graded) - 1 - stats[v]["last"], v)))
    return out


def old_split(thr: set, goals: Dict[str, int]) -> Dict[str, float]:
    """Steady split under the old rule: each throttled route with goals gets one probe per PROBE attempts on the
    others; the open routes share the rest in proportion to their goal counts (the scouts interleave)."""
    routes = [v for v, n in goals.items() if n > 0]
    thr_r = [v for v in routes if v in thr]
    open_r = [v for v in routes if v not in thr]
    if not open_r:
        return {v: 1.0 / len(thr_r) for v in thr_r} if thr_r else {}
    probe = 1.0 / (PROBE + 1)
    rest = max(0.0, 1.0 - probe * len(thr_r))
    tot = sum(goals[v] for v in open_r)
    split = {v: probe for v in thr_r}
    split.update({v: rest * goals[v] / tot for v in open_r})
    return split


MAX_TRIES = 3  # core/agent/goal_source.MAX_TRIES: tries per goal per round


def simulate(alloc: Dict[str, Dict[str, Any]], goals: Dict[str, int], rule: str, horizon: int = 200,
             live_thr: Optional[List[str]] = None) -> Dict[str, Any]:
    """Next horizon attempts with goal supply: a route can run goals x MAX_TRIES attempts this round.
    old: the live throttled routes get one probe per PROBE attempts elsewhere; when every route with tries
    left is throttled, the least recently run one is released (round robin). new: the route furthest below
    its target share (targets over the routes with tries left, recent share over the last window).
    Expected keeps = sum of the route posterior keep rates; hours = sum of route secs."""
    left = {v: n * MAX_TRIES for v, n in goals.items() if n > 0 and v in alloc}
    thr = set(live_thr or [])
    last: Dict[str, int] = {v: -10**6 for v in left}
    hist: List[str] = []
    used: Dict[str, int] = {v: 0 for v in left}
    keeps = secs = 0.0
    marks: Dict[str, Dict[str, float]] = {}
    for t in range(horizon):
        if t in (25, 50, 100):
            marks[str(t)] = {"expected_keeps": round(keeps, 3), "hours": round(secs / 3600.0, 1)}
        avail = [v for v, n in left.items() if n > 0]
        if not avail:
            break
        if rule == "old":
            open_r = [v for v in avail if v not in thr or t - last[v] > PROBE]
            if not open_r:
                open_r = [min(avail, key=lambda v: (last[v], v))]
            pick = max(open_r, key=lambda v: (v in thr and t - last[v] > PROBE, left[v], -last[v], v))
        else:
            tot = sum(alloc[v]["kph"] for v in avail) or 1.0
            m = min(RS.min_share(), 0.5 / len(avail))
            win = [v for v in hist[-RS.window():] if v in avail]
            def gap(v):
                target = m + (1 - m * len(avail)) * alloc[v]["kph"] / tot
                recent = win.count(v) / len(win) if win else 0.0
                return target - recent
            pick = max(avail, key=lambda v: (gap(v), v))
        left[pick] -= 1
        used[pick] += 1
        last[pick] = t
        hist.append(pick)
        keeps += alloc[pick]["p"]
        secs += alloc[pick]["secs"]
    hours = secs / 3600.0
    return {"attempts": len(hist), "by_route": used, "after": marks, "expected_keeps": round(keeps, 3),
            "hours": round(hours, 1),
            "keeps_per_hour": round(keeps / hours, 4) if hours else 0.0}


def replay(rows: List[Dict[str, Any]], goals: Dict[str, int], live_thr: Optional[List[str]] = None) -> Dict[str, Any]:
    graded = RS.graded_real(rows)
    avail = {v for v, n in goals.items() if n > 0}
    thr_old = old_throttled(graded)
    alloc = RS.allocate(graded, routes=avail)
    thr_new = RS.throttled(graded, avail)
    split_old = old_split(thr_old, goals)
    split_new = {v: c["target"] for v, c in alloc.items()}
    raw = {v: {"n": sum(1 for r in graded if RS.via_of(r) == v),
               "kept": sum(1 for r in graded if RS.via_of(r) == v and RS.is_keep(r))} for v in sorted(avail)}
    # lifetime raw keep rates instead of the decayed posterior (sensitivity)
    alloc_raw = {v: {**c, "p": (raw[v]["kept"] / raw[v]["n"]) if raw[v]["n"] else 0.0} for v, c in alloc.items()}
    # how often each rule throttled each route over the last 300 recorded graded attempts
    tail_n = min(300, len(graded))
    blocked_old: Dict[str, int] = dict.fromkeys(avail, 0)
    blocked_new: Dict[str, int] = dict.fromkeys(avail, 0)
    for i in range(len(graded) - tail_n, len(graded)):
        hist = graded[:i]
        to, tn = old_throttled(hist), RS.throttled(hist, avail)
        for v in avail:
            blocked_old[v] += 1 if v in to else 0
            blocked_new[v] += 1 if v in tn else 0
    return {
        "graded_rows": len(graded),
        "open_goals": goals,
        "routes_lifetime": raw,
        "old": {"throttled_now": sorted(thr_old & avail),
                "runnable_goals_now": sum(n for v, n in goals.items() if v not in thr_old),
                "split": {v: round(x, 4) for v, x in split_old.items()},
                "expected_kph": RS.expected_kph(alloc, split_old),
                "expected_kph_raw_rates": RS.expected_kph(alloc_raw, split_old),
                "blocked_share_last_%d" % tail_n: {v: round(n / tail_n, 3) for v, n in blocked_old.items()}},
        "new": {"throttled_now": sorted(thr_new),
                "runnable_goals_now": sum(n for v, n in goals.items() if v not in thr_new),
                "routes_with_budget": sorted(v for v, x in split_new.items() if x > 0),
                "split": {v: round(x, 4) for v, x in split_new.items()},
                "expected_kph": RS.expected_kph(alloc, split_new),
                "expected_kph_raw_rates": RS.expected_kph(alloc_raw, split_new),
                "blocked_share_last_%d" % tail_n: {v: round(n / tail_n, 3) for v, n in blocked_new.items()}},
        "alloc": alloc,
        "horizon_200": {"old_live": simulate(alloc, goals, "old", 200, live_thr),
                        "new": simulate(alloc, goals, "new", 200)},
        "old_live": None if live_thr is None else {
            "throttled": sorted(live_thr),
            "runnable_goals": sum(n for v, n in goals.items() if v not in set(live_thr)),
            "split": {v: round(x, 4) for v, x in old_split(set(live_thr), goals).items()},
            "expected_kph": RS.expected_kph(alloc, old_split(set(live_thr), goals)),
            "expected_kph_raw_rates": RS.expected_kph(alloc_raw, old_split(set(live_thr), goals))},
        "note": "ESTIMATES: keep rates and secs are from the recorded rows; open goals from the box scan fixture",
    }


def git_rows() -> List[Dict[str, Any]]:
    from scripts.lazy_baseline_replay import git_rows as g

    return g(ROOT)


def main(argv: Optional[List[str]] = None) -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--rows")
    ap.add_argument("--goals", default=str(GOALS_FIXTURE))
    a = ap.parse_args(argv)
    rows = json.loads(Path(a.rows).read_text(encoding="utf-8")) if a.rows else git_rows()
    goals = json.loads(Path(a.goals).read_text(encoding="utf-8"))
    live = json.loads(LIVE_FIXTURE.read_text(encoding="utf-8")).get("throttled_routes_inferred") \
        if LIVE_FIXTURE.is_file() else None
    print(json.dumps(replay(rows, goals, live), indent=1))
    return 0


if __name__ == "__main__":
    sys.exit(main())
