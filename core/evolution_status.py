"""Stage 4 — controlled evolution health surface for doctor / CLI."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any, Dict, List

ROOT = Path(__file__).resolve().parents[1]
QUARANTINE = ROOT / "tools" / "quarantine"
PERSISTENT = ROOT / "tools" / "persistent"
FAIL_STREAK = ROOT / "memory" / "learning" / "fail_streak.json"
FABRICATE_LOG = ROOT / "memory" / "tools" / "fabricate.jsonl"


def _count_py(dir_path: Path) -> int:
    if not dir_path.exists():
        return 0
    return sum(1 for p in dir_path.glob("*.py") if p.name not in {"_lib.py", "__init__.py"})


def _tail_jsonl(path: Path, n: int = 5) -> List[Dict[str, Any]]:
    if not path.exists():
        return []
    try:
        lines = path.read_text(encoding="utf-8", errors="ignore").splitlines()
    except Exception:
        return []
    out: List[Dict[str, Any]] = []
    for line in lines[-n:]:
        line = line.strip()
        if not line:
            continue
        try:
            row = json.loads(line)
            if isinstance(row, dict):
                out.append(row)
        except json.JSONDecodeError:
            continue
    return out


def evolution_status(evolution_data):
    """
    Reconstructs the evolution status from a list of goal data.
    
    Args:
        evolution_data (list): A list of dictionaries containing 'ts', 'goal', and optionally 'via'.
        
    Returns:
        dict: A dictionary with 'before' and 'after' keys, each containing the reconstructed goals.
              If no valid goals are found, returns {'before': None, 'after': None}.
    """
    if not evolution_data:
        return {"before": None, "after": None}

    before = []
    after = []

    for row in evolution_data:
        ts = row.get("ts")
        goal = row.get("goal")
        via = row.get("via")

        # Reconstruct the goal state based on the goal string
        if isinstance(goal, str):
            # Assuming a simple reconstruction logic where we parse the goal string
            # If the goal is "ok", it's a success; otherwise, it might be an error or pending.
            # We'll treat any non-empty string as a valid state for now, 
            # but in a real scenario, this would involve parsing the specific format.
            reconstructed = {"ts": ts, "goal": goal}
        else:
            reconstructed = {"ts": ts, "goal": str(goal)}

        before.append(reconstructed)
        
        if via is not None:
            after.append(reconstructed)
    
    return {"before": before, "after": after}

    # In the original error context, 'goals' was likely a list of these reconstructed items.
    # The error "Value of type 'int | str' is not indexable" suggests that somewhere 
    # in the code (likely inside this function or called by it), there's an attempt to index 
    # a variable that mypy thinks could be int or str, but should be a list.
    
    # Based on the error location (line 58) and typical patterns for such errors:
    #
