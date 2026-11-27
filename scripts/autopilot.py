"""Batch 11: phase B (ETHER_SWARM=1) promotes and rolls back by itself, from measurement only.

Phase A (default, config/host_defaults.json): ETHER_SWARM=record, the swarm critics run in shadow and
change nothing. After ETHER_AUTOPILOT_HEALTHY_H (6) healthy hours in a row the host switches to
ETHER_SWARM=1 (K=2 serialized proposals, one model call at a time, best one gated).

Kill switch: once phase B has spent ETHER_AUTOPILOT_JUDGE_GPU_H (6) GPU-hours, real kept per GPU-hour
since promotion is compared with phase A's (same window rule). Down more than ETHER_AUTOPILOT_DROP
(0.10) -> back to record, no re-promotion for ETHER_AUTOPILOT_COOLDOWN_H (168 h). Kept counts come from
learning_summary.json metrics (honest-gate real kept only; planted attempts are not in them).

Healthy pass: the previous host_main.json has no 'failing' signal and no queue / sota_stale signal.
If the owner set ETHER_SWARM in the environment, the autopilot only reports and never changes it.
State and every decision: artifacts/autopilot.json.
"""
from __future__ import annotations

import json
import os
import time
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Dict, Optional

STATE = "artifacts/autopilot.json"
BAD_SIGNALS = {"queue", "sota_stale"}


def _f(name: str, default: float) -> float:
    try:
        return float(os.getenv(name, str(default)))
    except ValueError:
        return default


def _read(path: Path) -> Dict[str, Any]:
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
        return data if isinstance(data, dict) else {}
    except Exception:
        return {}


def _iso(now: float) -> str:
    return datetime.fromtimestamp(now, timezone.utc).isoformat(timespec="seconds")


def healthy(host: Dict[str, Any]) -> bool:
    if not host:
        return False
    for s in host.get("health_signals") or []:
        if not isinstance(s, dict):
            continue
        if s.get("level") == "failing" or s.get("name") in BAD_SIGNALS:
            return False
    return True


def counters(root: Path) -> Dict[str, float]:
    m = _read(Path(root) / "artifacts" / "learning_summary.json").get("metrics") or {}
    return {"kept": float(m.get("kept") or 0), "gpu_hours": float(m.get("gpu_hours") or 0),
            "attempts": float(m.get("attempts") or 0)}


def rate(now_c: Dict[str, float], since: Dict[str, float]) -> Optional[float]:
    gh = now_c["gpu_hours"] - float(since.get("gpu_hours") or 0)
    if gh <= 0:
        return None
    return (now_c["kept"] - float(since.get("kept") or 0)) / gh


def step(root: Path, now: Optional[float] = None) -> Dict[str, Any]:
    """Decide this pass's ETHER_SWARM and record why. Returns the artifact row."""
    root = Path(root)
    now = time.time() if now is None else now
    st = _read(root / STATE)
    st.setdefault("phase", "A")
    explicit = "ETHER_SWARM" in {k for k in os.getenv("ETHER_EXPLICIT_KEYS", "").split(",") if k}
    if os.getenv("ETHER_AUTOPILOT", "1") == "0" or explicit:
        if explicit:
            st["note"] = "owner override: ETHER_SWARM=%s" % os.getenv("ETHER_SWARM", "0")
        else:
            st["note"] = "ETHER_AUTOPILOT=0"
        st["ts"] = _iso(now)
        _save(root, st)
        return st
    host = _read(root / "artifacts" / "host_main.json")
    c = counters(root)
    ok = healthy(host)
    events = [e for e in (st.get("events") or []) if isinstance(e, dict)]
    if st["phase"] == "A":
        if not ok:
            st["healthy_since"] = None
            st.pop("a_start", None)
        elif not st.get("healthy_since"):
            st["healthy_since"] = now
            st["a_start"] = c
        hours = (now - float(st["healthy_since"])) / 3600 if st.get("healthy_since") else 0.0
        st["healthy_h"] = round(hours, 2)
        blocked = now < float(st.get("no_promote_until") or 0)
        if ok and hours >= _f("ETHER_AUTOPILOT_HEALTHY_H", 6) and not blocked:
            base = rate(c, st.get("a_start") or {})
            if base is None:
                base = (c["kept"] / c["gpu_hours"]) if c["gpu_hours"] > 0 else 0.0
            st.update({"phase": "B", "promoted_ts": now, "b_start": c, "baseline_kpgh": round(base, 4)})
            events.append({"ts": _iso(now), "event": "promote", "baseline_kpgh": round(base, 4),
                           "healthy_h": round(hours, 2)})
    else:
        b_start = st.get("b_start") or {}
        spent = c["gpu_hours"] - float(b_start.get("gpu_hours") or 0)
        st["b_gpu_hours"] = round(spent, 3)
        if spent >= _f("ETHER_AUTOPILOT_JUDGE_GPU_H", 6) and not st.get("judged"):
            b = rate(c, b_start) or 0.0
            base = float(st.get("baseline_kpgh") or 0)
            st["b_kpgh"] = round(b, 4)
            if b < base * (1 - _f("ETHER_AUTOPILOT_DROP", 0.10)):
                st.update({"phase": "A", "healthy_since": None, "judged": False,
                           "no_promote_until": now + _f("ETHER_AUTOPILOT_COOLDOWN_H", 168) * 3600})
                events.append({"ts": _iso(now), "event": "rollback", "b_kpgh": round(b, 4), "baseline_kpgh": base})
            else:
                st["judged"] = True
                events.append({"ts": _iso(now), "event": "confirm", "b_kpgh": round(b, 4), "baseline_kpgh": base})
    os.environ["ETHER_SWARM"] = "1" if st["phase"] == "B" else "record"
    st.update({"ts": _iso(now), "swarm": os.environ["ETHER_SWARM"], "healthy": ok, "counters": c,
               "events": events[-30:], "note": "auto"})
    _save(root, st)
    return st


def _save(root: Path, st: Dict[str, Any]) -> None:
    path = Path(root) / STATE
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(".tmp")
    tmp.write_text(json.dumps(st, indent=2, default=str) + "\n", encoding="utf-8")
    os.replace(tmp, path)
