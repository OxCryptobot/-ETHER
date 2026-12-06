"""Batch 11: phase B (ETHER_SWARM=1) promotes and rolls back by itself, from measurement only.

Phase A (default, config/host_defaults.json): ETHER_SWARM=record, the swarm critics run in shadow and
change nothing. After ETHER_AUTOPILOT_HEALTHY_H (6) healthy hours in a row the host switches to
ETHER_SWARM=1 (K=2 serialized proposals, one model call at a time, best one gated).

Kill switch: once phase B has spent ETHER_AUTOPILOT_JUDGE_GPU_H (6) GPU-hours, real kept per GPU-hour
since promotion is compared with phase A's (same window rule). Down more than ETHER_AUTOPILOT_DROP
(0.10) -> back to record, no re-promotion for ETHER_AUTOPILOT_COOLDOWN_H (168 h). Kept counts come from
learning_summary.json metrics (honest-gate real kept only; planted attempts are not in them).

Batch 12 (the 0.0 vs 0.0 bug): on the host phase A measured 0 keeps, so baseline_kpgh was 0.0; the
swarm was promoted and then "confirmed" (0.0 >= 0.0 x 0.9) after 19.8 GPU-hours with 0 keeps. Now:
  * promote only when the phase-A window has >= ETHER_AUTOPILOT_MIN_BASE_GPU_H (3) GPU-hours AND
    >= ETHER_AUTOPILOT_MIN_BASE_KEPT (1) keeps, so baseline_kpgh > 0; otherwise stay in A ("no_baseline").
  * confirm only with phase-B keeps >= ETHER_AUTOPILOT_MIN_B_KEPT (1) and kpgh >= baseline x (1 - DROP).
  * a phase B with baseline_kpgh <= 0 (state written by batch 11) rolls back on the next pass.
  * a phase B with 0 keeps after ETHER_AUTOPILOT_ZERO_KEEP_GPU_H (3) GPU-hours rolls back, judged or not.
Rollback = ETHER_SWARM=record (phase A: shadow critics only, one model call per try).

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
            a0 = st.get("a_start") or {}
            win_gh = c["gpu_hours"] - float(a0.get("gpu_hours") or 0)
            win_kept = c["kept"] - float(a0.get("kept") or 0)
            if win_gh < _f("ETHER_AUTOPILOT_MIN_BASE_GPU_H", 3) or win_kept < _f("ETHER_AUTOPILOT_MIN_BASE_KEPT", 1):
                # batch 12: no measurable baseline -> nothing to judge phase B against; do not promote
                st["note_baseline"] = "no_baseline: %.2f GPU-h, %d kept in phase A window" % (win_gh, int(win_kept))
            else:
                base = win_kept / win_gh
                st.pop("note_baseline", None)
                st.update({"phase": "B", "promoted_ts": now, "b_start": c, "baseline_kpgh": round(base, 4),
                           "judged": False})
                events.append({"ts": _iso(now), "event": "promote", "baseline_kpgh": round(base, 4),
                               "healthy_h": round(hours, 2)})
    else:
        b_start = st.get("b_start") or {}
        spent = c["gpu_hours"] - float(b_start.get("gpu_hours") or 0)
        st["b_gpu_hours"] = round(spent, 3)
        b_kept = c["kept"] - float(b_start.get("kept") or 0)
        st["b_kept"] = int(b_kept)
        base = float(st.get("baseline_kpgh") or 0)
        b = rate(c, b_start) or 0.0
        why = ""
        if base <= 0:
            why = "no_baseline"  # batch 12: promoted against 0.0 by batch 11; nothing can confirm it
        elif b_kept <= 0 and spent >= _f("ETHER_AUTOPILOT_ZERO_KEEP_GPU_H", 3):
            why = "zero_keeps"
        elif spent >= _f("ETHER_AUTOPILOT_JUDGE_GPU_H", 6) and not st.get("judged"):
            st["b_kpgh"] = round(b, 4)
            if b_kept < _f("ETHER_AUTOPILOT_MIN_B_KEPT", 1) or b < base * (1 - _f("ETHER_AUTOPILOT_DROP", 0.10)):
                why = "below_baseline"
            else:
                st["judged"] = True
                events.append({"ts": _iso(now), "event": "confirm", "b_kpgh": round(b, 4), "baseline_kpgh": base,
                               "b_kept": int(b_kept)})
        if why:
            st["b_kpgh"] = round(b, 4)
            st.update({"phase": "A", "healthy_since": None, "judged": False, "a_start": None,
                       "no_promote_until": now + _f("ETHER_AUTOPILOT_COOLDOWN_H", 168) * 3600})
            events.append({"ts": _iso(now), "event": "rollback", "why": why, "b_kpgh": round(b, 4),
                           "baseline_kpgh": base, "b_kept": int(b_kept), "b_gpu_hours": round(spent, 3)})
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
