"""Batch 19: self-growing goal supply.

Measured on the host: goal supply, not the gate or the split, bounds keeps (53-71 open goals, 3 tries each; every
route split ends at the same expected keeps once the supply is spent). This module adds REAL goals only. Each new
goal has a concrete, machine-checked defect at creation time and is kept by the unchanged honest gate only:

* "variant" - a goal whose tries are spent (MAX_TRIES) gets ONE more target per alternative place the failing test
  points at: another repo function on the traceback (multi_edit.frame_alts) or another repo function the test
  imports and calls (multi_edit.test_alts, called_imports; the same module as the parent counts), or a repo function
  the parent's target calls directly (callees, at most 3). Same failing node id; the gate still needs that node to
  pass with 0 regressions. The parent's failure text is the evidence; nothing is invented.
* "lint_ext" - ruff rules beyond F821 / F811 / F841 that flag real bugs inside a function (F823 local used before
  assignment, F632 is-literal, F601 / F602 repeated dict keys, F631 assert on a tuple, F702 / F704 / F706 misplaced
  continue / yield / return, B006 mutable default, PLE errors). The finding comes from ruff on the current file; the
  gate needs ruff to stop reporting it plus 0 regressions.

Never: synthetic / mutated code, model-written tests, or goals without a reproducible finding. Dedupe against open,
done, dropped and already generated ids. At most ETHER_SUPPLY_MAX_NEW goals per run, one run per
ETHER_SUPPLY_EVERY_S. ETHER_GOAL_SUPPLY=0 (code default) = off; the host turns it on in config/host_defaults.json.
"""
from __future__ import annotations

import os
import re
import time
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Dict, List, Optional

LINT_EXT_RULES = ("F823", "F632", "F601", "F602", "F631", "F702", "F704", "F706", "B006", "PLE")
# Batch 24 (ETHER_SUPPLY_LINT_V2, code default off, host on): high-yield function-scoped static-bug rules
# (B007 unused loop var, B018 useless expr, B023 loop var closure bug, B904 raise without from,
# B905 zip without strict, F541 f-string without placeholders). Adds 15+ real lint goals on the repo.
LINT_EXT_RULES_V2 = ("B007", "B018", "B023", "B904", "B905", "F541")
# Batch 28 (ETHER_SUPPLY_AUTOGROW, code default off, host on): crisp single-function Ruff rules
# requiring zero new imports, measured to add 100+ real selectable lint goals across core/gems/scripts.
LINT_EXT_RULES_V3 = (
    "C401", "C408", "C416", "C420",
    "SIM102", "SIM103", "SIM108", "SIM114",
    "RET503", "RET504",
    "PIE808", "PIE810",
    "UP031", "UP034",
    "B010",
)


# Reserve rules used only after every primary supply source is exhausted.
LINT_EXT_RESERVE = (
    ("PERF401", "RUF005", "FURB167", "FURB171", "FURB188", "RUF046", "FURB105",
     "FURB192", "FURB110", "SIM113", "SIM210", "PERF102", "PERF402", "SIM110", "RUF019"),
    ("UP006", "UP045", "UP037"),
)


def enabled() -> bool:
    return os.getenv("ETHER_GOAL_SUPPLY", "0").strip().lower() not in ("0", "off", "false", "no", "")


def _f(name: str, default: float) -> float:
    try:
        return float(os.getenv(name, str(default)))
    except ValueError:
        return default


def max_new() -> int:
    return max(0, int(_f("ETHER_SUPPLY_MAX_NEW", 6)))


def every_s() -> float:
    return max(0.0, _f("ETHER_SUPPLY_EVERY_S", 1800))


def lint_v2_on() -> bool:
    return os.getenv("ETHER_SUPPLY_LINT_V2", "0").strip().lower() in ("1", "on", "true", "yes")


def autogrow_on() -> bool:
    """Batch 28 (ETHER_SUPPLY_AUTOGROW, code default off, host on): bypass scout dry-cooldown on
    complete starvation (selectable == 0) and expand safe single-function lint discovery."""
    return os.getenv("ETHER_SUPPLY_AUTOGROW", "0").strip().lower() in ("1", "on", "true", "yes")


def lint_rules() -> List[str]:
    raw = os.getenv("ETHER_SUPPLY_LINT_RULES")
    if raw is not None:
        return [r.strip() for r in raw.split(",") if r.strip()]
    base = list(LINT_EXT_RULES)
    if lint_v2_on():
        base += [r for r in LINT_EXT_RULES_V2 if r not in base]
    if autogrow_on():
        base += [r for r in LINT_EXT_RULES_V3 if r not in base]
    return base


def _vid(parent: str, rel: str, sym: str) -> str:
    return (parent + "__alt_" + re.sub(r"[^A-Za-z0-9_]+", "_", Path(rel).stem + "_" + sym))[:110]


def called_imports(root: Path, nodeid: str) -> List[Dict[str, Any]]:
    """Repo functions the failing test itself calls: names imported with "from <repo module> import ..." (in the
    test function or its module) that appear as calls in the test function. Same module as the parent allowed."""
    from core.agent import goal_source as gs
    from core.agent.goal_quality import protected

    src = gs._test_source(root, nodeid)
    try:
        module_src = (Path(root) / nodeid.split("::", 1)[0]).read_text(encoding="utf-8", errors="ignore")
    except OSError:
        module_src = ""
    out: List[Dict[str, Any]] = []
    for text in (src, module_src):
        for m in re.finditer(r"from ([A-Za-z_][\w.]*) import (?:\(([\w, \n]+)\)|([\w, ]+))", text):
            rel = gs.mod_rel(root, m.group(1))
            if not rel or protected(rel) or not (Path(root) / rel).is_file():
                continue
            names = (m.group(2) or m.group(3) or "").replace("\n", ",").split(",")
            for name in [n.strip().split(" as ")[0] for n in names]:
                if name and re.search(r"\b" + re.escape(name) + r"\(", src) and gs._is_function(root, rel, name) \
                        and all((t["file"], t["symbol"]) != (rel, name) for t in out):
                    out.append({"file": rel, "symbol": name, "kind": "function"})
    return out


MAX_CALLEES = 3


def callees(root: Path, rel: str, symbol: str) -> List[Dict[str, Any]]:
    """Repo functions the parent's target calls directly (module-level functions of the same file, or names imported
    from repo modules into it), in call order, at most MAX_CALLEES. A fault the test reaches through the target can
    sit one call deeper; the variant is still judged by the same failing test."""
    import ast

    from core.agent import goal_source as gs
    from core.agent.goal_quality import protected

    try:
        tree = ast.parse((Path(root) / rel).read_text(encoding="utf-8", errors="ignore"))
    except (OSError, SyntaxError):
        return []
    imported: Dict[str, str] = {}
    for node in tree.body:
        if isinstance(node, ast.ImportFrom) and node.module and not node.level:
            r = gs.mod_rel(root, node.module)
            if r and (Path(root) / r).is_file():
                for al in node.names:
                    imported[al.asname or al.name] = r
    target = None
    parts = symbol.split(".")
    body = tree.body
    for i, name in enumerate(parts):
        target = next((n for n in body if isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef))
                       and n.name == name), None)
        if target is None:
            return []
        body = getattr(target, "body", [])
    if not isinstance(target, (ast.FunctionDef, ast.AsyncFunctionDef)):
        return []
    out: List[Dict[str, Any]] = []
    calls = sorted((n for n in ast.walk(target) if isinstance(n, ast.Call) and isinstance(n.func, ast.Name)),
                   key=lambda n: (n.lineno, n.col_offset))
    for c in calls:
        name = c.func.id
        where = imported.get(name, rel)
        if name == parts[-1] or protected(where) or not gs._is_function(root, where, name):
            continue
        if all((t["file"], t["symbol"]) != (where, name) for t in out):
            out.append({"file": where, "symbol": name, "kind": "function"})
        if len(out) >= MAX_CALLEES:
            break
    return out


def variants(root: Path, data: Dict[str, Any]) -> List[Dict[str, Any]]:
    """Variant goals for exhausted fix_test goals (see the module doc)."""
    from core.agent import goal_source as gs
    from core.agent import multi_edit
    from core.agent.goal_quality import protected

    tries = data.get("tries") or {}
    out: List[Dict[str, Any]] = []
    for gid, g in sorted((data.get("goals") or {}).items()):
        if g.get("kind") != "fix_test" or not g.get("nodeid") or g.get("parent"):
            continue  # one generation only: a variant never spawns variants
        if int(tries.get(gid, 0)) < gs.MAX_TRIES:
            continue
        text = str(g.get("error") or "")
        try:
            alts = multi_edit.frame_alts(root, text, (g["file"], g["symbol"]))
            for extra in (multi_edit.test_alts(root, g["nodeid"], (g["file"], g["symbol"])),
                          called_imports(root, g["nodeid"]), callees(root, g["file"], g["symbol"])):
                alts += [a for a in extra if all((a["file"], a["symbol"]) != (b["file"], b["symbol"]) for b in alts)]
        except Exception:
            continue
        for a in alts:
            rel, sym = a["file"], a["symbol"]
            if (rel, sym) == (g["file"], g["symbol"]) or protected(rel):
                continue
            v = gs._goal(root, g["nodeid"], g.get("test_file") or "", rel, sym, False, text, via="variant")
            if v is None or not gs.fits_reply(root, v):
                continue
            v["id"] = _vid(gid, rel, sym)
            v["parent"] = gid
            out.append(v)
    return out


def lint_ext(root: Path) -> List[Dict[str, Any]]:
    from core.agent import goal_source as gs

    rules = lint_rules()
    return gs.lint_goals(root, rules=rules) if rules else []


def type_goals_fit(root: Path) -> List[Dict[str, Any]]:
    """Batch 21: mypy findings (core/agent/type_goals, ETHER_TYPE_GOALS); a function too large for one reply
    becomes an edit window on the finding's line, like ruff lint goals."""
    from core.agent import goal_source as gs
    from core.agent import span_edit, type_goals

    if not type_goals.enabled():
        return []
    out = []
    for g in type_goals.goals(root):
        if gs.fits_reply(root, g):
            out.append(g)
            continue
        sp = span_edit.make_span(root, g, g["error"], frame_line=int(g.get("lint_line") or 0) or None)
        if sp is not None and sp.get("span") and gs.fits_reply(root, sp):
            out.append(sp)
    return out


def grow_goals(root: Path, data: Dict[str, Any]) -> List[Dict[str, Any]]:
    """Batch 21: test-growth goals (core/agent/test_growth, ETHER_TEST_GROWTH), capped by ETHER_GROW_MAX_OPEN."""
    from core.agent import test_growth

    return test_growth.supply(root, data)


def starve_every_s() -> float:
    return max(0.0, _f("ETHER_SUPPLY_STARVE_EVERY_S", 600))


def starve_max_new() -> int:
    return max(0, int(_f("ETHER_SUPPLY_STARVE_MAX_NEW", 12)))


def starve(root: Path, now: Optional[float] = None) -> Dict[str, Any]:
    """Batch 23 (called by refill.keep_floor when selectable < ETHER_QUEUE_FLOOR_N): one supply run that skips the
    ETHER_SUPPLY_EVERY_S cadence, adds up to ETHER_SUPPLY_STARVE_MAX_NEW goals, and runs at most every
    ETHER_SUPPLY_STARVE_EVERY_S. Same sources, same dedupe, same honest gate. Off when ETHER_GOAL_SUPPLY is off."""
    from core.agent import goal_source as gs

    if not enabled():
        return {"ran": False, "why": "off"}
    now = time.time() if now is None else now
    data = gs.load_index(root)
    last = gs._ts(data.get("starve_ts"))
    if last is not None and now - last < starve_every_s():
        return {"ran": False, "why": "recent"}
    data["starve_ts"] = datetime.fromtimestamp(now, timezone.utc).isoformat()
    gs.save_index(root, data)
    row = generate(root, now=now, force=True, cap=starve_max_new())
    row["starve"] = True
    return row


def generate(root: Path, now: Optional[float] = None, force: bool = False, write: bool = True,
             cap: Optional[int] = None) -> Dict[str, Any]:
    """One supply run. Returns {"ran", "added", "by_source", "candidates", "ids"}; write=False only counts.
    cap: goals per run (default ETHER_SUPPLY_MAX_NEW; batch 23 starvation runs pass a larger one)."""
    from core.agent import goal_source as gs

    root = Path(root)
    now = time.time() if now is None else now
    if not enabled() and not force:
        return {"ran": False, "why": "off"}
    data = gs.load_index(root)
    last = gs._ts(data.get("supply_ts"))
    if not force and last is not None and now - last < every_s():
        return {"ran": False, "why": "recent"}
    t0 = time.monotonic()
    known = set(data.get("goals") or {}) | set(data.get("done") or []) | set(data.get("dropped") or {}) \
        | set(data.get("supply_seen") or [])
    cands: List[Dict[str, Any]] = []
    sources = [("variant", lambda: variants(root, data)), ("lint_ext", lambda: lint_ext(root)),
               ("type", lambda: type_goals_fit(root)), ("grow", lambda: grow_goals(root, data))]
    for src, fn in sources:
        try:
            for g in fn():
                g["supply"] = src
                cands.append(g)
        except Exception:
            continue
    new: List[Dict[str, Any]] = []
    from core.agent import repair_ledger

    for g in cands:
        if g["id"] in known or any(g["id"] == n["id"] for n in new):
            continue
        if repair_ledger.blocks(root, g):
            continue  # batch 31: no new cleanup goals on functions restored after a harmful keep
        new.append(g)
    reserve_tier = 0
    low = False
    if not new and autogrow_on() and os.getenv("ETHER_SUPPLY_LINT_RULES") is None:
        try:
            # Preserve reserve rules while enough existing goals remain selectable.
            low = not data.get("goals") or int(gs.why_blocked(root).get("selectable") or 0) < gs.queue_floor_n()
        except Exception:
            low = False
    if low:
        for tier, rules in enumerate(LINT_EXT_RESERVE, 1):
            extra = [r for r in rules if r not in lint_rules()]
            if not extra:
                continue
            try:
                found = gs.lint_goals(root, rules=extra)
            except Exception:
                continue
            seen = set(known)
            for g in found:
                g["supply"] = "lint_ext"
                cands.append(g)
                if g["id"] not in seen:
                    seen.add(g["id"])
                    new.append(g)
            if new:
                reserve_tier = tier
                break
    # batch 21: round-robin over sources, so 23 type findings cannot crowd out variants or grown tests
    by_src: Dict[str, List[Dict[str, Any]]] = {}
    for g in new:
        by_src.setdefault(g["supply"], []).append(g)
    limit = max_new() if cap is None else max(0, int(cap))
    mixed: List[Dict[str, Any]] = []
    while len(mixed) < limit and any(by_src.values()):
        for src in list(by_src):
            if by_src[src] and len(mixed) < limit:
                mixed.append(by_src[src].pop(0))
    new = mixed
    by: Dict[str, int] = {}
    for g in new:
        by[g["supply"]] = by.get(g["supply"], 0) + 1
    row = {"ran": True, "candidates": len(cands), "added": len(new), "by_source": by,
           "ids": [g["id"] for g in new][:20], "secs": round(time.monotonic() - t0, 2)}
    if reserve_tier:
        row["reserve_tier"] = reserve_tier
    if write:
        data = gs.load_index(root)
        for g in new:
            g["tractability"] = gs.tractability(root, g)
            data["goals"].setdefault(g["id"], g)
        seen = list(data.get("supply_seen") or [])
        data["supply_seen"] = (seen + [g["id"] for g in new])[-2000:]
        data["supply_ts"] = datetime.fromtimestamp(now, timezone.utc).isoformat()
        data["supply_total"] = int(data.get("supply_total") or 0) + len(new)
        data["supply_last"] = {k: row[k] for k in ("candidates", "added", "by_source", "secs")}
        gs.save_index(root, data)
    return row
