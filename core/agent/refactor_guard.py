"""Preserve behavior when ETHER only intends to clean up lint or type annotations."""

from __future__ import annotations
import ast
import copy
import itertools
import random
import re
from collections import Counter
from typing import Any, Dict, List, Optional

REFACTOR_PREFIXES = ("SIM", "C4", "PERF", "FURB", "RUF", "UP", "PIE", "RET", "PLR", "PLC", "mypy:")


def refactor_goal(goal: Optional[Dict[str, Any]]) -> str:
    if not isinstance(goal, dict):
        return ""
    rule = str(goal.get("rule") or "")
    if not rule:
        gid = str(goal.get("id") or "")
        parts = gid.split("_", 2)
        if len(parts) > 1 and parts[0] == "lint":
            rule = parts[1]
        elif gid.startswith("type_"):
            rule = "mypy:"
    if rule.startswith(REFACTOR_PREFIXES):
        return rule
    return ""


def _atom(n):
    return ast.unparse(n)


def _bool_call(n) -> bool:
    return (
        isinstance(n, ast.Call)
        and isinstance(n.func, ast.Name)
        and n.func.id == "bool"
        and len(n.args) == 1
        and not n.keywords
    )


# Batch 31: calls a correct fix for the rule is expected to remove (measured on ruff's own fixes).
# Anything else a "cleanup" drops is still treated as a behaviour change.
RULE_CALL_LOSS: Dict[str, frozenset] = {
    "C400": frozenset({"list"}), "C401": frozenset({"set"}), "C402": frozenset({"dict"}),
    "C403": frozenset({"set"}), "C404": frozenset({"dict"}), "C405": frozenset({"set"}),
    "C406": frozenset({"dict"}), "C408": frozenset({"dict", "list", "tuple"}),
    "C409": frozenset({"tuple"}), "C410": frozenset({"list"}), "C411": frozenset({"list"}),
    "C413": frozenset({"list", "reversed"}), "C414": frozenset({"list", "sorted", "tuple", "set"}),
    "C416": None, "C417": None, "C419": None, "C420": None,  # None: any comprehension rewrite
    "FURB192": frozenset({"sorted"}), "RUF046": frozenset({"int"}),
    "FURB188": frozenset({"startswith", "endswith", "len"}),
    "PERF401": frozenset({"append", "extend"}), "PERF402": frozenset({"append", "extend"}),
    "PERF102": frozenset({"items"}), "SIM210": frozenset(), "SIM118": frozenset({"keys"}),
    "UP018": frozenset({"str", "int", "float", "bool", "bytes"}),
}


def allowed_call_loss(rule: str):
    """Calls a correct fix for rule may drop; None = any (comprehension rewrites)."""
    return RULE_CALL_LOSS.get(rule, frozenset())


_NEG = {ast.IsNot: ast.Is, ast.NotIn: ast.In, ast.NotEq: ast.Eq}


def _boolish(v) -> bool:
    return (
        isinstance(v, (ast.BoolOp, ast.Compare))
        or (isinstance(v, ast.UnaryOp) and isinstance(v.op, ast.Not))
        or (isinstance(v, ast.Constant) and isinstance(v.value, bool))
        or _bool_call(v)
    )


def is_predicate(fn) -> bool:
    """Every return in fn (outside nested defs) returns a truth value: a SIM103-style predicate."""
    rets = []

    def walk(n):
        for c in ast.iter_child_nodes(n):
            if isinstance(c, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef, ast.Lambda)):
                continue
            if isinstance(c, ast.Return):
                rets.append(c.value)
            walk(c)

    walk(fn)
    return bool(rets) and all(v is not None and _boolish(v) for v in rets)


def analyze(fn, predicate: bool = False):
    atoms = {}

    def atom(n):
        k = _atom(n)
        atoms.setdefault(k, len(atoms))
        return ("atom", k)

    def cond(n):
        if isinstance(n, ast.Constant):
            if isinstance(n.value, (bool, type(None))):
                return ("const", bool(n.value))
        if isinstance(n, ast.UnaryOp) and isinstance(n.op, ast.Not):
            return ("not", cond(n.operand))
        if _bool_call(n):
            return cond(n.args[0])
        if isinstance(n, ast.Compare) and len(n.ops) == 1 and type(n.ops[0]) in _NEG:
            pos = ast.Compare(left=n.left, ops=[_NEG[type(n.ops[0])]()], comparators=n.comparators)
            return ("not", atom(pos))  # x is not y == not (x is y): same atom both ways  # bool(x) has the truth value of x (canonical SIM103/SIM210 fixes)
        if isinstance(n, ast.BoolOp):
            return ("and" if isinstance(n.op, ast.And) else "or", [cond(v) for v in n.values])
        return atom(n)

    paths = [(("const", True), [], False)]

    def both(a, b):
        return ("and", [a, b])

    def block(stmts, paths):
        for s in stmts:
            new = []
            for c, ev, stopped in paths:
                if stopped:
                    new.append((c, ev, True))
                    continue
                if isinstance(s, ast.If):
                    t = cond(s.test)
                    new += block(s.body, [(both(c, t), list(ev), False)])
                    new += block(s.orelse, [(both(c, ("not", t)), list(ev), False)])
                elif isinstance(s, ast.Return):
                    v = s.value
                    if (
                        isinstance(v, (ast.BoolOp, ast.Compare))
                        or (isinstance(v, ast.UnaryOp) and isinstance(v.op, ast.Not))
                        or (isinstance(v, ast.Constant) and isinstance(v.value, bool))
                        or _bool_call(v)
                        or (predicate and v is not None)
                    ):
                        t = cond(v)
                        new.append((both(c, t), ev + ["return:True"], True))
                        new.append((both(c, ("not", t)), ev + ["return:False"], True))
                    else:
                        new.append(
                            (c, ev + ["return:" + ("" if v is None else ast.unparse(v))], True)
                        )
                elif isinstance(s, (ast.For, ast.While, ast.AsyncFor)):
                    head = ast.unparse(
                        ast.copy_location(
                            type(s)(
                                **{
                                    k: [] if k in ("body", "orelse") else getattr(s, k)
                                    for k in s._fields
                                }
                            ),
                            s,
                        )
                    )
                    p = [(c, ev + ["start:" + head], False)]
                    p = block(s.body, p)
                    p = [(pc, pe + ["end loop"], ps) for pc, pe, ps in p]
                    new += block(s.orelse, p)
                elif isinstance(s, (ast.With, ast.AsyncWith)):
                    head = ", ".join((ast.unparse(i) for i in s.items))
                    p = block(s.body, [(c, ev + ["with:" + head], False)])
                    new += [(pc, pe + ["end with"], ps) for pc, pe, ps in p]
                else:
                    new.append((c, ev + [ast.unparse(s)], False))
                if len(new) > 256:
                    raise ValueError("too many paths")
            paths = new
        return paths

    paths = block(body(fn), paths)
    return (paths, atoms)


def evl(f, a):
    k = f[0]
    if k == "const":
        return f[1]
    if k == "atom":
        return a[f[1]]
    if k == "not":
        return not evl(f[1], a)
    if k == "and":
        return all((evl(x, a) for x in f[1]))
    if k == "or":
        return any((evl(x, a) for x in f[1]))


def body(fn):
    b = list(fn.body)
    if (
        b
        and isinstance(b[0], ast.Expr)
        and isinstance(b[0].value, ast.Constant)
        and isinstance(b[0].value.value, str)
    ):
        b = b[1:]
    return b


def allfuncs(t):
    out = {}

    def walk(n, p=""):
        for c in ast.iter_child_nodes(n):
            if isinstance(c, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
                q = p + c.name
                out[q] = c
                walk(c, q + ".")
            else:
                walk(c, p)

    walk(t)
    return out


def logic_diff(o, a):
    if isinstance(o, ast.ClassDef) or isinstance(a, ast.ClassDef):
        return False
    ob, ab = (body(o), body(a))
    od = [ast.dump(x) for x in ob]
    ad = [ast.dump(x) for x in ab]
    start = 0
    while start < min(len(od), len(ad)) and od[start] == ad[start]:
        start += 1
    end = 0
    while end < min(len(od), len(ad)) - start and od[-1 - end] == ad[-1 - end]:
        end += 1
    os_ = ob[start : len(ob) - end if end else len(ob)]
    as_ = ab[start : len(ab) - end if end else len(ab)]
    try:
        x = copy.copy(o)
        y = copy.copy(a)
        x.body = os_ or [ast.Pass()]
        y.body = as_ or [ast.Pass()]
        pred = is_predicate(o)
        px, ax = analyze(x, predicate=pred)
        py, ay = analyze(y, predicate=pred)
    except Exception:
        return None
    keys = sorted(set(ax) | set(ay))
    if len(keys) <= 10:
        it = itertools.product([False, True], repeat=len(keys))
    else:
        rng = random.Random(0)
        it = (tuple((rng.choice([False, True]) for _ in keys)) for _ in range(256))
    for bits in it:
        ass = dict(zip(keys, bits))
        rx = {tuple(e) for c, e, _ in px if evl(c, ass)}
        ry = {tuple(e) for c, e, _ in py if evl(c, ass)}
        if rx != ry:
            return True
    return False


class Sub(ast.NodeTransformer):
    def __init__(self, name, value):
        self.name = name
        self.value = value

    def visit_Name(self, n):
        if n.id == self.name and isinstance(n.ctx, ast.Load):
            return copy.deepcopy(self.value)
        return n


def optimized(o, a):
    o = copy.deepcopy(o)
    a = copy.deepcopy(a)

    def names(fn):
        return {n.id for n in ast.walk(fn) if isinstance(n, ast.Name)}

    added = names(a) - names(o)

    class Inline(ast.NodeTransformer):
        def generic_visit(self, node):
            for field, val in ast.iter_fields(node):
                if isinstance(val, list):
                    out = []
                    for i, item in enumerate(val):
                        if (
                            isinstance(item, ast.AST)
                            and isinstance(item, ast.Assign)
                            and (len(item.targets) == 1)
                            and isinstance(item.targets[0], ast.Name)
                            and (item.targets[0].id in added)
                        ):
                            name = item.targets[0].id
                            stores = [
                                n
                                for n in ast.walk(a)
                                if isinstance(n, ast.Name)
                                and isinstance(n.ctx, ast.Store)
                                and (n.id == name)
                            ]
                            if len(stores) == 1:
                                for later in val[i + 1 :]:
                                    if isinstance(later, ast.AST):
                                        Sub(name, item.value).visit(later)
                                continue
                        out.append(self.visit(item) if isinstance(item, ast.AST) else item)
                    setattr(node, field, out)
                elif isinstance(val, ast.AST):
                    setattr(node, field, self.visit(val))
            return node

    a = Inline().visit(a)
    return logic_diff(o, a)


def _params(fn):
    a = fn.args
    return (
        [x.arg for x in a.posonlyargs],
        [x.arg for x in a.args],
        a.vararg.arg if a.vararg else None,
        [x.arg for x in a.kwonlyargs],
        a.kwarg.arg if a.kwarg else None,
    )


def _strip_annotations(fn):
    fn = copy.deepcopy(fn)
    for n in ast.walk(fn):
        if isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef)):
            n.returns = None
        elif isinstance(n, ast.arg):
            n.annotation = None
        elif isinstance(n, ast.AnnAssign) and n.value is not None:
            n.annotation = ast.Constant(value=None)
    return fn


def _tokens(fn):
    c = Counter()
    for n in ast.walk(_strip_annotations(fn)):
        if isinstance(n, ast.Name):
            c["name", n.id] += 1
        elif isinstance(n, ast.Attribute):
            c["attr", n.attr] += 1
        elif isinstance(n, ast.Constant):
            c["const", repr(n.value)] += 1
    return c


def _plain_strings(tree):
    inside = set()
    for n in ast.walk(tree):
        if isinstance(n, ast.JoinedStr):
            for x in ast.walk(n):
                inside.add(id(x))
    return Counter(
        (
            n.value
            for n in ast.walk(tree)
            if isinstance(n, ast.Constant) and isinstance(n.value, str) and (id(n) not in inside)
        )
    )


def _percent_operands(tree):
    c = Counter()
    for n in ast.walk(tree):
        if (
            isinstance(n, ast.BinOp)
            and isinstance(n.op, ast.Mod)
            and isinstance(n.left, ast.Constant)
            and isinstance(n.left.value, str)
        ):
            vals = n.right.elts if isinstance(n.right, ast.Tuple) else [n.right]
            for v in vals:
                c[ast.unparse(v)] += 1
    return c


def _interpolations(tree):
    c = Counter()
    for n in ast.walk(tree):
        if isinstance(n, ast.FormattedValue):
            c[ast.unparse(n.value)] += 1
        elif (
            isinstance(n, ast.Call)
            and isinstance(n.func, ast.Attribute)
            and (n.func.attr == "format")
        ):
            for v in list(n.args) + [k.value for k in n.keywords]:
                c[ast.unparse(v)] += 1
    return c + _percent_operands(tree)


class _HideChildren(ast.NodeTransformer):
    def __init__(self):
        self.root = True

    def generic_visit(self, node):
        if not self.root and isinstance(
            node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)
        ):
            return ast.copy_location(
                ast.Expr(value=ast.Constant(value="nested:" + node.name)), node
            )
        self.root = False
        return super().generic_visit(node)


def _calls(fn):
    calls = set()
    for n in ast.walk(_strip_annotations(fn)):
        if isinstance(n, ast.Call):
            calls.add(ast.unparse(n.func).rsplit(".", 1)[-1])
    return calls


def check(
    original: ast.AST, after: ast.AST, goal: Optional[Dict[str, Any]], rel: str = ""
) -> List[str]:
    rule = refactor_goal(goal)
    if not rule:
        return []
    if rel.replace("\\", "/") == "core/verifier.py":
        return ["core/verifier.py is protected from automated lint and type edits"]
    out: List[str] = []
    old, new = (allfuncs(original), allfuncs(after))
    for q, o in old.items():
        a = new.get(q)
        if a is None or isinstance(o, ast.ClassDef) or isinstance(a, ast.ClassDef):
            continue
        if ast.dump(o) == ast.dump(a):
            continue
        if _params(o) != _params(a):
            out.append(f"{rule} cleanup changes the parameters of {q}()")
        xo, yo = (
            _tokens(_HideChildren().visit(copy.deepcopy(o))),
            _tokens(_HideChildren().visit(copy.deepcopy(a))),
        )
        own_lost = sum((xo - yo).values())
        if own_lost >= 3 and own_lost >= 0.45 * max(1, sum(xo.values())):
            out.append(
                f"{rule} cleanup rewrites {q}() ({own_lost} of {sum(xo.values())} names and literals lost)"
            )
        lost_calls = _calls(_HideChildren().visit(copy.deepcopy(o))) - _calls(
            _HideChildren().visit(copy.deepcopy(a))
        )
        allowed = allowed_call_loss(rule)
        if allowed is not None:
            lost_calls = lost_calls - allowed
        if lost_calls and allowed is not None:
            out.append(
                f"{rule} cleanup removes calls from {q}(): " + ", ".join(sorted(lost_calls)[:5])
            )
        if rule in ("SIM102", "SIM103", "SIM114"):
            ho = _HideChildren().visit(copy.deepcopy(o))
            ha = _HideChildren().visit(copy.deepcopy(a))
            if ast.dump(ho) != ast.dump(ha) and optimized(ho, ha) is True:
                out.append(f"{rule} cleanup may change the behavior or conditions of {q}()")
    if rule == "UP031":
        before = _interpolations(original)
        now = _interpolations(after)
        missing = before - now
        if missing:
            out.append("UP031 cleanup drops formatted values: " + ", ".join(sorted(missing)[:5]))
        names = {n.id for n in ast.walk(after) if isinstance(n, ast.Name)}
        names |= {n.arg for n in ast.walk(after) if isinstance(n, ast.arg)}
        for literal in _plain_strings(after) - _plain_strings(original):
            for expr in re.findall(
                "\\{([A-Za-z_][A-Za-z0-9_.]*)(?:![rsa])?(?::[^{}]*)?\\}", literal
            ):
                if expr.split(".")[0] in names:
                    out.append("UP031 cleanup leaves an unformatted placeholder: " + expr)
                    break
    return list(dict.fromkeys(out))
