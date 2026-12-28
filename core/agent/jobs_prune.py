"""Batch 23 + Batch 30: the pending job FIFO stops growing (ETHER_JOBS_PRUNE / ETHER_JOBS_PRUNE_MEDIC, code default off, host on). CPU only, no spawn.

Live 12-12 10:47 AM Bogota: artifacts/jobs/pending held 92 jobs, 53 medic_hb_* (an outside medic enqueues one
heartbeat check whenever host commits look stale) and 39 gem_energy_publish_* (one per day since 2026-10-12).
Since batch 11 the supervisor owns the loop and no FIFO worker drains FAST jobs on the 1650, so both families only
pile up (docs/AUDIT_SOTA_2026-11-21_B5 already counted 31).

prune(root, alive):
  * heartbeat families (ETHER_JOBS_PRUNE_HEARTBEAT, default medic_hb): a running host IS the answer to a heartbeat
    check; while host_main reports alive every pending one is closed as answered. Under ETHER_JOBS_PRUNE_MEDIC=1,
    medic_hb_* jobs are ALSO auto-archived whenever they are older than ETHER_JOBS_PRUNE_MEDIC_AGE_S (default 300s)
    or whenever a fresh artifacts/app_alive.json reports alive=true;
  * superseding families (ETHER_JOBS_PRUNE_SUPERSEDE, default gem_energy_publish): only the newest job of the family
    stays pending; older ones are closed as superseded.
Closed jobs are MOVED to artifacts/jobs/done/ with a report {"ok": true, "skipped": true, "pruned": <why>} (nothing
is deleted, nothing is run). LIVE-class jobs and every other family are never touched. At most
ETHER_JOBS_PRUNE_MAX (200) per pass.
"""
from __future__ import annotations

import json
import os
import re
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

_FAMILY = re.compile(r"^(?P<fam>[A-Za-z][A-Za-z_]*?)_(?P<stamp>\d{8}(?:_\d{6})?)$")


def medic_prune_enabled() -> bool:
    return os.getenv("ETHER_JOBS_PRUNE_MEDIC", "0").strip().lower() in ("1", "on", "true", "yes")


def enabled() -> bool:
    return (
        os.getenv("ETHER_JOBS_PRUNE", "0").strip().lower() in ("1", "on", "true", "yes")
        or medic_prune_enabled()
    )


def _list(name: str, default: str) -> List[str]:
    return [x.strip() for x in os.getenv(name, default).split(",") if x.strip()]


def family(stem: str) -> str:
    m = _FAMILY.match(stem)
    return m.group("fam") if m else ""


def _stamp(p: Path) -> str:
    m = _FAMILY.match(p.stem)
    return m.group("stamp") if m else ""


def _parse_stamp_utc(p: Path) -> Optional[datetime]:
    st = _stamp(p)
    for fmt in ("%Y%m%d_%H%M%S", "%Y%m%d"):
        try:
            return datetime.strptime(st, fmt).replace(tzinfo=timezone.utc)
        except ValueError:
            continue
    return None


def _fresh_app_alive(root: Path, now: datetime, max_age_s: float = 1800.0) -> bool:
    p = Path(root) / "artifacts" / "app_alive.json"
    if not p.is_file():
        return False
    try:
        doc = json.loads(p.read_text(encoding="utf-8"))
        if not isinstance(doc, dict) or not doc.get("alive"):
            return False
        ts_raw = str(doc.get("ts") or "").strip()
        if not ts_raw:
            return False
        ts = datetime.fromisoformat(ts_raw.replace("Z", "+00:00"))
        if ts.tzinfo is None:
            ts = ts.replace(tzinfo=timezone.utc)
        return (now - ts).total_seconds() <= max_age_s
    except Exception:
        return False


def _medic_age_s(p: Path, now: datetime) -> float:
    ts = _parse_stamp_utc(p)
    if ts is not None:
        return max(0.0, (now - ts).total_seconds())
    try:
        return max(0.0, now.timestamp() - p.stat().st_mtime)
    except OSError:
        return 0.0


def prune(root: Path, alive: bool = True, now: Optional[datetime] = None) -> Dict[str, Any]:
    root = Path(root)
    pend = root / "artifacts" / "jobs" / "pending"
    done = root / "artifacts" / "jobs" / "done"
    if not pend.is_dir():
        return {"ran": False, "why": "no pending dir"}
    now = now or datetime.now(timezone.utc)
    heart = set(_list("ETHER_JOBS_PRUNE_HEARTBEAT", "medic_hb"))
    sup = set(_list("ETHER_JOBS_PRUNE_SUPERSEDE", "gem_energy_publish"))
    medic_on = medic_prune_enabled()
    try:
        medic_max_age = max(0.0, float(os.getenv("ETHER_JOBS_PRUNE_MEDIC_AGE_S", "300")))
    except ValueError:
        medic_max_age = 300.0
    try:
        cap = max(0, int(os.getenv("ETHER_JOBS_PRUNE_MAX", "200")))
    except ValueError:
        cap = 200
    fresh_alive = _fresh_app_alive(root, now) if medic_on else False
    fams: Dict[str, List[Path]] = {}
    for p in sorted(pend.glob("*.json")):
        f = family(p.stem)
        if f in heart or f in sup:
            fams.setdefault(f, []).append(p)
    victims: List[Tuple[Path, str]] = []
    for f, ps in sorted(fams.items()):
        ps = sorted(ps, key=_stamp)
        if f in heart:
            for p in ps:
                if alive:
                    victims.append((p, "heartbeat answered: host alive"))
                elif medic_on and fresh_alive:
                    victims.append((p, "heartbeat answered: fresh app_alive.json"))
                elif medic_on and _medic_age_s(p, now) >= medic_max_age:
                    victims.append((p, f"heartbeat expired: older than {int(medic_max_age)}s"))
        else:
            victims += [(p, "superseded by " + ps[-1].stem) for p in ps[:-1]]
    moved: Dict[str, int] = {}
    kept_live = 0
    for p, why in victims[:cap]:
        try:
            job = json.loads(p.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            continue
        if not isinstance(job, dict) or str(job.get("class") or "").lower() == "live":
            kept_live += 1
            continue
        job["report"] = {"ok": True, "skipped": True, "pruned": why, "finished": now.isoformat(timespec="seconds")}
        done.mkdir(parents=True, exist_ok=True)
        try:
            tmp = done / (p.name + ".tmp")
            tmp.write_text(json.dumps(job, indent=2) + "\n", encoding="utf-8")
            os.replace(tmp, done / p.name)
            p.unlink()
        except OSError:
            continue
        moved[family(p.stem)] = moved.get(family(p.stem), 0) + 1
    left = len(list(pend.glob("*.json")))
    return {
        "ran": True,
        "moved": moved,
        "n": sum(moved.values()),
        "pending_left": left,
        "live_kept": kept_live,
        "alive": bool(alive),
        "medic_pruned": int(moved.get("medic_hb", 0)),
    }
