"""Batch 24: durable lifetime route ledger (ETHER_ROUTE_LEDGER, code default off, host on).

Live 2026-12-18 9:39 PM COT: trajectories.jsonl rotates at MAX_TRAJ=2000. sbfl had 0/495 on Dec 12 and was
retired, but as older rows aged out its window count fell to 272 (< 300) and it un-retired itself (since_last: 3).
variant is at 0/301 and will resurrect the same way once 2 rows age out.

This module persists cumulative per-route counts and lifetime retirement state in memory/learning/route_ledger.json
(next to trajectories.jsonl):
  * observe(root, row) increments total_graded and the route's cumulative n / kept / last_at on every graded real
    attempt (called from outcome.record).
  * sync(root, rows) reconciles the ledger against the current trajectory window on load (monotonic max of n and
    kept) so upgrading from a pre-ledger host starts from at least the full window counts.
  * Once a route reaches n >= ETHER_ROUTE_RETIRE_N with kept == 0, retired_ever stays True across trajectory
    rotations; only a real keep (kept > 0) lifts it. Probes still fire every ETHER_ROUTE_RETIRE_PROBE graded
    attempts on other routes (measured via total_graded - last_at).
"""
from __future__ import annotations

import json
import os
from pathlib import Path
from typing import Any, Dict, List, Optional

LEDGER_FILE = "route_ledger.json"


def enabled() -> bool:
    return os.getenv("ETHER_ROUTE_LEDGER", "0").strip().lower() in ("1", "on", "true", "yes")


def seed_enabled() -> bool:
    """Batch 27 (ETHER_ROUTE_LEDGER_SEED, code default off, host on): monotonically seed the
    durable ledger from bandit_<kind>.json lifetime per-route counts so zero-keep routes that aged
    out of the 2000-row trajectory window (e.g. sbfl 0/659) stay retired immediately."""
    return os.getenv("ETHER_ROUTE_LEDGER_SEED", "0").strip().lower() in ("1", "on", "true", "yes")


def bandit_route_counts(root: Path) -> Dict[str, Dict[str, int]]:
    out: Dict[str, Dict[str, int]] = {}
    try:
        from core.agent import bandit as _bandit
    except Exception:
        return out
    for kind in ("fix_test", "lint", "grow_test"):
        try:
            bdata = _bandit.load(Path(root), kind)
        except Exception:
            continue
        for via, rrow in (bdata.get("routes") or {}).items():
            cells = (rrow or {}).get("arms") or {}
            n = sum(int((c or {}).get("n") or 0) for c in cells.values())
            p = sum(int((c or {}).get("passes") or 0) for c in cells.values())
            if n <= 0:
                continue
            cur = out.setdefault(str(via), {"n": 0, "passes": 0})
            cur["n"] += n
            cur["passes"] += p
    return out


def merge_bandit_seed(data: Dict[str, Any], bcounts: Dict[str, Dict[str, int]],
                      n_min: Optional[int] = None) -> Dict[str, Any]:
    """Pure monotonic seed of zero-keep lifetime route counts from bandit into ledger."""
    if not bcounts:
        return data
    nm = _n_min(n_min)
    routes = {k: dict(v) for k, v in (data.get("routes") or {}).items()}
    tot = int(data.get("total_graded") or 0)
    for via, bc in bcounts.items():
        bn, bp = int(bc.get("n") or 0), int(bc.get("passes") or 0)
        if bn <= 0 or bp > 0:
            continue  # only seed strictly zero-keep routes so we never undercount keeps
        old = dict(routes.get(via) or {"n": 0, "kept": 0, "last_at": 0, "retired_ever": False})
        if int(old.get("kept") or 0) > 0:
            continue
        n = max(int(old.get("n") or 0), bn)
        retired_ever = bool(old.get("retired_ever")) or (n >= nm)
        routes[via] = {"n": n, "kept": 0, "last_at": int(old.get("last_at") or 0), "retired_ever": retired_ever}
        tot = max(tot, n)
    return {"schema": 1, "total_graded": tot, "routes": routes}


def _n_min(n_min: Optional[int] = None) -> int:
    if n_min is not None:
        return max(1, int(n_min))
    try:
        return max(1, int(float(os.getenv("ETHER_ROUTE_RETIRE_N", "300"))))
    except ValueError:
        return 300


def _probe(probe: Optional[int] = None) -> int:
    if probe is not None:
        return max(0, int(probe))
    try:
        return max(0, int(float(os.getenv("ETHER_ROUTE_RETIRE_PROBE", "200"))))
    except ValueError:
        return 200


def ledger_path(root: Path) -> Path:
    from core.agent.outcome import _dir

    return _dir(Path(root)) / LEDGER_FILE


def load(root: Path) -> Dict[str, Any]:
    path = ledger_path(root)
    if path.is_file():
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
            if isinstance(data, dict) and isinstance(data.get("routes"), dict):
                data.setdefault("schema", 1)
                data.setdefault("total_graded", 0)
                return data
        except Exception:
            pass
    return {"schema": 1, "total_graded": 0, "routes": {}}


def save(root: Path, data: Dict[str, Any]) -> None:
    path = ledger_path(root)
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(".tmp")
    tmp.write_text(json.dumps(data, indent=2, sort_keys=True) + "\n", encoding="utf-8")
    os.replace(tmp, path)


def _window_stats(rows: List[Dict[str, Any]]) -> Dict[str, Dict[str, int]]:
    from core.agent import route_share

    out: Dict[str, Dict[str, int]] = {}
    for i, r in enumerate(rows):
        v = route_share.via_of(r)
        c = out.setdefault(v, {"n": 0, "kept": 0, "last": -1})
        c["n"] += 1
        c["kept"] += 1 if route_share.is_keep(r) else 0
        c["last"] = i
    return out


def merge_with_window(data: Dict[str, Any], rows: List[Dict[str, Any]],
                      n_min: Optional[int] = None) -> Dict[str, Any]:
    """Pure monotonic merge of a loaded ledger with the current graded real trajectory window."""
    nm = _n_min(n_min)
    win = _window_stats(rows)
    w_tot = len(rows)
    tot = max(int(data.get("total_graded") or 0), w_tot)
    routes: Dict[str, Dict[str, Any]] = {}
    for v in sorted(set(data.get("routes") or {}) | set(win)):
        old = dict((data.get("routes") or {}).get(v) or {})
        w = win.get(v)
        n = max(int(old.get("n") or 0), w["n"] if w else 0)
        kept = max(int(old.get("kept") or 0), w["kept"] if w else 0)
        old_last = int(old.get("last_at") or 0)
        if w is not None:
            # Align window recency onto total_graded scale (most recent row = tot)
            win_last = tot - (w_tot - 1 - w["last"])
            last_at = max(old_last, win_last)
        else:
            last_at = old_last
        retired_ever = bool(old.get("retired_ever")) or (n >= nm and kept == 0)
        if kept > 0:
            retired_ever = False
        routes[v] = {"n": n, "kept": kept, "last_at": last_at, "retired_ever": retired_ever}
    return {"schema": 1, "total_graded": tot, "routes": routes}


def observe(root: Path, row: Dict[str, Any], n_min: Optional[int] = None) -> Dict[str, Any]:
    """Record one newly graded real attempt into the durable ledger."""
    from core.agent import route_share

    if row.get("kind") not in ("pass", "fail") or (row.get("goal_kind") or "legacy") == "legacy":
        return load(root)
    nm = _n_min(n_min)
    data = load(root)
    tot = int(data.get("total_graded") or 0) + 1
    data["total_graded"] = tot
    v = route_share.via_of(row)
    c = dict((data.get("routes") or {}).get(v) or {"n": 0, "kept": 0, "last_at": 0, "retired_ever": False})
    c["n"] = int(c.get("n") or 0) + 1
    if route_share.is_keep(row):
        c["kept"] = int(c.get("kept") or 0) + 1
        c["retired_ever"] = False
    elif c["n"] >= nm and int(c.get("kept") or 0) == 0:
        c["retired_ever"] = True
    c["last_at"] = tot
    data.setdefault("routes", {})[v] = c
    save(root, data)
    return data


def report(root: Optional[Path], rows: List[Dict[str, Any]],
           n_min: Optional[int] = None, probe: Optional[int] = None,
           data: Optional[Dict[str, Any]] = None) -> Dict[str, Dict[str, Any]]:
    """Drop-in replacement for goal_source.retire_report using cumulative durable counts."""
    nm = _n_min(n_min)
    pr = _probe(probe)
    base = data if data is not None else (load(root) if root is not None else {"schema": 1, "total_graded": 0, "routes": {}})
    if seed_enabled() and root is not None:
        base = merge_bandit_seed(base, bandit_route_counts(root), n_min=nm)
    merged = merge_with_window(base, rows, n_min=nm)
    tot = int(merged.get("total_graded") or 0)
    out: Dict[str, Dict[str, Any]] = {}
    for v, c in (merged.get("routes") or {}).items():
        n = int(c.get("n") or 0)
        kept = int(c.get("kept") or 0)
        since = max(0, tot - int(c.get("last_at") or 0))
        dead = (bool(c.get("retired_ever")) or n >= nm) and kept == 0
        probe_due = bool(dead and pr and since >= pr)
        out[v] = {"n": n, "kept": kept, "since_last": since, "retired": bool(dead and not probe_due),
                  "probe_due": probe_due}
    return out
