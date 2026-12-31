"""Batch 30 Pillar 3: per-epoch, per-rule-family, and per-flag live attribution rollup
(ETHER_FLAG_ATTRIBUTION, code default off, host on).

Records a compact `caps` snapshot on each trajectory and aggregates `attribution` in
`artifacts/learning_summary.json` so every capability upgrade has direct hardware telemetry.
"""
from __future__ import annotations

import os
import re
from typing import Any, Dict, List

TRACKED_FLAGS = (
    "ETHER_STRUCT_GATE_V2",
    "ETHER_SUPPLY_AUTOGROW",
    "ETHER_QUEUE_EPOCH_REFRESH",
    "ETHER_GROW_MUTANT_FIX",
    "ETHER_DUP_AVOID_DIFF",
    "ETHER_MEMORY_STRICT_MATCH",
    "ETHER_TYPE_AST_CONTEXT",
    "ETHER_GROW_ORACLE_PROBE",
    "ETHER_LOCALIZE_ERROR_SPAN",
    "ETHER_TYPING_IMPORT_AUTO",
    "ETHER_GROW_ORACLE_V2",
    "ETHER_FLAG_ATTRIBUTION",
    "ETHER_JOBS_PRUNE_MEDIC",
    # batch 31
    "ETHER_REPAIR_LEDGER",
    "ETHER_GROW_SUPPLY_V2",
    "ETHER_GROW_ORACLE_PROVENANCE",
    "ETHER_GROW_ORACLE_SYNTH",
    "ETHER_LINT_HINTS",
    "ETHER_DEDUP_ESCALATE",
    "ETHER_STRATEGY_LAB",
    # batch 32
    "ETHER_ROUTE_YIELD_BUDGET",
    "ETHER_GROW_MODEL_EXEMPLARS",
    "ETHER_REPAIR_AUTO_BLOCK",
    "ETHER_LAB_SEQUENTIAL",
    "ETHER_TYPE_MICRO_HINTS",
)

_LINT_CODE = re.compile(r"^lint_([A-Za-z]+)\d+")
_MYPY_PREFIXES = (
    "arg_type",
    "union_attr",
    "attr_defined",
    "assignment",
    "return_value",
    "call_arg",
    "index",
    "operator",
    "override",
    "var_annotated",
    "misc",
    "import",
    "name_defined",
    "no_redef",
    "list_item",
    "dict_item",
    "str_format",
)


def enabled() -> bool:
    return os.getenv("ETHER_FLAG_ATTRIBUTION", "0").strip().lower() in ("1", "on", "true", "yes")


def _flag_on(name: str) -> bool:
    return os.getenv(name, "0").strip().lower() in ("1", "on", "true", "yes")


def active_flags() -> List[str]:
    return [f for f in TRACKED_FLAGS if _flag_on(f)]


def capability_epoch() -> int:
    try:
        return max(0, int(os.getenv("ETHER_CAPABILITY_EPOCH", "28")))
    except ValueError:
        return 28


def rule_family(goal_id: str, via: str = "", goal_kind: str = "") -> str:
    """Compact low-cardinality rule family for a goal id / route."""
    gid = str(goal_id or "")
    v = str(via or "")
    gk = str(goal_kind or "")
    if v == "test_growth" or gk == "grow_test" or gid.startswith("grow_"):
        return "test_growth"
    if gid.startswith("lint_"):
        m = _LINT_CODE.match(gid)
        if m:
            prefix = m.group(1).upper()
            if prefix == "C" and len(gid) > 6 and gid[6].isdigit():
                return f"lint:C{gid[6]}"
            return f"lint:{prefix}"
        return "lint:other"
    if gid.startswith("type_"):
        rest = gid[5:]
        for p in _MYPY_PREFIXES:
            if rest.startswith(p + "_") or rest == p:
                return "mypy:" + p.replace("_", "-")
        return "mypy:other"
    if v:
        return v
    if gk:
        return gk
    return "other"


def snapshot(goal_id: str = "", via: str = "", goal_kind: str = "") -> Dict[str, Any]:
    """Compact capability snapshot stamped onto a trajectory row."""
    return {
        "epoch": capability_epoch(),
        "flags": active_flags(),
        "rule_family": rule_family(goal_id, via, goal_kind),
    }


def _gate_reached(row: Dict[str, Any]) -> bool:
    if row.get("kind") == "pass":
        return True
    if row.get("t_gate_s") is not None or row.get("gate_stage"):
        return True
    note = str(row.get("note") or "")
    return note.startswith("tests failed") or note.startswith("regression")


def _bump(buckets: Dict[str, Dict[str, int]], key: str, kept: bool, gate: bool) -> None:
    b = buckets.setdefault(key, {"attempts": 0, "kept": 0, "gate_reached": 0})
    b["attempts"] += 1
    if kept:
        b["kept"] += 1
    if gate:
        b["gate_reached"] += 1


def _finalize(buckets: Dict[str, Dict[str, int]], max_keys: int = 0) -> Dict[str, Dict[str, Any]]:
    items = sorted(buckets.items(), key=lambda kv: (-kv[1]["attempts"], kv[0]))
    if max_keys > 0:
        items = items[:max_keys]
    out: Dict[str, Dict[str, Any]] = {}
    for k, b in items:
        n = b["attempts"]
        out[k] = {
            "attempts": n,
            "kept": b["kept"],
            "keep_rate": round(b["kept"] / n, 4) if n else 0.0,
            "gate_reached": b["gate_reached"],
        }
    return out


def rollup(rows: List[Dict[str, Any]]) -> Dict[str, Any]:
    """Aggregate keep_rate and gate_reached by epoch, rule_family, and active SOTA flag."""
    by_epoch: Dict[str, Dict[str, int]] = {}
    by_rule: Dict[str, Dict[str, int]] = {}
    by_flag: Dict[str, Dict[str, int]] = {}
    by_lab: Dict[str, Dict[str, int]] = {}  # batch 31: one-knob A/B arms (core/agent/strategy_lab.py)
    for r in rows:
        if r.get("kind") not in ("pass", "fail") or r.get("planted"):
            continue
        kept = r.get("kind") == "pass"
        gate = _gate_reached(r)
        caps = r.get("caps") if isinstance(r.get("caps"), dict) else None
        ep = str(caps.get("epoch")) if caps and caps.get("epoch") is not None else "pre_b30"
        rf = (str(caps.get("rule_family")) if caps and caps.get("rule_family")
              else rule_family(str(r.get("goal") or ""), str(r.get("via") or ""), str(r.get("goal_kind") or "")))
        _bump(by_epoch, ep, kept, gate)
        _bump(by_rule, rf, kept, gate)
        if caps and isinstance(caps.get("flags"), list):
            for fl in caps["flags"]:
                if isinstance(fl, str) and fl:
                    _bump(by_flag, fl, kept, gate)
        lab = r.get("lab") if isinstance(r.get("lab"), dict) else None
        if lab and lab.get("exp"):
            _bump(by_lab, f"{lab.get('exp')}:{lab.get('arm')}={lab.get('v')}", kept, gate)
    out = {
        "by_epoch": _finalize(by_epoch),
        "by_rule_family": _finalize(by_rule, max_keys=20),
        "by_flag": _finalize(by_flag),
    }
    if by_lab:
        out["by_lab"] = _finalize(by_lab, max_keys=24)
    return out
