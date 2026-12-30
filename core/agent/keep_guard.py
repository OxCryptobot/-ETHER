"""Batch 12c: an edit the honest gate passed is checked once more before it is kept, and audited after.

Evidence (the 1650, origin main, Dec 7-8 2026): the gate kept three edits that broke passing tests or
gutted a module; full-suite failures went 7 -> 20 (tests/test_registry.py, test_loop_verify.py):
  a7424b5a32  core/registry.py: register() writes self._plans, get()/execute() still read self._gems
  9ac3bf84e4  scripts/ether_evolve.py: cycle() replaced by a stub that always returns {"ok": True, ...}
  d0ce13e38e  core/loop/handlers/verify.py: 281 -> 87 lines, audit / critique / holdout stages deleted
Re-running the batch-11 gate on the box at the parent commits: the evolve stub passes every test the
guard suite holds (85 of 85: the tests only assert row["ok"]), so no test-based gate can see it; the
registry and verify edits are rejected on the box (6 and 12 regressions) but were kept on the 1650,
whose gate baseline counted those tests as not passing. goal_source.regressions() only counts a test
that *passed in the gate's own baseline run*, and that run (a) keeps every user-wide ETHER_* flag
(tests/conftest.py skips its scrub when ETHER_TEST_STATE_ROOT is set), (b) runs under the Windows job
jail, and (c) after baseline timeouts is trimmed to the test file + the 6 smallest importers. A test
failing, erroring or absent in that baseline is never a regression.

This module (all flags default off in code; config/host_defaults.json turns them on for the 1650):

ETHER_KEEP_STRUCT=1  structural(): before the gate runs, reject an edit that deletes more than
    ETHER_KEEP_MAX_DELETE (0.30) of a file's lines (files >= 20 lines), removes a public def / class /
    method, turns a non-trivial function (>= 3 statements) into `return <constant>` / pass / ... /
    raise NotImplementedError, shrinks a function of >= 25 lines by more than ETHER_KEEP_MAX_FN_SHRINK
    (0.60), stops updating an attribute other methods read (and nothing else updates), or adds an
    undefined name (ruff F821, when ruff is installed). Not when the goal text asks for it
    (delete / remove / drop / stub / simplify ...).
ETHER_KEEP_GUARD=1   check(): after the gate passes, run the edited files' dependents (every test file
    that imports the module, names it by dotted path / file path, or is named test_*<stem>*.py; no
    cap of 6) plus a fixed smoke set (ETHER_KEEP_SMOKE), once with the parent content and once with
    the edit, both in a clean environment (no ETHER_* flags, like a plain `pytest`). Reject on any test
    id that fails / errors / disappears with the edit but did not fail at the parent. A timeout, an
    empty run, a dependent file with no results in either run, or more than ETHER_KEEP_DEPS_MAX (60)
    dependents is a reject. The parent run is cached per (file, content hash) across tries.
ETHER_KEEP_AUDIT=1   audit(): every kept edit goes to memory/learning/kept_ledger.json (goal, arm,
    files, content hashes, dependents, parent failures; the parent text in keep_blobs/). At the start
    of the next pass, inside the pass budget, the dependents of the last ETHER_KEEP_AUDIT_K (3)
    unaudited keeps run again. A new failure that goes away with the parent content is reverted with
    a new commit (never a reset), the goal is reopened, the arm gets a 0 reward with regressions, and
    the event is published in learning_summary.json (`keep_audit`).
"""
from __future__ import annotations

import ast
import hashlib
import json
import os
import re
import shutil
import subprocess
import sys
import time
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Dict, Iterable, List, Optional, Tuple

LEDGER = "memory/learning/kept_ledger.json"
BLOBS = "memory/learning/keep_blobs"
SMOKE = ("tests/test_ether_batch1_ladder.py", "tests/test_batch2_goal_source.py",
         "tests/test_registry.py", "tests/test_evolve.py")
ASK_FIELDS = ("task", "intent", "desc", "description", "title", "why", "ask", "instruction")
ASK_RE = re.compile(r"\b(delet|remov|drop|stub|strip|deprecat|shrink|simplif|gut|prune|dead code)", re.I)
MUTATORS = frozenset({"append", "extend", "insert", "update", "setdefault", "add", "pop", "popitem",
                      "remove", "discard", "clear", "__setitem__"})
_BEFORE_CACHE: Dict[str, Dict[str, Any]] = {}


def _on(name: str) -> bool:
    return os.getenv(name, "0").strip().lower() in ("1", "on", "true", "yes")


def struct_on() -> bool:
    return _on("ETHER_KEEP_STRUCT")


def struct_v2_on() -> bool:
    """Batch 28 (ETHER_STRUCT_GATE_V2, code default off, host on): AST guards against signature drift,
    dummy parameter-name string-literal stand-in args, and stateful/logic body stubbing on short functions."""
    return _on("ETHER_STRUCT_GATE_V2")


def guard_on() -> bool:
    return _on("ETHER_KEEP_GUARD")


def audit_on() -> bool:
    return _on("ETHER_KEEP_AUDIT")


def _f(name: str, default: float) -> float:
    try:
        return float(os.getenv(name, str(default)))
    except ValueError:
        return default


def _i(name: str, default: int) -> int:
    try:
        return int(os.getenv(name, str(default)))
    except ValueError:
        return default


def _now() -> str:
    return datetime.now(timezone.utc).isoformat()


def sha(text: str) -> str:
    return hashlib.sha1((text or "").encode("utf-8", errors="replace")).hexdigest()


def asked(goal: Optional[Dict[str, Any]]) -> bool:
    """The goal itself asks for a deletion / stub (natural-language fields only, not the test id)."""
    if not isinstance(goal, dict):
        return False
    if goal.get("allow_delete") or goal.get("allow_stub"):
        return True
    text = " ".join(str(goal.get(k) or "") for k in ASK_FIELDS)
    return bool(ASK_RE.search(text))


# ---------------------------------------------------------------- structural guard

def _defs(tree: ast.AST) -> Dict[str, ast.AST]:
    """qualname -> FunctionDef / ClassDef for top level and one class level."""
    out: Dict[str, ast.AST] = {}
    for node in getattr(tree, "body", []):
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
            out[node.name] = node
        if isinstance(node, ast.ClassDef):
            for sub in node.body:
                if isinstance(sub, (ast.FunctionDef, ast.AsyncFunctionDef)):
                    out[f"{node.name}.{sub.name}"] = sub
    return out


def _public(qual: str) -> bool:
    return all(not part.startswith("_") for part in qual.split("."))


def _body(fn: ast.AST) -> List[ast.stmt]:
    body = list(getattr(fn, "body", []))
    if body and isinstance(body[0], ast.Expr) and isinstance(getattr(body[0], "value", None), ast.Constant) \
            and isinstance(body[0].value.value, str):
        body = body[1:]
    return body


def _n_stmts(fn: ast.AST) -> int:
    return sum(1 for b in _body(fn) for n in ast.walk(b) if isinstance(n, ast.stmt))


def _literal(node: Optional[ast.AST]) -> bool:
    if node is None:
        return True
    try:
        ast.literal_eval(node)
        return True
    except Exception:
        return False


def stub_kind(fn: ast.AST) -> str:
    """'' or why the function body is a stub."""
    body = _body(fn)
    if not body:
        return "empty"
    if len(body) != 1:
        return ""
    s = body[0]
    if isinstance(s, ast.Pass):
        return "pass"
    if isinstance(s, ast.Expr) and isinstance(s.value, ast.Constant) and s.value.value is Ellipsis:
        return "..."
    if isinstance(s, ast.Return) and _literal(s.value):
        return "a constant return"
    if isinstance(s, ast.Raise):
        exc = s.exc.func if isinstance(s.exc, ast.Call) else s.exc
        if isinstance(exc, ast.Name) and exc.id == "NotImplementedError":
            return "raise NotImplementedError"
    return ""


def _span(fn: ast.AST) -> int:
    end = getattr(fn, "end_lineno", None) or getattr(fn, "lineno", 0)
    return int(end) - int(getattr(fn, "lineno", 0)) + 1


def _self_attrs(fn: ast.AST) -> Tuple[set, set]:
    """(attributes of self the function updates, attributes it reads)."""
    writes, reads = set(), set()
    args = getattr(fn, "args", None)
    me = args.args[0].arg if args is not None and args.args else "self"

    def base(node: ast.AST) -> str:
        while isinstance(node, ast.Subscript):
            node = node.value
        if isinstance(node, ast.Attribute) and isinstance(node.value, ast.Name) and node.value.id == me:
            return node.attr
        return ""

    for node in ast.walk(fn):
        targets: List[ast.AST] = []
        if isinstance(node, ast.Assign):
            targets = list(node.targets)
        elif isinstance(node, (ast.AugAssign, ast.AnnAssign)):
            targets = [node.target]
        elif isinstance(node, ast.Delete):
            targets = list(node.targets)
        for t in targets:
            for sub in (t.elts if isinstance(t, (ast.Tuple, ast.List)) else [t]):
                name = base(sub)
                if name:
                    writes.add(name)
        if isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute) and node.func.attr in MUTATORS:
            name = base(node.func.value)
            if name:
                writes.add(name)
        if isinstance(node, ast.Attribute) and isinstance(node.value, ast.Name) and node.value.id == me:
            reads.add(node.attr)
    return writes, reads


def _dropped_state(o_tree: ast.AST, a_tree: ast.AST) -> List[str]:
    out: List[str] = []
    o_classes = {n.name: n for n in getattr(o_tree, "body", []) if isinstance(n, ast.ClassDef)}
    for cls in [n for n in getattr(a_tree, "body", []) if isinstance(n, ast.ClassDef)]:
        old = o_classes.get(cls.name)
        if old is None:
            continue
        o_methods = {m.name: m for m in old.body if isinstance(m, (ast.FunctionDef, ast.AsyncFunctionDef))}
        a_methods = {m.name: m for m in cls.body if isinstance(m, (ast.FunctionDef, ast.AsyncFunctionDef))}
        for name, a_m in a_methods.items():
            o_m = o_methods.get(name)
            if o_m is None or ast.dump(o_m) == ast.dump(a_m):
                continue
            o_w, _ = _self_attrs(o_m)
            _, a_r = _self_attrs(a_m)
            a_w, _ = _self_attrs(a_m)
            for attr in sorted(o_w - a_w - a_r):
                others = {k: _self_attrs(m) for k, m in a_methods.items() if k != name}
                readers = sorted(k for k, (_, r) in others.items() if attr in r and k != "__init__")
                writers = [k for k, (w, _) in others.items() if attr in w and k != "__init__"]
                if readers and not writers:
                    out.append(f"{cls.name}.{name}() no longer updates self.{attr} (read by {', '.join(readers[:3])})")
    return out


def _ruff() -> List[str]:
    exe = os.getenv("ETHER_RUFF") or shutil.which("ruff") or ""
    if exe:
        return [exe]
    try:
        import importlib.util

        if importlib.util.find_spec("ruff") is not None:
            return [sys.executable, "-m", "ruff"]
    except Exception:
        pass
    return []


def undefined_names(text: str, rel: str = "x.py") -> Optional[List[str]]:
    """F821 names via ruff on stdin, None when ruff is unavailable."""
    cmd = _ruff()
    if not cmd:
        return None
    try:
        proc = subprocess.run(cmd + ["check", "--isolated", "--select", "F821", "--output-format", "json",
                                     "--stdin-filename", rel, "-"], input=text, capture_output=True,
                              text=True, encoding="utf-8", errors="replace", timeout=30)
        rows = json.loads(proc.stdout or "[]")
    except Exception:
        return None
    names = []
    for r in rows:
        m = re.search(r"`([^`]+)`", str(r.get("message") or ""))
        names.append(m.group(1) if m else str(r.get("message") or ""))
    return names



def _fn_param_info(fn: ast.AST) -> Tuple[List[str], int]:
    """(all positional/kwonly param names, count of required positional+kwonly params)."""
    args = getattr(fn, "args", None)
    if args is None:
        return [], 0
    pos = list(getattr(args, "posonlyargs", [])) + list(getattr(args, "args", []))
    kwo = list(getattr(args, "kwonlyargs", []))
    names = [a.arg for a in pos] + [a.arg for a in kwo]
    req_pos = max(0, len(pos) - len(getattr(args, "defaults", [])))
    req_kwo = sum(1 for d in getattr(args, "kw_defaults", []) if d is None)
    return names, req_pos + req_kwo


def _sig_drift(o_defs: Dict[str, ast.AST], a_defs: Dict[str, ast.AST]) -> List[str]:
    """Batch 28: reject incompatible signature drift (e.g. adding self/cls to module-level fn or changing required args)."""
    out: List[str] = []
    for q, a_fn in a_defs.items():
        o_fn = o_defs.get(q)
        if o_fn is None or isinstance(a_fn, ast.ClassDef) or isinstance(o_fn, ast.ClassDef):
            continue
        o_names, o_req = _fn_param_info(o_fn)
        a_names, a_req = _fn_param_info(a_fn)
        if "." not in q and a_names and a_names[0] in ("self", "cls") and (not o_names or o_names[0] != a_names[0]):
            out.append(f"{q}() adds '{a_names[0]}' to module-level function")
            continue
        if a_req != o_req:
            out.append(f"{q}() changes required parameters ({o_req} -> {a_req})")
            continue
        if len(a_names) < len(o_names) and o_names[:len(a_names)] != a_names:
            out.append(f"{q}() changes parameter signature ({o_names} -> {a_names})")
    return out


def _call_dummy_hits(tree: ast.AST) -> List[Tuple[str, Tuple[str, ...]]]:
    """Find calls passing string-literal positional args that mirror callee parameter names."""
    callee_params: Dict[str, List[str]] = {}
    for node in ast.walk(tree):
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
            names, _ = _fn_param_info(node)
            callee_params[node.name] = names
    placeholders = {"self", "cls", "args", "kwargs"}
    hits: List[Tuple[str, Tuple[str, ...]]] = []
    for node in ast.walk(tree):
        if not isinstance(node, ast.Call) or not node.args:
            continue
        if isinstance(node.func, ast.Name):
            cname = node.func.id
        elif isinstance(node.func, ast.Attribute):
            cname = node.func.attr
        else:
            continue
        str_args = [a.value for a in node.args if isinstance(a, ast.Constant) and isinstance(a.value, str)]
        if not str_args:
            continue
        params = callee_params.get(cname, [])
        pset = set(params) | placeholders
        matched = [s for s in str_args if s in pset]
        if len(matched) >= 2 and (len(matched) == len(str_args) or (params and matched == params[:len(matched)])):
            hits.append((cname, tuple(matched)))
        elif len(str_args) == 1 and str_args[0] in ("self", "cls") and params and params[0] == str_args[0]:
            hits.append((cname, (str_args[0],)))
    return hits


def _dummy_str_args(o_tree: ast.AST, a_tree: ast.AST) -> List[str]:
    """Batch 28: reject new calls passing parameter-name string literals as stand-ins (e.g. _budget_ok('self','budget','cost'))."""
    before = set(_call_dummy_hits(o_tree))
    out: List[str] = []
    for cname, vals in _call_dummy_hits(a_tree):
        if (cname, vals) in before:
            continue
        joined = ", ".join(repr(v) for v in vals[:4])
        msg = f"call to {cname}() passes dummy parameter-name string literals ({joined})"
        if msg not in out:
            out.append(msg)
    return out


def _has_state_or_calls(fn: ast.AST) -> bool:
    calls = 0
    for node in ast.walk(fn):
        if isinstance(node, ast.Call):
            calls += 1
        elif isinstance(node, (ast.Assign, ast.AugAssign, ast.AnnAssign)):
            targets = node.targets if isinstance(node, ast.Assign) else [node.target]
            if any(isinstance(t, (ast.Attribute, ast.Subscript)) for t in targets):
                return True
    return calls >= 2


def _stateful_stub(o_fn: ast.AST, a_fn: ast.AST, q: str) -> str:
    """Batch 28: reject replacing a stateful/logic function body (even <25 lines) with a trivial 1-statement stub."""
    a_body = _body(a_fn)
    if len(a_body) != 1 or _n_stmts(o_fn) < 3 or not _has_state_or_calls(o_fn):
        return ""
    s = a_body[0]
    if not isinstance(s, (ast.Return, ast.Pass, ast.Expr)):
        return ""
    has_call = any(isinstance(n, ast.Call) for n in ast.walk(s))
    has_mut = any(isinstance(n, (ast.Assign, ast.AugAssign, ast.AnnAssign)) for n in ast.walk(s))
    if not has_call and not has_mut:
        return f"replaces stateful/logic body of {q}() with trivial 1-statement stub"
    return ""


def structural(original: str, after: str, goal: Optional[Dict[str, Any]] = None, rel: str = "") -> Dict[str, Any]:
    """Reasons an edit is a deletion / stub / state break rather than a fix. ok=True when none."""
    rel = rel or str((goal or {}).get("file") or "x.py")
    res: Dict[str, Any] = {"ok": True, "reasons": [], "asked": False}
    if not rel.endswith(".py") or original == after:
        return res
    reasons: List[str] = []
    o_n, a_n = len(original.splitlines()), len(after.splitlines())
    max_del = _f("ETHER_KEEP_MAX_DELETE", 0.30)
    if o_n >= _i("ETHER_KEEP_MIN_LINES", 20) and o_n > 0 and (o_n - a_n) / o_n > max_del:
        reasons.append(f"deletes {round(100 * (o_n - a_n) / o_n)}% of {rel} ({o_n} -> {a_n} lines)")
    try:
        o_tree, a_tree = ast.parse(original), ast.parse(after)
    except SyntaxError:
        o_tree = a_tree = None
    if o_tree is not None and a_tree is not None:
        o_defs, a_defs = _defs(o_tree), _defs(a_tree)
        gone = sorted(q for q in o_defs if q not in a_defs and _public(q))
        if gone:
            reasons.append("removes public " + ", ".join(gone[:5]))
        min_stmts = _i("ETHER_KEEP_STUB_MIN_STMTS", 3)
        fn_cap = _f("ETHER_KEEP_MAX_FN_SHRINK", 0.60)
        fn_min = _i("ETHER_KEEP_FN_MIN_LINES", 25)
        for q, a_fn in a_defs.items():
            o_fn = o_defs.get(q)
            if o_fn is None or isinstance(a_fn, ast.ClassDef) or isinstance(o_fn, ast.ClassDef):
                continue
            kind = stub_kind(a_fn)
            if kind and not stub_kind(o_fn) and _n_stmts(o_fn) >= min_stmts:
                reasons.append(f"{q}() is now {kind} (was {_n_stmts(o_fn)} statements)")
                continue
            o_s, a_s = _span(o_fn), _span(a_fn)
            if o_s >= fn_min and a_s < o_s * (1.0 - fn_cap):
                reasons.append(f"{q}() shrinks {o_s} -> {a_s} lines")
        reasons += _dropped_state(o_tree, a_tree)
        if struct_v2_on():
            reasons += _sig_drift(o_defs, a_defs)
            reasons += _dummy_str_args(o_tree, a_tree)
            for q, a_fn in a_defs.items():
                o_fn = o_defs.get(q)
                if o_fn is None or isinstance(a_fn, ast.ClassDef) or isinstance(o_fn, ast.ClassDef):
                    continue
                why_stub = _stateful_stub(o_fn, a_fn, q)
                if why_stub:
                    reasons.append(why_stub)
    if os.getenv("ETHER_KEEP_F821", "1") != "0":
        before_u, after_u = undefined_names(original, rel), undefined_names(after, rel)
        if before_u is not None and after_u is not None:
            new = sorted(set(after_u) - set(before_u))
            if new:
                reasons.append("adds undefined name " + ", ".join(new[:5]))
    refactor_reasons: List[str] = []
    if o_tree is not None and a_tree is not None:
        from core.agent import refactor_guard

        try:
            refactor_reasons = refactor_guard.check(o_tree, a_tree, goal, rel=rel)
        except Exception as exc:
            refactor_reasons = [f"refactor guard error: {type(exc).__name__}"]
    if refactor_reasons:
        # A lint description such as "simplify" must not allow a change in behavior.
        res["reasons"] = reasons + refactor_reasons
        res["ok"] = False
        return res
    res["reasons"] = reasons
    if reasons and asked(goal):
        res["asked"] = True
        return res
    res["ok"] = not reasons
    return res


# ---------------------------------------------------------------- dependents

def _module(rel: str) -> str:
    mod = rel[:-3].replace("/", ".")
    return mod[: -len(".__init__")] if mod.endswith(".__init__") else mod


def dependents(root: Path, rel: str) -> List[str]:
    """Every test file that imports the module, names it, or is named after it. Smallest first."""
    root = Path(root)
    rel = rel.replace("\\", "/")
    if not rel.endswith(".py"):
        return []
    mod = _module(rel)
    pkg, _, leaf = mod.rpartition(".")
    stem = Path(rel).stem if Path(rel).stem != "__init__" else Path(rel).parent.name
    pats = [rf"\bfrom\s+{re.escape(mod)}\s+import\b", rf"\bimport\s+{re.escape(mod)}\b",
            rf"['\"]{re.escape(mod)}(\.[\w.]+)?['\"]", re.escape(rel), re.escape(rel.replace("/", "\\\\"))]
    if pkg:
        pats.append(rf"\bfrom\s+{re.escape(pkg)}\s+import\s+\(?[\w\s,]*\b{re.escape(leaf)}\b")
    pat = re.compile("|".join(f"(?:{p})" for p in pats))
    stem_tokens = stem.split("_")
    hits: List[str] = []
    tests = sorted(p.relative_to(root).as_posix() for p in (root / "tests").rglob("test_*.py"))
    for t in tests:
        tokens = Path(t).stem.split("_")[1:]
        named = any(tokens[i:i + len(stem_tokens)] == stem_tokens for i in range(len(tokens)))
        try:
            text = (root / t).read_text(encoding="utf-8", errors="ignore")
        except OSError:
            continue
        if named or pat.search(text):
            hits.append(t)
    hits.sort(key=lambda t: ((root / t).stat().st_size, t))
    return hits


def suite_for(root: Path, files: Iterable[str], goal: Optional[Dict[str, Any]] = None) -> List[str]:
    root = Path(root)
    out: List[str] = []
    if goal and goal.get("test_file") and (root / str(goal["test_file"])).is_file():
        out.append(str(goal["test_file"]))
    for rel in files:
        out += [t for t in dependents(root, rel) if t not in out]
    smoke = [s.strip() for s in os.getenv("ETHER_KEEP_SMOKE", ",".join(SMOKE)).split(",") if s.strip()]
    out += [s for s in smoke if (root / s).is_file() and s not in out]
    return out


# ---------------------------------------------------------------- runs and comparison

def _bad(status: Optional[str]) -> bool:
    return status not in ("pass", "skip")


def new_failures(before: Dict[str, str], after: Dict[str, str]) -> List[str]:
    """Test ids that fail / error / vanish with the edit and did not fail at the parent."""
    new = [n for n, s in after.items() if _bad(s) and not (n in before and _bad(before[n]))]
    new += [n for n, s in before.items() if not _bad(s) and n not in after]
    return sorted(set(new))


def _file_of(nodeid: str) -> str:
    return nodeid.split("::", 1)[0] if "::" in nodeid and nodeid.split("::", 1)[0].endswith(".py") else ""


def unverified(suite: Iterable[str], before: Dict[str, str], after: Dict[str, str]) -> List[str]:
    """Suite files with no real test result in the parent run or in the edited run."""
    def files(status: Dict[str, str]) -> set:
        return {_file_of(n) for n in status if _file_of(n)}

    b, a = files(before), files(after)
    return sorted(f for f in suite if f.endswith(".py") and (f not in b or f not in a))


def _run(root: Path, suite: List[str]) -> Dict[str, Any]:
    from core.agent import goal_source as gs

    timeout = gs.gate_timeout(root, len(suite), 0)
    return gs.run_pytest(root, suite, timeout=timeout, clean_env=True)


def _failed_run(res: Dict[str, Any]) -> str:
    if res.get("timeout") or res.get("rc") == -9:
        return "timeout"
    if res.get("sandbox_error"):
        return "sandbox error"
    if not res.get("status"):
        return "no test results"
    return ""


def _swap(root: Path, texts: Dict[str, str]) -> Dict[str, str]:
    """Write texts, return what was there."""
    old: Dict[str, str] = {}
    for rel, text in texts.items():
        p = Path(root) / rel
        old[rel] = p.read_text(encoding="utf-8") if p.is_file() else ""
        p.write_text(text, encoding="utf-8")
    return old


def run_parent(root: Path, originals: Dict[str, str], suite: List[str]) -> Dict[str, Any]:
    """The suite at the parent content (cached per file hashes + suite)."""
    key = sha(json.dumps([sorted((r, sha(t)) for r, t in originals.items()), suite]))
    if key in _BEFORE_CACHE:
        return _BEFORE_CACHE[key]
    edited = _swap(root, originals)
    try:
        res = _run(root, suite)
    finally:
        _swap(root, edited)
    if not _failed_run(res):
        if len(_BEFORE_CACHE) > 16:
            _BEFORE_CACHE.clear()
        _BEFORE_CACHE[key] = res
    return res


def check(root: Path, goal: Dict[str, Any], originals: Dict[str, str]) -> Dict[str, Any]:
    """Dependents + smoke at the parent vs with the edit (already on disk). ok=False on any new failure."""
    root = Path(root)
    files = sorted(originals)
    suite = suite_for(root, files, goal)
    row: Dict[str, Any] = {"ok": False, "suite_n_files": len(suite), "new": [], "n_new": 0, "why": ""}
    cap = _i("ETHER_KEEP_DEPS_MAX", 60)
    if len(suite) > cap:
        row["why"] = f"{len(suite)} dependent test files exceed ETHER_KEEP_DEPS_MAX={cap}"
        return row
    if not suite:
        row["why"] = "no dependent tests"
        return row
    t0 = time.monotonic()
    before = run_parent(root, originals, suite)
    why = _failed_run(before)
    if why:
        row["why"] = "parent run: " + why
        row["secs"] = round(time.monotonic() - t0, 1)
        return row
    after = _run(root, suite)
    row["secs"] = round(time.monotonic() - t0, 1)
    why = _failed_run(after)
    if why:
        row["why"] = "edited run: " + why
        return row
    b, a = before["status"], after["status"]
    new = new_failures(b, a)
    miss = unverified(suite, b, a)
    row.update({"new": new[:20], "n_new": len(new), "unverified": miss[:10], "n_tests": len(a),
                "parent_fail": sorted(n for n, s in b.items() if _bad(s))[:200]})
    if new:
        row["why"] = f"{len(new)} new failing: " + ", ".join(new[:3])
    elif miss:
        row["why"] = "no results for " + ", ".join(miss[:3])
    else:
        row["ok"] = True
    row["suite"] = suite
    return row


# ---------------------------------------------------------------- ledger + audit

def _load(root: Path) -> Dict[str, Any]:
    p = Path(root) / LEDGER
    try:
        data = json.loads(p.read_text(encoding="utf-8"))
        if isinstance(data, dict):
            data.setdefault("keeps", [])
            data.setdefault("events", [])
            data.setdefault("totals", {})
            return data
    except Exception:
        pass
    return {"keeps": [], "events": [], "totals": {}}


def _save(root: Path, data: Dict[str, Any]) -> None:
    p = Path(root) / LEDGER
    p.parent.mkdir(parents=True, exist_ok=True)
    data["keeps"] = data["keeps"][-40:]
    data["events"] = data["events"][-40:]
    keep_blobs = {f.get("blob") for k in data["keeps"] for f in k.get("files") or []}
    bdir = Path(root) / BLOBS
    if bdir.is_dir():
        for b in bdir.iterdir():
            if b.name not in keep_blobs:
                try:
                    b.unlink()
                except OSError:
                    pass
    tmp = p.with_name(p.name + ".tmp")
    tmp.write_text(json.dumps(data, indent=1, sort_keys=True) + "\n", encoding="utf-8")
    os.replace(tmp, p)


def _bump(data: Dict[str, Any], key: str) -> None:
    data["totals"][key] = int(data["totals"].get(key, 0)) + 1


def record_keep(root: Path, goal: Dict[str, Any], originals: Dict[str, str], pick: Any = None,
                guard: Optional[Dict[str, Any]] = None) -> Dict[str, Any]:
    root = Path(root)
    data = _load(root)
    files = []
    for rel, text in sorted(originals.items()):
        p = root / rel
        after = p.read_text(encoding="utf-8") if p.is_file() else ""
        blob = sha(text)
        (root / BLOBS).mkdir(parents=True, exist_ok=True)
        (root / BLOBS / blob).write_text(text, encoding="utf-8")
        files.append({"rel": rel, "before_sha": blob, "after_sha": sha(after), "blob": blob})
    guard = guard or {}
    entry = {"id": sha(str(goal.get("id")) + _now())[:12], "ts": _now(), "goal": str(goal.get("id") or ""),
             "kind": str(getattr(pick, "kind", "") or goal.get("kind") or ""), "bucket": str(getattr(pick, "bucket", "") or ""),
             "arm": str(getattr(pick, "arm", "") or ""), "files": files,
             "suite": list(guard.get("suite") or suite_for(root, sorted(originals), goal)),
             "parent_fail": list(guard.get("parent_fail") or []), "parent_known": bool(guard.get("suite")),
             "audited": False, "tries": 0}
    data["keeps"].append(entry)
    _bump(data, "kept")
    _save(root, data)
    return entry


def _est_run_s(root: Path, n_files: int) -> float:
    from core.agent import goal_source as gs

    per = float(gs.load_timing(root).get("secs_per_file") or 6.0)
    return max(30.0, per * max(1, n_files))


def _git(root: Path, *args: str) -> subprocess.CompletedProcess:
    return subprocess.run(["git", "-c", "user.email=ether@local", "-c", "user.name=ether-exe", *args],
                          cwd=str(root), capture_output=True, text=True, timeout=60)


def _commit_revert(root: Path, entry: Dict[str, Any], rels: List[str], n_new: int) -> Dict[str, Any]:
    msg = f"keep-audit: revert {entry['goal']} ({n_new} new failing tests)"
    try:
        add = _git(root, "add", "--", *rels)
        if add.returncode != 0:
            return {"committed": False, "why": (add.stderr or "")[-160:]}
        com = _git(root, "commit", "-m", msg, "--", *rels)
        if com.returncode != 0:
            return {"committed": False, "why": ((com.stderr or "") + (com.stdout or ""))[-160:]}
        head = _git(root, "rev-parse", "HEAD")
        return {"committed": True, "sha": (head.stdout or "").strip()[:12]}
    except Exception as exc:
        return {"committed": False, "why": type(exc).__name__}


def _penalize(root: Path, entry: Dict[str, Any], n_new: int) -> None:
    try:
        from core.agent import goal_source as gs

        data = gs.load_index(root)
        gid = entry["goal"]
        if gid in (data.get("done") or []):
            data["done"].remove(gid)
        data.setdefault("reverted", {})[gid] = _now()
        tries = data.setdefault("tries", {})
        tries[gid] = int(tries.get(gid, 0)) + 1
        gs.save_index(root, data)
    except Exception:
        pass
    try:
        from core.agent import bandit

        if entry.get("kind") in ("fix_test", "lint") and entry.get("arm"):
            bandit.record(root, entry["kind"], entry.get("bucket") or "", entry["arm"], 0, regressions=max(1, n_new))
    except Exception:
        pass
    try:
        from core.agent import sota

        state = sota.load(root)
        state["goals"] = [g for g in (state.get("goals") or []) if g != entry["goal"]]
        lessons = [str(x) for x in (state.get("lessons") or [])]
        lessons.append(f"{datetime.now(timezone.utc).date().isoformat()} {entry['goal']}: reverted by keep audit"[:240])
        state["lessons"] = lessons[-8:]
        sota.save(root, state)
    except Exception:
        pass


def audit(root: Path, k: Optional[int] = None) -> Dict[str, Any]:
    """Re-run the dependents of the last K unaudited keeps; revert a keep its own edit broke."""
    root = Path(root)
    row: Dict[str, Any] = {"ran": False, "audited": 0, "reverted": [], "events": []}
    if not audit_on():
        row["why"] = "off"
        return row
    from core.agent import pass_budget

    data = _load(root)
    k = _i("ETHER_KEEP_AUDIT_K", 3) if k is None else k
    todo = [e for e in data["keeps"] if not e.get("audited")][-k:]
    if not todo:
        row["why"] = "nothing to audit"
        return row
    row["ran"] = True
    for entry in todo:
        suite = [s for s in entry.get("suite") or [] if (root / s).is_file()]
        need = 2 * _est_run_s(root, len(suite)) + pass_budget.reserve_s() + pass_budget.est_attempt_s(root)
        if pass_budget.remaining() < need:
            row["why"] = "pass budget"
            break
        event = {"ts": _now(), "goal": entry["goal"], "keep": entry["id"], "files": [f["rel"] for f in entry["files"]]}
        current = {}
        for f in entry["files"]:
            p = root / f["rel"]
            current[f["rel"]] = p.read_text(encoding="utf-8") if p.is_file() else ""
        if any(sha(current[f["rel"]]) != f["after_sha"] for f in entry["files"]):
            entry["audited"] = True
            event["result"] = "changed since keep"
            _bump(data, "changed")
        elif not suite:
            entry["audited"] = True
            event["result"] = "no dependents"
        else:
            res = _run(root, suite)
            why = _failed_run(res)
            if why:
                entry["tries"] = int(entry.get("tries") or 0) + 1
                event["result"] = "run failed: " + why
                if entry["tries"] >= 3:
                    entry["audited"] = True
                    _bump(data, "unverifiable")
            else:
                originals = {}
                for f in entry["files"]:
                    blob = root / BLOBS / f["blob"]
                    originals[f["rel"]] = blob.read_text(encoding="utf-8") if blob.is_file() else None
                if entry.get("parent_known"):
                    parent_fail = set(entry.get("parent_fail") or [])
                    new = sorted(n for n, s in res["status"].items() if _bad(s) and n not in parent_fail)
                elif all(v is not None for v in originals.values()):
                    pres = run_parent(root, originals, suite)  # type: ignore[arg-type]
                    new = new_failures(pres.get("status") or {}, res["status"]) if not _failed_run(pres) else []
                else:
                    new = []
                entry["audited"] = True
                _bump(data, "audited")
                row["audited"] += 1
                event["n_new"] = len(new)
                if not new:
                    event["result"] = "clean"
                elif any(v is None for v in originals.values()):
                    event["result"] = "new failures, parent text missing"
                else:
                    # confirm: do the new failures go away with the parent content?
                    edited = _swap(root, originals)  # type: ignore[arg-type]
                    conf = _run(root, suite)
                    gone = [n for n in new if not _bad((conf.get("status") or {}).get(n))] if not _failed_run(conf) else []
                    if gone:
                        rels = sorted(originals)
                        event.update({"result": "reverted", "new": new[:10], "fixed_by_revert": len(gone)})
                        event.update(_commit_revert(root, entry, rels, len(new)))
                        _penalize(root, entry, len(new))
                        _bump(data, "reverted")
                        row["reverted"].append(entry["goal"])
                    else:
                        _swap(root, edited)
                        event.update({"result": "not attributable", "new": new[:10]})
                        _bump(data, "not_attributable")
        data["events"].append(event)
        row["events"].append(event)
    _save(root, data)
    return row


def note_reject(root: Path, kind: str, goal: str, why: str) -> None:
    """Count pre-keep rejects (structural / dependents) for learning_summary."""
    try:
        data = _load(root)
        _bump(data, "rejected_" + kind)
        data["events"].append({"ts": _now(), "goal": goal, "result": "rejected " + kind, "why": str(why)[:160]})
        _save(root, data)
    except Exception:
        pass


def summary(root: Path) -> Dict[str, Any]:
    """Published (learning_summary.json `keep_audit`): counts and the last events, no diffs."""
    data = _load(root)
    ev = [{k: e.get(k) for k in ("ts", "goal", "result", "n_new", "sha", "why") if e.get(k) is not None}
          for e in data["events"][-6:]]
    return {"on": {"struct": struct_on(), "guard": guard_on(), "audit": audit_on()},
            "totals": dict(data["totals"]), "pending": sum(1 for e in data["keeps"] if not e.get("audited")),
            "events": ev}
