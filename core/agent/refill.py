"""Batch 11: the queue refills itself. No env flag, no chat, no human.

Live evidence: 2026-11-24 21:14Z to 2026-11-27 the 1650 ran 124+ supervisor cycles with
`next_goal: none` while real_queue showed 95 open goals: every goal was exhausted or filtered
(ETHER_GOAL_LIVE_ONLY=1 was set user-wide), planted goals and scouts were behind flags nobody set.

ensure(root) runs at the start of every writer pass (scripts/host_main._learn), before next_goal.
When no real goal is selectable it climbs a ladder and stops at the first rung that yields one:

  1. widen     ETHER_GOAL_LIVE_ONLY off for this process (sticky for ETHER_SELF_DRIVE_WIDEN_H, 24 h,
               so the queue does not flap); skipped if the owner set it explicitly AND
               ETHER_SELF_DRIVE_RESPECT_LIVE_ONLY=1.
  2. readmit   exhausted goals get a fresh round now (goal_source.readmit(force=True)).
  3. unpark    goals parked after ETHER_ABORT_MAX baseline aborts older than 24 h get one more try
               (batch 10 made the gate timeout follow measured speed, so old aborts are stale).
  4. scouts    one CPU-only failing-test shard + lint scan (core/agent/scouts.refill), cooldown kept.
  5. planted   ETHER_PLANTED_GOALS=1 for this process: sota plants one validated bug in a scratch
               copy only when real selectable is still 0 (batch 10 item 5f).

Honesty: no rung creates a PASS. Readmitted / unparked goals are the same real goals and still need
tool edit + target test + 0 regressions. Planted attempts stay `planted: true` and are counted apart
(learning_summary real_kept vs planted_*). Every rung is written to artifacts/self_drive.json.
(Name: artifacts/self_heal.json already belongs to scripts/self_heal.py, the scheduled-task healer.)
"""
from __future__ import annotations

import json
import os
import time
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Dict, List, Optional

STATE = "artifacts/self_drive.json"
HISTORY = 50


def enabled() -> bool:
    return os.getenv("ETHER_SELF_DRIVE", "1") != "0"


def _now_iso(now: float) -> str:
    return datetime.fromtimestamp(now, timezone.utc).isoformat(timespec="seconds")


def _f(name: str, default: float) -> float:
    try:
        return float(os.getenv(name, str(default)))
    except ValueError:
        return default


def load(root: Path) -> Dict[str, Any]:
    try:
        data = json.loads((Path(root) / STATE).read_text(encoding="utf-8"))
        return data if isinstance(data, dict) else {}
    except Exception:
        return {}


def save(root: Path, data: Dict[str, Any]) -> None:
    path = Path(root) / STATE
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(".tmp")
    tmp.write_text(json.dumps(data, indent=2, default=str) + "\n", encoding="utf-8")
    os.replace(tmp, path)


def last_attempt_age_s(root: Path, now: Optional[float] = None) -> Optional[float]:
    """Seconds since sota.json last.ts (the last real or planted attempt), None if unknown."""
    now = time.time() if now is None else now
    try:
        data = json.loads((Path(root) / "artifacts" / "sota.json").read_text(encoding="utf-8"))
        ts = datetime.fromisoformat(str((data.get("last") or {}).get("ts")))
        if ts.tzinfo is None:
            ts = ts.replace(tzinfo=timezone.utc)
        return max(0.0, now - ts.timestamp())
    except Exception:
        return None


def _selectable(root: Path) -> int:
    from core.agent import goal_source as gs

    try:
        return int(gs.why_blocked(root).get("selectable") or 0)
    except Exception:
        return 0


def _explicit(key: str) -> bool:
    return key in {k for k in os.getenv("ETHER_EXPLICIT_KEYS", "").split(",") if k}


def _unpark(root: Path, now: float) -> List[str]:
    from core.agent import goal_source as gs

    data = gs.load_index(root)
    aborts = data.get("aborts") or {}
    back = []
    for gid, a in list(aborts.items()):
        if gid in data.get("done", []) or int(a.get("n") or 0) < gs.abort_max():
            continue
        ts = gs._ts(a.get("ts"))
        if ts is not None and now - ts < _f("ETHER_SELF_DRIVE_UNPARK_S", 86400):
            continue
        aborts[gid] = {**a, "n": gs.abort_max() - 1, "unparked": _now_iso(now)}
        back.append(gid)
    if back:
        data["aborts"] = aborts
        gs.save_index(root, data)
    return back


def keep_floor(root: Path, now: float, sel: int) -> Dict[str, Any]:
    """Batch 23 (ETHER_QUEUE_FLOOR): every pass, before the queue is empty.
      1. readmit goals whose cooldown has passed (goal_source.readmit, cooldown kept, no extra rounds);
      2. while selectable < ETHER_QUEUE_FLOOR_N, one starvation supply run (goal_supply.starve: no 30 min
         cadence, ETHER_SUPPLY_STARVE_MAX_NEW goals, at most every ETHER_SUPPLY_STARVE_EVERY_S).
    Readmitted goals are the same real goals; supplied goals carry a machine-checked finding. CPU only."""
    from core.agent import goal_source as gs

    out: Dict[str, Any] = {"floor": gs.queue_floor_n(), "selectable_in": sel}
    try:
        out["readmit_due"] = len(gs.readmit(root, now=now))
    except Exception as exc:
        out["readmit_error"] = type(exc).__name__
    sel = _selectable(root)
    if sel < gs.queue_floor_n():
        try:
            from core.agent import goal_supply

            sup = goal_supply.starve(root, now=now)
            out["supply"] = {k: sup.get(k) for k in ("ran", "why", "added", "by_source", "candidates", "secs")
                             if k in sup}
        except Exception as exc:
            out["supply_error"] = type(exc).__name__
        sel = _selectable(root)
    if sel < gs.queue_floor_n() and gs.epoch_refresh_on():
        try:
            er = gs.epoch_refresh(root, now=now)
            if er:
                out["epoch_refresh"] = len(er)
        except Exception as exc:
            out["epoch_refresh_error"] = type(exc).__name__
        sel = _selectable(root)
    out["selectable"] = sel
    return out


def ensure(root: Path, now: Optional[float] = None) -> Dict[str, Any]:
    """Make sure the next writer pass has something to learn from. Never calls the model."""
    root = Path(root)
    now = time.time() if now is None else now
    if not enabled():
        return {"ran": False, "why": "ETHER_SELF_DRIVE=0"}
    from core.agent import goal_source as gs

    if not gs.enabled():
        return {"ran": False, "why": "goal_source off"}
    st = load(root)
    widen_until = float(st.get("widen_until") or 0)
    sticky = now < widen_until
    if sticky:
        os.environ["ETHER_GOAL_LIVE_ONLY"] = "0"
    if st.get("planted_on") and not (_explicit("ETHER_PLANTED_GOALS") and os.getenv("ETHER_PLANTED_GOALS") == "0"):
        os.environ["ETHER_PLANTED_GOALS"] = "1"
    sel = _selectable(root)
    sel0 = sel
    floor = None
    if gs.queue_floor_on():  # batch 23: keep the queue above a floor before it runs dry
        floor = keep_floor(root, now, sel)
        sel = int(floor.get("selectable", sel))
    age = last_attempt_age_s(root, now)
    row: Dict[str, Any] = {"ts": _now_iso(now), "selectable_before": sel0, "steps": [],
                           "last_attempt_age_s": None if age is None else round(age),
                           "dry_streak": int(os.getenv("ETHER_DRY_STREAK", "0") or 0)}
    if floor is not None:
        row["floor"] = floor
    if sel > 0:
        st["dry_passes"] = 0
        row.update({"ran": False, "why": "selectable", "selectable": sel, "widened": sticky})
        if age is not None and age > _f("ETHER_SELF_DRIVE_STALE_H", 6) * 3600:
            # goals exist but nothing was attempted for hours: infra (Ollama, gate) not the queue
            row["stale"] = True
        st["last"] = row
        save(root, st)
        return row
    st["dry_passes"] = int(st.get("dry_passes") or 0) + 1
    st["dry_total"] = int(st.get("dry_total") or 0) + 1
    row["ran"] = True
    steps: List[Dict[str, Any]] = row["steps"]

    def _step(name: str, **info: Any) -> int:
        n = _selectable(root)
        steps.append({"step": name, "selectable": n, **info})
        return n

    # 1. widen: drop the live-only filter (a leaked user env var emptied the queue for 50+ h)
    from core.agent import planted

    if planted.live_only():
        if _explicit("ETHER_GOAL_LIVE_ONLY") and os.getenv("ETHER_SELF_DRIVE_RESPECT_LIVE_ONLY") == "1":
            steps.append({"step": "widen", "skipped": "owner pinned ETHER_GOAL_LIVE_ONLY"})
        else:
            os.environ["ETHER_GOAL_LIVE_ONLY"] = "0"
            st["widen_until"] = now + _f("ETHER_SELF_DRIVE_WIDEN_H", 24) * 3600
            sel = _step("widen", live_only="off", until=_now_iso(st["widen_until"]))
    # 2. readmit exhausted goals now
    if sel == 0:
        try:
            back = gs.readmit(root, now=now, force=True)
        except Exception as exc:
            back = []
            steps.append({"step": "readmit", "error": type(exc).__name__})
        else:
            sel = _step("readmit", n=len(back))
    # 3. unpark long-parked aborts
    if sel == 0:
        try:
            back = _unpark(root, now)
        except Exception as exc:
            back = []
            steps.append({"step": "unpark", "error": type(exc).__name__})
        else:
            sel = _step("unpark", n=len(back))
    # 4. scouts: one CPU-only scan shard + lint (cooldown inside)
    if sel == 0:
        try:
            from core.agent import scouts

            sc = scouts.refill(root, now=now)
            sel = _step("scouts", ran=bool(sc.get("ran")), why=sc.get("why"),
                        added=(sc.get("scan") or {}).get("added"), lint_added=sc.get("lint_added"))
        except Exception as exc:
            steps.append({"step": "scouts", "error": type(exc).__name__})
    # 5. planted goals (scratch copy, counted apart from real)
    if sel == 0:
        if _explicit("ETHER_PLANTED_GOALS") and os.getenv("ETHER_PLANTED_GOALS") == "0":
            steps.append({"step": "planted", "skipped": "owner set ETHER_PLANTED_GOALS=0"})
        else:
            os.environ["ETHER_PLANTED_GOALS"] = "1"
            st["planted_on"] = True
            steps.append({"step": "planted", "on": True, "selectable": 0})
    row["selectable"] = sel
    st["last"] = row
    hist = [h for h in (st.get("history") or []) if isinstance(h, dict)]
    hist.append({"ts": row["ts"], "steps": [s.get("step") for s in steps], "selectable": sel})
    st["history"] = hist[-HISTORY:]
    save(root, st)
    return row
