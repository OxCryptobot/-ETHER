"""Batch 21: type-checker findings as goals (route "type_check", goal kind "lint", checker "mypy").

mypy (pyright needs node; mypy is a pip package and runs on the CPU in about 10 s for core / scripts / gems on the
box) reports errors the tests never hit. Only codes that are real defects are goals (ETHER_TYPE_CODES, default
name-defined, attr-defined, call-arg, call-overload, index, operator, return-value, used-before-def), never the
annotation-hygiene ones (type-arg, no-untyped-def, no-any-return, union-attr, ...). One goal per
(code, file, enclosing function), inside a function only, deduped against the index by goal_supply.

The goal is a lint goal, so the unchanged lint gate applies: the target check (lint_clear -> clear()) re-runs
mypy on the goal's file and needs that code gone from that function, and the regression stages still need 0
regressions. A silenced finding is not a fix: clear() fails when the function gained "type: ignore", "cast(" or
"Any" compared with the goal's creation. No mypy installed = no goals (and no clear), nothing else changes.
ETHER_TYPE_GOALS=0 (code default) = off.
"""
from __future__ import annotations

import importlib.util
import os
import re
import subprocess
import sys
import tempfile
from pathlib import Path
from typing import Any, Dict, List, Optional

REAL_CODES = ("name-defined", "attr-defined", "call-arg", "call-overload", "index", "operator", "return-value",
              "used-before-def")
# Batch 23 (ETHER_TYPE_CODES_EXT, code default off, host on): codes that are real defects more often than not
# (None reaching an attribute access, a wrong argument / assignment / container item type, a redefinition). Live
# 12-12: type_check is the best route (5 kept of 65) and the 8 core codes leave 18 goals on the whole repo; these
# add 200+ findings. Core-code findings are always offered first.
EXT_CODES = ("union-attr", "arg-type", "assignment", "dict-item", "list-item", "no-redef")
SILENCERS = ("type: ignore", "cast(", "Any")
# Not defects: platform-only names (the box is Linux, the host Windows; each side would flag the other's branch)
# and the strict-config re-export rule.
PLATFORM_ATTRS = ("STARTUPINFO", "STARTF_", "CREATE_NO_WINDOW", "CREATE_NEW_PROCESS_GROUP", "DETACHED_PROCESS",
                  "SW_HIDE", "windll", "WinDLL", "wintypes", "getwindowsversion", "msvcrt", "winreg", "setsid",
                  "getuid", "getpgid", "killpg", "SIGKILL", "fork", "geteuid", "O_BINARY")
NOT_DEFECT = ("does not explicitly export",)
_LINE = re.compile(r"^(?P<file>[^:\n]+\.py):(?P<line>\d+): error: (?P<msg>.*?)\s+\[(?P<code>[a-z-]+)\]$", re.M)
ARGS = ["--ignore-missing-imports", "--follow-imports=silent", "--show-error-codes", "--no-error-summary",
        "--hide-error-context", "--no-color-output", "--no-pretty", "--explicit-package-bases",
        "--exclude", r"(^|/)_[^/]*\.py$"]


def enabled() -> bool:
    return os.getenv("ETHER_TYPE_GOALS", "0").strip().lower() not in ("0", "off", "false", "no", "")


def ext_on() -> bool:
    return os.getenv("ETHER_TYPE_CODES_EXT", "0").strip().lower() in ("1", "on", "true", "yes")


def codes() -> List[str]:
    raw = os.getenv("ETHER_TYPE_CODES")
    if raw is not None:
        return [c.strip() for c in raw.split(",") if c.strip()]
    return list(REAL_CODES) + ([c for c in EXT_CODES if c not in REAL_CODES] if ext_on() else [])


def available() -> bool:
    return importlib.util.find_spec("mypy") is not None


def _cache() -> str:
    return os.getenv("ETHER_MYPY_CACHE") or str(Path(tempfile.gettempdir()) / "ether_mypy_cache")


def run(root: Path, targets: List[str], timeout: int = 240,
        want_codes: Optional[List[str]] = None) -> Optional[List[Dict[str, Any]]]:
    """[{"file", "line", "code", "msg"}] for the real codes (or want_codes), or None when mypy is missing or failed."""
    if not available():
        return None
    try:
        proc = subprocess.run([sys.executable, "-m", "mypy", *targets, *ARGS, "--cache-dir", _cache()],
                              cwd=str(root), capture_output=True, text=True, timeout=timeout,
                              **_hidden())
    except Exception:
        return None
    if proc.returncode not in (0, 1):
        return None
    want = set(codes() if want_codes is None else want_codes)
    out = []
    for m in _LINE.finditer(proc.stdout or ""):
        msg = m.group("msg")
        if any(s in msg for s in NOT_DEFECT) or (m.group("code") == "attr-defined"
                                                  and any(f'"{a}' in msg for a in PLATFORM_ATTRS)):
            continue
        if m.group("code") in want:
            out.append({"file": m.group("file").replace("\\", "/"), "line": int(m.group("line")),
                        "code": m.group("code"), "msg": m.group("msg")[:200]})
    return out


def _hidden() -> Dict[str, Any]:
    """No console window on the 1650 (core/winhide); nothing on POSIX (creationflags is Windows-only)."""
    if os.name != "nt":
        return {}
    try:
        from core.winhide import hidden_kwargs

        return hidden_kwargs({})
    except Exception:
        return {}


def _func_text(root: Path, rel: str, symbol: str) -> str:
    from core.agent import goal_source as gs

    try:
        return gs._func_source(Path(root) / rel, symbol) or ""
    except Exception:
        return ""


def silencers(text: str) -> int:
    return sum(text.count(s) for s in SILENCERS)


def goals(root: Path, dirs: tuple = ("core", "scripts", "gems")) -> List[Dict[str, Any]]:
    from core.agent import goal_source as gs
    from core.agent.goal_quality import protected

    root = Path(root)
    rows = run(root, [d for d in dirs if (root / d).is_dir()])
    if not rows:
        return []
    rows = sorted(rows, key=lambda r: 0 if r["code"] in REAL_CODES else 1)  # batch 23: core codes first
    out: Dict[str, Dict[str, Any]] = {}
    for r in rows:
        rel = r["file"]
        if protected(rel) or Path(rel).name.startswith("_"):
            continue
        symbol = gs._enclosing(root / rel, r["line"])
        if not symbol:
            continue
        gid = f"type_{r['code'].replace('-', '_')}_{Path(rel).stem}_{symbol.replace('.', '_')}"[:80]
        row = out.setdefault(gid, {"id": gid, "kind": "lint", "checker": "mypy", "rule": "mypy:" + r["code"],
                                   "via": "type_check", "file": rel, "symbol": symbol, "error_kind": "TypeError",
                                   "error": "", "lint_line": r["line"]})
        row["error"] = (row["error"] + f"\nline {r['line']}: {r['code']} {r['msg']}").strip()[-600:]
    for row in out.values():
        row["silencers"] = silencers(_func_text(root, row["file"], row["symbol"]))
    return list(out.values())


def clear(root: Path, goal: Dict[str, Any]) -> bool:
    """The target check: mypy on the goal's file reports no finding of the goal's code in the goal's function,
    and the function gained no silencer. mypy missing or failing = not clear (never a free pass)."""
    from core.agent import goal_source as gs

    code = str(goal.get("rule") or "").split(":", 1)[-1]
    # batch 23: always look for the goal's OWN code; a code dropped from codes() later must not read as fixed
    rows = run(Path(root), [goal["file"]], timeout=120, want_codes=[code])
    if rows is None:
        return False
    if silencers(_func_text(root, goal["file"], goal["symbol"])) > int(goal.get("silencers") or 0):
        return False
    for r in rows:
        if r["code"] == code and r["file"] == goal["file"] and gs._enclosing(Path(root) / goal["file"], r["line"]) \
                == goal["symbol"]:
            return False
    return True
