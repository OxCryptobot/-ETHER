"""Batch 31: one-line, rule-specific transformation hints for lint / type goals (ETHER_LINT_HINTS, code default off,
host on).

qwen3.5:4b sees the ruff/mypy message only ("Return the condition directly"). Ten of the fourteen harmful keeps found
in Batch 31 came from the model rewriting far more than the rule asked (a PIE810 fix that deleted 16 of 19 names, a
UP031 fix that dropped a formatted value). Each hint states the exact transformation and that nothing else changes.
Hints describe the rule, never the solution for this function (goal_quality's spoiler check stays meaningful).
"""

from __future__ import annotations

import os
from typing import Any, Dict, Optional

KEEP = "Change nothing else: keep every call, condition, argument, string and return value."

HINTS: Dict[str, str] = {
    "SIM102": "merge the nested `if a:` / `if b:` into one `if a and b:` (only when the outer if has no other body)",
    "SIM103": "replace `if cond: return True` / `return False` with `return cond` (use `return not cond` for the "
              "inverse; wrap in bool(...) only if cond is not already a bool)",
    "SIM108": "replace the if/else that assigns one variable with a single `x = a if cond else b`",
    "SIM110": "replace the for-loop that returns True on a match with `return any(...)` over the same condition",
    "SIM113": "replace the manual counter with enumerate(...) in the same loop",
    "SIM114": "combine the if/elif branches that have identical bodies with `or`, keeping their order",
    "SIM210": "replace `True if cond else False` with `bool(cond)`",
    "C401": "replace `set(x for x in y)` with the set comprehension `{x for x in y}`",
    "C408": "replace the empty `dict()`/`list()`/`tuple()` call (or dict(k=v)) with the literal `{}`/`[]`/`()`",
    "C416": "replace the identity comprehension `[x for x in y]` with `list(y)` (`set(y)`, `dict(y)`)",
    "C420": "replace `{k: v for k in keys}` with a constant v by `dict.fromkeys(keys, v)`",
    "RET503": "add an explicit `return None` at the end of the branch that falls through",
    "RET504": "return the expression directly instead of assigning it to a variable that is only returned",
    "PIE808": "drop the redundant start argument 0 from range(0, n); keep every other argument",
    "PIE810": "merge repeated `s.startswith(a) or s.startswith(b)` into ONE call with a tuple: "
              "`s.startswith((a, b))` (same for endswith); keep the other conditions",
    "UP031": "turn the `%` format into an f-string or .format with EVERY formatted value still present",
    "UP034": "remove only the extra parentheses around the expression",
    "B007": "rename the unused loop variable to `_` (or `_name`)",
    "B010": "replace `setattr(obj, 'name', v)` with `obj.name = v`",
    "B904": "inside except, use `raise ... from err` (or `from None`)",
    "B905": "add `strict=False` to zip(...) unless the lengths must match",
    "F541": "remove the f prefix from the f-string that has no placeholders",
    "PERF401": "build the list with a comprehension (or list.extend) instead of append in a loop; same order",
    "PERF102": "iterate .values() or .keys() when the other half of .items() is unused",
    "RUF005": "replace `a + [b]` concatenation with the unpacking `[*a, b]`",
    "RUF046": "drop the int(...) wrapped around round(x) (round of one argument already returns int)",
    "FURB110": "replace `x if x else y` with `x or y`",
    "FURB167": "spell the regex flag out: re.I -> re.IGNORECASE (re.M -> re.MULTILINE, re.S -> re.DOTALL)",
    "FURB171": "replace the membership test against a single-item collection with ==",
    "FURB188": "replace the startswith check plus slice with str.removeprefix (endswith -> removesuffix)",
    "FURB192": "replace sorted(x)[0] with min(x) and sorted(x)[-1] with max(x)",
    "UP006": "use the builtin generic: List[int] -> list[int], Dict -> dict, Tuple -> tuple, Set -> set",
    "UP045": "write Optional[X] as `X | None`",
    "UP037": "remove the quotes around the type annotation",
    "mypy:arg-type": "make the argument's type match the parameter (convert it or narrow it first); do not "
                     "change what the function computes",
    "mypy:assignment": "give the variable the type it really holds (annotation or conversion); logic unchanged",
    "mypy:union-attr": "narrow the Optional/Union before the attribute access (`if x is None: ...`) with the "
                       "same behaviour as now",
    "mypy:attr-defined": "use an attribute/method that exists on the type, or narrow the type first",
    "mypy:return-value": "return a value of the declared return type (fix the annotation if the value is right)",
    "mypy:call-arg": "call with the parameters the callee really has",
    "mypy:operator": "narrow or convert the operands so the operator is defined for their types",
}


def enabled() -> bool:
    return os.getenv("ETHER_LINT_HINTS", "0").strip().lower() in ("1", "on", "true", "yes")


def rule_of(goal: Optional[Dict[str, Any]]) -> str:
    if not isinstance(goal, dict):
        return ""
    rule = str(goal.get("rule") or "")
    if goal.get("checker") == "mypy" or str(goal.get("id") or "").startswith("type_"):
        code = str(goal.get("error_code") or goal.get("code") or "")
        if rule and ":" not in rule and "-" in rule:
            code = code or rule
        if not code:
            gid = str(goal.get("id") or "")
            for c in ("arg_type", "assignment", "union_attr", "attr_defined", "return_value", "call_arg",
                      "operator"):
                if gid.startswith("type_" + c):
                    code = c.replace("_", "-")
                    break
        return "mypy:" + code if code else ""
    return rule


def hint(goal: Optional[Dict[str, Any]]) -> str:
    """'' when off or the rule has no hint; else 'Rule hint (<rule>): ... Change nothing else ...' + newline."""
    if not enabled():
        return ""
    rule = rule_of(goal)
    text = HINTS.get(rule)
    if not text:
        return ""
    return f"Rule hint ({rule}): {text}. {KEEP}\n"
