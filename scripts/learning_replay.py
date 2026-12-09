"""Batch 14: replay recorded real-goal outcomes under the arm / route rules and report regressions per keep.

Rows: graded real attempts (reward01 0/1, regressions, arm, via, ts). Sources, first that has rows:
  --rows FILE   a JSON list or JSONL of rows
  memory/learning/trajectories.jsonl (the host's own log, not in git)
  --git         every committed artifacts/learning_summary.json "recent" window, deduplicated by (ts, goal)

Method (replay with rejection, Li et al. 2011, plus a direct-method estimate): rows are walked in time order.
A row whose route is throttled is skipped (its GPU time goes to other routes). A row whose arm is suspended on
its route is either skipped ("filter") or replaced by the mean outcome of the route's live arms ("dm", the
selector picks one of those instead). Rule state is built only from rows that ran, so no rule sees the future.
Nothing here changes host state.

  python scripts/learning_replay.py --git [--out FILE]
"""
from __future__ import annotations

import argparse
import json
import subprocess
import sys
from pathlib import Path
from typing import Any, Dict, Iterable, List, Optional

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from core.agent import bandit  # noqa: E402

FIELDS = ("ts", "goal", "goal_kind", "via", "arm", "reward01", "regressions", "temp", "kind")

POLICIES: Dict[str, Dict[str, Any]] = {
    "recorded": {},
    "batch12": {"demote": True, "cap_n": 250, "cap_map": {"frame": 40, "test_import_assign": 7}, "probe_every": 25},
    "batch14": {"suspend": True, "min_n": 20, "rate": 1.0, "probe": 30,
                "cap_n": 250, "cap_map": {"frame": 40, "test_import_assign": 7}, "probe_every": 25, "cool_n": 60},
    "batch14_arms_only": {"suspend": True, "min_n": 20, "rate": 1.0, "probe": 30},
    "batch14_cool_only": {"cap_n": 250, "cap_map": {"frame": 40, "test_import_assign": 7}, "probe_every": 25,
                          "cool_n": 60},
}


def compact(r: Dict[str, Any]) -> Dict[str, Any]:
    return {k: r.get(k) for k in FIELDS}


def graded(rows: Iterable[Dict[str, Any]]) -> List[Dict[str, Any]]:
    seen, out = set(), []
    for r in rows:
        if r.get("reward01") is None or not r.get("arm") or str(r.get("arm")).startswith("f:"):
            continue
        key = (r.get("ts"), r.get("goal"))
        if key in seen:
            continue
        seen.add(key)
        out.append(compact(r))
    return sorted(out, key=lambda r: str(r.get("ts") or ""))


def rows_from_git(root: Path, rel: str = "artifacts/learning_summary.json") -> List[Dict[str, Any]]:
    shas = subprocess.run(["git", "-C", str(root), "log", "--format=%H", "--", rel],
                          capture_output=True, text=True).stdout.split()
    rows: List[Dict[str, Any]] = []
    for sha in shas:
        text = subprocess.run(["git", "-C", str(root), "show", f"{sha}:{rel}"], capture_output=True, text=True).stdout
        try:
            rows.extend((json.loads(text) or {}).get("recent") or [])
        except Exception:
            continue
    return graded(rows)


def load_rows(path: Path) -> List[Dict[str, Any]]:
    text = path.read_text(encoding="utf-8")
    try:
        data = json.loads(text)
        return graded(data if isinstance(data, list) else data.get("rows") or [])
    except json.JSONDecodeError:
        return graded(json.loads(line) for line in text.splitlines() if line.strip())


def route_of(r: Dict[str, Any]) -> str:
    return bandit.route_key(str(r.get("goal_kind") or ""), {"via": r.get("via"), "kind": r.get("goal_kind")})


def _cell_rates(rows: List[Dict[str, Any]]) -> Dict[tuple, tuple]:
    agg: Dict[tuple, List[float]] = {}
    for r in rows:
        c = agg.setdefault((route_of(r), r["arm"]), [0, 0, 0])
        c[0] += 1
        c[1] += int(r["reward01"])
        c[2] += 0 if r["reward01"] else int(r.get("regressions") or 0)
    return {k: (v[1] / v[0], v[2] / v[0], v[0]) for k, v in agg.items()}


def _throttled(st: Dict[str, Any], since: int, cap: int, cool: int, pol: Dict[str, Any]) -> bool:
    if not pol.get("cap_n") or since >= pol.get("probe_every", 25) or st["n"] == 0:
        return False
    return (st["n"] >= cap and st["kept"] == 0) or bool(cool and len(st["tail"]) >= cool
                                                           and sum(st["tail"][-cool:]) == 0)


def simulate(rows: List[Dict[str, Any]], pol: Dict[str, Any], mode: str = "filter") -> Dict[str, Any]:
    rates = _cell_rates(rows) if mode == "dm" else {}
    arm_names = sorted({r["arm"] for r in rows})
    routes: Dict[str, Dict[str, Any]] = {}
    kind_cells: Dict[str, Dict[str, Dict[str, float]]] = {}
    rstat: Dict[str, Dict[str, Any]] = {}
    ran = 0
    out = {"attempts": 0.0, "kept": 0.0, "regressions": 0.0, "skipped_route": 0, "suspended": 0, "probes": 0,
           "kept_skipped": 0}
    for r in rows:
        via = route_of(r)
        st = rstat.setdefault(via, {"n": 0, "kept": 0, "last": -1, "tail": []})
        since = ran - 1 - st["last"] if st["last"] >= 0 else ran
        cap = (pol.get("cap_map") or {}).get(via, pol.get("cap_n", 0))
        cool = pol.get("cool_n", 0)
        throttled = _throttled(st, since, cap, cool, pol)
        if throttled and cool:  # same release as goal_source.throttled_routes: all routes throttled -> oldest runs
            others = {v: _throttled(o, ran - 1 - o["last"], (pol.get("cap_map") or {}).get(v, pol.get("cap_n", 0)),
                                    cool, pol) for v, o in rstat.items()}
            if all(others.values()):
                throttled = via != max(others, key=lambda v: (ran - 1 - rstat[v]["last"], v))
        if throttled:
            out["skipped_route"] += 1
            out["kept_skipped"] += int(r["reward01"])
            continue
        arm = r["arm"]
        route = routes.setdefault(via, {})
        blocked: List[str] = []
        if pol.get("suspend"):
            cells = route.get("arms") or {}
            names = [a for a in arm_names if a in cells] or [arm]
            sus = bandit.route_suspended(cells, names, pol.get("min_n", 20), pol.get("rate", 1.0))
            probe = bool(sus) and int(route.get("since_probe", 0)) >= pol.get("probe", 30)
            if probe:
                out["probes"] += 1
                route["since_probe"] = 0
            elif arm in sus:
                blocked = sus
        elif pol.get("demote"):
            kc = kind_cells.setdefault(str(r.get("goal_kind")), {})
            c = kc.get(arm) or {}
            if int(c.get("n", 0)) >= 20 and float(c.get("reg", 0)) > int(c.get("n", 0)) and len(kc) > 1:
                blocked = [arm]
        if blocked:
            out["suspended"] += 1
            out["kept_skipped"] += int(r["reward01"])
            route["since_probe"] = int(route.get("since_probe", 0)) + 1
            if mode == "dm":
                alts = [rates[(via, a)] for a in arm_names if a not in blocked and (via, a) in rates]
                n = sum(x[2] for x in alts)
                if n:
                    out["attempts"] += 1
                    out["kept"] += sum(x[0] * x[2] for x in alts) / n
                    out["regressions"] += sum(x[1] * x[2] for x in alts) / n
            continue
        reg = 0 if r["reward01"] else int(r.get("regressions") or 0)
        out["attempts"] += 1
        out["kept"] += int(r["reward01"])
        out["regressions"] += reg
        bandit.route_update(route, arm, int(r["reward01"]), reg)
        kc = kind_cells.setdefault(str(r.get("goal_kind")), {})
        c = kc.setdefault(arm, {"n": 0, "reg": 0.0})
        c["n"] += 1
        c["reg"] += reg
        st["n"] += 1
        st["kept"] += int(r["reward01"])
        st["tail"].append(int(r["reward01"]))
        st["last"] = ran
        ran += 1
    k = out["kept"]
    out["regressions_per_keep"] = round(out["regressions"] / k, 1) if k else None
    out["kept_per_attempt"] = round(k / out["attempts"], 4) if out["attempts"] else None
    out["regressions_per_attempt"] = round(out["regressions"] / out["attempts"], 3) if out["attempts"] else None
    for key in ("attempts", "kept", "regressions"):
        out[key] = round(out[key], 1)
    return out


def report(rows: List[Dict[str, Any]], policies: Optional[Dict[str, Dict[str, Any]]] = None) -> Dict[str, Any]:
    policies = policies or POLICIES
    return {"rows": len(rows), "first": rows[0]["ts"] if rows else None, "last": rows[-1]["ts"] if rows else None,
            "filter": {n: simulate(rows, p, "filter") for n, p in policies.items()},
            "dm": {n: simulate(rows, p, "dm") for n, p in policies.items()}}


def main(argv: Optional[List[str]] = None) -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--root", default=str(ROOT))
    ap.add_argument("--rows")
    ap.add_argument("--git", action="store_true")
    ap.add_argument("--out")
    ap.add_argument("--dump-rows")
    a = ap.parse_args(argv)
    root = Path(a.root)
    traj = root / "memory" / "learning" / "trajectories.jsonl"
    if a.rows:
        rows, src = load_rows(Path(a.rows)), a.rows
    elif traj.is_file() and not a.git:
        rows, src = load_rows(traj), str(traj)
    else:
        rows, src = rows_from_git(root), "git:artifacts/learning_summary.json recent"
    if a.dump_rows:
        Path(a.dump_rows).write_text(json.dumps(rows, separators=(",", ":")) + "\n", encoding="utf-8")
    doc = {"source": src, **report(rows)}
    text = json.dumps(doc, indent=2)
    if a.out:
        Path(a.out).write_text(text + "\n", encoding="utf-8")
    print(text)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
