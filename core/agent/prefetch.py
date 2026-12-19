"""Batch 25: Read-only CPU/GPU overlap prefetch (ETHER_CPU_GPU_OVERLAP, code default off, host on).

While the GPU executes the current Ollama model call (~36 s median), a single bounded daemon worker thread
pre-computes strictly READ-ONLY CPU state for the next candidate goal:
  1. Resolves next_goal(root, skip=skip) (read-only index lookup),
  2. Pre-warms agentic_ctx.cross_file_context(root, next_goal) (populates the in-process AST signature cache),
  3. Pre-warms gate_stages._fhash / impact.graph(root) for the next goal's guard files.

Strictly zero file writes, zero git mutations, zero model calls. Single-writer and 1-call-at-a-time GPU
invariants are completely untouched.
"""
from __future__ import annotations

import concurrent.futures as cf
import os
import time
from pathlib import Path
from typing import Any, Dict, Iterable, Optional

_POOL: Optional[cf.ThreadPoolExecutor] = None
_LAST: Dict[str, Any] = {}


def enabled() -> bool:
    return os.getenv("ETHER_CPU_GPU_OVERLAP", "0").strip().lower() in ("1", "on", "true", "yes")


def _pool() -> cf.ThreadPoolExecutor:
    global _POOL
    if _POOL is None:
        _POOL = cf.ThreadPoolExecutor(max_workers=1, thread_name_prefix="ether-prefetch")
    return _POOL


def _warm(root: Path, skip: tuple) -> Dict[str, Any]:
    t0 = time.monotonic()
    out: Dict[str, Any] = {"ok": False, "goal": None, "ctx_chars": 0, "hashed": 0}
    try:
        from core.agent import agentic_ctx, gate_stages, goal_source as gs

        nxt = gs.next_real(root, skip=skip)
        if not nxt:
            out["ok"] = True
            out["secs"] = round(time.monotonic() - t0, 3)
            return out
        out["goal"] = nxt.get("id")
        if agentic_ctx.context_on():
            ctx = agentic_ctx.cross_file_context(root, nxt)
            out["ctx_chars"] = len(ctx)
        # Pre-warm file hashes for the next goal's test/source files (strictly read-only stat + sha1 cache)
        hashed = 0
        for rel in (nxt.get("file"), nxt.get("test_file")):
            if rel and (root / rel).is_file():
                gate_stages._fhash(root / rel)
                hashed += 1
        out["hashed"] = hashed
        out["ok"] = True
    except Exception as exc:
        out["error"] = type(exc).__name__
    out["secs"] = round(time.monotonic() - t0, 3)
    _LAST.clear()
    _LAST.update(out)
    return out


def start(root: Path, skip: Iterable[str] = ()) -> Optional[cf.Future]:
    """Launch non-blocking read-only CPU prefetch for the next goal while the GPU runs."""
    if not enabled():
        return None
    try:
        return _pool().submit(_warm, Path(root), tuple(skip))
    except Exception:
        return None


def last() -> Dict[str, Any]:
    return dict(_LAST)
