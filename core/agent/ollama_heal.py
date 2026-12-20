"""Batch 27 Pillar 1: rich HTTPError diagnostics + bounded Ollama self-healing (ETHER_OLLAMA_HEAL).

Live 2026-12-19 02:12–09:12 AM COT: every learning cycle failed with opaque `infra: HTTPError`
because `sota._guard` caught `HTTPError` as `OSError` and kept only `type(exc).__name__`,
discarding the HTTP status code and Ollama's JSON error body, while `live_host.ollama_up()`
only checked `GET /api/tags` (200 OK even when `/api/chat` returns 500 OOM / runner crash).

This module provides:
  * `format_infra_error(exc)`: extracts HTTP status + sanitized body snippet (max 160 chars,
    never leaking bearer/token strings) so `host_main.json` logs the exact failure reason.
  * `is_recoverable_http(exc)`: True for transient 5xx (500/502/503/504) or runner/OOM errors.
  * `trim_prompt(prompt, max_chars)`: deterministic head+tail prompt trim for reduced-ctx retry.
  * `restart_ollama_hidden(root)`: rate-limited, completely windowless (`scripts/win_quiet.py`)
    Ollama restart when `/api/chat` is stuck in a 5xx runner crash loop.
  * `call_with_heal(call_fn, prompt, num_ctx, root, ...)`: bounded 1-step reduced-ctx retry
    plus optional rate-limited restart retry when `ETHER_OLLAMA_HEAL=1` (code default off, host on).
"""
from __future__ import annotations

import json
import os
import re
import time
import urllib.error
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Callable, Dict, Optional

_SECRET_RE = re.compile(
    r"(?i)(bearer\s+[a-z0-9._\-]{8,}|ghp_[a-z0-9]{10,}|github_pat_[a-z0-9_]{10,}|sk-[a-z0-9]{10,})"
)
_RECOVERABLE_STATUS = {500, 502, 503, 504}
_RESTART_HINTS = ("runner", "terminated", "memory", "oom", "cuda", "vram", "eof", "load", "killed", "500", "503")


def enabled() -> bool:
    return os.getenv("ETHER_OLLAMA_HEAL", "0").strip().lower() in ("1", "on", "true", "yes")


def restart_cooldown_s() -> float:
    try:
        return max(30.0, float(os.getenv("ETHER_OLLAMA_RESTART_COOLDOWN_S", "300")))
    except ValueError:
        return 300.0


def _sanitize(text: str, limit: int = 160) -> str:
    cleaned = _SECRET_RE.sub("[REDACTED]", text or "")
    cleaned = " ".join(cleaned.split())
    return cleaned[:limit]


def _extract_http_body(exc: BaseException) -> str:
    body = ""
    cached = getattr(exc, "_ether_body", None)
    if isinstance(cached, str):
        return cached
    read_fn = getattr(exc, "read", None)
    if callable(read_fn):
        try:
            raw = read_fn()
            if isinstance(raw, bytes):
                body = raw.decode("utf-8", errors="replace")
            elif isinstance(raw, str):
                body = raw
        except Exception:
            body = ""
    if body:
        try:
            parsed = json.loads(body)
            if isinstance(parsed, dict) and parsed.get("error"):
                body = str(parsed["error"])
        except Exception:
            pass
    try:
        setattr(exc, "_ether_body", body)
    except Exception:
        pass
    return body


def error_details(exc: BaseException) -> Dict[str, Any]:
    """Structured error metadata for infra logging (never raises)."""
    name = type(exc).__name__
    code = getattr(exc, "code", None)
    reason = str(getattr(exc, "reason", "") or "")
    body = _extract_http_body(exc) if isinstance(exc, urllib.error.HTTPError) or hasattr(exc, "read") else ""
    detail = _sanitize(body or reason or str(exc), limit=160)
    if code is not None:
        summary = f"{name} {code}: {detail}" if detail else f"{name} {code}"
    else:
        summary = f"{name}: {detail}" if detail and detail != name else name
    return {
        "type": name,
        "status": int(code) if isinstance(code, int) else None,
        "detail": detail,
        "summary": summary[:180],
    }


def format_infra_error(exc: BaseException) -> str:
    """Compact human-readable infra error string including HTTP status and sanitized body."""
    return str(error_details(exc)["summary"])


def is_recoverable_http(exc: BaseException) -> bool:
    code = getattr(exc, "code", None)
    if isinstance(code, int) and code in _RECOVERABLE_STATUS:
        return True
    if isinstance(exc, (TimeoutError, ConnectionResetError, ConnectionAbortedError, BrokenPipeError)):
        return True
    return False


def needs_restart_hint(exc: BaseException) -> bool:
    info = error_details(exc)
    if info["status"] in (500, 502, 503):
        return True
    low = (info["detail"] or "").lower()
    return any(h in low for h in _RESTART_HINTS)


def trim_prompt(prompt: str, max_chars: int = 4200) -> str:
    """Keep the task header and trailing code/instructions when shrinking context on retry."""
    if len(prompt) <= max_chars:
        return prompt
    head = int(max_chars * 0.55)
    tail = max_chars - head - 32
    return prompt[:head].rstrip() + "\n\n... [trimmed for context] ...\n\n" + prompt[-max(200, tail):].lstrip()


def _state_path(root: Path) -> Path:
    return Path(root) / "artifacts" / "ollama_heal.json"


def _load_state(root: Path) -> Dict[str, Any]:
    path = _state_path(root)
    if path.is_file():
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
            if isinstance(data, dict):
                return data
        except Exception:
            pass
    return {"restarts": 0, "last_restart_ts": 0.0, "events": []}


def _record_event(root: Path, event: Dict[str, Any], *, restarted: bool = False,
                  now: Optional[float] = None) -> None:
    try:
        state = _load_state(root)
        ts_now = time.time() if now is None else now
        if restarted:
            state["restarts"] = int(state.get("restarts") or 0) + 1
            state["last_restart_ts"] = ts_now
        events = list(state.get("events") or [])
        events.append({"ts": datetime.now(timezone.utc).isoformat(), **event})
        state["events"] = events[-20:]
        path = _state_path(root)
        path.parent.mkdir(parents=True, exist_ok=True)
        tmp = path.with_suffix(".tmp")
        tmp.write_text(json.dumps(state, indent=2) + "\n", encoding="utf-8")
        os.replace(tmp, path)
    except Exception:
        pass


def can_restart(root: Path, now: Optional[float] = None) -> bool:
    state = _load_state(root)
    ts_now = time.time() if now is None else now
    last = float(state.get("last_restart_ts") or 0.0)
    return (ts_now - last) >= restart_cooldown_s()


def restart_ollama_hidden(root: Path, *, now: Optional[float] = None) -> Dict[str, Any]:
    """Rate-limited, windowless Ollama restart (Windows: taskkill + popen_hidden via win_quiet)."""
    if not can_restart(root, now=now):
        return {"ok": False, "reason": "cooldown"}
    if os.name != "nt":
        _record_event(root, {"action": "restart_skipped", "reason": "non_windows"}, now=now)
        return {"ok": False, "reason": "non_windows"}
    try:
        from scripts.live_host import ollama_up, start_ollama
        from scripts.win_quiet import run_hidden

        run_hidden(["taskkill", "/F", "/IM", "ollama.exe", "/T"], timeout=10)
        run_hidden(["taskkill", "/F", "/IM", "ollama_llama_server.exe", "/T"], timeout=10)
        time.sleep(1.5)
        started = bool(start_ollama())
        deadline = time.monotonic() + 12.0
        up = ollama_up()
        while not up and time.monotonic() < deadline:
            time.sleep(0.5)
            up = ollama_up()
        res = {"ok": bool(started and up), "started": started, "up": up}
        _record_event(root, {"action": "restart", **res}, restarted=True, now=now)
        return res
    except Exception as exc:
        res = {"ok": False, "reason": type(exc).__name__}
        _record_event(root, {"action": "restart_error", **res}, restarted=True, now=now)
        return res


def call_with_heal(
    call_fn: Callable[[str, int], str],
    prompt: str,
    ctx: int,
    root: Optional[Path] = None,
    *,
    restart_fn: Optional[Callable[[Path], Dict[str, Any]]] = None,
) -> str:
    """Execute an Ollama call; on recoverable 5xx/OOM when ETHER_OLLAMA_HEAL=1, retry once with
    reduced context and (if still failing) once after a rate-limited hidden Ollama restart."""
    try:
        return call_fn(prompt, ctx)
    except Exception as exc:
        if not enabled() or not is_recoverable_http(exc):
            raise
        info = error_details(exc)
        smaller_ctx = max(2048, ctx // 2)
        trimmed = trim_prompt(prompt, max_chars=4200)
        if root is not None:
            _record_event(root, {"action": "retry_reduced_ctx", "ctx_from": ctx, "ctx_to": smaller_ctx,
                                 "error": info["summary"]})
        try:
            return call_fn(trimmed, smaller_ctx)
        except Exception as exc2:
            if root is None or not needs_restart_hint(exc2):
                raise
            restarter = restart_fn or restart_ollama_hidden
            rst = restarter(root)
            if not rst.get("ok"):
                raise
            return call_fn(trimmed, smaller_ctx)
