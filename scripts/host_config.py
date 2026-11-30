"""Batch 11: committed host defaults instead of hand-set user env vars.

Before batch 11 every behaviour switch (planted goals, scouts, pre-gates, swarm) was an ETHER_* variable
the owner had to set user-wide on the 1650, and a leaked one (ETHER_GOAL_LIVE_ONLY=1) emptied the queue.
Now config/host_defaults.json is read at the start of every supervisor cycle and every writer pass:

  * a key already in the environment wins (the owner can still override anything);
  * ETHER_EXPLICIT_KEYS lists the keys that came from the real environment, so later code
    (scripts/autopilot.py, core/agent/refill.py) knows which values it may change by itself;
  * nothing here runs on import, and tests/conftest.py scrubs ETHER_* so tests never see it.
"""
from __future__ import annotations

import json
import os
from pathlib import Path
from typing import Any, Dict, MutableMapping, Optional

DEFAULTS = "config/host_defaults.json"
EXPLICIT = "ETHER_EXPLICIT_KEYS"


def load(root: Path) -> Dict[str, str]:
    try:
        data = json.loads((Path(root) / DEFAULTS).read_text(encoding="utf-8"))
    except Exception:
        return {}
    raw = data.get("defaults") if isinstance(data, dict) else None
    if not isinstance(raw, dict):
        return {}
    return {str(k): str(v) for k, v in raw.items() if str(k).startswith("ETHER_")}


def explicit(env: Optional[MutableMapping[str, str]] = None) -> set:
    env = os.environ if env is None else env
    return {k for k in str(env.get(EXPLICIT, "")).split(",") if k}


def apply(root: Path, env: Optional[MutableMapping[str, str]] = None) -> Dict[str, Any]:
    """Fill missing keys from the committed defaults. Returns what was applied (for artifacts)."""
    env = os.environ if env is None else env
    defaults = load(root)
    if EXPLICIT in env:
        mine = explicit(env)  # a parent (the supervisor) already recorded the owner's own keys
    else:
        mine = {k for k in defaults if k in env}
        env[EXPLICIT] = ",".join(sorted(mine))
    applied = {}
    for k, v in defaults.items():
        if k not in env:
            env[k] = v
            applied[k] = v
    return {"defaults": len(defaults), "applied": applied, "explicit": sorted(mine),
            "overrides": {k: env.get(k) for k in sorted(mine) if k in defaults}}
