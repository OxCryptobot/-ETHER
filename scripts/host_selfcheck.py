"""Host self-check (batch 5): broken imports on the writer path fail loudly, with the message.

    python -m scripts.host_selfcheck            # import check, JSON on stdout, rc 0/1
    python -m scripts.host_selfcheck --smoke    # + compile of every host-path module (post-pull smoke)

Why: the live host logged `plan_error: ImportError` every tick for 12 days (a publish had
deleted core.kernel.plan.heartbeat_plan) and nothing else showed it. host_main now runs
check_imports() at the start of every tick and writes the result into host_main.json
("selfcheck"); the supervisor runs --smoke after every pull that moved HEAD, before the
next writer pass, and (ETHER_PULL_ROLLBACK=1) rolls back locally to the last good commit.
Read-only: imports and compile() in memory, never writes the repo.
"""
from __future__ import annotations

import ast
import gc
import importlib
import json
import os
import subprocess
import sys
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

ROOT_HERE = Path(__file__).resolve().parents[1]

# Entry points of one writer pass and the modules the learning path imports lazily.
HOST_MODULES = (
    "scripts/host_main.py",
    "scripts/host_supervisor.py",
    "scripts/origin_publish.py",
    "scripts/live_edit_tx.py",
    "core/kernel/plan.py",
    "core/agent/sota.py",
    "core/agent/goal_source.py",
    "core/agent/outcome.py",
    "core/agent/bandit.py",
    "core/agent/fault_loc.py",
    "core/agent/multi_edit.py",
    "core/agent/refactor.py",
    "core/agent/goal_quality.py",
    "core/agent/react.py",
)
PKGS = ("core", "scripts", "gems")


def imports_of(root: Path, rel: str, pkgs: Tuple[str, ...] = PKGS) -> List[Tuple[str, Optional[str], int]]:
    """(module, name or None, line) for every repo import in the file, lazy ones included."""
    try:
        tree = ast.parse((Path(root) / rel).read_text(encoding="utf-8"))
    except (OSError, SyntaxError):
        return []
    out: List[Tuple[str, Optional[str], int]] = []
    for node in ast.walk(tree):
        if isinstance(node, ast.ImportFrom) and node.module and node.level == 0 \
                and node.module.split(".")[0] in pkgs:
            for alias in node.names:
                out.append((node.module, None if alias.name == "*" else alias.name, node.lineno))
        elif isinstance(node, ast.Import):
            for alias in node.names:
                if alias.name.split(".")[0] in pkgs:
                    out.append((alias.name, None, node.lineno))
    return out


def _err(exc: BaseException) -> str:
    return f"{type(exc).__name__}: {str(exc)[:160]}"


def check_imports(root: Optional[Path] = None, rels: Tuple[str, ...] = HOST_MODULES,
                  pkgs: Tuple[str, ...] = PKGS) -> Dict[str, Any]:
    """Import every repo module the host path names and resolve every `from X import Y`."""
    root = Path(root or os.environ.get("ETHER_ROOT") or ROOT_HERE)
    if str(root) not in sys.path:
        sys.path.insert(0, str(root))
    broken: List[str] = []
    checked = 0
    seen: Dict[str, Any] = {}
    for rel in rels:
        if not (Path(root) / rel).is_file():
            broken.append(f"{rel}: missing")
            continue
        for mod, name, line in imports_of(root, rel, pkgs):
            checked += 1
            if mod not in seen:
                try:
                    seen[mod] = importlib.import_module(mod)
                except BaseException as exc:  # noqa: BLE001 - SystemExit from a module is a break too
                    seen[mod] = exc
            m = seen[mod]
            if isinstance(m, BaseException):
                broken.append(f"{rel}:{line} {mod}: {_err(m)}")
                continue
            if name and not hasattr(m, name):
                try:
                    importlib.import_module(f"{mod}.{name}")
                except BaseException as exc:  # noqa: BLE001
                    broken.append(f"{rel}:{line} {mod}.{name}: ImportError: cannot import name '{name}'"
                                  + ("" if isinstance(exc, ModuleNotFoundError) else f" ({_err(exc)})"))
    # one line per distinct break
    uniq = list(dict.fromkeys(broken))
    return {"ok": not uniq, "checked": checked, "modules": len(seen), "broken": uniq[:20],
            "n_broken": len(uniq)}


def compile_host(root: Optional[Path] = None, rels: Tuple[str, ...] = HOST_MODULES) -> Dict[str, Any]:
    """compile() (in memory) every host-path module and every repo module they import."""
    root = Path(root or os.environ.get("ETHER_ROOT") or ROOT_HERE)
    files = set(r for r in rels if (root / r).is_file())
    for rel in list(files):
        for mod, _name, _line in imports_of(root, rel):
            base = mod.replace(".", "/")
            for cand in (base + ".py", base + "/__init__.py"):
                if (root / cand).is_file():
                    files.add(cand)
                    break
    bad = []
    for rel in sorted(files):
        try:
            compile((root / rel).read_text(encoding="utf-8"), rel, "exec")
        except SyntaxError as exc:
            bad.append(f"{rel}:{exc.lineno} SyntaxError: {exc.msg}")
        except (OSError, ValueError) as exc:
            bad.append(f"{rel}: {_err(exc)}")
    return {"ok": not bad, "files": len(files), "bad": bad[:20]}


def light_enabled() -> bool:
    """Batch 27 (ETHER_SELFCHECK_LIGHT, code default off, host on): run import check in a
    short-lived hidden subprocess so module RAM is reclaimed immediately, falling back to an
    AST+compile static verifier if the host hits MemoryError under 11.8 GB RAM pressure."""
    return os.getenv("ETHER_SELFCHECK_LIGHT", "0").strip().lower() in ("1", "on", "true", "yes")


def _module_file(root: Path, mod: str) -> Optional[Path]:
    base = mod.replace(".", "/")
    for cand in (base + ".py", base + "/__init__.py"):
        p = Path(root) / cand
        if p.is_file():
            return p
    return None


def _defined_symbols(path: Path) -> Tuple[Optional[set], Optional[str]]:
    try:
        src = path.read_text(encoding="utf-8")
        compile(src, str(path), "exec")
        tree = ast.parse(src)
    except SyntaxError as exc:
        return None, f"SyntaxError: {exc.msg} (line {exc.lineno})"
    except OSError as exc:
        return None, _err(exc)
    syms: set = set()
    for node in tree.body:
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
            syms.add(node.name)
        elif isinstance(node, ast.Assign):
            for t in node.targets:
                if isinstance(t, ast.Name):
                    syms.add(t.id)
                elif isinstance(t, (ast.Tuple, ast.List)):
                    for elt in t.elts:
                        if isinstance(elt, ast.Name):
                            syms.add(elt.id)
        elif isinstance(node, ast.AnnAssign) and isinstance(node.target, ast.Name):
            syms.add(node.target.id)
        elif isinstance(node, (ast.Import, ast.ImportFrom)):
            for alias in node.names:
                if alias.name == "*":
                    syms.add("*")
                else:
                    syms.add((alias.asname or alias.name).split(".")[0])
        elif isinstance(node, (ast.If, ast.Try, ast.With)):
            for sub in ast.walk(node):
                if isinstance(sub, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
                    syms.add(sub.name)
                elif isinstance(sub, ast.Assign):
                    for t in sub.targets:
                        if isinstance(t, ast.Name):
                            syms.add(t.id)
                elif isinstance(sub, (ast.Import, ast.ImportFrom)):
                    for alias in sub.names:
                        if alias.name == "*":
                            syms.add("*")
                        else:
                            syms.add((alias.asname or alias.name).split(".")[0])
    return syms, None


def check_imports_ast(root: Optional[Path] = None, rels: Tuple[str, ...] = HOST_MODULES,
                      pkgs: Tuple[str, ...] = PKGS) -> Dict[str, Any]:
    """Low-memory AST + compile() static import/symbol verifier (<15 MB RAM, zero sys.modules bloat)."""
    root = Path(root or os.environ.get("ETHER_ROOT") or ROOT_HERE)
    broken: List[str] = []
    checked = 0
    seen: Dict[str, Tuple[Optional[set], Optional[str]]] = {}
    for rel in rels:
        p = root / rel
        if not p.is_file():
            broken.append(f"{rel}: missing")
            continue
        for mod, name, line in imports_of(root, rel, pkgs):
            checked += 1
            if mod not in seen:
                mpath = _module_file(root, mod)
                if mpath is None:
                    seen[mod] = (None, f"ModuleNotFoundError: No module named '{mod}'")
                else:
                    seen[mod] = _defined_symbols(mpath)
            syms, err = seen[mod]
            if err is not None:
                broken.append(f"{rel}:{line} {mod}: {err}")
                continue
            if name and syms is not None and "*" not in syms and name not in syms:
                if _module_file(root, f"{mod}.{name}") is None:
                    broken.append(f"{rel}:{line} {mod}.{name}: ImportError: cannot import name '{name}'")
    gc.collect()
    uniq = list(dict.fromkeys(broken))
    return {"ok": not uniq, "checked": checked, "modules": len(seen), "broken": uniq[:20],
            "n_broken": len(uniq), "mode": "ast"}


def check_imports_isolated(root: Optional[Path] = None, rels: Tuple[str, ...] = HOST_MODULES,
                           pkgs: Tuple[str, ...] = PKGS, *, timeout: int = 30) -> Dict[str, Any]:
    """Run check_imports in a short-lived hidden subprocess so imported modules never stay in host_main RAM.
    Falls back to check_imports_ast on MemoryError."""
    root = Path(root or os.environ.get("ETHER_ROOT") or ROOT_HERE)
    if rels != HOST_MODULES or pkgs != PKGS:
        return check_imports_ast(root, rels, pkgs)
    env = dict(os.environ)
    env["ETHER_ROOT"] = str(root)
    env["PYTHONPATH"] = str(root) + (os.pathsep + env["PYTHONPATH"] if env.get("PYTHONPATH") else "")
    argv = [sys.executable, "-m", "scripts.host_selfcheck", "--inproc"]
    try:
        if os.name == "nt":
            from scripts.win_quiet import run_hidden

            proc = run_hidden(argv, cwd=str(root), timeout=timeout, env=env)
        else:
            proc = subprocess.run(argv, cwd=str(root), capture_output=True, text=True, timeout=timeout, env=env)
        out_txt = (proc.stdout or "").strip()
        err_txt = (proc.stderr or "").strip()
        if "MemoryError" in out_txt or "MemoryError" in err_txt:
            res = check_imports_ast(root, rels, pkgs)
            res["mode"] = "ast_fallback"
            res["fallback_reason"] = "MemoryError"
            return res
        if out_txt:
            data = json.loads(out_txt.splitlines()[-1])
            if isinstance(data, dict) and "ok" in data:
                data["mode"] = "subprocess"
                return data
    except MemoryError:
        res = check_imports_ast(root, rels, pkgs)
        res["mode"] = "ast_fallback"
        res["fallback_reason"] = "MemoryError"
        return res
    except Exception:
        pass
    return check_imports_ast(root, rels, pkgs)


def smoke(root: Optional[Path] = None) -> Dict[str, Any]:
    comp = compile_host(root)
    imp = check_imports_isolated(root) if light_enabled() else check_imports(root)
    return {"ok": bool(comp["ok"] and imp["ok"]), "compile": comp, "imports": imp}


def main(argv: Optional[List[str]] = None) -> int:
    args = list(sys.argv[1:] if argv is None else argv)
    if "--inproc" in args:
        out = check_imports()
    elif "--ast" in args:
        out = check_imports_ast()
    elif "--smoke" in args:
        out = smoke()
    else:
        out = check_imports_isolated() if light_enabled() else check_imports()
    print(json.dumps(out, default=str))
    return 0 if out.get("ok") else 1


if __name__ == "__main__":
    raise SystemExit(main())
