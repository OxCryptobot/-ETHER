"""Batch 21: test-impact selection for the full gate stage (ETHER_IMPACT: off | shadow | on).

Before: the guard suite was the target's test file + direct importers (<= 6) + transitive importers within depth 2
(<= 10 files in all) + 2 smoke files + 3 seeded random small files. That is a capped sample, not every test that
can see the edit, so a kept edit could break a test the gate never ran.

impact(root, rel) computes the IMPACT-COMPLETE set for an edit of rel:
* static: every test file whose import closure (AST imports, relative imports and package __init__ chains
  resolved, string-literal importlib.import_module / __import__ resolved) contains rel's module;
* text: every test file that names rel's path in a string literal (source-text tests read the file);
* uncertain: every test file whose closure contains an UNRESOLVED dynamic import (a non-literal
  import_module / __import__ (in a library module: no repo module name written as a string literal in the same
  file to resolve it to; exec of a string is not an import of a repo file) or, in a test file, a subprocess
  running a repo script or a
  glob over code). These can reach anything, so they are always included. (A glob in a non-test module reads
  whatever root it is given; tests give it tmp repos, and a test that scans the real tree is flagged itself.)
complete = rel is a repo .py module in the graph and not a conftest.py / sitecustomize. A conftest edit, a file
outside the graph or a graph error = not complete -> the old guard suite runs unchanged (fallback).

Mode "on": the full stage runs the target's test file + smoke files + the impact-complete set, when it is complete
and at most ETHER_IMPACT_MAX_FILES files; otherwise the old guard suite. Only a run of the complete set (or the old
guard) can accept; the accept rule itself is unchanged. "shadow": computed and logged (trace "impact"), suite
unchanged. Cost: one AST pass over the repo per code tree (cached by file mtimes), no test run.
"""
from __future__ import annotations

import ast
import os
import re
from pathlib import Path
from typing import Any, Dict, List, Set, Tuple

DIRS = ("core", "scripts", "gems", "tests", "dashboard")
_CACHE: Dict[str, Any] = {}
LAST: Dict[str, Any] = {}
_DYN_CALL = re.compile(r"\b(import_module|__import__|run_path|run_module|exec)\s*\(")
_SCRIPT_RUN = re.compile(r"(sys\.executable|\"python\"|'python')[^\n]{0,120}(scripts|core|gems)[/\\\"']")
_GLOB = re.compile(r"\.(rglob|glob)\(\s*[\"']\*\*?/?\*?\.py[\"']")
_PATH_LIT = re.compile(r"[\"']((?:core|scripts|gems|dashboard)/[\w/]+\.py)[\"']")


def mode() -> str:
    raw = os.getenv("ETHER_IMPACT", "off").strip().lower()
    return raw if raw in ("off", "shadow", "on") else "off"


def max_files() -> int:
    try:
        return max(1, int(os.getenv("ETHER_IMPACT_MAX_FILES", "24")))
    except ValueError:
        return 24


def fill_on() -> bool:
    return os.getenv("ETHER_IMPACT_FILL", "1").strip().lower() not in ("0", "off", "false", "no")


def reuse_on() -> bool:
    """ETHER_GATE_REUSE: the full stage does not re-run files the core stage just ran on the same edited tree."""
    return os.getenv("ETHER_GATE_REUSE", "0").strip().lower() not in ("0", "off", "false", "no", "")


def _mod(rel: str) -> str:
    m = rel[:-3].replace("/", ".")
    return m[: -len(".__init__")] if m.endswith(".__init__") else m


def _files(root: Path) -> List[str]:
    out = []
    for d in DIRS:
        base = root / d
        if base.is_dir():
            out += [p.relative_to(root).as_posix() for p in base.rglob("*.py") if "__pycache__" not in p.parts]
    return sorted(out)


def _imports(rel: str, src: str, mods: Dict[str, str]) -> Tuple[Set[str], bool, Set[str]]:
    """(repo files imported, has an unresolved dynamic import, files named by path literal)."""
    try:
        tree = ast.parse(src)
    except (SyntaxError, ValueError):
        return set(), True, set()
    pkg = _mod(rel).split(".")
    if not rel.endswith("__init__.py"):
        pkg = pkg[:-1]
    names: Set[str] = set()
    dynamic = False
    for n in ast.walk(tree):
        if isinstance(n, ast.Import):
            names |= {a.name for a in n.names}
        elif isinstance(n, ast.ImportFrom):
            base = n.module or ""
            if n.level:
                up = pkg[: len(pkg) - (n.level - 1)] if n.level - 1 <= len(pkg) else []
                base = ".".join(up + ([base] if base else []))
            names.add(base)
            names |= {f"{base}.{a.name}" if base else a.name for a in n.names}
        elif isinstance(n, ast.Call):
            fname = n.func.attr if isinstance(n.func, ast.Attribute) else getattr(n.func, "id", "")
            if fname in ("import_module", "__import__"):
                arg = n.args[0] if n.args else None
                if isinstance(arg, ast.Constant) and isinstance(arg.value, str):
                    names.add(arg.value)
                else:
                    dynamic = True
            elif fname in ("run_path", "run_module", "exec"):
                dynamic = True
    if rel.startswith("tests/") and (_SCRIPT_RUN.search(src) or _GLOB.search(src)):
        dynamic = True  # a test that runs repo scripts or scans the code tree can see any file
    out: Set[str] = set()
    for name in names:
        parts = name.split(".")
        for i in range(1, len(parts) + 1):  # package __init__ chain + the module itself
            f = mods.get(".".join(parts[:i]))
            if f and f != rel:
                out.add(f)
    if dynamic and not rel.startswith("tests/"):
        # a non-literal import_module / __import__ / exec in a library module: its targets are the repo module
        # names written as string literals in the same file (e.g. a list of {"mod": "core.x"} rows), all of them
        lits = {n.value for n in ast.walk(tree) if isinstance(n, ast.Constant) and isinstance(n.value, str)}
        found = {mods[s] for s in lits if s in mods and mods[s] != rel}
        out |= found
        dynamic = not found and any(isinstance(n, ast.Call) and getattr(n.func, "id", "") == "__import__"
                                    or isinstance(n, ast.Call) and getattr(n.func, "attr", "") == "import_module"
                                    for n in ast.walk(tree))
    texts = {m.group(1) for m in _PATH_LIT.finditer(src)}
    return out, dynamic, texts


def graph(root: Path) -> Dict[str, Any]:
    root = Path(root)
    files = _files(root)
    sig = str(len(files)) + ":" + str(max(((root / f).stat().st_mtime_ns for f in files), default=0))
    key = str(root.resolve())
    hit = _CACHE.get(key)
    if hit and hit["sig"] == sig:
        return hit
    mods = {_mod(f): f for f in files}
    deps: Dict[str, Set[str]] = {}
    dyn: Set[str] = set()
    text: Dict[str, Set[str]] = {}
    for f in files:
        try:
            src = (root / f).read_text(encoding="utf-8", errors="ignore")
        except OSError:
            dyn.add(f)
            continue
        d, is_dyn, t = _imports(f, src, mods)
        deps[f] = d
        if is_dyn:
            dyn.add(f)
        if f.startswith("tests/"):
            for p in t:
                text.setdefault(p, set()).add(f)
    rdeps: Dict[str, Set[str]] = {}
    for f, ds in deps.items():
        for d in ds:
            rdeps.setdefault(d, set()).add(f)
    tests = [f for f in files if f.startswith("tests/") and Path(f).name.startswith("test_")]
    uncertain: Set[str] = set()
    for t in tests:  # a test whose closure holds an unresolved dynamic import can reach anything
        seen, stack = {t}, [t]
        while stack:
            cur = stack.pop()
            if cur in dyn:
                uncertain.add(t)
                break
            for d in deps.get(cur, ()):
                if d not in seen:
                    seen.add(d)
                    stack.append(d)
    g = {"sig": sig, "files": set(files), "deps": deps, "rdeps": rdeps, "dyn": dyn, "text": text,
         "tests": tests, "uncertain": uncertain}
    _CACHE.clear()
    _CACHE[key] = g
    return g


def impact(root: Path, rel: str) -> Dict[str, Any]:
    """{"complete", "tests" (static + text), "uncertain", "all" (sorted union), "why"}."""
    try:
        g = graph(Path(root))
    except Exception as exc:
        return {"complete": False, "why": "graph error " + type(exc).__name__, "tests": [], "uncertain": [], "all": []}
    name = Path(rel).name
    if rel not in g["files"] or not rel.endswith(".py"):
        return {"complete": False, "why": "not in graph", "tests": [], "uncertain": [], "all": []}
    if name in ("conftest.py", "sitecustomize.py") or rel.startswith("tests/"):
        return {"complete": False, "why": "test infrastructure", "tests": [], "uncertain": [], "all": []}
    dist = {rel: 0}
    queue = [rel]
    while queue:  # breadth first: dist = import hops from the edited file
        cur = queue.pop(0)
        for r in sorted(g["rdeps"].get(cur, ())):
            if r not in dist:
                dist[r] = dist[cur] + 1
                queue.append(r)
    test_set = set(g["tests"])
    for t in g["text"].get(rel) or set():
        dist.setdefault(t, 1)
    tests = {f for f in dist if f in test_set}
    unc = set(g["uncertain"]) - tests
    order = sorted(tests, key=lambda t: (dist[t], t)) + sorted(unc)
    return {"complete": True, "why": "", "tests": sorted(tests), "uncertain": sorted(unc),
            "all": sorted(tests | unc), "order": order}


def select(root: Path, goal: Dict[str, Any], guard: List[str], smoke: Tuple[str, ...] = ()) -> List[str]:
    """The suite the full stage runs. Records LAST (mode, complete, sizes, used) for the trace."""
    LAST.clear()
    m = mode()
    if m == "off" or guard == ["tests"]:
        return guard
    files = [goal.get("file")] + [t.get("file") for t in (goal.get("targets") or []) if isinstance(t, dict)]
    union: Set[str] = set()
    complete = True
    why = ""
    for rel in [f for f in files if f]:
        imp = impact(root, rel)
        complete = complete and imp["complete"]
        why = why or imp["why"]
        union |= set(imp["all"])
    head = [t for t in [goal.get("test_file")] if t]
    head += [t for t in smoke if (Path(root) / t).is_file() and t not in head]
    sel = head + sorted((t for t in union if t not in head), key=lambda t: _size(root, t))
    use = m == "on" and complete and len(sel) <= max_files()
    LAST.update({"mode": m, "complete": complete and len(sel) <= max_files(), "n_impact": len(sel),
                 "n_guard": len(guard), "used": "complete" if use else "",
                 "missed_by_guard": len([t for t in union if t not in set(guard)]),
                 "why": why or ("" if len(sel) <= max_files() else "over max files")})
    if use:
        return sel
    if m != "on" or not complete:
        return guard  # fallback: the batch 9 guard suite, unchanged
    # Too large to run complete: same file budget as the old guard, but no file the edit cannot reach. Guard files
    # outside the impact set (seeded random samples) are replaced by the closest impact tests (ETHER_IMPACT_FILL=1)
    # or dropped (0). Still a capped run, exactly as the old guard was; the accept rule is unchanged.
    keep = [t for t in guard if t in union or t in head]
    dropped = [t for t in guard if t not in keep]
    order: List[str] = []
    for rel in [f for f in files if f]:
        order += [t for t in impact(root, rel).get("order") or [] if t not in order]
    fill = [t for t in order if t not in keep][: len(dropped)] if fill_on() else []
    LAST.update({"used": "capped", "dropped": len(dropped), "filled": len(fill)})
    return keep + fill


def _size(root: Path, rel: str) -> int:
    try:
        return (Path(root) / rel).stat().st_size
    except OSError:
        return 0
