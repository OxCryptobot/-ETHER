"""Batch 20: experience memory v2 (retrieval of gate-kept edits + failure patterns to avoid).

v1 (core/agent/exemplars.py) showed up to 2 kept diffs to fix_test prompts only, chosen by token overlap. Host
record: library 12, shown 29 times, 0 keeps when shown vs 1.13% otherwise, with no controlled comparison.

v2, behind ETHER_MEMORY_V2 (code default off, host on):
* retrieval over the same gate-kept library (only edits the honest gate kept; v1's anti-leak rules apply: never
  this goal, its test node, its (file, symbol), or a diff that defines this goal's symbol), scored by v1's idf token
  overlap plus same route (+0.06), same file (+0.08) and same error kind (v1, +0.1); every goal kind.
* "avoid" lines: the distinct failure notes of earlier tries on THIS goal (trajectories) as one-line rules, at most
  ETHER_MEMORY_AVOID.
* compact: one block of at most ETHER_MEMORY_CHARS characters (default 900, about 270 tokens), inside the room the
  code context leaves (build_prompt).
* deterministic A/B (ETHER_MEMORY_AB=1): sha1(goal id, prior tries) splits attempts 50/50 into "mem" (block shown)
  and "ctl" (no memory at all; v1 show off too). Logged per row (mem_ab); learning_summary "memory_ab" compares keep
  rate, gate reached and target pass per arm. ETHER_MEMORY_AB=0 = always "mem".
CPU only, no model call.
"""
from __future__ import annotations

import hashlib
import os
from pathlib import Path
from typing import Any, Dict, List, Optional

ROW_HEAD = "Past fix that passed this repo's tests"
AVOID_HEAD = "Avoid (earlier tries on this goal):"
AVOID = (  # note prefix (spaces or underscores) -> rule shown to the model
    ("no function", "your reply had no complete function; reply with the whole function, nothing else"),
    ("no edit: syntax", "your reply did not parse; reply with complete, valid code"),
    ("no edit: no change", "your reply repeated the current code; change it"),
    ("no edit: stale span", "edit exactly the marked lines"),
    ("structure blocked", "your edit deleted or stubbed code; keep the rest of the function"),
    ("swarm blocked", "a candidate edit was rejected before the tests; make a different, minimal fix"),
    ("duplicate reply", "your reply repeated an edit that already failed; write a different fix"),
    ("regression", "a fix broke other tests that passed before; keep them passing"),
    ("siblings failed", "a fix broke the target's sibling tests; fix the shared cause"),
    ("tests failed", "an earlier fix did not make the test pass; try a different approach"),
    ("gem blocked", "do not add subprocess / os.system / network calls"),
    ("keep guard", "an edit changed behaviour outside the target; keep it local"),
)


def enabled() -> bool:
    return os.getenv("ETHER_MEMORY_V2", "0").strip().lower() not in ("0", "off", "false", "no", "")


def ab_on() -> bool:
    return os.getenv("ETHER_MEMORY_AB", "1").strip().lower() not in ("0", "off", "false", "no")


def _i(name: str, default: int) -> int:
    try:
        return int(os.getenv(name, str(default)))
    except ValueError:
        return default


def k() -> int:
    return min(3, max(0, _i("ETHER_MEMORY_K", 2)))


def max_chars() -> int:
    return max(0, _i("ETHER_MEMORY_CHARS", 900))


def max_avoid() -> int:
    return min(5, max(0, _i("ETHER_MEMORY_AVOID", 3)))


def arm_for(goal: Dict[str, Any], prior_tries: int) -> str:
    """Deterministic per attempt: the same goal + the same number of earlier tries always gets the same arm."""
    if not ab_on():
        return "mem"
    h = hashlib.sha1(f"{goal.get('id')}:{int(prior_tries)}".encode("utf-8")).digest()
    return "mem" if h[0] % 2 == 0 else "ctl"


def score(goal: Dict[str, Any], row: Dict[str, Any], df: Dict[str, int], n_docs: int) -> float:
    from core.agent import exemplars

    s = exemplars.score(goal, row, df, n_docs)
    if s <= 0:
        return 0.0
    if row.get("via") and row.get("via") == (goal.get("via") or goal.get("kind")):
        s += 0.06
    if row.get("file") and row.get("file") == goal.get("file"):
        s += 0.08
    return round(s, 4)


def retrieve(root: Path, goal: Optional[Dict[str, Any]], kk: Optional[int] = None,
             rows: Optional[List[Dict[str, Any]]] = None) -> List[Dict[str, Any]]:
    from core.agent import exemplars

    if not goal:
        return []
    kk = k() if kk is None else kk
    rows = exemplars.load(root) if rows is None else rows
    cands = [r for r in rows if not exemplars.leaks(goal, r)]
    if not cands or kk <= 0:
        return []
    df: Dict[str, int] = {}
    for r in rows:
        for t in set(r.get("tokens") or []):
            df[t] = df.get(t, 0) + 1
    scored = sorted(((score(goal, r, df, len(rows)), r) for r in cands), key=lambda x: (-x[0], str(x[1].get("ts"))))
    return [{**r, "score": s} for s, r in scored[:kk] if s >= exemplars.MIN_SCORE]


def avoid(goal: Dict[str, Any], trajectories: List[Dict[str, Any]]) -> List[str]:
    """Rules from the failure notes of earlier tries on this goal (newest first, distinct, at most max_avoid())."""
    out: List[str] = []
    if max_avoid() <= 0:
        return out
    for t in reversed(trajectories):
        if t.get("goal") != goal.get("id") or t.get("kind") == "pass":
            continue
        note = str(t.get("note") or "").replace("_", " ").lower()
        for pre, rule in AVOID:
            if note.startswith(pre) and rule not in out:
                out.append(rule)
                break
        if len(out) >= max_avoid():
            break
    return out


def block(rows: List[Dict[str, Any]], rules: List[str], room: int) -> str:
    """The memory block, never longer than min(max_chars(), room). '' when nothing fits."""
    cap = min(max_chars(), max(0, room))
    if cap < 120 or (not rows and not rules):
        return ""
    out = ""
    if rules:
        part = AVOID_HEAD + "\n" + "".join(f"- {r}\n" for r in rules)
        if len(part) <= cap:
            out += part
    for r in rows:
        head = (ROW_HEAD + f" ({r.get('file')}, {r.get('error_kind') or r.get('kind')}; "
                "a pattern, not your answer):\n")
        body = str(r.get("diff") or "")
        left = cap - len(out) - len(head) - 1
        if left < 80:
            break
        if len(body) > left:
            body = body[:max(0, left - 4)].rsplit("\n", 1)[0] + "\n..."
        out += head + body + "\n"
    return out if len(out) <= cap else ""


def select(root: Path, goal: Dict[str, Any], prior_tries: int,
           trajectories: Optional[List[Dict[str, Any]]] = None) -> Dict[str, Any]:
    """{"arm", "rows", "rules"} for this attempt; rows / rules empty for the control arm."""
    arm = arm_for(goal, prior_tries)
    if arm != "mem":
        return {"arm": arm, "rows": [], "rules": []}
    if trajectories is None:
        try:
            from core.agent.outcome import trajectories as _t

            trajectories = _t(root)
        except Exception:
            trajectories = []
    return {"arm": arm, "rows": retrieve(root, goal), "rules": avoid(goal, trajectories or [])}


def summary(rows: List[Dict[str, Any]]) -> Dict[str, Any]:
    """learning_summary "memory_ab": per arm n, kept, gate reached (the gate ran), target pass."""
    out: Dict[str, Any] = {}
    for arm in ("mem", "ctl"):
        rs = [r for r in rows if r.get("mem_ab") == arm and r.get("kind") in ("pass", "fail")]
        if not rs:
            continue
        n = len(rs)
        kept = sum(1 for r in rs if r.get("kind") == "pass" and r.get("tests_ok"))
        out[arm] = {"n": n, "kept": kept, "keep_rate": round(kept / n, 4),
                    "gate_reached": sum(1 for r in rs if r.get("t_gate_s") is not None),
                    "target_pass": sum(1 for r in rs if r.get("target_pass")),
                    "shown": sum(1 for r in rs if r.get("mem_shown")),
                    "avoid_shown": sum(1 for r in rs if r.get("mem_avoid"))}
    return out
