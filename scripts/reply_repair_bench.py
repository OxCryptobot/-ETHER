#!/usr/bin/env python3
"""Batch 18 benchmark: how many broken model replies become parseable / applicable with the deterministic repairs.

The host never published reply texts, so the replies are synthetic: real windows and functions from this repo,
broken the way the recorded rows broke (error classes weighted by the counts in tests/fixtures/batch18/rows.json:
"no edit: syntax: ..." for span windows, "no function" for whole-function replies). Each case is applied twice
with the production code: span_edit.apply(repair=False / True) and goal_source.extract_function(repair=False /
True). "applicable" = the edit compiles into the file with the target intact (the state in which the honest gate
would run it). "exact" = the repaired file equals the file from the unbroken reply (only possible for the indent
class; a cut-off reply loses its tail, so its repair is a different, compilable edit the gate must judge).

usage: python scripts/reply_repair_bench.py [--n 600] [--seed 18] [--json out.json]
"""
from __future__ import annotations

import argparse
import ast
import io
import json
import random
import sys
import tempfile
import tokenize
from collections import Counter
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from core.agent import goal_source as gs  # noqa: E402
from core.agent import span_edit  # noqa: E402

ROWS = ROOT / "tests" / "fixtures" / "batch18" / "rows.json"
SPAN_CLASSES = {  # phrase in the recorded "no edit: syntax: ..." note (published as a slug) -> class
    "unexpected indent": "unexpected_indent",
    "was never closed": "never_closed",
    "closing parenthesis": "paren_mismatch",
    "unterminated triple-quoted": "unterminated_triple",
    "expected an indented block": "expected_block",
    "unterminated string": "unterminated_string",
}
TRUNC = {"never_closed", "unterminated_triple", "expected_block", "unterminated_string"}


def recorded_weights(rows_path: Path = ROWS) -> Counter:
    rows = json.loads(rows_path.read_text(encoding="utf-8"))
    out: Counter = Counter()
    for r in rows:
        note = str(r.get("note") or "").replace("_", " ")
        if note.startswith("no edit: syntax:"):
            out[next((c for k, c in SPAN_CLASSES.items() if k in note), "other")] += 1
        elif note == "no function":
            out["no_function"] += 1
    return out


def functions(limit_files: int = 400):
    """(rel, source, FunctionDef) for real functions of 12..120 lines."""
    files = sorted(p for p in (ROOT / "core").rglob("*.py") if "__pycache__" not in p.parts)[:limit_files]
    for p in files:
        try:
            src = p.read_text(encoding="utf-8")
            tree = ast.parse(src)
        except Exception:
            continue
        for node in tree.body:
            if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
                lineno = node.lineno
                end_lineno = getattr(node, 'end_lineno', None)
                if end_lineno is not None:
                    line_count = end_lineno - lineno
                    if 12 <= line_count <= 120:
                        yield str(p.relative_to(ROOT)), src, node
                else:
                    continue


def _tokens(text: str):
    try:
        return list(tokenize.generate_tokens(io.StringIO(text).readline))
    except (tokenize.TokenError, IndentationError, SyntaxError):
        return []


def _offset(lines, row, col):
    return sum(len(x) + 1 for x in lines[: row - 1]) + col


def cut_points(text: str, cls: str):
    """Character offsets where cutting the reply produces the class's error."""
    lines = text.split("\n")
    toks = _tokens(text + "\n")
    pts = []
    if cls == "never_closed":
        depth = 0
        for t in toks:
            if t.type == tokenize.OP and t.string in "([{":
                depth += 1
                pts.append(_offset(lines, *t.end))
            elif t.type == tokenize.OP and t.string in ")]}":
                depth -= 1
            elif depth > 0 and t.type in (tokenize.NAME, tokenize.NUMBER):
                pts.append(_offset(lines, *t.end))
    elif cls in ("unterminated_triple", "unterminated_string"):
        for t in toks:
            if t.type == tokenize.STRING:
                body = t.string.lstrip("rbfuRBFU")
                triple = body[:3] in ('"""', "'''")
                if (triple and cls == "unterminated_triple") or (
                        not triple and cls == "unterminated_string" and t.start[0] == t.end[0]):
                    a = _offset(lines, *t.start) + (len(t.string) - len(body)) + (3 if triple else 1)
                    b = _offset(lines, *t.end) - (3 if triple else 1)
                    if b - a >= 2:
                        pts.append((a + b) // 2)
    elif cls == "expected_block":
        off = 0
        for line in lines[:-1]:
            if line.rstrip().endswith(":") and not line.lstrip().startswith("#"):
                pts.append(off + len(line))
            off += len(line) + 1
    return pts


def corrupt(text: str, cls: str, rnd: random.Random):
    """The broken reply, or None when this text cannot show the class."""
    lines = text.split("\n")
    if cls in TRUNC:
        pts = cut_points(text, cls)
        if not pts:
            return None
        return text[: rnd.choice(pts)].rstrip("\n")
    if cls == "unexpected_indent":
        body = [i for i, x in enumerate(lines) if x.strip()]
        if len(body) < 2:
            return None
        if rnd.random() < 0.5:  # the first line aligned with the marker, the rest kept their indent
            return "\n".join([lines[body[0]].lstrip()] + lines[body[0] + 1:])
        i = rnd.choice(body[1:])  # one stray line pushed right
        return "\n".join(lines[:i] + ["    " + lines[i]] + lines[i + 1:])
    if cls == "paren_mismatch":
        toks = [t for t in _tokens(text + "\n") if t.type == tokenize.OP and t.string in ")]}"]
        if not toks:
            return None
        t = rnd.choice(toks)
        swap = {")": "]", "]": ")", "}": ")"}[t.string]
        off = _offset(lines, *t.start)
        return text[:off] + swap + text[off + 1:]
    return None


def span_case(rel, src, node, rnd):
    lines = src.splitlines()
    start, end = node.lineno, node.end_lineno
    anchor = rnd.randint(start + 1, end)
    lo, hi = span_edit.window(start, end, anchor)
    old = lines[lo - 1: hi]
    if len(old) < span_edit.MIN_SPAN_LINES:
        return None
    ind = min((len(x) - len(x.lstrip()) for x in old if x.strip()), default=0)
    reply = "\n".join(old + [" " * ind + "pass  # bench edit"])  # a minimal real change at the window's indent
    goal = {"id": "bench", "file": rel, "symbol": node.name, "kind": "fix_test",
            "span": {"start": lo, "end": hi, "sha": span_edit.sha("\n".join(old))}}
    return goal, reply


def run_span(root: Path, goal, broken, reply):
    (root / goal["file"]).parent.mkdir(parents=True, exist_ok=True)
    path = root / goal["file"]
    original = (ROOT / goal["file"]).read_text(encoding="utf-8")
    path.write_text(original, encoding="utf-8")
    if not span_edit.apply(root, goal, reply).get("ok"):
        return None  # the unbroken reply does not fit this window (protected file, open expression): no case
    want = path.read_text(encoding="utf-8")
    out = {}
    for mode in (False, True):
        path.write_text(original, encoding="utf-8")
        res = span_edit.apply(root, goal, broken, repair=mode)
        out[mode] = (bool(res.get("ok")), path.read_text(encoding="utf-8") == want if res.get("ok") else False,
                     res.get("repair") or "", str(res.get("reason") or ""))
    return out


def fn_case(src, node, cls, rnd):
    text = "\n".join(src.splitlines()[node.lineno - 1: node.end_lineno])
    first = text.split("\n")[0]
    text = "\n".join(x[len(first) - len(first.lstrip()):] for x in text.split("\n"))
    if cls == "unexpected_indent":
        return None  # the function path re-indents itself; the recorded indent errors are span rows
    broken = corrupt(text, cls, rnd)
    if broken is None:
        return None
    return node.name, "Here is the fix:\n```python\n" + broken, text


def bench(n: int = 600, seed: int = 18):
    rnd = random.Random(seed)
    weights = recorded_weights()
    span_w = {k: v for k, v in weights.items() if k in set(SPAN_CLASSES.values())}
    classes, wts = zip(*sorted(span_w.items()), strict=True)
    funcs = list(functions())
    rnd.shuffle(funcs)
    span = {c: Counter() for c in classes}
    fn = {c: Counter() for c in classes if c != "unexpected_indent"}
    kinds: Counter = Counter()
    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp)
        i = 0
        while sum(c["n"] for c in span.values()) < n and i < 50 * n:
            rel, src, node = funcs[i % len(funcs)]
            i += 1
            cls = rnd.choices(classes, weights=wts)[0]
            case = span_case(rel, src, node, rnd)
            if case:
                goal, reply = case
                broken = corrupt(reply, cls, rnd)
                if broken is not None and broken.strip():
                    r = run_span(root, goal, broken, reply)
                    if r is None or r[False][0]:
                        continue  # the break did not break this window (e.g. a cut at a block end): not a case
                    c = span[cls]
                    c["n"] += 1
                    c["after_ok"] += r[True][0]
                    c["after_exact"] += r[True][1]
                    if r[True][2]:
                        kinds[r[True][2]] += 1
            if cls in fn and fn[cls]["n"] < n // len(classes):
                fc = fn_case(src, node, cls, rnd)
                if fc:
                    name, reply_text, _ = fc
                    before = bool(gs.extract_function(reply_text, name, repair=False))
                    if not before:
                        after = bool(gs.extract_function(reply_text, name, repair=True))
                        fn[cls]["n"] += 1
                        fn[cls]["after_ok"] += after
    def summ(d, w):
        tot_w = sum(w.get(c, 0) for c in d if d[c]["n"])
        rate = sum(w.get(c, 0) * d[c]["after_ok"] / d[c]["n"] for c in d if d[c]["n"]) / max(1, tot_w)
        return {"by_class": {c: {"n": d[c]["n"], "applicable_after": d[c]["after_ok"],
                                 "exact_after": d[c].get("after_exact", 0),
                                 "rate": round(d[c]["after_ok"] / d[c]["n"], 3) if d[c]["n"] else None}
                             for c in d},
                "weighted_rate": round(rate, 3)}
    s = summ(span, span_w)
    f = summ(fn, {k: v for k, v in span_w.items() if k in fn})
    recorded = sum(span_w.values())
    return {"recorded": dict(weights), "span": s, "function": f, "repair_kinds": dict(kinds.most_common()),
            "span_rows_recoverable_est": round(s["weighted_rate"] * recorded, 1), "span_rows_recorded": recorded,
            "note": "before = 0 applicable for every case by construction (each case failed span_edit.apply / "
                    "extract_function without repair). Estimates: synthetic breaks on real code, weighted by the "
                    "recorded error classes."}


def main(argv=None) -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--n", type=int, default=600)
    ap.add_argument("--seed", type=int, default=18)
    ap.add_argument("--json", default="")
    a = ap.parse_args(argv)
    out = bench(a.n, a.seed)
    text = json.dumps(out, indent=2)
    if a.json:
        Path(a.json).write_text(text + "\n", encoding="utf-8")
    print(text)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
