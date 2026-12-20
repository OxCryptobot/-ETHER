"""Batch 27 Pillar 2: poison-goal infra backoff & rotation (ETHER_INFRA_BACKOFF, default off, host on).

Live 2026-12-19 02:12–09:12 AM COT: `sota._guard` treated every `infra: HTTPError` as a
non-lesson and never cooled the goal, so the host hammered the exact same `fix_test` goal
(`fix_test_every_arm_produces_a_distinguishable_prompt`) for 7+ hours straight.

This module persists per-goal consecutive infra failure counts in
`memory/learning/infra_backoff.json` (next to `trajectories.jsonl`):
  * `record_infra(root, goal_id, error)` increments consecutive infra failures for `goal_id`.
    Once `n >= ETHER_INFRA_BACKOFF_N` (default 2), sets an exponential cooldown starting at
    `ETHER_INFRA_BACKOFF_S` (default 3600 s, capped at 21600 s = 6 h).
  * `clear_goal(root, goal_id)` resets the entry on any non-infra attempt (pass or normal fail).
  * `cooling_goals(root)` returns the set of goal IDs currently in infra cooldown so
    `goal_source._blocked` skips them and `sota.run` rotates cleanly to healthy goals.
"""
from __future__ import annotations

import json
import os
import time
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Dict, Optional, Set

BACKOFF_FILE = "infra_backoff.json"
MAX_COOLDOWN_S = 21600.0  # 6 hours hard cap


def enabled() -> bool:
    return os.getenv("ETHER_INFRA_BACKOFF", "0").strip().lower() in ("1", "on", "true", "yes")


def threshold_n() -> int:
    try:
        return max(1, int(float(os.getenv("ETHER_INFRA_BACKOFF_N", "2"))))
    except ValueError:
        return 2


def base_cooldown_s() -> float:
    try:
        return max(60.0, float(os.getenv("ETHER_INFRA_BACKOFF_S", "3600")))
    except ValueError:
        return 3600.0


def backoff_path(root: Path) -> Path:
    from core.agent.outcome import _dir

    return _dir(Path(root)) / BACKOFF_FILE


def load(root: Path) -> Dict[str, Any]:
    path = backoff_path(root)
    if path.is_file():
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
            if isinstance(data, dict) and isinstance(data.get("goals"), dict):
                return data
        except Exception:
            pass
    return {"schema": 1, "goals": {}}


def save(root: Path, data: Dict[str, Any]) -> None:
    path = backoff_path(root)
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(".tmp")
    tmp.write_text(json.dumps(data, indent=2, sort_keys=True) + "\n", encoding="utf-8")
    os.replace(tmp, path)


def record_infra(root: Path, goal_id: str, error: str = "", *, now: Optional[float] = None) -> Dict[str, Any]:
    """Increment consecutive infra errors for goal_id; return entry including `cooled: bool`."""
    if not goal_id:
        return {"n": 0, "cooled": False, "until": 0.0}
    ts_now = time.time() if now is None else now
    data = load(root)
    goals = data.setdefault("goals", {})
    entry = dict(goals.get(goal_id) or {"n": 0, "until": 0.0})
    n = int(entry.get("n") or 0) + 1
    thr = threshold_n()
    until = float(entry.get("until") or 0.0)
    cooled = False
    if n >= thr:
        cool_s = min(MAX_COOLDOWN_S, base_cooldown_s() * (2 ** min(4, n - thr)))
        until = ts_now + cool_s
        cooled = True
    entry = {
        "n": n,
        "until": round(until, 1),
        "cooled": cooled,
        "last_error": str(error or "")[:160],
        "ts": datetime.fromtimestamp(ts_now, timezone.utc).isoformat(timespec="seconds"),
    }
    goals[goal_id] = entry
    # Keep state bounded to last 200 goals
    if len(goals) > 200:
        oldest = sorted(goals.items(), key=lambda kv: str((kv[1] or {}).get("ts") or ""))[: len(goals) - 200]
        for k, _ in oldest:
            goals.pop(k, None)
    save(root, data)
    return entry


def clear_goal(root: Path, goal_id: str) -> None:
    """Clear infra backoff state for goal_id once a non-infra attempt completes."""
    if not goal_id:
        return
    path = backoff_path(root)
    if not path.is_file():
        return
    data = load(root)
    if goal_id in (data.get("goals") or {}):
        data["goals"].pop(goal_id, None)
        save(root, data)


def cooling_goals(root: Path, *, now: Optional[float] = None) -> Set[str]:
    """Goal IDs currently in infra cooldown."""
    if not enabled():
        return set()
    ts_now = time.time() if now is None else now
    data = load(root)
    out: Set[str] = set()
    for gid, entry in (data.get("goals") or {}).items():
        if isinstance(entry, dict) and float(entry.get("until") or 0.0) > ts_now:
            out.add(str(gid))
    return out


def soonest_until(root: Path, *, now: Optional[float] = None) -> Optional[float]:
    if not enabled():
        return None
    ts_now = time.time() if now is None else now
    data = load(root)
    times = [float(e.get("until") or 0.0) for e in (data.get("goals") or {}).values()
             if isinstance(e, dict) and float(e.get("until") or 0.0) > ts_now]
    return min(times) if times else None
