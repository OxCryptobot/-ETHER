"""Sub-function (span) goals for targets too large to rewrite in one reply (batch 6).

A function whose full text does not fit the reply cap used to be dropped ("too_large"). With
ETHER_SPAN_EDIT=1 (default on) such a goal gets a window of at most SPAN_LINES lines inside the
function, anchored on evidence: the deepest traceback frame inside it, else the line whose
string literals / names best match the failing assert. The model sees the window between
markers (plus a few read-only lines around it) and replies with replacement lines for the
window only. Apply checks the window text is unchanged since the scan (sha), re-indents,
compiles, keeps the function's name, and refuses protected paths. The gate is unchanged:
target test + siblings + guard suite, revert on any failure. Generate-only never counts.

Batch 15 (stale span): the span (lines + sha) is computed at scan time and persisted in the goal index.
When the file changed after the scan (a keep, a pull, a restore, a leaked edit) or a re-scan re-targeted the
goal but kept the old span, every attempt showed the model the CURRENT lines and then refused the reply
because the scan-time sha no longer matched ("no edit: stale span"; 70 of 951 graded host attempts).
rebase() now re-anchors the span on the current file right before the prompt is built: unchanged window ->
as is; the same text moved inside the function (unique) -> relocated; target now fits a whole-function reply
-> span dropped; else a window of the same size on the anchor's offset from the def. The sha is the sha of
the text the model is shown, so apply() still only replaces exactly what the prompt showed. If the file
changes between prompt and apply, apply() relocates the shown text (exact, then whitespace-normalised),
only on a unique match inside the target; anything ambiguous stays "stale span". ETHER_SPAN_REBASE=0 turns
rebase off.
"""
from __future__ import annotations

import ast
import hashlib
import os
import re
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

SPAN_LINES = 30
MIN_SPAN_LINES = 6
CONTEXT_LINES = 4
MARK_START = "# >>> EDIT START"
MARK_END = "# <<< EDIT END"
STOP = {"assert", "self", "None", "True", "False", "return", "import", "from", "test", "tests", "AssertionError",
        "where", "lower", "with", "text", "json", "dict", "list", "str", "len", "def", "for", "and", "not"}


def enabled() -> bool:
    return os.getenv("ETHER_SPAN_EDIT", "1") == "1"


def rebase_on() -> bool:
    return os.getenv("ETHER_SPAN_REBASE", "1").strip().lower() not in ("0", "off", "false", "no")


def _func_node(tree: ast.Module, symbol: str):
    body, node = tree.body, None
    for name in symbol.split("."):
        node = next((n for n in body if isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef))
                     and n.name == name), None)
        if node is None:
            return None
        body = getattr(node, "body", [])
    return node if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)) else None


def _range(tree: ast.Module, goal: Dict[str, Any]) -> Optional[Tuple[int, int]]:
    """(first, last) line of the target: a function, or a module-level assignment (symbol_kind=assign)."""
    if goal.get("symbol_kind") == "assign":
        from core.agent.goal_source import _assign_span

        return _assign_span(tree, goal["symbol"])
    node = _func_node(tree, goal["symbol"])
    if node is None:
        return None
    return min([node.lineno] + [d.lineno for d in node.decorator_list]), node.end_lineno or node.lineno


def sha(text: str) -> str:
    return hashlib.sha1(text.encode("utf-8")).hexdigest()[:16]


def evidence_words(text: str, test_src: str = "") -> List[str]:
    """Literals and identifiers from the failing assert lines (E lines + the assert in the test)."""
    lines = [ln for ln in (text or "").splitlines() if ln.lstrip().startswith(("E ", "assert ")) or "assert " in ln]
    lines += [ln for ln in (test_src or "").splitlines() if "assert " in ln]
    words: List[str] = []
    for ln in lines:
        for lit in re.findall(r"""["']([^"'\n]{3,60})["']""", ln):
            words.append(lit)
        for ident in re.findall(r"\b[A-Za-z_][A-Za-z0-9_]{3,}\b", ln):
            if ident not in STOP:
                words.append(ident)
    seen, out = set(), []
    for w in words:
        if w not in seen:
            seen.add(w)
            out.append(w)
    return out[:40]


def assert_words(root: Path, nodeid: str, text: str) -> List[str]:
    """Literals/identifiers of the test's own failing line (the deepest frame in the test file)."""
    rel = nodeid.split("::", 1)[0]
    hits = re.findall(rf"^{re.escape(rel)}:(\d+):", text or "", re.M)
    if not hits:
        return []
    try:
        line = (Path(root) / rel).read_text(encoding="utf-8").splitlines()[int(hits[-1]) - 1]
    except Exception:
        return []
    return evidence_words("", line)


def anchor_line(lines: List[str], start: int, end: int, words: List[str], min_score: float = 1.0) -> Optional[int]:
    """1-based line in [start, end] with the most evidence hits (literals weigh 2), or None."""
    best, best_score = None, 0.0
    for i in range(start, end + 1):
        ln = lines[i - 1]
        score = 0.0
        for w in words:
            if not w:
                continue
            if f'"{w}"' in ln or f"'{w}'" in ln:
                score += 2.0
            elif re.search(rf"\b{re.escape(w)}\b", ln):
                score += 1.0
        if score > best_score:
            best, best_score = i, score
    return best if best_score >= min_score else None


def window(start: int, end: int, anchor: int, n: int = SPAN_LINES) -> Tuple[int, int]:
    """n-line window inside the function body around the anchor (never the def line)."""
    body_start = start + 1
    lo = max(body_start, anchor - n // 3)
    hi = min(end, lo + n - 1)
    lo = max(body_start, min(lo, hi - n + 1))
    return lo, hi


def make_span(root: Path, goal: Dict[str, Any], text: str, test_src: str = "",
              frame_line: Optional[int] = None, words: Optional[List[str]] = None,
              min_score: float = 1.0, cap_tokens: Optional[int] = None) -> Optional[Dict[str, Any]]:
    """The goal with a "span" added, or None when there is no evidence anchor in the function."""
    from core.agent.goal_quality import protected

    if not enabled() or protected(goal.get("file", "")):
        return None
    path = Path(root) / goal["file"]
    try:
        src = path.read_text(encoding="utf-8")
        tree = ast.parse(src)
    except Exception:
        return None
    rng = _range(tree, goal)
    if rng is None:
        return None
    start, end = rng
    lines = src.splitlines()
    anchor = frame_line if frame_line and start < frame_line <= end else None
    via = "frame"
    if anchor is None:
        anchor = anchor_line(lines, start + 1, end, words if words is not None else evidence_words(text, test_src),
                             min_score=min_score)
        via = "assert_literal" if words is not None else "evidence"
    if anchor is None:
        return None
    n = SPAN_LINES
    while True:
        lo, hi = window(start, end, anchor, n)
        block = "\n".join(lines[lo - 1: hi])
        if cap_tokens is None or int((len(block) / 3.3 + 1) * 1.1) <= cap_tokens or n <= MIN_SPAN_LINES:
            break
        n = max(MIN_SPAN_LINES, n * 2 // 3)
    return {**goal, "span": {"start": lo, "end": hi, "anchor": anchor, "anchor_via": via, "sha": sha(block),
                             "func_start": start, "func_end": end}}


def span_text(root: Path, goal: Dict[str, Any]) -> str:
    sp = goal["span"]
    try:
        lines = (Path(root) / goal["file"]).read_text(encoding="utf-8").splitlines()
    except Exception:
        return ""
    return "\n".join(lines[sp["start"] - 1: sp["end"]])


def fits(root: Path, goal: Dict[str, Any], reply_max: int, est_tokens) -> bool:
    cur = span_text(root, goal)
    return bool(cur) and int(est_tokens(cur) * 1.1) <= reply_max


def context_block(root: Path, goal: Dict[str, Any], bare: bool = False) -> str:
    """def line, read-only lines around the window, and the window between markers.

    bare=True (the no_context arm): only the marked window. The window is the edit target, not
    workspace context, so an ablation arm must never hide it (else no reply can be applied).
    """
    sp = goal["span"]
    lines = (Path(root) / goal["file"]).read_text(encoding="utf-8").splitlines()
    if bare:
        return "\n".join([MARK_START + f" (lines {sp['start']}-{sp['end']})"] +
                         lines[sp["start"] - 1: sp["end"]] + [MARK_END])
    head = lines[sp["func_start"] - 1]
    before = lines[max(sp["func_start"], sp["start"] - 1 - CONTEXT_LINES): sp["start"] - 1]
    after = lines[sp["end"]: min(sp["func_end"], sp["end"] + CONTEXT_LINES)]
    out = [head, "    ..."] + before + [MARK_START + f" (lines {sp['start']}-{sp['end']})"] + \
        lines[sp["start"] - 1: sp["end"]] + [MARK_END] + after + ["    ..."]
    return "\n".join(out)


def prompt_tail(goal: Dict[str, Any]) -> str:
    sp = goal["span"]
    return (f"Reply with ONLY the replacement for lines {sp['start']}-{sp['end']} of `{goal['symbol']}` "
            f"(the lines between `{MARK_START}` and `{MARK_END}`), same indentation, no markdown. "
            "Everything outside the markers stays as it is.\n")


def extract(reply: str) -> str:
    text = re.sub(r"```(?:python)?", "", (reply or "").replace("\r\n", "\n"))
    if MARK_START in text:
        text = text.split(MARK_START, 1)[1]
        text = text.split("\n", 1)[1] if "\n" in text else ""
    if MARK_END in text:
        text = text.split(MARK_END, 1)[0]
    lines = text.split("\n")
    while lines and not lines[0].strip():
        lines.pop(0)
    while lines and not lines[-1].strip():
        lines.pop()
    return "\n".join(lines)


def _block(lines: List[str], lo: int, hi: int) -> str:
    return "\n".join(lines[lo - 1: hi])


def rebase(root: Path, goal: Dict[str, Any], fits=None) -> Tuple[Dict[str, Any], Dict[str, Any]]:
    """(goal re-anchored on the current file, info). Never edits anything.

    info["rebase"]: fresh | relocated | whole_function | rewindowed | no_target | unreadable | off | none.
    fits(goal_without_span) -> bool decides whether the target now fits a whole-function reply
    (default: goal_source.fits_reply on root).
    """
    sp = goal.get("span")
    if not sp:
        return goal, {"rebase": "none"}
    if not rebase_on():
        return goal, {"rebase": "off"}
    try:
        src = (Path(root) / goal["file"]).read_text(encoding="utf-8")
        tree = ast.parse(src)
    except Exception:
        return goal, {"rebase": "unreadable"}
    rng = _range(tree, goal)
    if rng is None:
        return goal, {"rebase": "no_target"}  # apply() refuses; the scan drops the goal
    start, end = rng
    lines = src.splitlines()
    old_lo, old_hi = int(sp.get("start") or 0), int(sp.get("end") or 0)
    n = max(MIN_SPAN_LINES, old_hi - old_lo + 1) if old_hi >= old_lo > 0 else SPAN_LINES
    base = {k: v for k, v in goal.items() if k != "span"}

    def made(lo: int, hi: int, anchor: int, how: str) -> Tuple[Dict[str, Any], Dict[str, Any]]:
        block = _block(lines, lo, hi)
        new = {**sp, "start": lo, "end": hi, "anchor": min(max(anchor, lo), hi), "sha": sha(block), "text": block,
               "func_start": start, "func_end": end}
        if how != "fresh":
            new["rebased"] = how
        return {**goal, "span": new}, {"rebase": how, "from": [old_lo, old_hi], "to": [lo, hi]}

    if start < old_lo <= old_hi <= end and sha(_block(lines, old_lo, old_hi)) == sp.get("sha"):
        return made(old_lo, old_hi, int(sp.get("anchor") or old_lo), "fresh")
    width = old_hi - old_lo + 1
    if width > 0 and sp.get("sha"):
        hits = [i for i in range(start + 1, end - width + 2) if sha(_block(lines, i, i + width - 1)) == sp["sha"]]
        if len(hits) == 1:
            lo = hits[0]
            return made(lo, lo + width - 1, int(sp.get("anchor") or old_lo) + (lo - old_lo), "relocated")
    if fits is None:
        from core.agent.goal_source import fits_reply

        def fits(g: Dict[str, Any]) -> bool:
            return fits_reply(root, g)
    try:
        whole = bool(fits(base))
    except Exception:
        whole = False
    if whole:
        return base, {"rebase": "whole_function", "from": [old_lo, old_hi]}
    if end - start < 2:
        return goal, {"rebase": "no_target"}
    off = int(sp.get("anchor") or old_lo or start + 1) - int(sp.get("func_start") or start)
    anchor = min(max(start + 1, start + off), end)
    lo, hi = window(start, end, anchor, n)
    return made(lo, hi, anchor, "rewindowed")


def _relocate(lines: List[str], sp: Dict[str, Any], rng: Optional[Tuple[int, int]]) -> Optional[Tuple[int, int, str]]:
    """(start, end, how) of the shown window text in the current lines: exact, then whitespace-normalised.
    Only a unique match inside the target counts; None otherwise (never guess)."""
    text = sp.get("text")
    if not isinstance(text, str) or not text.strip() or rng is None:
        return None
    want = text.split("\n")
    w = len(want)
    lo_ok, hi_ok = rng
    for how, norm in (("exact", lambda x: x), ("normalised", lambda x: " ".join(x.split()))):
        target = [norm(x) for x in want]
        hits = [i for i in range(1, len(lines) - w + 2) if [norm(x) for x in lines[i - 1: i - 1 + w]] == target]
        if len(hits) == 1 and lo_ok < hits[0] and hits[0] + w - 1 <= hi_ok:
            return hits[0], hits[0] + w - 1, how
        if hits:
            return None  # several places (or one outside the target): ambiguous, refuse
    return None


def _indent(s: str) -> int:
    return len(s) - len(s.lstrip())


def _align(new_lines: List[str], old: List[str]) -> List[str]:
    """Shift the reply so its minimum indent equals the window's."""
    old_ind = min((_indent(x) for x in old if x.strip()), default=0)
    new_ind = min((_indent(x) for x in new_lines if x.strip()), default=0)
    if new_ind == old_ind:
        return new_lines
    shift = old_ind - new_ind
    return [(" " * shift + x if shift > 0 else x[min(-shift, _indent(x)):]) if x.strip() else x for x in new_lines]


def _splice(lines: List[str], lo: int, hi: int, new_lines: List[str], path: Path) -> tuple:
    """(new text, tree, '') or ('', None, syntax error message)."""
    new = "\n".join(lines[: lo - 1] + new_lines + lines[hi:]) + "\n"
    try:
        tree = ast.parse(new)
        compile(new, str(path), "exec")
    except SyntaxError as exc:
        return "", None, str(exc.msg)
    return new, tree, ""


def apply(root: Path, goal: Dict[str, Any], block: str, repair: bool = False) -> Dict[str, Any]:
    """Replace the window. Returns {"ok", "original"} like goal_source.apply_edit."""
    from core.agent.goal_quality import protected

    if protected(goal.get("file", "")):
        return {"ok": False, "reason": "protected path"}
    if not block.strip():
        return {"ok": False, "reason": "empty edit"}
    sp = goal["span"]
    path = Path(root) / goal["file"]
    original = path.read_text(encoding="utf-8")
    lines = original.splitlines()
    lo, hi, moved = sp["start"], sp["end"], ""
    old = lines[lo - 1: hi]
    if sha("\n".join(old)) != sp.get("sha"):
        # batch 15: the file changed after the prompt; re-find the shown text, unique matches only
        try:
            rng = _range(ast.parse(original), goal)
        except SyntaxError:
            rng = None
        loc = _relocate(lines, sp, rng)
        if loc is None:
            return {"ok": False, "reason": "stale span"}
        lo, hi, moved = loc
        old = lines[lo - 1: hi]
    new_lines = _align(block.split("\n"), old)
    if len(new_lines) > 2 * SPAN_LINES:
        return {"ok": False, "reason": "reply longer than twice the window"}
    if new_lines == old:
        return {"ok": False, "reason": "no change"}
    new, tree, err = _splice(lines, lo, hi, new_lines, path)
    repaired = ""
    if err:
        # batch 18: deterministic repairs (other alignments, close what a cut-off reply left open); the
        # repaired window still goes through every pre-gate and the unchanged honest gate
        from core.agent import reply_repair

        if not (repair and reply_repair.enabled()):
            return {"ok": False, "reason": f"syntax: {err}"}
        tries = [(k, _align(v, old) if k in ("tabs", "stray") else v)
                 for k, v in reply_repair.indent_variants(block.split("\n"), old)]
        tries += [(k, _align(t.rstrip("\n").split("\n"), old)) for k, t in reply_repair.candidates(block)]
        for kind, cand in tries:
            if not cand or cand == old or len(cand) > 2 * SPAN_LINES:
                continue
            new2, tree2, err2 = _splice(lines, lo, hi, cand, path)
            if not err2:
                new, tree, err, repaired = new2, tree2, "", kind
                break
        if err:
            return {"ok": False, "reason": f"syntax: {err}"}
    if _range(tree, goal) is None:
        return {"ok": False, "reason": "edit removed the target"}
    path.write_text(new, encoding="utf-8")
    out = {"ok": True, "original": original, "span": True}
    if repaired:
        out["repair"] = repaired
    if moved:
        out["relocated"] = moved
    return out
