"""Batch 8: sampling temperature by try index (ETHER_SAMPLE_TEMP) + duplicate-reply accounting.

Why: every real-goal reply is greedy (scripts/host_main.py `_code` -> scripts/live_edit_tx.py `_ask`,
temperature=0). A goal gets up to MAX_TRIES=3 attempts (goal_source.py), and with the same arm a greedy
retry tends to return the same reply = the same miss. A fresh sample on a retry is the cheapest
repeated-sampling lever (docs/RL_METHODS.md, rl_sim E3).

Flags (all default off; with them unset prompts, model calls and decisions are unchanged):
  ETHER_SAMPLE_TEMP   comma list indexed by try number on this goal (prior attempts + inner retry),
                      the last value repeats. "0,0.7" = greedy first attempt, T=0.7 after. Unset/"0" = off.
  ETHER_DEDUP_REPLY=1 a reply whose edit is byte-identical to one the gate already reverted for this
                      goal, on the same target-file content, is not re-gated; it is logged as the same
                      miss (reward 0, note "duplicate reply"). The verdict reused is the gate's own.
Always on (measurement only, no decision changes): each graded attempt's trajectory row gets
`reply_hash` (12 hex of the extracted edit), `file_hash`, `temp`, and `dup` (same goal + same edit
hash seen before) so first_hour_report can show the duplicate-reply rate in Phase 0.
"""
from __future__ import annotations

import hashlib
import inspect
import os
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional

MAX_TEMP = 1.2


def schedule() -> List[float]:
    raw = (os.getenv("ETHER_SAMPLE_TEMP") or "").strip()
    if not raw or raw == "0":
        return []
    out: List[float] = []
    for part in raw.split(","):
        try:
            out.append(min(MAX_TEMP, max(0.0, float(part))))
        except ValueError:
            return []
    return out if any(t > 0 for t in out) else []


def enabled() -> bool:
    return bool(schedule())


def temp_for(index: int) -> float:
    s = schedule()
    if not s:
        return 0.0
    return s[min(max(0, int(index)), len(s) - 1)]


def dedup_on() -> bool:
    return os.getenv("ETHER_DEDUP_REPLY", "0") == "1"


def dedup_retry_on() -> bool:
    """Batch 24 (ETHER_DEDUP_RETRY, code default off, host on): break T=0.0 duplicate_reply / no_change loops.
    Live 2026-12-18: dup_share hit 50.9% because retries at T=0.0 re-selected the same arm with empty feedback.
    With this flag: bandit.choose rotates to untried arms for the goal, sota seeds prior failure feedback on
    tries >= 2, and goals stuck in >= ETHER_DEDUP_STUCK_N consecutive duplicate/no_change outcomes cool early."""
    return os.getenv("ETHER_DEDUP_RETRY", "0").strip().lower() in ("1", "on", "true", "yes")


def stuck_n() -> int:
    try:
        return max(1, int(os.getenv("ETHER_DEDUP_STUCK_N", "2")))
    except ValueError:
        return 2


def dup_temp_escape_on() -> bool:
    """Batch 27 (ETHER_DUP_TEMP_ESCAPE, code default off, host on): when a goal already hit a
    duplicate-reply miss at T=0.0, bump ONLY that escape retry to ETHER_DUP_ESCAPE_TEMP (0.25)."""
    return os.getenv("ETHER_DUP_TEMP_ESCAPE", "0").strip().lower() in ("1", "on", "true", "yes")


def dup_escape_temp() -> float:
    try:
        return min(MAX_TEMP, max(0.05, float(os.getenv("ETHER_DUP_ESCAPE_TEMP", "0.25"))))
    except ValueError:
        return 0.25


def had_dup_miss(root: Path, goal_id: str, rows: Optional[List[Dict[str, Any]]] = None) -> bool:
    if not goal_id:
        return False
    if rows is None:
        try:
            from core.agent.outcome import trajectories

            rows = trajectories(root)
        except Exception:
            return False
    for r in reversed(rows):
        if r.get("goal") != goal_id:
            continue
        if r.get("kind") == "pass":
            return False
        if r.get("dup") or r.get("dedup_skipped") or str(r.get("note") or "").strip().lower() == "duplicate reply":
            return True
    return False


def prior_arms(rows: List[Dict[str, Any]], goal_id: str) -> List[str]:
    """Arms already tried on goal_id in graded failed attempts (ordered most recent last)."""
    if not goal_id:
        return []
    out: List[str] = []
    for r in rows:
        if r.get("goal") == goal_id and r.get("kind") == "fail" and r.get("arm"):
            a = str(r["arm"])
            if a not in out:
                out.append(a)
    return out


def prior_feedback(rows: List[Dict[str, Any]], goal_id: str, limit: int = 2) -> str:
    """Concise 1-line summary of prior failed attempts on goal_id to break identical T=0.0 retries."""
    if not goal_id:
        return ""
    notes: List[str] = []
    for r in reversed(rows):
        if r.get("goal") != goal_id or r.get("kind") != "fail":
            continue
        n = str(r.get("note") or "").strip()
        if n and n not in notes:
            notes.append(n)
        if len(notes) >= limit:
            break
    if not notes:
        return ""
    return ("Prior attempt(s) on this goal failed (" + "; ".join(notes)
            + "). Write a DIFFERENT fix; do not repeat an unchanged or previously failed edit.")


def is_stuck_note(note: str) -> bool:
    s = (note or "").strip().lower()
    return s == "duplicate reply" or s.startswith("no edit: no change")


def stuck_count(rows: List[Dict[str, Any]], goal_id: str, current_note: str = "") -> int:
    """Consecutive trailing duplicate/no_change fails on goal_id (including current_note if given)."""
    if not goal_id:
        return 0
    n = 0
    if current_note:
        if not is_stuck_note(current_note):
            return 0
        n = 1
    for r in reversed(rows):
        if r.get("goal") != goal_id or r.get("kind") not in ("pass", "fail"):
            continue
        if r.get("kind") == "pass" or not is_stuck_note(str(r.get("note") or "")):
            break
        n += 1
    return n


def accepts_temperature(fn: Callable[..., Any]) -> bool:
    flag = getattr(fn, "accepts_temperature", None)
    if flag is not None:
        return bool(flag)
    try:
        params = inspect.signature(fn).parameters.values()
    except (TypeError, ValueError):
        return False
    return any(p.name == "temperature" or p.kind == p.VAR_KEYWORD for p in params)


def with_temp(ask: Callable[..., str], temp: float) -> Callable[..., str]:
    """ask unchanged at T=0 or when it cannot take a temperature; else a wrapper passing it."""
    if temp <= 0.0 or not accepts_temperature(ask):
        return ask

    def sampled(prompt: str, n: int = 240) -> str:
        return ask(prompt, n=n, temperature=temp)

    return sampled


def edit_hash(edit: Dict[str, Any]) -> str:
    parts = [str(edit.get("function") or "").strip(), str(edit.get("span") or "").strip()]
    for k, v in sorted((edit.get("assigns") or {}).items()):
        parts.append(f"{k}={str(v).strip()}")
    blob = "\n\x00".join(parts)
    return hashlib.sha1(blob.encode("utf-8")).hexdigest()[:12] if blob.strip("\n\x00") else ""


def file_hash(text: str, baseline: Optional[Dict[str, str]] = None) -> str:
    """Target-file content + the guard suite's baseline (a kept edit elsewhere changes it)."""
    blob = (text or "") + "\n\x00" + "\n".join(f"{k}={v}" for k, v in sorted((baseline or {}).items()))
    return hashlib.sha1(blob.encode("utf-8")).hexdigest()[:12]


def seen_before(rows: List[Dict[str, Any]], goal_id: str, h: str) -> bool:
    return bool(h) and any(r.get("goal") == goal_id and r.get("reply_hash") == h for r in rows)


def reverted_before(root: Path, goal_id: str, h: str, fh: str,
                    rows: Optional[List[Dict[str, Any]]] = None) -> bool:
    """The gate already refused this exact edit for this goal on this exact state (target file content
    + the guard suite's baseline statuses, both folded into `fh`)."""
    if not h or not fh:
        return False
    if rows is None:
        from core.agent.outcome import trajectories

        rows = trajectories(root)
    return any(r.get("goal") == goal_id and r.get("reply_hash") == h and r.get("file_hash") == fh
               and r.get("kind") == "fail" for r in rows)


def dup_avoid_diff_on() -> bool:
    """Batch 28 (ETHER_DUP_AVOID_DIFF, code default off, host on): inject a compact, strictly budgeted
    (<= ETHER_DUP_AVOID_CHARS, default 350) summary of the last 1-2 failed edits + failure reasons into
    retry prompts so 4B does not repeat identical failed diffs."""
    return os.getenv("ETHER_DUP_AVOID_DIFF", "0").strip().lower() in ("1", "on", "true", "yes")


def dup_avoid_chars() -> int:
    try:
        return max(120, min(800, int(os.getenv("ETHER_DUP_AVOID_CHARS", "350"))))
    except ValueError:
        return 350


def compact_diff(before: str, after: str, max_chars: int = 140) -> str:
    """Tight -/+ hunk summary of changed lines between before and after, capped at max_chars."""
    import difflib

    if before == after:
        return "(no change)"
    lines = []
    for ln in difflib.unified_diff(before.splitlines(), after.splitlines(), lineterm="", n=0):
        if ln.startswith(("---", "+++", "@@")):
            continue
        s = ln[0] + ln[1:].strip()
        if s not in ("-", "+"):
            lines.append(s)
    out = " | ".join(lines)
    if len(out) > max_chars:
        out = out[: max(0, max_chars - 3)].rstrip() + "..."
    return out


def failed_diff_block(rows: List[Dict[str, Any]], goal_id: str,
                      extra: Optional[List[Dict[str, str]]] = None,
                      max_chars: Optional[int] = None, limit: int = 2) -> str:
    """Strictly budgeted (<= max_chars) 'PREVIOUS FAILED ATTEMPTS (DO NOT REPEAT):' block from the
    last 1-2 failed edits for goal_id (combining trajectory rows and in-session retries)."""
    cap = dup_avoid_chars() if max_chars is None else max(80, int(max_chars))
    items: List[Dict[str, str]] = []
    seen = set()
    for e in reversed(extra or []):
        why = str(e.get("why") or "failed").strip()[:70]
        diff = str(e.get("diff") or "").strip()[:120]
        key = (why, diff)
        if (why or diff) and key not in seen:
            seen.add(key)
            items.append({"why": why, "diff": diff})
        if len(items) >= limit:
            break
    if len(items) < limit and goal_id:
        for r in reversed(rows or []):
            if r.get("goal") != goal_id or r.get("kind") != "fail":
                continue
            why = str(r.get("note") or "failed").strip()[:70]
            diff = str(r.get("failed_diff") or "").strip()[:120]
            if not diff and not why:
                continue
            key = (why, diff)
            if key not in seen:
                seen.add(key)
                items.append({"why": why, "diff": diff})
            if len(items) >= limit:
                break
    if not items:
        return ""
    head = "PREVIOUS FAILED ATTEMPTS (DO NOT REPEAT):"
    lines = [head]
    used = len(head)
    for idx, it in enumerate(items, 1):
        entry = f"{idx}) [{it['why']}] {it['diff']}" if it["diff"] else f"{idx}) [{it['why']}]"
        rem = cap - used - 1
        if rem < 24:
            break
        if len(entry) > rem:
            entry = entry[: max(0, rem - 3)].rstrip() + "..."
        lines.append(entry)
        used += 1 + len(entry)
    out = "\n".join(lines)
    return out[:cap]


# ---------------------------------------------------------------- batch 31: duplicate-reply escalation

def dedup_escalate_on() -> bool:
    """Batch 31 (ETHER_DEDUP_ESCALATE, code default off, host on). Live: 287 of 570 graded attempts in 7 days were
    duplicate replies. Three gaps: (1) a dedup skip on the last planned try ended the attempt, so the model call
    was spent and nothing was gated; (2) the batch 27 escape only fired at T=0.0, so a duplicate at T=0.25 was
    retried at 0.25; (3) a T=0.0 retry with a byte-identical prompt to an earlier failed attempt reproduces the
    same reply. Fix: one extra try after a dedup skip, the next try runs hotter than every temperature that
    already duplicated (step ETHER_DUP_ESCALATE_STEP, cap ETHER_DUP_ESCALATE_MAX), and an identical
    prompt that already failed at T=0.0 starts at the escape temperature."""
    return os.getenv("ETHER_DEDUP_ESCALATE", "0").strip().lower() in ("1", "on", "true", "yes")


def escalate_max() -> float:
    try:
        return min(MAX_TEMP, max(0.05, float(os.getenv("ETHER_DUP_ESCALATE_MAX", "0.45"))))
    except ValueError:
        return 0.45


def escalate_step() -> float:
    try:
        return min(0.5, max(0.05, float(os.getenv("ETHER_DUP_ESCALATE_STEP", "0.1"))))
    except ValueError:
        return 0.1


def escalate_temp(dup_temps: List[float]) -> float:
    """The temperature for the try after duplicates at dup_temps: above all of them, capped."""
    if not dup_temps:
        return 0.0
    hi = max(float(t or 0.0) for t in dup_temps)
    nxt = dup_escape_temp() if hi <= 0.0 else hi + escalate_step()
    return round(min(escalate_max(), nxt), 3)


def prompt_hash(prompt: str) -> str:
    import hashlib

    return hashlib.sha1((prompt or "").encode("utf-8", errors="ignore")).hexdigest()[:12]


def prompt_failed_cold(rows: List[Dict[str, Any]], goal_id: str, ph: str) -> bool:
    """A graded failed attempt on goal_id already sent this exact prompt at T=0.0 (it would reply the same)."""
    if not goal_id or not ph:
        return False
    for r in rows:
        if r.get("goal") == goal_id and r.get("prompt_hash") == ph and r.get("kind") == "fail" \
                and float(r.get("temp") or 0.0) <= 0.0:
            return True
    return False
