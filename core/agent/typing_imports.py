"""Batch 30 Pillar 1: safe automatic typing-import injection (ETHER_TYPING_IMPORT_AUTO, default off, host on).

When a candidate function edit introduces standard typing annotations (e.g. Optional, Mapping, Union)
that are not yet imported in the target module, inject or extend a top-level `from typing import ...`
statement BEFORE keep_guard.structural and the pytest/mypy gate run.
"""
from __future__ import annotations

import ast
import os
from pathlib import Path
from typing import Dict, FrozenSet, List, Optional, Set, Tuple

TYPING_ALLOWLIST: FrozenSet[str] = frozenset({
    "Any",
    "Callable",
    "Dict",
    "Iterable",
    "Iterator",
    "List",
    "Mapping",
    "Optional",
    "Sequence",
    "Set",
    "Tuple",
    "Union",
})


def enabled() -> bool:
    return os.getenv("ETHER_TYPING_IMPORT_AUTO", "0").strip().lower() in ("1", "on", "true", "yes")


def _store_names(target: ast.AST) -> Set[str]:
    out: Set[str] = set()
    for n in ast.walk(target):
        if isinstance(n, ast.Name) and isinstance(n.ctx, ast.Store):
            out.add(n.id)
    return out


def _stmt_bound_names(stmts: List[ast.stmt]) -> Tuple[Set[str], bool]:
    """Return (names defined/imported in stmts, has_typing_star_import)."""
    bound: Set[str] = set()
    typing_star = False
    for st in stmts:
        if isinstance(st, ast.Import):
            for a in st.names:
                bound.add(a.asname or a.name.split(".")[0])
        elif isinstance(st, ast.ImportFrom):
            for a in st.names:
                if a.name == "*":
                    if st.module == "typing":
                        typing_star = True
                else:
                    bound.add(a.asname or a.name)
        elif isinstance(st, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
            bound.add(st.name)
        elif isinstance(st, ast.Assign):
            for t in st.targets:
                bound.update(_store_names(t))
        elif isinstance(st, ast.AnnAssign):
            bound.update(_store_names(st.target))
        elif isinstance(st, (ast.For, ast.AsyncFor)):
            bound.update(_store_names(st.target))
            b2, s2 = _stmt_bound_names(st.body + st.orelse)
            bound.update(b2)
            typing_star = typing_star or s2
        elif isinstance(st, (ast.With, ast.AsyncWith)):
            for item in st.items:
                if item.optional_vars is not None:
                    bound.update(_store_names(item.optional_vars))
            b2, s2 = _stmt_bound_names(st.body)
            bound.update(b2)
            typing_star = typing_star or s2
        elif isinstance(st, ast.If):
            b2, s2 = _stmt_bound_names(st.body + st.orelse)
            bound.update(b2)
            typing_star = typing_star or s2
        elif isinstance(st, ast.Try):
            for h in st.handlers:
                if h.name:
                    bound.add(h.name)
                b2, s2 = _stmt_bound_names(h.body)
                bound.update(b2)
                typing_star = typing_star or s2
            b3, s3 = _stmt_bound_names(st.body + st.orelse + st.finalbody)
            bound.update(b3)
            typing_star = typing_star or s3
    return bound, typing_star


def _arg_names(args: ast.arguments) -> Set[str]:
    names: Set[str] = set()
    for a in list(args.posonlyargs) + list(args.args) + list(args.kwonlyargs):
        names.add(a.arg)
    if args.vararg:
        names.add(args.vararg.arg)
    if args.kwarg:
        names.add(args.kwarg.arg)
    return names


def _collect_unbound(node: ast.AST, bound: Set[str], missing: Set[str]) -> None:
    if isinstance(node, ast.Name):
        if isinstance(node.ctx, ast.Load) and node.id in TYPING_ALLOWLIST and node.id not in bound:
            missing.add(node.id)
        return
    if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
        for d in node.decorator_list:
            _collect_unbound(d, bound, missing)
        for d in list(node.args.defaults) + [x for x in node.args.kw_defaults if x is not None]:
            _collect_unbound(d, bound, missing)
        for a in list(node.args.posonlyargs) + list(node.args.args) + list(node.args.kwonlyargs):
            if a.annotation is not None:
                _collect_unbound(a.annotation, bound, missing)
        if node.args.vararg and node.args.vararg.annotation is not None:
            _collect_unbound(node.args.vararg.annotation, bound, missing)
        if node.args.kwarg and node.args.kwarg.annotation is not None:
            _collect_unbound(node.args.kwarg.annotation, bound, missing)
        if node.returns is not None:
            _collect_unbound(node.returns, bound, missing)
        local_bound, star = _stmt_bound_names(node.body)
        if star:
            return
        inner = bound | _arg_names(node.args) | local_bound | {node.name}
        for st in node.body:
            _collect_unbound(st, inner, missing)
        return
    if isinstance(node, ast.ClassDef):
        for d in node.decorator_list:
            _collect_unbound(d, bound, missing)
        for b in node.bases:
            _collect_unbound(b, bound, missing)
        for kw in node.keywords:
            _collect_unbound(kw.value, bound, missing)
        cls_bound, star = _stmt_bound_names(node.body)
        if star:
            return
        inner = bound | cls_bound | {node.name}
        for st in node.body:
            _collect_unbound(st, inner, missing)
        return
    if isinstance(node, ast.Lambda):
        for d in list(node.args.defaults) + [x for x in node.args.kw_defaults if x is not None]:
            _collect_unbound(d, bound, missing)
        _collect_unbound(node.body, bound | _arg_names(node.args), missing)
        return
    if isinstance(node, (ast.ListComp, ast.SetComp, ast.GeneratorExp, ast.DictComp)):
        inner = set(bound)
        for gen in node.generators:
            _collect_unbound(gen.iter, inner, missing)
            inner.update(_store_names(gen.target))
            for cond in gen.ifs:
                _collect_unbound(cond, inner, missing)
        if isinstance(node, ast.DictComp):
            _collect_unbound(node.key, inner, missing)
            _collect_unbound(node.value, inner, missing)
        else:
            _collect_unbound(node.elt, inner, missing)
        return
    for child in ast.iter_child_nodes(node):
        _collect_unbound(child, bound, missing)


def missing_typing_names(src: str) -> List[str]:
    """Return sorted allowlisted typing symbols referenced in src without a binding."""
    try:
        tree = ast.parse(src)
    except SyntaxError:
        return []
    mod_bound, typing_star = _stmt_bound_names(tree.body)
    if typing_star:
        return []
    missing: Set[str] = set()
    for st in tree.body:
        _collect_unbound(st, mod_bound, missing)
    return sorted(missing)


def _insertion_index(tree: ast.Module, lines: List[str]) -> int:
    """0-based line index after module docstring and any `from __future__ import ...`."""
    idx = 0
    body = tree.body
    if (body and isinstance(body[0], ast.Expr)
            and isinstance(body[0].value, ast.Constant)
            and isinstance(body[0].value.value, str)):
        idx = int(getattr(body[0], "end_lineno", body[0].lineno) or 0)
        body = body[1:]
    for st in body:
        if isinstance(st, ast.ImportFrom) and st.module == "__future__" and st.level == 0:
            idx = max(idx, int(getattr(st, "end_lineno", st.lineno) or 0))
        else:
            break
    if idx == 0:
        while idx < len(lines) and (lines[idx].startswith("#") or not lines[idx].strip()):
            idx += 1
    return idx


def _find_typing_import(tree: ast.Module) -> Optional[ast.ImportFrom]:
    for st in tree.body:
        if isinstance(st, ast.ImportFrom) and st.module == "typing" and st.level == 0:
            if not any(a.name == "*" for a in st.names):
                return st
    return None


def ensure_typing_imports(src: str) -> Tuple[str, List[str]]:
    """Inject missing allowlisted typing imports into src. Returns (new_src, added_names)."""
    missing = missing_typing_names(src)
    if not missing:
        return src, []
    try:
        tree = ast.parse(src)
    except SyntaxError:
        return src, []
    lines = src.splitlines(keepends=True)
    nl = "\r\n" if "\r\n" in src else "\n"
    existing = _find_typing_import(tree)
    if existing is not None and existing.lineno and getattr(existing, "end_lineno", None):
        start = existing.lineno - 1
        end = int(existing.end_lineno)
        items: List[Tuple[str, Optional[str]]] = [(a.name, a.asname) for a in existing.names]
        present = {a.asname or a.name for a in existing.names}
        for m in missing:
            if m not in present:
                items.append((m, None))
        items.sort(key=lambda pair: (pair[0].lower(), pair[0]))
        formatted = [f"{n} as {a}" if a else n for n, a in items]
        one_line = f"from typing import {', '.join(formatted)}{nl}"
        if (end - start) == 1 and len(one_line) <= 115:
            replacement = [one_line]
        else:
            replacement = [f"from typing import ({nl}"] + [f"    {f},{nl}" for f in formatted] + [f"){nl}"]
        new_src = "".join(lines[:start] + replacement + lines[end:])
    else:
        ins = _insertion_index(tree, lines)
        stmt = f"from typing import {', '.join(missing)}{nl}"
        new_src = "".join(lines[:ins] + [stmt] + lines[ins:])
    try:
        ast.parse(new_src)
    except SyntaxError:
        return src, []
    if missing_typing_names(new_src):
        return src, []
    return new_src, missing


def apply_to_files(croot: Path, rels: List[str]) -> Dict[str, List[str]]:
    """Apply ensure_typing_imports to each relative path under croot when enabled."""
    if not enabled():
        return {}
    added_map: Dict[str, List[str]] = {}
    croot = Path(croot)
    for rel in rels:
        if not rel or not str(rel).endswith(".py"):
            continue
        p = croot / rel
        if not p.is_file():
            continue
        try:
            src = p.read_text(encoding="utf-8", errors="ignore")
        except OSError:
            continue
        new_src, added = ensure_typing_imports(src)
        if added and new_src != src:
            try:
                p.write_text(new_src, encoding="utf-8")
                added_map[rel] = added
            except OSError:
                continue
    return added_map
