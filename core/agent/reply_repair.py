"""Batch 18: cheap repairs for model replies that do not parse, and truncation telemetry.

Recorded host data (every learning_summary "recent" row on origin, 1,168 rows): 74 attempts ended
"no edit: syntax: ..." and 81 ended "no function" (a reply with no parseable function):

    was never closed 20, unexpected indent 20, closing parenthesis does not match 16,
    unterminated triple-quoted string 10, expected an indented block 4, unterminated string 3, other 1

Half of the syntax rows (never closed, unterminated, expected an indented block) are what a reply cut off by
num_predict looks like. The published rows do not carry the reply text or the stop reason, so the cause could
not be proven from the record; the stop reason is recorded from now on (LAST / note_call: Ollama's done_reason
and eval_count against num_predict, trace "reply_truncated").

What this module does, all deterministic and cheap. Every repaired candidate still goes through the unchanged
pre-gates and the honest gate (target + siblings + 0 regressions); a repair can only turn "unparseable" into
"testable", never into "kept":

* candidates(text): close what was left open (brackets, a string, a triple-quoted string), drop a cut-off last
  line or two and close again. At most MAX_CANDIDATES variants, cheapest first.
* indent_variants(lines, old_lines): for span windows, align the reply's FIRST line to the window's first line
  (span_edit aligns the minimum indents, which a reply starting inside a deeper block breaks).
* extract_function falls back to the reply from the def to the end (the line-collection loop stops at any
  line at or left of the def's indent: a closing bracket or docstring line at column 0 cut good functions short).
"""
from __future__ import annotations

import os
import time
from typing import Any, Dict, List, Optional, Tuple

MAX_CANDIDATES = 8
TRUNC_MSGS = ("was never closed", "unterminated", "unexpected eof", "expected an indented block")
LAST: Dict[str, Any] = {}
_CLOSE = {"(": ")", "[": "]", "{": "}"}


def enabled() -> bool:
    return os.getenv("ETHER_REPLY_REPAIR", "1").strip().lower() not in ("0", "off", "false", "no")


def retry_on() -> bool:
    return os.getenv("ETHER_REPLY_RETRY", "1").strip().lower() not in ("0", "off", "false", "no")


def retry_mult() -> float:
    try:
        return max(1.0, float(os.getenv("ETHER_REPLY_RETRY_MULT", "1.5")))
    except ValueError:
        return 1.5


def retry_max() -> int:
    try:
        return max(240, int(os.getenv("ETHER_REPLY_RETRY_MAX", "1152")))
    except ValueError:
        return 1152


def note_call(done_reason: Any, eval_count: Any, num_predict: Any) -> None:
    """Called by the model client after every edit call (scripts/live_edit_tx._ask)."""
    LAST.clear()
    try:
        LAST.update({"t": time.time(), "done_reason": str(done_reason or ""), "eval_count": int(eval_count or 0),
                     "num_predict": int(num_predict or 0)})
    except (TypeError, ValueError):
        LAST.update({"t": time.time(), "done_reason": str(done_reason or "")})


def truncated_since(t0: float) -> Optional[bool]:
    """True / False when the last model call after t0 reported its stop reason; None when unknown."""
    if not LAST or float(LAST.get("t") or 0) < t0:
        return None
    if LAST.get("done_reason"):
        return LAST["done_reason"] == "length"
    n, cap = int(LAST.get("eval_count") or 0), int(LAST.get("num_predict") or 0)
    return (n >= cap) if cap else None


def is_trunc_msg(reason: str) -> bool:
    low = str(reason or "").lower()
    return any(m in low for m in TRUNC_MSGS)


def _scan(text: str) -> Tuple[List[str], str]:
    """Open brackets (in order) and the open string quote ('' when none) at the end of text."""
    stack: List[str] = []
    i, n = 0, len(text)
    quote = ""
    while i < n:
        ch = text[i]
        if quote:
            if ch == "\\" and len(quote) == 1:
                i += 2
                continue
            if text.startswith(quote, i):
                i += len(quote)
                quote = ""
                continue
            if ch == "\n" and len(quote) == 1:
                quote = ""  # an unterminated one-line string ends at the line end (a syntax error anyway)
            i += 1
            continue
        if ch == "#":
            j = text.find("\n", i)
            i = n if j < 0 else j
            continue
        if ch in "\"'":
            q3 = ch * 3
            quote = q3 if text.startswith(q3, i) else ch
            i += len(quote)
            continue
        if ch in _CLOSE:
            stack.append(ch)
        elif ch in ")]}":
            if stack and _CLOSE[stack[-1]] == ch:
                stack.pop()
        i += 1
    return stack, quote


def close_open(text: str) -> str:
    """text plus whatever closes its open string and brackets ('' when nothing is open)."""
    stack, quote = _scan(text)
    if not stack and not quote:
        return ""
    out = text.rstrip("\n")
    if quote:
        out += quote
    if stack:
        out += "".join(_CLOSE[c] for c in reversed(stack))
    return out + "\n"


def candidates(text: str) -> List[Tuple[str, str]]:
    """Repaired variants of an unparseable reply, cheapest first; never the input itself."""
    out: List[Tuple[str, str]] = []
    seen = {text}

    def add(kind: str, t: str) -> None:
        if t and t not in seen and len(out) < MAX_CANDIDATES:
            seen.add(t)
            out.append((kind, t))

    add("close", close_open(text))
    lines = text.rstrip("\n").split("\n")
    for k in (1, 2):
        if len(lines) > k + 1:
            cut = "\n".join(lines[:-k]) + "\n"
            add(f"drop{k}", cut)
            add(f"drop{k}+close", close_open(cut))
    if text.count('"""') % 2 == 1:
        add("close3", text.rstrip("\n") + '"""\n')
    if text.count("'''") % 2 == 1:
        add("close3s", text.rstrip("\n") + "'''\n")
    return out


def _indent(x: str) -> int:
    return len(x) - len(x.lstrip(" "))


def indent_variants(new_lines: List[str], old_lines: List[str]) -> List[Tuple[str, List[str]]]:
    """Span windows: alternative alignments of the reply (tabs expanded; first line aligned to the window's)."""
    out: List[Tuple[str, List[str]]] = []
    exp = [x.expandtabs(4) for x in new_lines]
    if exp != new_lines:
        out.append(("tabs", exp))
    first_new = next((x for x in exp if x.strip()), None)
    first_old = next((x for x in old_lines if x.strip()), None)
    if first_new is not None and first_old is not None:
        shift = _indent(first_old) - _indent(first_new)
        if shift:
            al = [(" " * shift + x if shift > 0 else x[min(-shift, _indent(x)):]) if x.strip() else x for x in exp]
            out.append(("align_first", al))
            # the model re-indented only its first line (aligned with the marker); the rest kept the window's indent
            k = exp.index(first_new)
            out.append(("first_only", exp[:k] + [" " * _indent(first_old) + first_new.lstrip()] + exp[k + 1:]))
    snapped = _snap_stray(exp)
    if snapped != exp:
        out.append(("stray", snapped))
    return out


def _snap_stray(lines: List[str]) -> List[str]:
    """A line indented deeper than the line before it, where nothing opened a block or a bracket, is snapped back
    to the previous line's indent (a stray indent in a reply)."""
    out: List[str] = []
    prev = None
    for x in lines:
        if x.strip() and prev is not None:
            p = prev.rstrip()
            stack, state = _scan("\n".join(out))
            opener = p.endswith((":", "\\", ",")) or p.lstrip().startswith(("@", "#")) or stack or state
            if _indent(x) > _indent(prev) and not opener:
                x = " " * _indent(prev) + x.lstrip()
        out.append(x)
        if x.strip():
            prev = x
    return out
