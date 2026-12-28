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
            rel = gs.mod_rel(root, node.module) or (node.module.replace(".", "/") + ".py")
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


# ---------------------------------------------------------------- Batch 29: AST-guided type_check context

def type_ast_context_on() -> bool:
    """Batch 29 (ETHER_TYPE_AST_CONTEXT, code default off, host on): extract compact AST type context
    (local annotations, callee signatures/returns, and class/TypedDict fields) for type_check goals."""
    return os.getenv("ETHER_TYPE_AST_CONTEXT", "0").strip().lower() in ("1", "on", "true", "yes")


def max_type_ast_chars() -> int:
    try:
        return max(0, int(os.getenv("ETHER_TYPE_AST_CHARS", "450")))
    except ValueError:
        return 450


def _is_type_check_goal(goal: Dict[str, Any]) -> bool:
    if str(goal.get("via") or "") == "type_check" or str(goal.get("checker") or "") == "mypy":
        return True
    return str(goal.get("rule") or "").startswith("mypy:")


def _find_symbol_node(tree: ast.Module, symbol: str) -> Tuple[Optional[ast.AST], Optional[ast.ClassDef]]:
    """Return (target_node, enclosing_class_or_None) for 'func' or 'Class.method'."""
    parts = [p for p in str(symbol or "").split(".") if p]
    if not parts:
        return None, None
    body: List[ast.stmt] = list(tree.body)
    enc_cls: Optional[ast.ClassDef] = None
    node: Optional[ast.AST] = None
    for i, name in enumerate(parts):
        node = next(
            (n for n in body if isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)) and n.name == name),
            None,
        )
        if node is None:
            return None, None
        if isinstance(node, ast.ClassDef) and i < len(parts) - 1:
            enc_cls = node
            body = list(node.body)
    return node, enc_cls


def _error_line_from_goal(goal: Dict[str, Any]) -> int:
    try:
        ln = int(goal.get("line") or 0)
        if ln > 0:
            return ln
    except (TypeError, ValueError):
        pass
    err = str(goal.get("error") or "")
    m = re.search(r"(?:line\s+|:)(\d+)(?::|\b)", err)
    return int(m.group(1)) if m else 0


def _compact_class_summary(node: ast.ClassDef, focus_attr: str = "") -> str:
    bases = ", ".join(ast.unparse(b) for b in node.bases)
    head = f"class {node.name}({bases}):" if bases else f"class {node.name}:"
    fields: List[str] = []
    methods: List[str] = []
    for item in node.body:
        if isinstance(item, ast.AnnAssign) and isinstance(item.target, ast.Name):
            fields.append(f"{item.target.id}: {ast.unparse(item.annotation)}")
        elif isinstance(item, (ast.FunctionDef, ast.AsyncFunctionDef)):
            if focus_attr and item.name == focus_attr:
                methods.insert(0, _format_sig(item))
            elif item.name == "__init__" or not item.name.startswith("_"):
                methods.append(_format_sig(item))
    parts = [head]
    if fields:
        parts.append("  fields: " + ", ".join(fields[:6]))
    for ms in methods[:3]:
        parts.append("  " + ms)
    return "\n".join(parts)


def type_ast_context(root: Path, goal: Dict[str, Any], max_chars: Optional[int] = None) -> str:
    """AST-guided type context for mypy/type_check goals, strictly bounded to <= max_chars (default 450)."""
    if not _is_type_check_goal(goal):
        return ""
    cap = max_type_ast_chars() if max_chars is None else max(0, int(max_chars))
    if cap < 60 or not goal.get("file"):
        return ""
    root = Path(root)
    target_path = root / str(goal["file"])
    if not target_path.is_file():
        return ""
    try:
        src = target_path.read_text(encoding="utf-8", errors="ignore")
        tree = ast.parse(src)
    except (OSError, SyntaxError):
        return ""

    sym = str(goal.get("symbol") or "")
    fn, enc_cls = _find_symbol_node(tree, sym)
    err_txt = str(goal.get("error") or "")
    err_line = _error_line_from_goal(goal)
    lines: List[str] = []
    seen_lines: Set[str] = set()

    def _add(entry: str) -> None:
        e = entry.strip()
        if e and e not in seen_lines:
            seen_lines.add(e)
            lines.append(e)

    # (a) Local parameter, return, and variable type annotations in scope
    ann_types: Set[str] = set()
    if isinstance(fn, (ast.FunctionDef, ast.AsyncFunctionDef)):
        p_anns: List[str] = []
        for a in list(fn.args.posonlyargs) + list(fn.args.args) + list(fn.args.kwonlyargs):
            if a.annotation is not None:
                at = ast.unparse(a.annotation)
                p_anns.append(f"{a.arg}: {at}")
                ann_types.update(re.findall(r"\b([A-Z][A-Za-z0-9_]*)\b", at))
        ret_s = f" -> {ast.unparse(fn.returns)}" if fn.returns is not None else ""
        if fn.returns is not None:
            ann_types.update(re.findall(r"\b([A-Z][A-Za-z0-9_]*)\b", ast.unparse(fn.returns)))
        if p_anns or ret_s:
            _add(f"scope: ({', '.join(p_anns[:5])}){ret_s}")
        locals_ann: List[str] = []
        for n in ast.walk(fn):
            if isinstance(n, ast.AnnAssign) and isinstance(n.target, ast.Name) and n.annotation is not None:
                at = ast.unparse(n.annotation)
                locals_ann.append(f"{n.target.id}: {at}")
                ann_types.update(re.findall(r"\b([A-Z][A-Za-z0-9_]*)\b", at))
        if locals_ann:
            _add("locals: " + ", ".join(locals_ann[:4]))

    # Index top-level defs/classes in same file + local imports
    local_defs: Dict[str, ast.AST] = {}
    for node in tree.body:
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
            local_defs[node.name] = node
    imports = _local_imports(root, tree)

    # (b) Callees referenced on or near the error line
    callee_names: List[str] = []
    attr_calls: List[Tuple[str, str]] = []
    if fn is not None:
        for n in ast.walk(fn):
            if not isinstance(n, ast.Call):
                continue
            n_ln = getattr(n, "lineno", 0)
            if err_line > 0 and n_ln > 0 and abs(n_ln - err_line) > 3:
                continue
            if isinstance(n.func, ast.Name):
                callee_names.append(n.func.id)
            elif isinstance(n.func, ast.Attribute) and isinstance(n.func.value, ast.Name):
                attr_calls.append((n.func.value.id, n.func.attr))
        # Fallback to whole function if nothing in +/-3 line window
        if not callee_names and not attr_calls:
            for n in ast.walk(fn):
                if isinstance(n, ast.Call):
                    if isinstance(n.func, ast.Name):
                        callee_names.append(n.func.id)
                    elif isinstance(n.func, ast.Attribute) and isinstance(n.func.value, ast.Name):
                        attr_calls.append((n.func.value.id, n.func.attr))

    for cname in dict.fromkeys(callee_names):
        if cname == sym.split(".")[-1]:
            continue
        if cname in local_defs:
            sig = _format_sig(local_defs[cname])
            if sig:
                _add(sig.splitlines()[0])
        elif cname in imports:
            rel, isym = imports[cname]
            if isym:
                sig = _symbol_summary(root / rel, isym)
                if sig:
                    _add(f"{rel}: {sig.splitlines()[0]}")

    for base, attr in dict.fromkeys(attr_calls):
        if base == "self" and enc_cls is not None:
            for item in enc_cls.body:
                if isinstance(item, (ast.FunctionDef, ast.AsyncFunctionDef)) and item.name == attr:
                    _add(f"{enc_cls.name}.{_format_sig(item)}")
                    break
        elif base in imports:
            rel, isym = imports[base]
            if isym is None:
                sig = _symbol_summary(root / rel, attr)
                if sig:
                    _add(f"{rel}: {sig.splitlines()[0]}")

    # (c) Class / dataclass / TypedDict definitions named in error or annotations
    err_types: List[str] = []
    for quoted in re.findall(r'"([^"]+)"', err_txt):
        err_types.extend(re.findall(r"\b([A-Z][A-Za-z0-9_]*)\b", quoted))
    m_attr = re.search(r'has no attribute "([A-Za-z_][A-Za-z0-9_]*)"', err_txt)
    focus_attr = m_attr.group(1) if m_attr else ""
    builtin_types = {"None", "Optional", "Union", "Any", "Dict", "List", "Set", "Tuple", "Sequence", "Mapping", "Iterable", "Callable", "Path"}
    cand_types = [t for t in dict.fromkeys(err_types + sorted(ann_types)) if t not in builtin_types]
    for tname in cand_types[:3]:
        node = local_defs.get(tname)
        if isinstance(node, ast.ClassDef):
            _add(_compact_class_summary(node, focus_attr=focus_attr))
        elif tname in imports:
            rel, isym = imports[tname]
            if isym:
                sig = _symbol_summary(root / rel, isym)
                if sig:
                    _add(f"{rel}: {sig}")

    if not lines:
        return ""
    header = "Type context:\n"
    out = header
    for ln in lines:
        piece = ln + "\n"
        if len(out) + len(piece) > cap:
            rem = cap - len(out) - 1
            if rem >= 30 and out == header:
                out += ln[:rem].rstrip() + "\n"
            break
        out += piece
    return out if out != header else ""
