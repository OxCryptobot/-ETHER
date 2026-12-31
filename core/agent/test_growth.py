"""Batch 21: test-growth goals (route "test_growth", goal kind "grow_test").

The model writes ONE new pytest file for an under-tested repo function. Nothing in the repo's code changes; the
suite grows. The new test has its own honest gate (check()), every point machine-checked:

1. non-trivial (static): the file parses, imports the target from its module and calls it, has at least one
   assert whose test is not a constant, and has no "assert True", skip / xfail, bare or broad except, mock of
   the target, subprocess / network / os.system, or writes outside tmp_path.
2. new file only: tests/grown/test_grown_<module>_<function>.py, which must not exist yet.
3. stable: passes ETHER_GROW_RUNS (3) times on the unchanged code, every node "pass", none skipped.
4. mutation check: deliberate mutants of the target function (comparison / arithmetic / boolean / constant /
   return flips, mutants()) are written into the scratch tree one at a time; the new test must fail on at least
   ETHER_GROW_MIN_KILL (0.5) of them, and on at least one. Measured: a test that only checks the result's type
   kills 1 of 6 mutants (the "return None" one) and is rejected; a test with real expected values kills 6 of 6.
   The original file is always restored.
5. no regressions: the target's existing test files run together with the new file; every node that passed
   without it still passes.

Kept only if all five hold; then the file is promoted into the live checkout as one host commit (journaled). Rate
caps: ETHER_GROW_MAX_OPEN open goals, ETHER_GROW_MAX_NEW per supply run. Dedupe: a function referenced by any
test file is not a candidate (a kept grown test removes its function from the pool). Own route and bandit table
(outcome.real_kind), so its reward never mixes with fix_test / lint. ETHER_TEST_GROWTH=0 (code default) = off.
"""
from __future__ import annotations

import ast
import json
import os
import re
import subprocess
import sys
import time
from pathlib import Path
from typing import Any, Dict, List, Optional, Set, Tuple

GROWN_DIR = "tests/grown"
IO_TOKENS = ("open(", "subprocess", "os.system", "requests", "urllib", "socket", "write_text", "write_bytes",
             "unlink", "rmtree", "sleep(", "Popen", "input(", "os.environ", "getenv", "datetime.now", "time.time",
             "random", "uuid", "mkdir", "shutil", "Path(", "glob", "json.load", "read_text", "threading", "asyncio")
BAD_TEST = (re.compile(r"\bassert\s+(True|1|not\s+False)\s*(,|#|$)", re.M),
            re.compile(r"pytest\.(skip|xfail|importorskip)"),
            re.compile(r"mark\.(skip|xfail)"), re.compile(r"except\s*:"),
            re.compile(r"except\s+\(?\s*(Exception|BaseException)"),
            re.compile(r"\b(subprocess|os\.system|socket|requests|urllib)\b"), re.compile(r"monkeypatch\.setattr"),
            re.compile(r"\bmock\b|\bMagicMock\b|\bpatch\("))


def enabled() -> bool:
    return os.getenv("ETHER_TEST_GROWTH", "0").strip().lower() not in ("0", "off", "false", "no", "")


def _i(name: str, default: int) -> int:
    try:
        return int(os.getenv(name, str(default)))
    except ValueError:
        return default


def runs() -> int:
    return max(1, _i("ETHER_GROW_RUNS", 3))


def max_mutants() -> int:
    return max(1, _i("ETHER_GROW_MUTANTS", 6))


def max_open() -> int:
    return max(0, _i("ETHER_GROW_MAX_OPEN", 3))


def max_new() -> int:
    return max(0, _i("ETHER_GROW_MAX_NEW", 2))


def min_kill() -> float:
    try:
        return min(1.0, max(0.0, float(os.getenv("ETHER_GROW_MIN_KILL", "0.5"))))
    except ValueError:
        return 0.5


def need_kills(n: int) -> int:
    import math

    return max(1, math.ceil(min_kill() * n)) if n else 1


def all_mutants() -> bool:
    return os.getenv("ETHER_GROW_ALL_MUTANTS", "0").strip().lower() in ("1", "on", "true", "yes")


def context_on() -> bool:
    """Batch 24 (ETHER_GROW_CONTEXT, code default off, host on): include module-level constants and helpers
    referenced by the target function in the test_growth prompt, and skip candidates calling side-effect helpers."""
    return os.getenv("ETHER_GROW_CONTEXT", "0").strip().lower() in ("1", "on", "true", "yes")


def retry_on() -> bool:
    """Batch 24 (ETHER_GROW_RETRY, code default off, host on): one repair retry when a generated test fails
    at the static or stable stage (27/31 live failures), feeding back the exact pytest failure tail. Honest gate
    unchanged (3x stability + >=50% mutant kill + 0 regressions)."""
    return os.getenv("ETHER_GROW_RETRY", "0").strip().lower() in ("1", "on", "true", "yes")


def mutant_fix_on() -> bool:
    """Batch 28 (ETHER_GROW_MUTANT_FIX, code default off, host on): require >=2 compiled mutants per
    candidate, allocate fair per-symbol referenced_context budgets so multi-constant functions are not
    truncated before later symbols, prioritize self-contained targets, and record target_mutants early."""
    return os.getenv("ETHER_GROW_MUTANT_FIX", "0").strip().lower() in ("1", "on", "true", "yes")


SIDE_EFFECT_CALLS = ("chat_post(", "subprocess.", "urllib.", "requests.", "socket.", "sqlite3.", "shutil.")


# ---------------------------------------------------------------- candidates

def _test_words(root: Path) -> Set[str]:
    words: Set[str] = set()
    for p in (Path(root) / "tests").rglob("*.py"):
        try:
            words |= set(re.findall(r"[A-Za-z_][A-Za-z0-9_]*", p.read_text(encoding="utf-8", errors="ignore")))
        except OSError:
            continue
    return words


def _module(rel: str) -> str:
    return rel[:-3].replace("/", ".")


def test_path(rel: str, name: str) -> str:
    return f"{GROWN_DIR}/test_grown_{Path(rel).stem}_{name}.py"


def _eligible(fn: ast.FunctionDef, seg: str) -> bool:
    a = fn.args
    if fn.name.startswith("_") or fn.decorator_list or a.vararg or a.kwarg or a.posonlyargs:
        return False
    required = len(a.args) - len(a.defaults) + sum(1 for d in a.kw_defaults if d is None)
    if not (1 <= required <= 4):
        return False
    n = (fn.end_lineno or fn.lineno) - fn.lineno + 1
    if not (3 <= n <= 60) or any(t in seg for t in IO_TOKENS):
        return False
    if context_on() and any(t in seg for t in SIDE_EFFECT_CALLS):
        return False
    if not any(isinstance(x, ast.Return) and x.value is not None for x in ast.walk(fn)):
        return False
    return any(isinstance(x, (ast.Compare, ast.BinOp, ast.BoolOp, ast.If, ast.IfExp)) for x in ast.walk(fn))


def candidates(root: Path, limit: int = 0, dirs: Tuple[str, ...] = ("core",)) -> List[Dict[str, Any]]:
    """Under-tested pure-ish functions: top level, public, 1-4 required args, 3-60 lines, a returned value and
    some logic, no I/O tokens, and the name appears in no test file. Each has at least one mutant site."""
    from core.agent.goal_quality import protected

    root = Path(root)
    words = _test_words(root)
    out: List[Dict[str, Any]] = []
    for d in dirs:
        for p in sorted((root / d).rglob("*.py")):
            rel = p.relative_to(root).as_posix()
            if protected(rel) or p.name.startswith("_") or "/tests/" in rel:
                continue
            try:
                src = p.read_text(encoding="utf-8")
                tree = ast.parse(src)
            except (OSError, SyntaxError, ValueError):
                continue
            for fn in tree.body:
                if not isinstance(fn, ast.FunctionDef) or fn.name in words:
                    continue
                seg = ast.get_source_segment(src, fn) or ""
                if not _eligible(fn, seg):
                    continue
                n_mut = len(_sites(fn))
                if n_mut == 0:
                    continue
                compiled_n = n_mut
                ctx_truncated = False
                if mutant_fix_on():
                    compiled_n = len(mutants(src, fn.name))
                    if compiled_n < 2:
                        continue
                    ctx_s = referenced_context(src, tree, fn)
                    ctx_truncated = "# ... truncated" in ctx_s
                row = {"id": f"grow_{Path(rel).stem}_{fn.name}"[:80], "kind": "grow_test", "via": "test_growth",
                       "file": rel, "symbol": fn.name, "test_file": test_path(rel, fn.name),
                       "mutant_sites": n_mut, "lines": (fn.end_lineno or fn.lineno) - fn.lineno + 1,
                       "error_kind": "TestGrowth", "error": f"no test references {_module(rel)}.{fn.name}"}
                if mutant_fix_on():
                    row["compiled_mutants"] = compiled_n
                    row["_ctx_trunc"] = ctx_truncated
                out.append(row)
    if mutant_fix_on():
        out.sort(key=lambda g: (1 if g.get("_ctx_trunc") else 0, g["lines"], -int(g.get("compiled_mutants") or 0), g["id"]))
        for g in out:
            g.pop("_ctx_trunc", None)
    else:
        out.sort(key=lambda g: (g["lines"], g["id"]))
    return out[:limit] if limit else out


# ---------------------------------------------------------------- mutants

_CMP = {ast.Lt: ast.GtE, ast.GtE: ast.Lt, ast.Gt: ast.LtE, ast.LtE: ast.Gt, ast.Eq: ast.NotEq, ast.NotEq: ast.Eq,
        ast.In: ast.NotIn, ast.NotIn: ast.In, ast.Is: ast.IsNot, ast.IsNot: ast.Is}
_BIN = {ast.Add: ast.Sub, ast.Sub: ast.Add, ast.Mult: ast.Add, ast.Div: ast.Mult, ast.FloorDiv: ast.Mult,
        ast.Mod: ast.FloorDiv}


def _sites(fn: ast.AST) -> List[Tuple[int, str]]:
    """(walk index, operator) of every mutable spot inside the function, in a fixed order."""
    out: List[Tuple[int, str]] = []
    for i, node in enumerate(ast.walk(fn)):
        if isinstance(node, ast.Compare) and type(node.ops[0]) in _CMP:
            out.append((i, "cmp"))
        elif isinstance(node, ast.BinOp) and type(node.op) in _BIN and not (
                isinstance(node.op, ast.Mod) and isinstance(node.left, (ast.Constant, ast.JoinedStr))):
            out.append((i, "bin"))
        elif isinstance(node, ast.BoolOp):
            out.append((i, "bool"))
        elif isinstance(node, ast.UnaryOp) and isinstance(node.op, ast.Not):
            out.append((i, "not"))
        elif isinstance(node, ast.Constant) and type(node.value) in (int, bool):
            out.append((i, "const"))
        elif isinstance(node, ast.Return) and node.value is not None and not (
                isinstance(node.value, ast.Constant) and node.value.value is None):
            out.append((i, "ret"))
    return out


def _mutate(fn: ast.FunctionDef, idx: int, op: str) -> Optional[ast.FunctionDef]:
    import copy

    new = copy.deepcopy(fn)
    nodes = list(ast.walk(new))
    node = nodes[idx]
    if op == "cmp":
        node.ops = [_CMP[type(node.ops[0])]()] + node.ops[1:]
    elif op == "bin":
        node.op = _BIN[type(node.op)]()
    elif op == "bool":
        node.op = ast.Or() if isinstance(node.op, ast.And) else ast.And()
    elif op == "not":
        for parent in nodes:
            for field, value in ast.iter_fields(parent):
                if value is node:
                    setattr(parent, field, node.operand)
                    return new
                if isinstance(value, list) and any(v is node for v in value):
                    setattr(parent, field, [node.operand if v is node else v for v in value])
                    return new
        return None
    elif op == "const":
        node.value = (not node.value) if isinstance(node.value, bool) else node.value + 1
    elif op == "ret":
        node.value = ast.Constant(value=None)
    return new


def mutants(src: str, symbol: str, k: Optional[int] = None) -> List[Dict[str, str]]:
    """Up to k compiled mutants of top-level function symbol: [{"op", "line", "text" (the whole file)}],
    sites spread evenly over the function."""
    k = max_mutants() if k is None else k
    tree = ast.parse(src)
    fn = next((n for n in tree.body if isinstance(n, ast.FunctionDef) and n.name == symbol), None)
    if fn is None:
        return []
    sites = _sites(fn)
    if len(sites) > k:
        step = len(sites) / k
        sites = [sites[int(j * step)] for j in range(k)]
    lines = src.splitlines(keepends=True)
    start = min((d.lineno for d in fn.decorator_list), default=fn.lineno) - 1
    head, tail = "".join(lines[:start]), "".join(lines[fn.end_lineno:])
    out: List[Dict[str, str]] = []
    original = ast.unparse(fn)
    walk = list(ast.walk(fn))
    for idx, op in sites:
        m = _mutate(fn, idx, op)
        if m is None:
            continue
        body = ast.unparse(ast.fix_missing_locations(m))
        if body == original:
            continue
        text = head + body + "\n" + tail
        try:
            compile(text, "<mutant>", "exec")
        except SyntaxError:
            continue
        out.append({"op": op, "line": str(getattr(walk[idx], "lineno", fn.lineno)), "text": text})
    return out


# ---------------------------------------------------------------- the gate

def static_check(test_src: str, goal: Dict[str, Any]) -> str:
    """'' when the test is non-trivial, else the reason."""
    try:
        tree = ast.parse(test_src)
    except SyntaxError:
        return "syntax"
    for pat in BAD_TEST:
        if pat.search(test_src):
            return "forbidden: " + pat.pattern[:30]
    if re.search(r"open\([^)]*['\"][wa]", test_src) and "tmp_path" not in test_src:
        return "forbidden: writes a file outside tmp_path"
    mod, name = _module(goal["file"]), goal["symbol"]
    imported = False
    for n in ast.walk(tree):
        if isinstance(n, ast.ImportFrom) and n.module == mod and any(a.name == name for a in n.names):
            imported = True
        if isinstance(n, ast.Import) and any(a.name == mod for a in n.names):
            imported = True
    if not imported:
        return f"does not import {name} from {mod}"
    calls = [n for n in ast.walk(tree) if isinstance(n, ast.Call) and (
        (isinstance(n.func, ast.Name) and n.func.id == name)
        or (isinstance(n.func, ast.Attribute) and n.func.attr == name))]
    if not calls:
        return f"never calls {name}"
    tests = [n for n in tree.body if isinstance(n, ast.FunctionDef) and n.name.startswith("test")]
    if not tests:
        return "no test function"
    asserts = [n for n in ast.walk(tree) if isinstance(n, ast.Assert) and not isinstance(n.test, ast.Constant)]
    raises = [n for n in ast.walk(tree) if isinstance(n, ast.With) and "raises" in ast.unparse(n.items[0].context_expr)]
    if not asserts and not raises:
        return "no real assert"
    return ""


def extract_test(reply: str) -> str:
    text = reply or ""
    fence = chr(96) * 3
    if fence in text:
        parts = text.split(fence)
        blocks = [p.split("\n", 1)[1] if "\n" in p else "" for p in parts[1::2]]
        text = max(blocks, key=len) if blocks else text
    lines = text.splitlines()
    start = next((i for i, ln in enumerate(lines) if ln.startswith(("import ", "from ", "def test", "@"))), 0)
    return "\n".join(lines[start:]).strip() + "\n"


def _passed(res: Dict[str, Any]) -> Tuple[bool, int]:
    st = res.get("status") or {}
    return bool(st) and all(v == "pass" for v in st.values()) and not res.get("timeout"), len(st)


def check(croot: Path, goal: Dict[str, Any], test_src: str, live_root: Optional[Path] = None) -> Dict[str, Any]:
    """The test-growth gate (module doc, points 1-5). Runs in croot (scratch tree); restores the target file."""
    from core.agent import goal_source as gs

    croot = Path(croot)
    t0 = time.monotonic()
    v: Dict[str, Any] = {"ok": False, "runs": 0, "mutants": 0, "killed": 0, "regressions": 0, "stage": "static"}
    why = static_check(test_src, goal)
    if why:
        v["why"] = why
        return v
    rel = goal["test_file"]
    if not rel.startswith(GROWN_DIR + "/") or any((Path(r) / rel).exists() for r in {croot, live_root or croot}):
        v["why"] = "test file exists or outside tests/grown"
        return v
    path = croot / rel
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(test_src, encoding="utf-8")
    if mutant_fix_on():
        try:
            _orig_t = (croot / goal["file"]).read_text(encoding="utf-8")
            v["target_mutants"] = len(mutants(_orig_t, goal["symbol"]))
        except Exception:
            v["target_mutants"] = 0
    v["stage"] = "stable"
    n_nodes = 0
    for _ in range(runs()):
        res = gs.run_pytest(croot, [rel], timeout=gs.gate_timeout(croot, 1))
        ok, n_nodes = _passed(res)
        if not ok:
            v["why"] = "not stable on unchanged code" if v["runs"] else "fails on unchanged code"
            v["tail"] = str(next(iter((res.get("fail") or {}).values()), ""))[-300:]
            path.unlink(missing_ok=True)
            return v
        v["runs"] += 1
    v["nodes"] = n_nodes
    v["stage"] = "mutation"
    target = croot / goal["file"]
    original = target.read_text(encoding="utf-8")
    muts = mutants(original, goal["symbol"])
    v["mutants"] = len(muts)
    need = need_kills(len(muts))
    v["need"] = need
    try:
        for j, m in enumerate(muts):
            if not all_mutants() and (v["killed"] >= need or v["killed"] + len(muts) - j < need):
                break  # decided either way
            target.write_text(m["text"], encoding="utf-8")
            res = gs.run_pytest(croot, [rel], timeout=gs.gate_timeout(croot, 1))
            if res.get("timeout") and not res.get("status"):
                continue  # infra / endless mutant: neither a kill nor a survivor
            if not _passed(res)[0]:
                v["killed"] += 1
                v.setdefault("kills", []).append(m["op"] + "@" + m["line"])
    finally:
        target.write_text(original, encoding="utf-8")
    if target.read_text(encoding="utf-8") != original:
        v["why"] = "target not restored"
        return v
    if v["killed"] < need:
        v["why"] = f"kills {v['killed']} of {len(muts)} mutants (needs {need})"
        path.unlink(missing_ok=True)
        return v
    v["stage"] = "regression"
    others = [t for t in gs.affected_tests(croot, goal["file"], limit=4) if t != rel]
    if others:
        before = gs.run_pytest(croot, others, timeout=gs.gate_timeout(croot, len(others), files=others))
        after = gs.run_pytest(croot, [rel] + others,
                              timeout=gs.gate_timeout(croot, len(others) + 1, files=[rel] + others))
        if not before.get("status") or not after.get("status"):
            v["why"] = "regression check infra"
            path.unlink(missing_ok=True)
            return v
        regs = gs.regressions(before["status"], after["status"])
        v["regressions"] = len(regs)
        if regs:
            v["why"] = "regression: " + ", ".join(regs[:3])
            path.unlink(missing_ok=True)
            return v
    v.update({"ok": True, "stage": "kept", "secs": round(time.monotonic() - t0, 2)})
    return v


# ---------------------------------------------------------------- prompt + attempt

def referenced_context(src: str, tree: ast.Module, fn: ast.FunctionDef, max_chars: Optional[int] = None) -> str:
    """Top-level constants and helper functions from the same module that fn references, capped to max_chars."""
    cap = _i("ETHER_GROW_CONTEXT_CHARS", 1200) if max_chars is None else max(0, int(max_chars))
    if cap <= 0:
        return ""
    params = {a.arg for a in (fn.args.args + fn.args.kwonlyargs + fn.args.posonlyargs)}
    if fn.args.vararg:
        params.add(fn.args.vararg.arg)
    if fn.args.kwarg:
        params.add(fn.args.kwarg.arg)
    used = {n.id for n in ast.walk(fn) if isinstance(n, ast.Name) and isinstance(n.ctx, ast.Load)
            and n.id not in params and n.id != fn.name}
    if not used:
        return ""
    segs: List[str] = []
    for node in tree.body:
        if node is fn:
            continue
        names: Set[str] = set()
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
            names.add(node.name)
        elif isinstance(node, ast.Assign):
            for t in node.targets:
                if isinstance(t, ast.Name):
                    names.add(t.id)
        elif isinstance(node, ast.AnnAssign) and isinstance(node.target, ast.Name):
            names.add(node.target.id)
        if not (names & used):
            continue
        seg = ast.get_source_segment(src, node) or ""
        if seg:
            segs.append(seg)
    if not segs:
        return ""
    if mutant_fix_on() and len(segs) > 1 and sum(len(s) + 2 for s in segs) > cap:
        per = max(120, (cap - 2 * len(segs)) // len(segs))
        chunks: List[str] = []
        total = 0
        for seg in segs:
            rem = cap - total
            if rem <= 60:
                break
            lim = min(per, rem)
            if len(seg) > lim:
                chunks.append(seg[: max(40, lim - 16)].rstrip() + "\n# ... truncated")
                total += len(chunks[-1]) + 2
            else:
                chunks.append(seg)
                total += len(seg) + 2
        return "\n\n".join(chunks)
    chunks = []
    total = 0
    for seg in segs:
        if total + len(seg) > cap:
            rem = cap - total
            if rem > 80:
                chunks.append(seg[:rem].rstrip() + "\n# ... truncated")
            break
        chunks.append(seg)
        total += len(seg) + 1
    return "\n\n".join(chunks)


def oracle_v2_on() -> bool:
    """Batch 30: branch-covering AST + module-constant oracle synthesis & distinct-output selection."""
    return os.getenv("ETHER_GROW_ORACLE_V2", "0").strip().lower() in ("1", "on", "true", "yes")


def oracle_probe_on() -> bool:
    """Batch 29 (ETHER_GROW_ORACLE_PROBE, code default off, host on): run a safe, read-only, isolated
    1-shot subprocess probe on pure test_growth candidates to inject verified runtime examples."""
    return os.getenv("ETHER_GROW_ORACLE_PROBE", "0").strip().lower() in ("1", "on", "true", "yes")


def oracle_max_chars() -> int:
    return max(0, _i("ETHER_GROW_ORACLE_CHARS", 320))


_UNSAFE_CALLS = frozenset({
    "open", "exec", "eval", "compile", "__import__", "input", "breakpoint", "exit", "quit",
})
_UNSAFE_MODS = frozenset({
    "subprocess", "shutil", "socket", "urllib", "requests", "http", "ftplib", "smtplib",
    "sqlite3", "webbrowser", "ctypes", "multiprocessing", "threading", "asyncio",
})
_UNSAFE_OS_ATTRS = frozenset({
    "system", "popen", "remove", "unlink", "rmdir", "makedirs", "mkdir", "rename", "replace",
    "chmod", "chown", "kill", "fork", "spawn", "execv", "execl", "putenv", "unsetenv",
})
_UNSAFE_ATTRS = frozenset({
    "write_text", "write_bytes", "unlink", "rmdir", "mkdir", "makedirs", "rmtree", "copytree",
    "touch", "symlink_to", "hardlink_to", "Popen", "check_call", "check_output", "urlopen",
    "sleep", "kill", "terminate", "system", "popen",
})
_UNSAFE_PARAMS = frozenset({"root", "croot", "conn", "sock", "client", "session", "db"})


def _is_safe_to_probe(fn: ast.AST) -> bool:
    """True only when fn is a synchronous pure/read-only function safe for 1-shot oracle probing."""
    if not isinstance(fn, ast.FunctionDef):
        return False
    all_args = list(fn.args.posonlyargs) + list(fn.args.args) + list(fn.args.kwonlyargs)
    if any(a.arg in _UNSAFE_PARAMS for a in all_args):
        return False
    for node in ast.walk(fn):
        if isinstance(node, (ast.Yield, ast.YieldFrom, ast.Global, ast.Nonlocal, ast.AsyncFunctionDef)):
            return False
        if isinstance(node, ast.Call):
            f = node.func
            if isinstance(f, ast.Name) and f.id in _UNSAFE_CALLS:
                return False
            if isinstance(f, ast.Attribute):
                if f.attr in _UNSAFE_ATTRS:
                    return False
                if isinstance(f.value, ast.Name):
                    if f.value.id in _UNSAFE_MODS:
                        return False
                    if f.value.id == "os" and f.attr in _UNSAFE_OS_ATTRS:
                        return False
    return True


def _mine_module_constants(fn: ast.FunctionDef, tree: Optional[ast.Module]) -> Tuple[List[str], List[int], List[List[str]]]:
    """Safely mine literal string/int keys from module-level constants referenced by fn."""
    if tree is None:
        return [], [], []
    referenced: set[str] = {
        n.id for n in ast.walk(fn) if isinstance(n, ast.Name) and isinstance(n.ctx, ast.Load)
    }
    if not referenced:
        return [], [], []
    str_vals: List[str] = []
    int_vals: List[int] = []
    key_groups: List[List[str]] = []
    for st in tree.body:
        name = ""
        val_node: Optional[ast.AST] = None
        if isinstance(st, ast.Assign) and len(st.targets) == 1 and isinstance(st.targets[0], ast.Name):
            name, val_node = st.targets[0].id, st.value
        elif isinstance(st, ast.AnnAssign) and isinstance(st.target, ast.Name) and st.value is not None:
            name, val_node = st.target.id, st.value
        if not name or name not in referenced or val_node is None:
            continue
        try:
            lit = ast.literal_eval(val_node)
        except Exception:
            continue
        if isinstance(lit, dict):
            group: List[str] = []
            for k in list(lit.keys())[:8]:
                if isinstance(k, str) and 0 < len(k) <= 32:
                    str_vals.append(k)
                    group.append(k)
                elif isinstance(k, int) and not isinstance(k, bool) and -10000 <= k <= 10000:
                    int_vals.append(k)
            if group:
                key_groups.append(group)
        elif isinstance(lit, (list, tuple, set, frozenset)):
            group = []
            for item in list(lit)[:8]:
                if isinstance(item, str) and 0 < len(item) <= 32:
                    str_vals.append(item)
                    group.append(item)
                elif isinstance(item, int) and not isinstance(item, bool) and -10000 <= item <= 10000:
                    int_vals.append(item)
            if group:
                key_groups.append(group)
    return list(dict.fromkeys(str_vals)), list(dict.fromkeys(int_vals)), key_groups


def _synthesize_inputs(fn: ast.FunctionDef, limit: int = 6, tree: Optional[ast.Module] = None,
                       v2: bool = False) -> List[List[Any]]:
    """Synthesize up to limit JSON-serializable positional argument lists from fn's AST and annotations."""
    pos_args = list(fn.args.posonlyargs) + list(fn.args.args)
    n_pos = len(pos_args)
    n_req = n_pos - len(fn.args.defaults)
    if n_pos == 0:
        return [[]]
    if n_req > 4:
        return []
    use_n = min(n_pos, max(1, n_req))

    dict_keys: List[str] = []
    str_lits: List[str] = []
    int_lits: List[int] = []
    float_lits: List[float] = []
    delims: List[str] = []
    for n in ast.walk(fn):
        if isinstance(n, ast.Call) and isinstance(n.func, ast.Attribute):
            attr = n.func.attr
            if attr == "get" and n.args and isinstance(n.args[0], ast.Constant) and isinstance(n.args[0].value, str):
                dict_keys.append(n.args[0].value)
            elif v2 and attr in ("startswith", "endswith") and n.args:
                a0 = n.args[0]
                if isinstance(a0, ast.Constant) and isinstance(a0.value, str) and len(a0.value) <= 24:
                    str_lits.append(a0.value)
                    str_lits.append(a0.value + "x")
                elif isinstance(a0, (ast.Tuple, ast.List)):
                    for el in a0.elts[:4]:
                        if isinstance(el, ast.Constant) and isinstance(el.value, str) and len(el.value) <= 24:
                            str_lits.append(el.value)
            elif v2 and attr in ("partition", "split", "rsplit") and n.args:
                a0 = n.args[0]
                if isinstance(a0, ast.Constant) and isinstance(a0.value, str) and 1 <= len(a0.value) <= 3:
                    delims.append(a0.value)
        elif isinstance(n, ast.Subscript) and isinstance(n.slice, ast.Constant) and isinstance(n.slice.value, str):
            dict_keys.append(n.slice.value)
        elif isinstance(n, ast.Compare):
            for c in [n.left] + list(n.comparators):
                if isinstance(c, ast.Constant):
                    if isinstance(c.value, str) and len(c.value) <= 24:
                        str_lits.append(c.value)
                    elif isinstance(c.value, int) and not isinstance(c.value, bool) and -10000 <= c.value <= 10000:
                        int_lits.append(c.value)
                    elif v2 and isinstance(c.value, float) and -10000.0 <= c.value <= 10000.0:
                        float_lits.append(c.value)
                elif v2 and isinstance(c, (ast.Tuple, ast.List, ast.Set)):
                    for el in c.elts[:6]:
                        if isinstance(el, ast.Constant):
                            if isinstance(el.value, str) and len(el.value) <= 24:
                                str_lits.append(el.value)
                            elif isinstance(el.value, int) and not isinstance(el.value, bool) and -10000 <= el.value <= 10000:
                                int_lits.append(el.value)

    mod_strs: List[str] = []
    mod_ints: List[int] = []
    key_groups: List[List[str]] = []
    composite_strs: List[str] = []
    if v2:
        mod_strs, mod_ints, key_groups = _mine_module_constants(fn, tree)
        if "|" in delims:
            if len(key_groups) >= 2:
                for k1 in key_groups[0][:2]:
                    for k2 in key_groups[1][:2]:
                        composite_strs.append(f"{k1}|{k2}")
                        composite_strs.append(f"{k2}|{k1}")
            elif key_groups:
                for k1 in key_groups[0][:3]:
                    composite_strs.append(f"{k1}|simple")
            elif str_lits:
                for k1 in list(dict.fromkeys(str_lits))[:3]:
                    composite_strs.append(f"{k1}|simple")
        elif delims and (mod_strs or str_lits):
            d0 = delims[0]
            pool = list(dict.fromkeys(mod_strs + str_lits))
            if len(pool) >= 2:
                composite_strs.append(f"{pool[0]}{d0}{pool[1]}")

    uniq_dict_keys = [k for k in dict.fromkeys(dict_keys) if k]
    sample_dict: Dict[str, Any] = {k: 1 for k in uniq_dict_keys}
    sample_dict_str: Dict[str, Any] = {k: "a" for k in uniq_dict_keys}
    sample_dict_zero: Dict[str, Any] = {k: 0 for k in uniq_dict_keys}

    int_bounds: List[int] = []
    if v2:
        for k in list(dict.fromkeys(int_lits + mod_ints))[:4]:
            for b in (k - 1, k, k + 1):
                if b not in int_bounds:
                    int_bounds.append(b)
    float_bounds: List[float] = []
    if v2:
        for k in list(dict.fromkeys(float_lits))[:3]:
            for b in (round(k - 0.5, 4), k, round(k + 0.5, 4)):
                if b not in float_bounds:
                    float_bounds.append(b)
    if v2:
        _inter: List[str] = []
        _pools = [list(dict.fromkeys(composite_strs)), list(dict.fromkeys(str_lits)), list(dict.fromkeys(mod_strs))]
        _ml = max((len(p) for p in _pools), default=0)
        for _idx in range(_ml):
            for _p in _pools:
                if _idx < len(_p):
                    _inter.append(_p[_idx])
        mined_strs = list(dict.fromkeys(_inter))
    else:
        mined_strs = list(dict.fromkeys(str_lits))

    def _cands_for(arg: ast.arg) -> List[Any]:
        ann = ast.unparse(arg.annotation).lower() if arg.annotation is not None else ""
        vals: List[Any] = []
        if "bool" in ann:
            vals.extend([True, False])
        elif "int" in ann:
            if v2 and int_bounds:
                vals.extend(int_bounds[:6] + [0, 1, -1])
            else:
                vals.extend([0, 1, -1] + int_lits[:2])
        elif "float" in ann:
            if v2 and float_bounds:
                vals.extend(float_bounds[:6] + [0.0, 1.0, -0.5])
            else:
                vals.extend([0.0, 1.0, -0.5])
        elif "dict" in ann or "mapping" in ann:
            if sample_dict:
                vals.append(sample_dict)
                vals.append(sample_dict_str)
                if v2:
                    vals.append(sample_dict_zero)
                    if len(uniq_dict_keys) >= 2:
                        vals.append({uniq_dict_keys[0]: 1})
            vals.append({})
        elif "list" in ann or "sequence" in ann or "iterable" in ann:
            if v2 and mined_strs:
                vals.extend([[], [mined_strs[0]], mined_strs[:2], [1, 2]])
            else:
                vals.extend([[], ["a"], [1, 2]])
        elif "str" in ann:
            if v2:
                vals.extend(mined_strs[:7] + ["", "a"])
            else:
                vals.extend([""] + mined_strs[:3] + ["a"])
        else:
            if sample_dict:
                vals.append(sample_dict)
                if v2:
                    vals.append(sample_dict_zero)
            if v2:
                vals.extend(mined_strs[:5])
                vals.extend(int_bounds[:4])
            else:
                vals.extend(mined_strs[:2])
            vals.extend([None, "", "a", 0, 1, {}, []])
        if "optional" in ann or "none" in ann:
            if v2:
                vals.append(None)
            else:
                vals.insert(0, None)
        out: List[Any] = []
        for v in vals:
            if v not in out:
                out.append(v)
        return out or [None, "", 0]

    per_arg = [_cands_for(pos_args[i]) for i in range(use_n)]
    combos: List[List[Any]] = []
    if use_n == 1:
        for v in per_arg[0][:limit]:
            combos.append([v])
        if v2 and n_pos >= 2 and len(combos) < limit:
            arg2_cands = _cands_for(pos_args[1])[:2]
            for v1 in per_arg[0][:2]:
                for v2_val in arg2_cands:
                    pair = [v1, v2_val]
                    if pair not in combos and len(combos) < limit:
                        combos.append(pair)
    else:
        max_len = max(len(c) for c in per_arg)
        for idx in range(min(limit, max_len)):
            row = [c[idx % len(c)] for c in per_arg]
            if row not in combos:
                combos.append(row)
        if v2 and len(combos) < limit:
            base = [c[0] for c in per_arg]
            for pos in range(use_n):
                for alt in per_arg[pos][1:4]:
                    row = list(base)
                    row[pos] = alt
                    if row not in combos and len(combos) < limit:
                        combos.append(row)
    return combos[:limit]


_ORACLE_SCRIPT = """
import importlib, json, sys
mod_name, sym_name, raw_inputs = sys.argv[1], sys.argv[2], sys.argv[3]
inputs = json.loads(raw_inputs)
mod = importlib.import_module(mod_name)
fn = getattr(mod, sym_name)
out = []
for args in inputs:
    a_repr = ", ".join(repr(a) for a in args)
    try:
        res = fn(*args)
        r_repr = repr(res)
        if " object at 0x" in r_repr or len(r_repr) > 80:
            continue
        out.append({"args": a_repr, "res": r_repr, "exc": False})
    except Exception as exc:
        out.append({"args": a_repr, "res": type(exc).__name__, "exc": True})
print(json.dumps(out))
"""


def probe_rows(croot: Path, goal: Dict[str, Any], timeout: float = 3.0) -> List[Dict[str, Any]]:
    """Run a pure test_growth target on synthesized inputs in one windowless subprocess (3 s cap).
    Returns [{"args", "res", "exc"}] observed on the current code, [] when the target is not safe to probe."""
    from core import winhide

    croot = Path(croot)
    if not goal.get("file") or not goal.get("symbol"):
        return []
    target = croot / str(goal["file"])
    if not target.is_file():
        return []
    try:
        src = target.read_text(encoding="utf-8", errors="ignore")
        tree = ast.parse(src)
    except (OSError, SyntaxError):
        return []
    sym = str(goal["symbol"])
    fn = next((n for n in tree.body if isinstance(n, ast.FunctionDef) and n.name == sym), None)
    if fn is None or not _is_safe_to_probe(fn):
        return []
    v2 = oracle_v2_on()
    inputs = _synthesize_inputs(fn, limit=10 if v2 else 6, tree=tree, v2=v2)
    if provenance_on():
        extra = [x for x in provenance_inputs(fn, tree) if x not in inputs]
        inputs = (extra + inputs)[:14]
    if not inputs:
        return []
    mod = _module(str(goal["file"]))
    env = dict(os.environ)
    env["PYTHONPATH"] = str(croot) + (os.pathsep + env["PYTHONPATH"] if env.get("PYTHONPATH") else "")
    kw: Dict[str, Any] = {
        "cwd": str(croot),
        "capture_output": True,
        "text": True,
        "timeout": timeout,
        "env": env,
    }
    if winhide.enabled():
        kw = winhide.hidden_kwargs(kw)
    try:
        proc = subprocess.run([sys.executable, "-c", _ORACLE_SCRIPT, mod, sym, json.dumps(inputs)], **kw)
    except Exception:
        return []
    if proc.returncode != 0 or not (proc.stdout or "").strip():
        return []
    try:
        rows = json.loads(proc.stdout.strip().splitlines()[-1])
    except Exception:
        return []
    return [r for r in rows if isinstance(r, dict)] if isinstance(rows, list) else []


def probe_oracle(croot: Path, goal: Dict[str, Any], max_chars: Optional[int] = None,
                 timeout: float = 3.0) -> str:
    """Safely probe a pure test_growth target in a single windowless subprocess and format <= max_chars."""
    cap = oracle_max_chars() if max_chars is None else max(0, int(max_chars))
    if cap < 80:
        return ""
    rows = probe_rows(croot, goal, timeout=timeout)
    if not rows:
        return ""
    sym = str(goal["symbol"])
    v2 = oracle_v2_on()
    ok_rows = [r for r in rows if isinstance(r, dict) and not r.get("exc")]
    exc_rows = [r for r in rows if isinstance(r, dict) and r.get("exc")]
    if v2:
        chosen = []
        seen_res: set[str] = set()
        for r in ok_rows:
            rv = str(r.get("res") or "")
            if rv not in seen_res and len(chosen) < 4:
                seen_res.add(rv)
                chosen.append(r)
        for r in ok_rows:
            if r not in chosen and len(chosen) < 4:
                chosen.append(r)
        if len(chosen) < 4 and exc_rows:
            chosen.append(exc_rows[0])
    else:
        chosen = (ok_rows[:4] + exc_rows[:1])[:4]
    if not chosen:
        return ""
    header = "Observed runtime examples (verified on current code):\n"
    out = header
    for r in chosen:
        if r.get("exc"):
            line = f"  {sym}({r['args']}) -> raises {r['res']}\n"
        else:
            line = f"  {sym}({r['args']}) == {r['res']}\n"
        if len(out) + len(line) > cap:
            break
        out += line
    return out if out != header else ""


# ---------------------------------------------------------------- batch 31: provenance probes + synthesis

def provenance_on() -> bool:
    """Batch 31 (ETHER_GROW_ORACLE_PROVENANCE, code default off, host on): follow each parameter through
    `a, _, b = param.partition("|")` / `param.split(d)` into the module dicts it indexes (`D.get(a)`, `D[a]`)
    and build composite probes in the right order, e.g. hinted_arms("<CONTEXT_HINTS key>|<SCOPE_HINTS key>")."""
    return os.getenv("ETHER_GROW_ORACLE_PROVENANCE", "0").strip().lower() in ("1", "on", "true", "yes")


def _module_dict_keys(tree: Optional[ast.Module]) -> Dict[str, List[Any]]:
    out: Dict[str, List[Any]] = {}
    if tree is None:
        return out
    consts: Dict[str, Any] = {}  # module-level NAME = "literal", so {PHASE_X: ...} keys resolve
    for n in tree.body:
        if isinstance(n, (ast.Assign, ast.AnnAssign)):
            t = n.targets[0] if isinstance(n, ast.Assign) and len(n.targets) == 1 else getattr(n, "target", None)
            if isinstance(t, ast.Name) and isinstance(n.value, ast.Constant) and isinstance(n.value.value, (str, int)):
                consts[t.id] = n.value.value
    for n in tree.body:
        tgt = None
        val = None
        if isinstance(n, ast.Assign) and len(n.targets) == 1 and isinstance(n.targets[0], ast.Name):
            tgt, val = n.targets[0].id, n.value
        elif isinstance(n, ast.AnnAssign) and isinstance(n.target, ast.Name) and n.value is not None:
            tgt, val = n.target.id, n.value
        if tgt and isinstance(val, ast.Dict):
            keys = [k.value if isinstance(k, ast.Constant) else consts[k.id] for k in val.keys
                    if (isinstance(k, ast.Constant) and isinstance(k.value, (str, int)))
                    or (isinstance(k, ast.Name) and k.id in consts)]
            if keys:
                out[tgt] = keys[:8]
    return out


def provenance_inputs(fn: ast.FunctionDef, tree: Optional[ast.Module], limit: int = 8) -> List[List[Any]]:
    """Composite string probes whose parts are real keys of the module dicts the parts are looked up in."""
    params = [a.arg for a in list(fn.args.posonlyargs) + list(fn.args.args)]
    n_req = len(params) - len(fn.args.defaults)
    if not params or n_req > 1:
        return []
    dict_keys = _module_dict_keys(tree)
    if not dict_keys:
        return []
    # name -> (param, delimiter, position)
    parts: Dict[str, Tuple[str, str, int]] = {}
    for n in ast.walk(fn):
        if not (isinstance(n, ast.Assign) and len(n.targets) == 1 and isinstance(n.targets[0], ast.Tuple)):
            continue
        call = n.value
        if isinstance(call, ast.Subscript):
            call = call.value
        if not (isinstance(call, ast.Call) and isinstance(call.func, ast.Attribute)
                and call.func.attr in ("partition", "rpartition", "split", "rsplit")
                and isinstance(call.func.value, ast.Name) and call.func.value.id in params
                and call.args and isinstance(call.args[0], ast.Constant) and isinstance(call.args[0].value, str)):
            continue
        delim = call.args[0].value
        step = 2 if call.func.attr in ("partition", "rpartition") else 1
        for i, el in enumerate(n.targets[0].elts):
            if isinstance(el, ast.Name) and el.id != "_":
                parts[el.id] = (call.func.value.id, delim, i // step if step == 2 else i)
    if not parts:
        return []
    # part name -> dict keys it indexes
    used: Dict[str, List[Any]] = {}
    for n in ast.walk(fn):
        dname, arg = None, None
        if isinstance(n, ast.Call) and isinstance(n.func, ast.Attribute) and n.func.attr == "get" \
                and isinstance(n.func.value, ast.Name) and n.args:
            dname, arg = n.func.value.id, n.args[0]
        elif isinstance(n, ast.Subscript) and isinstance(n.value, ast.Name):
            dname, arg = n.value.id, n.slice
        if dname in dict_keys and isinstance(arg, ast.Name) and arg.id in parts:
            used.setdefault(arg.id, [])
            used[arg.id] += [k for k in dict_keys[dname] if isinstance(k, str) and k not in used[arg.id]]
    if not used:
        return []
    by_param: Dict[Tuple[str, str], Dict[int, List[str]]] = {}
    for name, (param, delim, pos) in parts.items():
        keys = used.get(name) or []
        by_param.setdefault((param, delim), {})[pos] = keys
    out: List[List[Any]] = []
    for (param, delim), slots in by_param.items():
        width = max(slots) + 1
        pools = [(slots.get(i) or ["x"])[:3] for i in range(width)]
        combos: List[List[str]] = [[]]
        for pool in pools:
            combos = [c + [k] for c in combos for k in pool][:limit]
        for c in combos:
            out.append([delim.join(c)])
        # each part alone (other parts missing / unknown): both sides of every .get() default
        for i, pool in enumerate(pools):
            for k in pool[:2]:
                filler = ["zz"] * width
                filler[i] = k
                out.append([delim.join(filler)])
        if params.index(param) != 0:
            return []
    seen: List[List[Any]] = []
    for x in out:
        if x not in seen:
            seen.append(x)
    return seen[:limit]


def synth_on() -> bool:
    """Batch 31 (ETHER_GROW_ORACLE_SYNTH, code default off, host on): when the model's test fails the gate, ETHER
    writes a characterization test itself from the verified probe observations and puts it through the SAME gate
    (static, 3x stable, >= 50% mutant kill, 0 regressions). Replay: 6 of 8 live targets pass, model tests 0 of 24.
    Keeps are tagged grow_source="oracle_synth" so tool-written tests never inflate the model's learning rates."""
    return os.getenv("ETHER_GROW_ORACLE_SYNTH", "0").strip().lower() in ("1", "on", "true", "yes")


def synth_test(croot: Path, goal: Dict[str, Any], max_asserts: int = 8) -> str:
    """A pytest file asserting the observed results of the target on probe inputs ('' when nothing to pin)."""
    rows = probe_rows(croot, goal)
    sym = str(goal.get("symbol") or "")
    lines: List[str] = []
    seen_res: Set[str] = set()
    ordered = sorted((r for r in rows if not r.get("exc")), key=lambda r: str(r.get("res")) in seen_res)
    for r in ordered:
        args, res = str(r.get("args") or ""), str(r.get("res") or "")
        try:
            ast.literal_eval("(" + args + ",)" if args else "()")
            ast.literal_eval(res)
        except (ValueError, SyntaxError, TypeError, MemoryError, RecursionError):
            continue
        if res in ("nan", "inf", "-inf"):
            continue
        line = f"    assert {sym}({args}) == {res}"
        if line not in lines:
            lines.append(line)
            seen_res.add(res)
        if len(lines) >= max_asserts:
            break
    if len(seen_res) < 2:
        return ""  # one constant result pins nothing worth a test
    mod = _module(str(goal["file"]))
    return (f"from {mod} import {sym}\n\n\n"
            f"def test_{sym}_observed_behaviour():\n" + "\n".join(lines) + "\n")


def model_exemplars_on() -> bool:
    """Batch 32 (ETHER_GROW_MODEL_EXEMPLARS, code default off, host on): inject a compact grounded 1-shot
    verified test exemplar from tests/grown/ into prompt() and run a targeted surgical assertion-repair
    pass on 'stable' failures using exact pytest failure lines before falling back to oracle_synth."""
    return os.getenv("ETHER_GROW_MODEL_EXEMPLARS", "0").strip().lower() in ("1", "on", "true", "yes")


def select_exemplar(croot: Path, goal: Dict[str, Any], max_chars: int = 650) -> str:
    """Pick one compact, verified grown test file as a structural 1-shot template (never the target itself)."""
    if not model_exemplars_on():
        return ""
    croot = Path(croot)
    target_rel = str(goal.get("test_file") or "").replace("\\", "/")
    target_sym = str(goal.get("symbol") or "")
    grown_dir = croot / "tests" / "grown"
    if not grown_dir.is_dir():
        return ""
    best_score = -1
    best_text = ""
    for p in sorted(grown_dir.glob("test_grown_*.py")):
        rel = p.relative_to(croot).as_posix()
        if rel == target_rel or (target_sym and target_sym in p.name):
            continue
        try:
            txt = p.read_text(encoding="utf-8", errors="ignore").strip()
        except OSError:
            continue
        if not txt or len(txt) > max_chars or "def test_" not in txt or "assert " not in txt:
            continue
        if "import pytest" in txt and "monkeypatch" in txt:
            continue
        try:
            tree = ast.parse(txt)
        except SyntaxError:
            continue
        n_asserts = sum(1 for n in ast.walk(tree) if isinstance(n, ast.Assert))
        n_funcs = sum(1 for n in tree.body if isinstance(n, ast.FunctionDef) and n.name.startswith("test_"))
        if n_asserts < 2 or n_funcs < 1:
            continue
        # Prefer concise, multi-assertion characterization tests (~150-550 chars)
        score = min(n_asserts, 8) * 10 - abs(len(txt) - 320) // 40
        if score > best_score:
            best_score = score
            best_text = txt
    return best_text


def extract_pytest_failure(tail: str, max_chars: int = 420) -> str:
    """Extract the exact failing assertion / error lines from a pytest tail for surgical repair."""
    if not tail:
        return ""
    lines = [ln.rstrip() for ln in str(tail).splitlines()]
    picked: List[str] = []
    for ln in lines:
        s = ln.strip()
        if (s.startswith("E ") or s.startswith(">") or "AssertionError" in s
                or "NameError" in s or "ImportError" in s or "TypeError" in s
                or "AttributeError" in s or "FAILED " in s):
            picked.append(ln)
    if not picked:
        return str(tail)[-max_chars:].strip()
    out = "\n".join(picked[-10:])
    return out[-max_chars:]


def prompt(croot: Path, goal: Dict[str, Any], feedback: str = "") -> str:
    src = (Path(croot) / goal["file"]).read_text(encoding="utf-8")
    tree = ast.parse(src)
    fn = next(n for n in tree.body if isinstance(n, ast.FunctionDef) and n.name == goal["symbol"])
    seg = ast.get_source_segment(src, fn) or ""
    mod = _module(goal["file"])
    imp = "from " + mod + " import " + goal["symbol"]
    ctx_block = ""
    if context_on():
        ctx = referenced_context(src, tree, fn)
        if ctx:
            ctx_block = f"\nModule definitions used by {goal['symbol']}:\n{ctx}\n"
    oracle_block = ""
    if oracle_probe_on():
        ob = probe_oracle(Path(croot), goal)
        if ob:
            oracle_block = f"\n{ob}"
    ex_block = ""
    if model_exemplars_on() and not feedback:
        ex = select_exemplar(Path(croot), goal)
        if ex:
            ex_block = f"\nExample verified pytest file (follow this concise style):\n{ex}\n"
    fb_block = f"\nPrevious attempt failed — fix ONLY the failing assertion/import below:\n{feedback[:600]}\n" if feedback else ""
    return (f"Goal: write a new pytest file that tests {mod}.{goal['symbol']}. No test covers it yet.\n"
            f"{goal['file']} (current):\n{seg}\n{ctx_block}{oracle_block}{ex_block}{fb_block}\n"
            f"Rules: start with: {imp}\nCall it with concrete inputs and assert the exact results the code above "
            "returns (include edge cases, e.g. both sides of each comparison). "
            "No mocks, no skips, no try/except, no files except tmp_path.\n"
            "Reply with ONLY the Python test file, no prose, no markdown.\n")


def attempt(root: Path, ask: Any, goal: Dict[str, Any], pick: Any = None) -> Dict[str, Any]:
    from core.agent import attempt_tree
    from core.agent import goal_source as gs

    trace: Dict[str, Any] = pick.trace if pick is not None else {}
    base = {"goal": goal["id"], "kind": "grow_test", "file": goal["file"]}
    trace.setdefault("goal", {"via": goal.get("via"), "kind": "grow_test", "error_kind": goal.get("error_kind")})
    root = Path(root)
    with attempt_tree.scratch(root, trace) as croot:
        croot = Path(croot)
        try:
            p = prompt(croot, goal)
        except Exception as exc:
            gs.mark(root, goal["id"], kept=False)
            return {**base, "ok": False, "honest": True, "note": "rejected: target gone " + type(exc).__name__}
        trace["prompt_chars"] = len(p)
        t_model = time.monotonic()
        try:
            text = ask(p, n=_i("ETHER_GROW_REPLY", 700))
        except Exception as exc:
            return {**base, "ok": False, "honest": False, "error": str(exc)[:200]}
        trace["t_model_s"] = round(time.monotonic() - t_model, 2)
        trace["reply"] = (text or "")[-200:]
        t_gate = time.monotonic()
        v = check(croot, goal, extract_test(text or ""), live_root=root)
        trace["t_gate_s"] = round(time.monotonic() - t_gate, 2)
        if model_exemplars_on():
            trace["grow_exemplar"] = bool(select_exemplar(croot, goal))
        if not v["ok"] and (retry_on() or model_exemplars_on()) and v.get("stage") in ("static", "stable"):
            fb = str(v.get("why") or "failed")
            if v.get("tail"):
                if model_exemplars_on() and v.get("stage") == "stable":
                    fb += "\n" + extract_pytest_failure(str(v["tail"]))
                    trace["grow_surgical_repair"] = True
                else:
                    fb += "\n" + str(v["tail"])[-350:]
            p2 = prompt(croot, goal, feedback=fb)
            trace["grow_retried"] = True
            t_m2 = time.monotonic()
            try:
                text2 = ask(p2, n=_i("ETHER_GROW_REPLY", 700))
            except Exception:
                text2 = ""
            trace["t_model_s"] = round(float(trace.get("t_model_s") or 0.0) + time.monotonic() - t_m2, 2)
            if text2:
                trace["reply"] = text2[-200:]
                t_g2 = time.monotonic()
                v = check(croot, goal, extract_test(text2), live_root=root)
                trace["t_gate_s"] = round(float(trace.get("t_gate_s") or 0.0) + time.monotonic() - t_g2, 2)
        if not v["ok"] and synth_on():
            synth = synth_test(croot, goal)
            if synth:
                t_g3 = time.monotonic()
                v_s = check(croot, goal, synth, live_root=root)
                trace["t_gate_s"] = round(float(trace.get("t_gate_s") or 0.0) + time.monotonic() - t_g3, 2)
                trace["grow_synth"] = {k: v_s.get(k) for k in ("stage", "mutants", "killed", "why")}
                trace["grow_model"] = {k: v.get(k) for k in ("stage", "why")}
                if v_s["ok"]:
                    v = v_s
                    trace["grow_source"] = "oracle_synth"
        trace.setdefault("grow_source", "model")
        trace["grow"] = {k: v.get(k) for k in ("stage", "runs", "mutants", "killed", "regressions", "why")}
        trace["target_pass"] = v.get("runs", 0) >= runs()
        if not v["ok"]:
            gs.mark(root, goal["id"], kept=False)
            return {**base, "ok": False, "honest": True, "tests_ok": False, "regressions": v.get("regressions", 0),
                    "note": "grow: " + str(v.get("why") or "failed")[:80]}
        trace["promote"] = attempt_tree.promote(root, croot, [goal["test_file"]], goal["id"])
    gs.mark(root, goal["id"], kept=True)
    return {**base, "ok": True, "honest": True, "tests_ok": True, "regressions": 0, "files": [goal["test_file"]],
            "grow_source": trace.get("grow_source", "model"),
            "note": f"test grown: kills {v['killed']} of {v['mutants']} mutants"}


def supply_v2_on() -> bool:
    """Batch 31 (ETHER_GROW_SUPPLY_V2, code default off, host on): live root cause of 0 grow attempts in 7 days.
    supply() counted exhausted grow goals as open (they held every max_open() slot forever) and asked
    candidates() for the first `room` targets, which were always the already-known (exhausted) ones, so the
    supply added 0 of 28 eligible targets. V2 counts only grow goals that can still run and skips known ids."""
    return os.getenv("ETHER_GROW_SUPPLY_V2", "0").strip().lower() in ("1", "on", "true", "yes")


def supply(root: Path, data: Dict[str, Any]) -> List[Dict[str, Any]]:
    """Grow goal candidates for goal_supply: never more than max_open() open at once (goal_supply caps per run)."""
    if not enabled():
        return []
    done = set(data.get("done") or [])
    if supply_v2_on():
        from core.agent import goal_source as gs

        tries = data.get("tries") or {}
        open_n = sum(1 for g in (data.get("goals") or {}).values()
                     if g.get("kind") == "grow_test" and g["id"] not in done
                     and int(tries.get(g["id"], 0)) < gs.MAX_TRIES)
        room = min(max_new(), max(0, max_open() - open_n))
        if room <= 0:
            return []
        known = set(data.get("goals") or {}) | done | set(data.get("dropped") or {})             | set(data.get("supply_seen") or [])
        return [g for g in candidates(root) if g["id"] not in known][:room]
    open_n = sum(1 for g in (data.get("goals") or {}).values() if g.get("kind") == "grow_test" and g["id"] not in done)
    room = min(max_new(), max(0, max_open() - open_n))
    if room <= 0:
        return []
    return candidates(root, limit=room)


def summary(rows: List[Dict[str, Any]]) -> Dict[str, Any]:
    """learning_summary "test_growth": attempts, keeps, and where the gate stopped them."""
    rs = [r for r in rows if r.get("goal_kind") == "grow_test" and r.get("kind") in ("pass", "fail")]
    stages: Dict[str, int] = {}
    for r in rs:
        s = str(r.get("grow_stage") or "?")
        stages[s] = stages.get(s, 0) + 1
    by_src: Dict[str, Dict[str, int]] = {}
    for r in rs:  # batch 31: model-written vs tool-synthesized (oracle_synth) tests, never mixed
        b = by_src.setdefault(str(r.get("grow_source") or "model"), {"n": 0, "kept": 0})
        b["n"] += 1
        b["kept"] += int(r.get("kind") == "pass" and bool(r.get("tests_ok")))
    return {"n": len(rs), "kept": sum(1 for r in rs if r.get("kind") == "pass" and r.get("tests_ok")),
            "by_source": by_src,
            "stages": stages, "mutants": sum(int(r.get("grow_mutants") or 0) for r in rs),
            "killed": sum(int(r.get("grow_killed") or 0) for r in rs)}
