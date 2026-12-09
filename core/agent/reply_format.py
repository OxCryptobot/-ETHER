"""Batch 20: reply format lock (ETHER_REPLY_FORMAT).

Recorded: 91 "no function" + 74 syntax rows out of 989 real graded attempts (16.7%). 40 of the 91 were lint goals cut
at 240 tokens (fixed in goal_source.reply_tokens, ETHER_LINT_REPLY_FIT). For the rest the reply format is the lever:
a 4B often writes prose before the code (spending num_predict, so the code is cut off) or after it.

Modes:
  off       unchanged (code default)
  contract  (host) a stricter prompt contract (the reply must START with the code: "def name(" or the window's
            first line; no prose, no fences) plus Ollama stop sequences that end the reply at prose after the code
            (a blank line followed by "Explanation", "This ", "Note", "The ", "###", "**", or a closing code fence
            followed by a blank line). Stops only match a line at column 0 after a blank line, which code inside a
            function never is.
  json      Ollama structured output: {"code": "<the function or window>"} enforced by the format schema. Parsed
            back to plain code; any parse failure falls back to the raw reply (the old extractors still run).
The model client (scripts/live_edit_tx._ask) reads the options for the current call from set_call().
"""
from __future__ import annotations

import json
import os
import re
from typing import Any, Dict, List, Optional

FENCE = chr(96) * 3
STOPS = ["\n\nExplanation", "\n\nThis ", "\n\nNote", "\n\nThe ", "\n\n###", "\n\n**", "\n" + FENCE + "\n\n"]
SCHEMA = {"type": "object", "properties": {"code": {"type": "string"}}, "required": ["code"]}
CALL: Dict[str, Any] = {}


def mode() -> str:
    raw = os.getenv("ETHER_REPLY_FORMAT", "off").strip().lower()
    return raw if raw in ("off", "contract", "json") else "off"


def set_call(goal: Optional[Dict[str, Any]]) -> None:
    """Called by sota right before the edit call; cleared after it."""
    CALL.clear()
    if goal is not None and mode() != "off":
        CALL.update({"mode": mode(), "span": bool(goal.get("span"))})


def clear() -> None:
    CALL.clear()


def ollama_extra() -> Dict[str, Any]:
    """Extra /api/chat fields for the current call: {"format": SCHEMA} or {"options": {"stop": [...]}}."""
    m = CALL.get("mode")
    if m == "json":
        return {"format": SCHEMA}
    if m == "contract":
        return {"options": {"stop": list(STOPS)}}
    return {}


def unwrap(content: str) -> str:
    """The code from a json-mode reply; anything else unchanged."""
    if CALL.get("mode") != "json":
        return content
    return parse_json_code(content)


def parse_json_code(content: str) -> str:
    text = (content or "").strip()
    try:
        obj = json.loads(text)
        if isinstance(obj, dict) and isinstance(obj.get("code"), str):
            return obj["code"]
    except (ValueError, TypeError):
        pass
    m = re.search(r'"code"\s*:\s*"((?:[^"\\]|\\.)*)', text, re.S)  # cut-off JSON: take the string so far
    if m:
        raw = m.group(1)
        while raw.endswith("\\") and not raw.endswith("\\\\"):
            raw = raw[:-1]
        try:
            return json.loads('"' + raw + '"')
        except ValueError:
            return raw.replace("\\n", "\n").replace('\\"', '"')
    return content


def contract_tail(goal: Dict[str, Any]) -> str:
    """The stricter last line of the prompt ('' when the mode is off)."""
    m = mode()
    if m == "off":
        return ""
    name = str(goal.get("symbol") or "").split(".")[-1]
    if goal.get("span"):
        what, start = "the replacement lines for the marked window", "the window's first line"
    elif goal.get("symbol_kind") == "assign":
        what, start = f"the assignment {name} = ...", f"{name} ="
    else:
        what, start = f"the complete function def {name}(...)", f"def {name}("
    if m == "json":
        return 'Answer as JSON {"code": "..."} where code is ' + what + " only.\n"
    return "Format: your reply must start with " + start + " and contain only " + what + \
        ". No prose, no markdown fences.\n"


def stops() -> List[str]:
    return list(STOPS)
