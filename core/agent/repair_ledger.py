"""Batch 31: keep repaired functions repaired (ETHER_REPAIR_LEDGER, code default off, host on).

ETHER kept 14 lint/type "cleanups" between 2026-12-21 and 2026-12-29 that changed behaviour (one stopped
calling the model at all, three weakened core/verifier.py). They were restored by hand in Batch 31 and the
refactor guard (core/agent/refactor_guard.py) now rejects edits like them. This module makes the repair stick:

* config/repair_ledger.json lists the harmful edits (goal ids, the functions they changed). A lint/type goal on a
  listed function is blocked ("repair_protected") so a reopened or newly supplied goal cannot redo the damage.
  fix_test / grow goals stay allowed: they need a failing or missing test, not a "cleanup".
* exemplar memory (core/agent/exemplars.py, used by experience memory v2) drops rows recorded from these edits, so
  ETHER never shows a harmful edit to the model as a successful example.
* reaudit(): every pass re-checks the last ETHER_REPAIR_REAUDIT_K retained `ether keep:` commits with the guard.
  A newly found harmful keep is added to memory/learning/repair_ledger_live.json (host-local) and gets the same
  blocking and memory purge; it is reported, never auto-reverted (the single writer owns code changes).
"""

from __future__ import annotations

import ast
import json
import os
import subprocess
import time
from pathlib import Path
from typing import Any, Dict, Iterable, List, Optional, Set, Tuple

LEDGER = "config/repair_ledger.json"
LIVE = "memory/learning/repair_ledger_live.json"
_CACHE: Dict[str, Any] = {}


def enabled() -> bool:
    return os.getenv("ETHER_REPAIR_LEDGER", "0").strip().lower() in ("1", "on", "true", "yes")


def auto_block_enabled() -> bool:
    """Batch 32 (ETHER_REPAIR_AUTO_BLOCK, code default off, host on): on live harmful keep detection, immediately
    purge matching rows from exemplars.json on disk and propagate blocking without waiting for a human batch."""
    return os.getenv("ETHER_REPAIR_AUTO_BLOCK", "0").strip().lower() in ("1", "on", "true", "yes")


def reaudit_k() -> int:
    try:
        return max(0, int(os.getenv("ETHER_REPAIR_REAUDIT_K", "12")))
    except ValueError:
        return 12


def _read(path: Path) -> Dict[str, Any]:
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
        return data if isinstance(data, dict) else {}
    except Exception:
        return {}


def entries(root: Path) -> List[Dict[str, Any]]:
    root = Path(root)
    key = str(root)
    stamp = tuple((root / rel).stat().st_mtime if (root / rel).is_file() else 0.0 for rel in (LEDGER, LIVE))
    hit = _CACHE.get(key)
    if hit and hit[0] == stamp:
        return hit[1]
    rows: List[Dict[str, Any]] = []
    for rel in (LEDGER, LIVE):
        doc = _read(root / rel)
        for k in ("entries", "collateral"):
            rows += [e for e in doc.get(k) or [] if isinstance(e, dict)]
    _CACHE[key] = (stamp, rows)
    return rows


def harmful_ids(root: Path) -> Set[str]:
    return {str(e.get("goal")) for e in entries(root) if e.get("goal")}


def protected_targets(root: Path) -> Set[Tuple[str, str]]:
    out: Set[Tuple[str, str]] = set()
    for e in entries(root):
        for f in e.get("functions") or []:
            rel, _, q = str(f).partition("::")
            if rel and q:
                out.add((rel.replace("\\", "/"), q))
    return out


def _is_refactor(goal: Dict[str, Any]) -> bool:
    from core.agent import refactor_guard

    return bool(refactor_guard.refactor_goal(goal)) or goal.get("kind") == "lint" or goal.get("checker") == "mypy"


def blocks(root: Path, goal: Optional[Dict[str, Any]]) -> bool:
    """True when goal is a lint/type cleanup of a function the ledger protects (or is a listed harmful goal)."""
    if not enabled() or not isinstance(goal, dict):
        return False
    gid = str(goal.get("id") or "")
    if gid in harmful_ids(root):
        return True
    if not _is_refactor(goal):
        return False
    rel = str(goal.get("file") or "").replace("\\", "/")
    sym = str(goal.get("symbol") or "")
    if not rel or not sym:
        return False
    targets = protected_targets(root)
    return (rel, sym) in targets or any(rel == r and (sym.startswith(q + ".") or q.startswith(sym + "."))
                                        for r, q in targets)


def exemplar_harmful(root: Path, row: Dict[str, Any]) -> bool:
    """An exemplar recorded from a harmful keep (by goal id, or the same file + function and a cleanup rule)."""
    if not enabled():
        return False
    if str(row.get("id") or "") in harmful_ids(root):
        return True
    rel = str(row.get("file") or "").replace("\\", "/")
    sym = str(row.get("symbol") or "")
    if (rel, sym) not in protected_targets(root):
        return False
    from core.agent import refactor_guard

    return bool(refactor_guard.refactor_goal({"id": row.get("id"), "rule": row.get("rule")})) or \
        str(row.get("via") or row.get("kind") or "") in ("lint", "type_check")


def filter_exemplars(root: Path, rows: Iterable[Dict[str, Any]]) -> List[Dict[str, Any]]:
    rows = list(rows)
    if not enabled():
        return rows
    return [r for r in rows if not exemplar_harmful(root, r)]


# ---------------------------------------------------------------- live re-audit

def _git(root: Path, *args: str, timeout: int = 30) -> str:
    from core import winhide

    kw: Dict[str, Any] = {"cwd": str(root), "capture_output": True, "text": True, "timeout": timeout}
    if winhide.enabled():
        kw = winhide.hidden_kwargs(kw)
    try:
        return subprocess.run(["git", *args], **kw).stdout or ""
    except Exception:
        return ""


def audit_commit(root: Path, sha: str, goal_id: str) -> Dict[str, Any]:
    from core.agent import refactor_guard

    goal = {"id": goal_id}
    files = [f for f in _git(root, "diff-tree", "--no-commit-id", "--name-only", "-r", sha).split()
             if f.endswith(".py")]
    reasons: List[str] = []
    changed: List[str] = []
    for rel in files:
        before = _git(root, "show", f"{sha}^:{rel}")
        after = _git(root, "show", f"{sha}:{rel}")
        if not before or not after:
            continue
        try:
            tb, ta = ast.parse(before), ast.parse(after)
            found = refactor_guard.check(tb, ta, goal, rel=rel)
        except (SyntaxError, ValueError, RecursionError):
            continue
        if found:
            reasons += found
            of, nf = refactor_guard.allfuncs(tb), refactor_guard.allfuncs(ta)
            changed += [f"{rel}::{q}" for q, n in of.items()
                        if not isinstance(n, ast.ClassDef) and (q not in nf or ast.dump(n) != ast.dump(nf[q]))]
    return {"sha": sha[:10], "goal": goal_id, "rejected": bool(reasons), "reasons": reasons[:4],
            "functions": changed}


def reaudit(root: Path, k: Optional[int] = None) -> Dict[str, Any]:
    """Re-check the last k retained keeps; record newly found harmful ones in the live ledger."""
    root = Path(root)
    if not enabled():
        return {"ran": False}
    k = reaudit_k() if k is None else max(0, int(k))
    if k <= 0:
        return {"ran": False}
    t0 = time.monotonic()
    log = _git(root, "log", f"-{k}", "--format=%H%x09%s", "--grep=ether keep:")
    known = {str(e.get("sha"))[:10] for e in entries(root)}
    live_path = root / LIVE
    live = _read(live_path)
    checked = live.setdefault("checked", {})
    found: List[Dict[str, Any]] = []
    n = 0
    for line in log.splitlines():
        sha, _, subj = line.partition("\t")
        short = sha[:10]
        if not sha or short in known or short in checked:
            continue
        n += 1
        row = audit_commit(root, sha, subj.split("ether keep:", 1)[-1].strip())
        checked[short] = bool(row["rejected"])
        if row["rejected"]:
            found.append(row)
    if n or found:
        live.setdefault("entries", []).extend(found)
        live["checked"] = dict(list(checked.items())[-400:])
        live_path.parent.mkdir(parents=True, exist_ok=True)
        tmp = live_path.with_suffix(".tmp")
        tmp.write_text(json.dumps(live, indent=1) + "\n", encoding="utf-8")
        os.replace(tmp, live_path)
        _CACHE.pop(str(root), None)
    purged = 0
    if found and auto_block_enabled():
        try:
            from core.agent import exemplars

            purged = exemplars.purge_harmful(root)
        except Exception:
            purged = 0
    out: Dict[str, Any] = {"ran": True, "checked": n, "harmful_new": [r["goal"] for r in found],
                           "ledger": len(entries(root)), "secs": round(time.monotonic() - t0, 2)}
    if auto_block_enabled():
        out["auto_blocked"] = bool(found)
        out["purged_exemplars"] = purged
    return out


def summary(root: Path) -> Dict[str, Any]:
    if not enabled():
        return {"on": False}
    live = _read(Path(root) / LIVE)
    return {"on": True, "entries": len(entries(root)), "protected_functions": len(protected_targets(root)),
            "live_found": len(live.get("entries") or []), "live_checked": len(live.get("checked") or {})}
