"""Batch 25: Agentic cross-file symbol context & fast pre-gate static self-repair.

Flags (code default off; host on in config/host_defaults.json):
  * ETHER_AGENTIC_CONTEXT=1      Extract compact signatures/fields of local repo symbols imported and
                                 referenced by the target function/error (capped to ETHER_AGENTIC_CONTEXT_CHARS).
  * ETHER_PREGATE_REPAIR=1       For lint / type_check goals, run the cheap single-file mypy/ruff target check
                                 after apply_edit and BEFORE the pytest regression gate; if it still fails,
                                 revert and give the model 1 bounded self-repair call with the exact diagnostic.
                                 Still 1 model call at a time; still gated by the full unchanged honest gate.
"""
from __future__ import annotations

import ast
import json
import os
import re
import subprocess
from pathlib import Path
from typing import Any, Dict, List, Optional, Set, Tuple

_SIG_CACHE: Dict[Tuple[str, int, int, str], str] = {}


def context_on() -> bool:
    return os.getenv("ETHER_AGENTIC_CONTEXT", "0").strip().lower() in ("1", "on", "true", "yes")


def pregate_repair_on() -> bool:
    return os.getenv("ETHER_PREGATE_REPAIR", "0").strip().lower() in ("1", "on", "true", "yes")


def max_context_chars() -> int:
    try:
        return max(0, int(os.getenv("ETHER_AGENTIC_CONTEXT_CHARS", "900")))
    except ValueError:
        return 900


def _local_imports(root: Path, tree: ast.Module) -> Dict[str, Tuple[str, Optional[str]]]:
    """Map local alias -> (repo_rel_path, symbol_name_or_None_for_module)."""
    from core.agent import goal_source as gs

    out: Dict[str, Tuple[str, Optional[str]]] = {}
    for node in tree.body:
        if isinstance(node, ast.ImportFrom) and node.module and not node.level:
            rel = gs.mod_rel(root, node.module)
            if rel and (Path(root) / rel).is_file():
                for al in node.names:
                    if al.name != "*":
                        out[al.asname or al.name] = (rel, al.name)
        elif isinstance(node, ast.Import):
            for al in node.names:
                rel = gs.mod_rel(root, al.name)
                if rel and (Path(root) / rel).is_file():
                    out[al.asname or al.name.split(".")[0]] = (rel, None)
    return out


def _format_sig(node: ast.AST) -> str:
    if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
        prefix = "async def " if isinstance(node, ast.AsyncFunctionDef) else "def "
        args = ast.unparse(node.args)
        ret = f" -> {ast.unparse(node.returns)}" if node.returns is not None else ""
        return f"{prefix}{node.name}({args}){ret}"
    if isinstance(node, ast.ClassDef):
        bases = ", ".join(ast.unparse(b) for b in node.bases)
        head = f"class {node.name}({bases}):" if bases else f"class {node.name}:"
        lines = [head]
        for item in node.body[:12]:
            if isinstance(item, (ast.FunctionDef, ast.AsyncFunctionDef)):
                lines.append("    " + _format_sig(item))
            elif isinstance(item, ast.AnnAssign) and isinstance(item.target, ast.Name):
                ann = ast.unparse(item.annotation)
                lines.append(f"    {item.target.id}: {ann}")
        return "\n".join(lines[:10])
    if isinstance(node, ast.AnnAssign) and isinstance(node.target, ast.Name):
        return ast.unparse(node)[:120]
    if isinstance(node, ast.Assign):
        return ast.unparse(node)[:120]
    return ""


def _symbol_summary(path: Path, symbol: str) -> str:
    try:
        st = path.stat()
    except OSError:
        return ""
    ck = (str(path), st.st_mtime_ns, st.st_size, symbol)
    if ck in _SIG_CACHE:
        return _SIG_CACHE[ck]
    try:
        tree = ast.parse(path.read_text(encoding="utf-8", errors="ignore"))
    except (OSError, SyntaxError):
        return ""
    res = ""
    for node in tree.body:
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)) and node.name == symbol:
            res = _format_sig(node)
            break
        if isinstance(node, ast.AnnAssign) and isinstance(node.target, ast.Name) and node.target.id == symbol:
            res = _format_sig(node)
            break
        if isinstance(node, ast.Assign) and any(isinstance(t, ast.Name) and t.id == symbol for t in node.targets):
            res = _format_sig(node)
            break
    if len(_SIG_CACHE) > 2048:
        _SIG_CACHE.clear()
    _SIG_CACHE[ck] = res
    return res


def cross_file_context(root: Path, goal: Dict[str, Any], max_chars: Optional[int] = None) -> str:
    """Compact signatures of local repo symbols imported and referenced by goal's target function or error."""
    from core.agent import goal_source as gs

    cap = max_context_chars() if max_chars is None else max(0, int(max_chars))
    if cap <= 0 or not goal.get("file"):
        return ""
    root = Path(root)
    target_path = root / goal["file"]
    if not target_path.is_file():
        return ""
    try:
        src = target_path.read_text(encoding="utf-8", errors="ignore")
        tree = ast.parse(src)
    except (OSError, SyntaxError):
        return ""
    imports = _local_imports(root, tree)
    if not imports:
        return ""
    fn_src = gs._func_source(target_path, str(goal.get("symbol") or "")) or ""
    err_txt = str(goal.get("error") or "")
    haystack = fn_src + "\n" + err_txt
    words = set(re.findall(r"[A-Za-z_][A-Za-z0-9_]*", haystack))
    chunks: List[str] = []
    seen: Set[Tuple[str, str]] = set()
    total = 0
    for alias, (rel, sym) in imports.items():
        if rel == goal["file"] or alias not in words:
            continue
        if sym is not None:
            key = (rel, sym)
            if key in seen:
                continue
            seen.add(key)
            sig = _symbol_summary(root / rel, sym)
            if sig:
                entry = f"# {rel}\n{sig}"
                if total + len(entry) + 1 > cap:
                    break
                chunks.append(entry)
                total += len(entry) + 1
        else:
            # Module import: look for alias.attr references in haystack
            for attr in sorted(set(re.findall(rf"\b{re.escape(alias)}\.([A-Za-z_][A-Za-z0-9_]*)\b", haystack))):
                key = (rel, attr)
                if key in seen:
                    continue
                seen.add(key)
                sig = _symbol_summary(root / rel, attr)
                if sig:
                    entry = f"# {rel}\n{sig}"
                    if total + len(entry) + 1 > cap:
                        break
                    chunks.append(entry)
                    total += len(entry) + 1
    if not chunks:
        return ""
    return "Referenced local signatures:\n" + "\n".join(chunks) + "\n"


def fast_target_diag(croot: Path, goal: Dict[str, Any]) -> str:
    """Cheap single-file mypy/ruff target check before pytest gate. '' = clear, else 1-3 line diagnostic."""
    from core.agent import goal_source as gs

    if goal.get("kind") != "lint":
        return ""
    croot = Path(croot)
    rel = str(goal.get("file") or "")
    sym = str(goal.get("symbol") or "")
    if not rel or not (croot / rel).is_file():
        return ""
    if goal.get("checker") == "mypy":
        from core.agent import type_goals

        code = str(goal.get("rule") or "").split(":", 1)[-1]
        rows = type_goals.run(croot, [rel], timeout=60, want_codes=[code])
        if rows is None:
            return ""  # mypy unavailable: let the normal gate decide
        if type_goals.silencers(type_goals._func_text(croot, rel, sym)) > int(goal.get("silencers") or 0):
            return f"mypy check rejected: do not add type: ignore, cast(), or Any to {sym}"
        hits = [r for r in rows if r["code"] == code and r["file"] == rel
                and gs._enclosing(croot / rel, r["line"]) == sym]
        if not hits:
            return ""
        lines = [f"line {r['line']}: [{r['code']}] {r['msg']}" for r in hits[:3]]
        return "mypy still reports the error after your edit:\n" + "\n".join(lines)
    ruff = gs.ruff_bin()
    if not ruff:
        return ""
    rule = str(goal.get("rule") or "")
    try:
        proc = subprocess.run([ruff, "check", rel, "--select", rule, "--output-format", "json",
                               "--exit-zero", "--no-cache"], cwd=str(croot), capture_output=True, text=True, timeout=30)
        rows = json.loads(proc.stdout or "[]")
    except Exception:
        return ""
    hits = [r for r in rows if gs._enclosing(croot / rel, int((r.get("location") or {}).get("row") or 0)) == sym]
    if not hits:
        return ""
    lines = [f"line {(r.get('location') or {}).get('row')}: [{r.get('code')}] {str(r.get('message') or '')[:160]}"
             for r in hits[:3]]
    return "ruff still reports the finding after your edit:\n" + "\n".join(lines)
