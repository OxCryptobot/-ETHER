"""Batch 26: Coordinated 2-file type_check edits (ETHER_CROSS_FILE_TYPE_FIX, code default off, host on).

type_check is ETHER's #1 route (36/617 = 5.8%), but strictly single-file edits cannot fix caller/callee
signature mismatches (arg-type, attr-defined, call-arg, union-attr, assignment) where the callee lives in
another local repo module.

When ETHER_CROSS_FILE_TYPE_FIX=1:
  * callee_target(root, goal) resolves at most ONE local non-protected callee function in another repo file
    (never tests/, never protected files).
  * prompt_hint() appends a compact optional 2-file edit format (# FILE: <rel>) that stays 100% backward-
    compatible with single-file replies.
  * extract_two() parses 1 or 2 functions; if only the primary file is edited, returns a 1-element list.
  * apply_two() applies edits atomically (full rollback on any error) and verifies mypy is clean
    with zero new silencers on BOTH files before the full unchanged regression gate runs.
"""
from __future__ import annotations

import ast
import os
import re
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

CROSS_CODES = ("arg-type", "attr-defined", "call-arg", "union-attr", "assignment")


def enabled() -> bool:
    return os.getenv("ETHER_CROSS_FILE_TYPE_FIX", "0").strip().lower() in ("1", "on", "true", "yes")


def callee_target(root: Path, goal: Dict[str, Any]) -> Optional[Dict[str, str]]:
    """Resolve at most one local non-protected callee function in another repo file for a type_check goal."""
    from core.agent import agentic_ctx
    from core.agent import goal_source as gs
    from core.agent.goal_quality import protected

    if goal.get("kind") != "lint" or goal.get("checker") != "mypy":
        return None
    code = str(goal.get("rule") or "").split(":", 1)[-1]
    if code not in CROSS_CODES:
        return None
    root = Path(root)
    primary = str(goal.get("file") or "")
    target_path = root / primary
    if not primary or not target_path.is_file():
        return None
    try:
        src = target_path.read_text(encoding="utf-8", errors="ignore")
        tree = ast.parse(src)
    except (OSError, SyntaxError):
        return None
    imports = agentic_ctx._local_imports(root, tree)
    if not imports:
        return None
    fn_src = gs._func_source(target_path, str(goal.get("symbol") or "")) or ""
    err_txt = str(goal.get("error") or "")
    haystack = err_txt + "\n" + fn_src
    words = set(re.findall(r"[A-Za-z_][A-Za-z0-9_]*", haystack))
    err_words = set(re.findall(r"[A-Za-z_][A-Za-z0-9_]*", err_txt))
    cands: List[Tuple[int, str, str]] = []
    for alias, (rel, sym) in imports.items():
        if rel == primary or rel.startswith("tests/") or protected(rel) or alias not in words:
            continue
        if sym is not None:
            if gs._is_function(root, rel, sym):
                pri = 0 if (alias in err_words or sym in err_words) else 1
                cands.append((pri, rel, sym))
        else:
            for attr in sorted(set(re.findall(rf"\b{re.escape(alias)}\.([A-Za-z_][A-Za-z0-9_]*)\b", haystack))):
                if gs._is_function(root, rel, attr):
                    pri = 0 if attr in err_words else 1
                    cands.append((pri, rel, attr))
    if not cands:
        return None
    cands.sort()
    _, rel, sym = cands[0]
    return {"file": rel, "symbol": sym}


def prompt_hint(goal: Dict[str, Any], secondary: Dict[str, str]) -> str:
    short = str(goal.get("symbol") or "").split(".")[-1]
    return (
        f"Optional 2-file edit: if fixing {goal['file']}:{goal['symbol']} also requires updating "
        f"{secondary['file']}:{secondary['symbol']}, output each function preceded by `# FILE: <path>` "
        f"(only {goal['file']} and {secondary['file']}). Otherwise reply with just def {short}(...).\n"
    )


def extract_two(reply: str, goal: Dict[str, Any], secondary: Optional[Dict[str, str]],
                repair: bool = False) -> List[Dict[str, Any]]:
    """Parse single-file or 2-file (# FILE: ...) reply into [{file, symbol, function}]. Backward-compatible."""
    from core.agent import goal_source as gs

    text = (reply or "").replace("\r\n", "\n")
    if not secondary or "# FILE:" not in text:
        fn = gs.extract_function(text, str(goal.get("symbol") or ""), repair=repair)
        return [{"file": goal["file"], "symbol": goal["symbol"], "function": fn}] if fn else []
    allowed = {goal["file"]: goal["symbol"], secondary["file"]: secondary["symbol"]}
    sections = re.split(r"(?m)^#\s*FILE:\s*([^\n]+)$", text)
    edits: List[Dict[str, Any]] = []
    seen = set()
    for i in range(1, len(sections) - 1, 2):
        rel = sections[i].strip().replace("\\", "/")
        body = sections[i + 1]
        if rel not in allowed or rel in seen:
            continue
        sym = allowed[rel]
        fn = gs.extract_function(body, sym, repair=repair)
        if fn:
            edits.append({"file": rel, "symbol": sym, "function": fn})
            seen.add(rel)
    if not edits:
        fn = gs.extract_function(text, str(goal.get("symbol") or ""), repair=repair)
        return [{"file": goal["file"], "symbol": goal["symbol"], "function": fn}] if fn else []
    return edits


def apply_two(croot: Path, edits: List[Dict[str, Any]]) -> Dict[str, Any]:
    """Apply 1 or 2 function edits atomically; on any error, restore every modified file."""
    from core.agent import goal_source as gs

    croot = Path(croot)
    originals: Dict[str, str] = {}
    applied_files: List[str] = []
    for e in edits:
        rel = e["file"]
        p = croot / rel
        if not p.is_file():
            for r, orig in originals.items():
                (croot / r).write_text(orig, encoding="utf-8")
            return {"ok": False, "reason": f"missing file {rel}"}
        originals[rel] = p.read_text(encoding="utf-8")
        res = gs.apply_edit(croot, {"file": rel, "symbol": e["symbol"]}, {"function": e["function"], "assigns": []})
        if not res.get("ok"):
            if res.get("reason") == "no change" and len(edits) > 1:
                originals.pop(rel, None)
                continue
            for r, orig in originals.items():
                (croot / r).write_text(orig, encoding="utf-8")
            return {"ok": False, "reason": f"{rel}: {res.get('reason')}"}
        applied_files.append(rel)
    if not applied_files:
        return {"ok": False, "reason": "no change"}
    return {"ok": True, "files": applied_files, "originals": originals, "original": originals.get(applied_files[0], "")}


def secondary_mypy_clean(croot: Path, secondary: Dict[str, str], orig_silencers: int) -> bool:
    """Verify the secondary file introduced no mypy real-code errors or silencers."""
    from core.agent import goal_source as gs
    from core.agent import type_goals

    rel, sym = secondary["file"], secondary["symbol"]
    if type_goals.silencers(type_goals._func_text(croot, rel, sym)) > orig_silencers:
        return False
    rows = type_goals.run(Path(croot), [rel], timeout=60)
    if rows is None:
        return False
    return not any(r["file"] == rel and gs._enclosing(Path(croot) / rel, r["line"]) == sym for r in rows)
