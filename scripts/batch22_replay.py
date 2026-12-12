"""Batch 22 offline replay (no model, no host): what the route split, route retirement and the adaptive memory
split would have done on the live record (artifacts/learning_summary.json metrics.by_via / memory_ab,
2026-12-10 04:45 UTC). The per-route attempt order is synthetic (attempts and keeps spread evenly over the record)
and every attempt costs the same (the live per-route secs are not published), so the numbers compare routing
rules, not absolute throughput.

    python scripts/batch22_replay.py [--out docs/results/batch22/replay.json]
"""
from __future__ import annotations

import argparse
import json
import os
import sys
from pathlib import Path
from typing import Any, Dict, List

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

# live metrics.by_via + memory_ab (learning_summary.json, generated 2026-12-10T04:45:46Z)
LIVE_BY_VIA = {"frame": (166, 1), "import_error": (4, 1), "lint": (77, 2), "sbfl": (495, 0), "test_growth": (7, 1),
               "test_import": (291, 7), "test_import_assign": (16, 0), "type_check": (60, 4), "variant": (25, 0)}
LIVE_AB = {"mem": (51, 2), "ctl": (68, 2)}
SECS = 58.5  # live gate.timed.secs_median, used for every route


def rows_from(by_via: Dict[str, tuple]) -> List[Dict[str, Any]]:
    cells = []
    for via, (n, k) in sorted(by_via.items()):
        keep_at = {int((j + 0.5) * n / k) for j in range(k)} if k else set()
        for i in range(n):
            cells.append(((i + 0.5) / n, via, i in keep_at))
    cells.sort()
    out = []
    for _, via, keep in cells:
        r = {"via": via, "goal_kind": "fix_test", "kind": "pass" if keep else "fail", "secs": SECS}
        if keep:
            r.update({"tests_ok": True, "regressions": 0})
        out.append(r)
    return out


def alloc_report(rows: List[Dict[str, Any]], avail: List[str]) -> Dict[str, Any]:
    from core.agent import route_share

    a = route_share.allocate(rows, routes=avail)
    shares = {v: c["target"] for v, c in a.items()}
    return {"targets": {v: round(s, 4) for v, s in sorted(shares.items())},
            "expected_keeps_per_gpu_hour": route_share.expected_kph(a, shares),
            "type_share": round(shares.get("type_check", 0.0), 4), "sbfl_share": round(shares.get("sbfl", 0.0), 4)}


def main(argv: List[str] | None = None) -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--out", default="")
    args = ap.parse_args(argv)
    for k in [k for k in os.environ if k.startswith("ETHER_")]:
        os.environ.pop(k)
    from core.agent import goal_source, learn_stats

    rows = rows_from(LIVE_BY_VIA)
    # routes that had open goals live: open_by_source type 20, grow 2, variant 9 + the fix_test routes
    fix_routes = ["frame", "sbfl", "test_import", "test_import_assign", "variant", "test_growth"]
    before = alloc_report(rows, fix_routes + ["lint"])  # type goals counted under "lint"; type rows ignored
    retired = sorted(v for v, c in goal_source.retire_report(rows).items() if c["retired"])
    after = alloc_report(rows, [v for v in fix_routes if v not in retired] + ["lint", "type_check"])
    m, c = LIVE_AB["mem"], LIVE_AB["ctl"]
    p = learn_stats.p_better(m[1], m[0], c[1], c[0])
    need = None
    for n in range(60, 2001, 20):  # attempts per arm at which the live rates (3.9 % vs 2.9 %) would clear 0.95
        if (learn_stats.p_better(round(n * m[1] / m[0]), n, round(n * c[1] / c[0]), n) or 0) >= 0.95:
            need = n
            break
    out = {"route_split_and_retire": {"before": before, "after": after, "retired": retired,
                                      "kph_gain": round(after["expected_keeps_per_gpu_hour"]
                                                        - before["expected_keeps_per_gpu_hour"], 4)},
           "memory_ab": {"p_mem_better": p, "mem_share_now": 0.5 if p is None or 0.05 < p < 0.95 else None,
                         "attempts_per_arm_to_decide_at_live_rates": need},
           "retire_report": goal_source.retire_report(rows)}
    text = json.dumps(out, indent=1, sort_keys=True)
    if args.out:
        Path(args.out).write_text(text + "\n", encoding="utf-8")
    print(text)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
