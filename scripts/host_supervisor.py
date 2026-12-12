"""ETHER-Host supervisor: the one long-lived process on the 1650.

    pythonw scripts/host_supervisor.py          # loop (Windows default)
    python  scripts/host_supervisor.py --once   # one writer pass, then exit

One cycle = stop-file check -> git pull --ff-only (disk updates the writer)
-> ensure Ollama -> `python -m scripts.host_main` in a child process with a
timeout. The child is the writer pass (host_main.tick writes app_alive).
The supervisor never fakes app_alive: it only writes artifacts/supervisor.json.

Singleton: OS lock on artifacts/host.lock (gone when the process dies).
Crash/timeout of a pass -> exponential backoff. Supervisor code changed by
the pull -> release lock, start a fresh copy, exit. Stop: artifacts/host.stop
(written by `host.cmd stop`) or SIGTERM/SIGINT.
"""
from __future__ import annotations

import json
import os
import signal
import subprocess
import sys
import tempfile
import threading
import time
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional

ROOT_HERE = Path(__file__).resolve().parents[1]
if str(ROOT_HERE) not in sys.path:
    sys.path.insert(0, str(ROOT_HERE))

from scripts.host_lock import HostLock  # noqa: E402

LOCK_NAME = "host.lock"
STOP_NAME = "host.stop"
STATE_NAME = "supervisor.json"
TICK_TIMEOUT_S = int(os.environ.get("ETHER_TICK_TIMEOUT_S", "1800"))
BACKOFF_BASE_S = float(os.environ.get("ETHER_BACKOFF_BASE_S", "15"))
BACKOFF_MAX_S = float(os.environ.get("ETHER_BACKOFF_MAX_S", "900"))
IDLE_S = 60.0
IDLE_MAX_S = float(os.environ.get("ETHER_IDLE_MAX_S", "900"))
SELF_FILES = ("scripts/host_supervisor.py", "scripts/host_lock.py")


def _alive(pid: int) -> bool:
    if pid <= 0:
        return False
    try:
        if os.name == "nt":
            import ctypes
            h = ctypes.windll.kernel32.OpenProcess(0x1000, False, pid)
            if h:
                ctypes.windll.kernel32.CloseHandle(h)
                return True
            return False
        os.kill(pid, 0)
        return True
    except Exception:
        return False


def root() -> Path:
    from scripts.host_main import _root
    return _root()


def paths(base: Path) -> Dict[str, Path]:
    art = Path(base) / "artifacts"
    return {"lock": art / LOCK_NAME, "stop": art / STOP_NAME, "state": art / STATE_NAME, "art": art}


def tick():
    """One in-process writer pass (kept for callers/tests that import it)."""
    from scripts.host_main import tick as host_tick
    return host_tick()


def backoff_s(failures: int, base: float = BACKOFF_BASE_S, cap: float = BACKOFF_MAX_S) -> float:
    if failures <= 0:
        return 0.0
    return float(min(cap, base * (2 ** (failures - 1))))


def drainable_count(base: Optional[Path] = None) -> int:
    """Pending jobs the host pass will actually run (live edit jobs; drain_live_fifo).

    Batch 5: idle_s counted *every* file in artifacts/jobs/pending. 31 medic_hb /
    gem_energy_publish jobs (Matrix/Actions enqueues, oldest 2026-10-12) are not drained
    by any host-path drainer, so the supervisor polled at BUSY 12 s forever: one pass
    every ~32 s and, without the publish throttle, ~230 artifact commits an hour."""
    try:
        from scripts.drain_live_fifo import _edit_job
        from core.kernel.queue import PENDING_DIR

        d = Path(base or os.environ.get("ETHER_ROOT") or ROOT_HERE) / PENDING_DIR
        return sum(1 for p in d.glob("*.json") if p.name != ".gitkeep" and _edit_job(p))
    except Exception:
        return 0


def idle_s() -> float:
    try:
        from core.kernel.poll import poll_seconds
        return float(poll_seconds(drainable_count()))
    except Exception:
        return IDLE_S


def pass_had_work(base: Path) -> Optional[bool]:
    """False when the last writer pass found nothing to do (queue empty, nothing kept)."""
    try:
        row = json.loads((Path(base) / "artifacts" / "host_main.json").read_text(encoding="utf-8"))
    except Exception:
        return None
    sota = row.get("sota") if isinstance(row, dict) else None
    if not isinstance(sota, dict):
        return None
    if int(sota.get("kept_n") or 0) > 0 or sota.get("tried"):
        return True
    return sota.get("note") != "queue empty"


def work_nap_s(default: float, base: Optional[Path] = None) -> float:
    """Batch 19 (ETHER_WORK_NAP_S, host 10): the nap after a pass that had work. The 60 s idle poll after every pass
    was ~6% of the 1650's wall time (passes of ~900 s back to back). Unset = the old poll cadence."""
    raw = os.environ.get("ETHER_WORK_NAP_S", "").strip()
    if not raw and base is not None:
        try:  # the supervisor's own env does not get the committed host defaults; its children do
            from scripts.host_config import load as load_defaults

            raw = str(load_defaults(Path(base)).get("ETHER_WORK_NAP_S") or "").strip()
        except Exception:
            raw = ""
    try:
        return max(1.0, float(raw)) if raw else float(default)
    except ValueError:
        return float(default)


def dry_backoff_s(streak: int, base: float = IDLE_S, cap: float = IDLE_MAX_S) -> float:
    """Empty queue: 60 s, 120 s, 240 s ... capped (no tight loop, no publish churn)."""
    return float(min(cap, base * (2 ** max(0, streak - 1))))


def _quiet_env(base: Path) -> Dict[str, str]:
    env = dict(os.environ)
    try:  # batch 11: committed defaults (config/host_defaults.json); the owner's own env still wins
        from scripts.host_config import apply as apply_defaults
        apply_defaults(base, env)
    except Exception:
        pass
    env["ETHER_ROOT"] = str(base)
    env["PYTHONPATH"] = str(base)
    env["ETHER_SUPERVISOR"] = "1"
    env["GIT_TERMINAL_PROMPT"] = "0"
    env["GCM_INTERACTIVE"] = "Never"
    env["PYTHONIOENCODING"] = "utf-8"
    # A pass started here is the local writer, never the Actions branch.
    for k in ("GITHUB_ACTIONS", "RUNNER_TRACKING_ID"):
        env.pop(k, None)
    return env


def _run_kwargs() -> Dict[str, Any]:
    kw: Dict[str, Any] = {"stdin": subprocess.DEVNULL, "capture_output": True, "text": True}
    if os.name == "nt":
        kw["creationflags"] = 0x08000000
    return kw


def git_head(base: Path) -> str:
    from scripts.host_main import _git
    try:
        p = subprocess.run([_git(), "-C", str(base), "rev-parse", "HEAD"], timeout=30, env=_quiet_env(base), **_run_kwargs())
        return (p.stdout or "").strip() if p.returncode == 0 else ""
    except Exception:
        return ""


STALE_GIT_LOCK_S = 600


def clear_stale_git_lock(base: Path, now: Optional[float] = None) -> bool:
    """Self-repair: a killed git leaves .git/index.lock and every later git call fails."""
    lock = Path(base) / ".git" / "index.lock"
    try:
        age = (now or time.time()) - lock.stat().st_mtime
    except OSError:
        return False
    if age < STALE_GIT_LOCK_S:
        return False
    try:
        lock.unlink()
        return True
    except OSError:
        return False


def _git_run(base: Path) -> Callable[[List[str]], subprocess.CompletedProcess]:
    def run(argv: List[str]) -> subprocess.CompletedProcess:
        return subprocess.run([argv[0], "-C", str(base), *argv[1:]], timeout=120,
                              env=_quiet_env(base), **_run_kwargs())
    return run


def _flag(base: Path, name: str, default: str) -> str:
    """The owner's env first, then config/host_defaults.json (the supervisor never applies them to itself)."""
    if name in os.environ:
        return os.environ[name]
    try:
        from scripts.host_config import load

        return load(base).get(name, default)
    except Exception:
        return default


def _push_runner(base: Path) -> Callable[[List[str]], subprocess.CompletedProcess]:
    """fetch / push with the gh token when there is one (scripts/origin_publish), else plain git."""
    try:
        from scripts.origin_publish import make_runner

        _, authed, _ = make_runner(base)
        return authed
    except Exception:
        return _git_run(base)


SYNC_KEYS = ("note", "quarantined", "stash", "stash_sha", "patch", "host_restored", "host_reapplied", "untracked_moved",
             "aborted", "pushed", "push_err", "local_only", "conflicts", "rollback", "pinned", "unrevert", "canary")


def git_sync(base: Path, smoke: Optional[Callable[[Path], Dict[str, Any]]] = None,
             tests: Optional[Callable[[Path], Dict[str, Any]]] = None,
             push: Optional[Callable[[List[str]], subprocess.CompletedProcess]] = None) -> Dict[str, Any]:
    """Batch 13 (ETHER_PULL_RECONCILE=1): reconcile (scripts/pull_recover.reconcile), then the canary
    (scripts/pull_canary) when the pull changed code. Never a reset; rollback is a revert commit + pin."""
    from scripts.host_main import _git
    from scripts import host_pin, pull_canary, pull_recover

    if not (Path(base) / ".git").exists():
        return {"ok": False, "note": "no_git"}
    cleared = clear_stale_git_lock(base)
    run, git = _git_run(base), _git()
    push = push or _push_runner(base)
    smoke = smoke or run_smoke
    tests = tests or pull_canary.run_tests
    before = git_head(base)
    row: Dict[str, Any] = {"mode": "reconcile", "before": before, "cleared_index_lock": cleared}
    pin = host_pin.pin(base)
    good = before
    pre: Optional[Dict[str, Any]] = None
    if pin.get("bad"):
        push([git, "fetch", "--quiet", "origin", "main"])
        if not host_pin.code_moved_since(run, git, str(pin["bad"])):
            row.update({"ok": True, "note": "pinned", "after": before, "moved": False, "pinned": pin})
            return row
        if pull_canary.enabled():
            pre = pull_canary.baseline(base, run, git, before, tests)  # the good code, before the unrevert
        row["unrevert"] = pull_canary.unrevert(base, run, git, pin)
        if not row["unrevert"].get("ok"):
            row.update({"ok": False, "note": "unrevert_failed", "after": git_head(base), "moved": False})
            return row

    def hook(r: Dict[str, Any]) -> Any:
        if not r.get("code_incoming") or not pull_canary.enabled():
            return None
        return pre if pre is not None else pull_canary.baseline(base, run, git, good, tests)

    rec = pull_recover.reconcile(base, run, git, push=push, before_merge=hook)
    row.update({k: rec[k] for k in SYNC_KEYS if k in rec})
    row["ok"] = bool(rec.get("ok"))
    if not rec.get("ok"):
        row["err"] = rec.get("err")
    after = git_head(base)
    row.update({"after": after, "moved": bool(before and after and before != after)})
    if rec.get("ok") and row["moved"] and pull_canary.enabled() and pull_canary.code_changed(run, git, good, after):
        b = rec.get("baseline")
        b = b if isinstance(b, dict) and (b.get("cached") or b.get("ok")) else None
        c = pull_canary.canary(base, run, git, good, after, smoke, tests, base_row=b)
        row["canary"] = c
        if (c.get("rollback") or {}).get("ok"):
            row["rollback"] = c["rollback"]
            row["pinned"] = c.get("pinned")
            row["after"] = git_head(base)
    pull_recover.write_report(base, row)
    return row


def git_pull(base: Path) -> Dict[str, Any]:
    """Fast-forward only. A diverged tree is left for host_main's publish sync.

    Batch 5: while a rollback pin is set, a tip whose code equals the pinned bad commit
    (artifact-only commits on top) is not pulled again; a new code change clears the pin
    and goes through the post-pull smoke like any other pull."""
    if _flag(base, "ETHER_PULL_RECONCILE", "0") == "1":
        return git_sync(base)  # batch 13: reconcile + canary, no reset ever
    from scripts.host_main import _git
    from scripts import host_pin
    if not (Path(base) / ".git").exists():
        return {"ok": False, "note": "no_git"}
    cleared = clear_stale_git_lock(base)
    before = git_head(base)
    pin = host_pin.pin(base)
    if pin.get("bad"):
        run = _git_run(base)
        try:
            run([_git(), "fetch", "--quiet", "origin", "main"])
            moved = host_pin.code_moved_since(run, _git(), str(pin["bad"]))
        except Exception as exc:
            return {"ok": False, "error": type(exc).__name__, "before": before, "pinned": pin}
        if not moved:
            return {"ok": True, "note": "pinned", "before": before, "after": before, "moved": False,
                    "pinned": pin}
        host_pin.clear_pin(base)
    try:
        p = subprocess.run(
            [_git(), "-C", str(base), "pull", "--ff-only", "--quiet", "origin", "main"],
            timeout=120, env=_quiet_env(base), **_run_kwargs(),
        )
        rc = p.returncode
        err = (p.stderr or "") if rc else ""
    except Exception as exc:
        return {"ok": False, "error": type(exc).__name__, "before": before}
    after = git_head(base)
    row = {"ok": rc == 0, "rc": rc, "before": before, "after": after,
           "moved": bool(before and after and before != after), "cleared_index_lock": cleared}
    if rc:
        from scripts.host_signals import redact
        row["err"] = redact(err.strip())[-300:]  # batch 9: say why (rc 128 alone hid a diverged clone)
        if os.environ.get("ETHER_PULL_RECOVER", "1") != "0":
            # batch 11: recover by itself (artifact-only divergence, dirty artifacts, mergeable code)
            try:
                from scripts.pull_recover import recover
                rec = recover(base, _git_run(base), _git())
            except Exception as exc:
                rec = {"ok": False, "note": "recover_error", "error": type(exc).__name__}
            row["recover"] = rec
            if rec.get("ok"):
                after = git_head(base)
                row.update({"ok": True, "rc": 0, "after": after, "note": "recovered:" + str(rec.get("note")),
                            "moved": bool(before and after and before != after)})
    return row


def self_changed(base: Path, before: str, after: str) -> bool:
    from scripts.host_main import _git
    if not before or not after or before == after:
        return False
    try:
        p = subprocess.run([_git(), "-C", str(base), "diff", "--name-only", before, after, "--", *SELF_FILES],
                           timeout=30, env=_quiet_env(base), **_run_kwargs())
        return bool((p.stdout or "").strip())
    except Exception:
        return False


def venv_python(base: Path, windowless: bool = False) -> str:
    scripts = Path(base) / ".venv" / ("Scripts" if os.name == "nt" else "bin")
    names = (["pythonw.exe", "python.exe"] if windowless else ["python.exe", "pythonw.exe"]) if os.name == "nt" else ["python"]
    for n in names:
        if (scripts / n).is_file():
            return str(scripts / n)
    return sys.executable


# ---------------------------------------------------------------- batch 22: hang-proof supervisor
#
# Live: the last host commit before the stall was 23:45 COT Dec 9 (5cef7d9094, supervisor cycle 70, pid 7908).
# Nothing ran again until 08:31 COT Dec 12 (pid 1920, cycle 0): 57 h. Medic heartbeats kept landing because they
# are written by an outside job that only enqueues artifacts/jobs/pending/medic_hb_* for a live host to drain
# (53 of the 91 pending jobs are undrained medic_hb); nothing in them can restart a Windows process. Every way back
# depended on the supervisor process: the task's 5-min trigger starts a copy that exits on the OS lock while the
# old one holds it, and the boot trigger needs a logon (InteractiveToken). Three off-switches close the in-process
# holes (code default off, host on):
#   ETHER_PASS_TREEKILL  the pass child writes to temp files, not pipes, and a timed-out pass is killed with its
#                        whole process tree (taskkill /T /F, windowless). On Windows, subprocess.run(timeout=...,
#                        capture_output=True) kills only the child and then calls communicate() again, which waits
#                        for EOF on the pipes; any grandchild that inherited them (git, pytest, a tool) blocks the
#                        supervisor for as long as it lives. (POSIX run() only waits for the child.)
#   ETHER_SUP_WATCHDOG   a watchdog thread: no loop progress for ETHER_SUP_STALL_S (3600 s; a pass is cut at
#                        ETHER_TICK_TIMEOUT_S 1800) -> kill the pass tree, write state "watchdog_exit", release the
#                        lock and exit 75, so the task's 5-min trigger / restart-on-failure starts a fresh copy. It
#                        also records every down gap (previous pid's last heartbeat -> this start, and whether the
#                        OS rebooted in between) in supervisor.json "gaps", which origin publishes.
#   ETHER_SUP_TAKEOVER   a new copy that finds the lock held while supervisor.json has not moved for
#                        ETHER_SUP_STALE_S (5400 s) kills the stale holder's tree and takes the lock (recorded in
#                        supervisor.json "takeover"). Covers a holder whose watchdog cannot run.
CHILD: Dict[str, Any] = {}


def _on(base: Path, name: str) -> bool:
    return str(_flag(base, name, "0")).strip().lower() in ("1", "on", "true", "yes")


def _num(base: Path, name: str, default: float) -> float:
    try:
        return float(_flag(base, name, str(default)))
    except (TypeError, ValueError):
        return default


def kill_tree(pid: int) -> bool:
    """Kill pid and every process it started. Windowless on Windows (taskkill under CREATE_NO_WINDOW)."""
    if pid <= 0 or pid == os.getpid():
        return False
    if os.name == "nt":
        try:
            from scripts.win_quiet import run_hidden

            return run_hidden(["taskkill", "/PID", str(pid), "/T", "/F"], timeout=60).returncode == 0
        except Exception:
            return False
    try:
        os.killpg(os.getpgid(pid), signal.SIGKILL)
        return True
    except Exception:
        try:
            os.kill(pid, signal.SIGKILL)
            return True
        except Exception:
            return False


def boot_age_s() -> Optional[float]:
    """Seconds since the OS booted (None when unknown)."""
    try:
        if os.name == "nt":
            import ctypes

            f = ctypes.windll.kernel32.GetTickCount64
            f.restype = ctypes.c_ulonglong
            return float(f()) / 1000.0
        with open("/proc/uptime", encoding="ascii") as fh:
            return float(fh.read().split()[0])
    except Exception:
        return None


def _iso_age(ts: str, now: Optional[float] = None) -> Optional[float]:
    try:
        t = datetime.fromisoformat(str(ts).replace("Z", "+00:00"))
    except ValueError:
        return None
    if t.tzinfo is None:
        t = t.replace(tzinfo=timezone.utc)
    return (now if now is not None else time.time()) - t.timestamp()


def gap_row(prev: Dict[str, Any], now: Optional[float] = None, boot_s: Optional[float] = None) -> Optional[Dict[str, Any]]:
    """The down gap between the previous supervisor's last heartbeat and this start (None if no previous row)."""
    if not prev or not prev.get("ts"):
        return None
    age = _iso_age(str(prev.get("ts")), now)
    if age is None:
        return None
    row = {"down_from": prev.get("ts"), "up_at": datetime.fromtimestamp(now if now is not None else time.time(),
                                                                         timezone.utc).isoformat(timespec="seconds"),
           "gap_s": round(age, 1), "prev_pid": prev.get("pid"), "prev_state": prev.get("state"),
           "prev_cycle": prev.get("cycle"), "boot_s": None if boot_s is None else round(boot_s, 1)}
    row["rebooted"] = None if boot_s is None else bool(boot_s < age)
    return row


def run_pass_tree(base: Path, timeout: int = TICK_TIMEOUT_S) -> Dict[str, Any]:
    """Batch 22 (ETHER_PASS_TREEKILL): run_pass without pipes; a timeout kills the whole tree."""
    argv = [venv_python(base), "-m", "scripts.host_main"]
    t0 = time.monotonic()
    tail = ""
    with tempfile.TemporaryFile() as err, tempfile.TemporaryFile() as out:
        kw = _run_kwargs()
        kw.pop("capture_output", None)
        kw.pop("text", None)
        kw.update({"stdout": out, "stderr": err})
        if os.name != "nt":
            kw["start_new_session"] = True
        try:
            p = subprocess.Popen(argv, cwd=str(base), env=_quiet_env(base), **kw)
        except Exception as exc:
            return {"rc": -1, "ok": False, "secs": 0.0, "err_tail": type(exc).__name__, **_last_stage(base)}
        CHILD["pid"] = p.pid
        try:
            rc = p.wait(timeout=timeout)
        except subprocess.TimeoutExpired:
            killed = kill_tree(p.pid)
            try:
                p.wait(timeout=30)
            except Exception:
                pass
            rc, tail = -9, "timeout" + ("" if killed else " (tree kill failed)")
        finally:
            CHILD.clear()
        if rc and not tail:
            try:
                err.seek(0)
                tail = err.read()[-1600:].decode("utf-8", "replace")[-400:]
            except Exception:
                tail = ""
    row = {"rc": rc, "ok": rc == 0, "secs": round(time.monotonic() - t0, 1), "err_tail": tail if rc else "",
           "tree": True}
    if rc:
        row.update(_last_stage(base))
    return row


def run_pass(base: Path, timeout: int = TICK_TIMEOUT_S) -> Dict[str, Any]:
    """One writer pass in a child process: fresh code from disk, crash- and hang-isolated."""
    if _on(base, "ETHER_PASS_TREEKILL"):
        return run_pass_tree(base, timeout)
    argv = [venv_python(base), "-m", "scripts.host_main"]
    t0 = time.monotonic()
    try:
        p = subprocess.run(argv, cwd=str(base), timeout=timeout, env=_quiet_env(base), **_run_kwargs())
        rc = p.returncode
        tail = (p.stderr or "")[-400:]
    except subprocess.TimeoutExpired:
        rc, tail = -9, "timeout"
    except Exception as exc:
        rc, tail = -1, type(exc).__name__
    row = {"rc": rc, "ok": rc == 0, "secs": round(time.monotonic() - t0, 1), "err_tail": tail if rc else ""}
    if rc:
        row.update(_last_stage(base))
    return row


def _last_stage(base: Path) -> Dict[str, Any]:
    """Batch 12: where a failed / killed pass was (artifacts/host_pass.json, written by host_main._stage)."""
    try:
        data = json.loads((Path(base) / "artifacts" / "host_pass.json").read_text(encoding="utf-8"))
        stages = data.get("stages") if isinstance(data.get("stages"), dict) else {}
        return {"stage": str(data.get("stage") or "")[:40], "stage_elapsed_s": data.get("elapsed_s"),
                "stage_ts": str(data.get("ts") or "")[:40],
                "stages": {str(k)[:40]: v for k, v in list(stages.items())[:16]}}
    except Exception:
        return {}


SMOKE_TIMEOUT_S = int(os.environ.get("ETHER_SMOKE_TIMEOUT_S", "300"))


def run_smoke(base: Path, timeout: int = SMOKE_TIMEOUT_S) -> Dict[str, Any]:
    """Post-pull smoke in a child process (fresh interpreter, new code from disk)."""
    argv = [venv_python(base), "-m", "scripts.host_selfcheck", "--smoke"]
    try:
        p = subprocess.run(argv, cwd=str(base), timeout=timeout, env=_quiet_env(base), **_run_kwargs())
    except subprocess.TimeoutExpired:
        return {"ok": False, "error": "smoke timeout"}
    except Exception as exc:
        return {"ok": False, "error": type(exc).__name__}
    try:
        row = json.loads((p.stdout or "").strip().splitlines()[-1])
    except Exception:
        row = {"error": ((p.stderr or "") + (p.stdout or ""))[-300:] or f"rc={p.returncode}"}
    row["ok"] = p.returncode == 0 and bool(row.get("ok", True))
    row["rc"] = p.returncode
    return row


def after_pull(base: Path, pull: Dict[str, Any], smoke: Callable[[Path], Dict[str, Any]],
               rollback: Optional[Callable[..., Dict[str, Any]]] = None) -> Dict[str, Any]:
    """Smoke-test a pull that moved HEAD; on failure (ETHER_PULL_ROLLBACK=1) roll back locally."""
    from scripts import host_pin
    from scripts.host_main import _git

    row = smoke(base)
    if row.get("ok"):
        host_pin.record_good(base, str(pull.get("after") or ""))
        return {"smoke": row}
    out: Dict[str, Any] = {"smoke": row}
    if host_pin.rollback_enabled():
        good = host_pin.last_good(base) or str(pull.get("before") or "")
        rb = rollback or host_pin.rollback
        out["rollback"] = rb(base, _git_run(base), _git(), good, str(pull.get("after") or ""), row)
    else:
        out["rollback"] = {"ok": False, "note": "ETHER_PULL_ROLLBACK off: running the new code anyway"}
    return out


def ensure_ollama() -> Dict[str, Any]:
    """Start `ollama serve` from the long-lived supervisor so it outlives each pass."""
    if os.name != "nt" and os.environ.get("ETHER_SUPERVISOR_OLLAMA") != "1":
        return {"ok": True, "note": "observe_only"}
    # 1650 has 4 GB VRAM: one resident model, one request at a time.
    os.environ.setdefault("OLLAMA_MAX_LOADED_MODELS", "1")
    os.environ.setdefault("OLLAMA_NUM_PARALLEL", "1")
    try:
        from scripts.live_host import start_ollama
        return {"ok": bool(start_ollama())}
    except Exception as exc:
        return {"ok": False, "error": type(exc).__name__}


def respawn(base: Path) -> Dict[str, Any]:
    argv = [venv_python(base, windowless=True), str(Path(base) / "scripts" / "host_supervisor.py")]
    try:
        from scripts.win_quiet import popen_hidden
        popen_hidden(argv, cwd=str(base), env=_quiet_env(base))
        return {"ok": True}
    except Exception as exc:
        return {"ok": False, "error": type(exc).__name__}


class Supervisor:
    """Loop with injectable seams so Linux tests can drive it without Windows or git."""

    def __init__(
        self,
        base: Path,
        *,
        pull: Optional[Callable[[Path], Dict[str, Any]]] = None,
        run: Optional[Callable[[Path], Dict[str, Any]]] = None,
        ollama: Optional[Callable[[], Dict[str, Any]]] = None,
        changed: Optional[Callable[[Path, str, str], bool]] = None,
        relaunch: Optional[Callable[[Path], Dict[str, Any]]] = None,
        sleep: Optional[Callable[[float], None]] = None,
        idle: Optional[Callable[[], float]] = None,
        max_cycles: Optional[int] = None,
        work: Optional[Callable[[Path], Optional[bool]]] = None,
        smoke: Optional[Callable[[Path], Dict[str, Any]]] = None,
        diverge: Optional[Callable[[Path], Dict[str, Any]]] = None,
        exit_fn: Optional[Callable[[int], None]] = None,
        kill: Optional[Callable[[int], bool]] = None,
    ) -> None:
        self.base = Path(base)
        self.p = paths(self.base)
        self.lock = HostLock(self.p["lock"])
        self.pull = pull or git_pull
        self.run = run or run_pass
        self.ollama = ollama or ensure_ollama
        self.changed = changed or self_changed
        self.relaunch = relaunch or respawn
        self._sleep = sleep or time.sleep
        self.idle = idle or idle_s
        self.max_cycles = max_cycles
        self.work = work or pass_had_work
        self.smoke = smoke or run_smoke
        if diverge is None:
            from scripts.host_signals import diverged as diverge
        self.diverge = diverge
        self.pull_failures = 0  # batch 9: consecutive failed pulls (counted toward health)
        self.health: Dict[str, Any] = {"health": "ok", "worst": None, "signals": [], "n_bad": 0}
        self.dry = 0
        self.failures = 0
        self.cycle = 0
        self.stopping = False
        self.history: List[Dict[str, Any]] = []
        self.started = datetime.now(timezone.utc).isoformat()
        self._exit = exit_fn or os._exit
        self._kill = kill or kill_tree
        self.beat = (time.monotonic(), "start")
        self.gaps: List[Dict[str, Any]] = []
        self.takeover: Optional[Dict[str, Any]] = None
        self.watchdog_on = _on(self.base, "ETHER_SUP_WATCHDOG")
        self.stall_s = _num(self.base, "ETHER_SUP_STALL_S", 3600.0)
        self._wd_stop = threading.Event()
        self.fired: Optional[Dict[str, Any]] = None

    def mark(self, stage: str) -> None:
        """Loop progress for the watchdog (batch 22)."""
        self.beat = (time.monotonic(), stage)

    def check_watchdog(self, now: Optional[float] = None) -> bool:
        """True (and the process exits through exit_fn) when the loop made no progress for stall_s."""
        t, stage = self.beat
        stalled = (time.monotonic() if now is None else now) - t
        if stalled <= self.stall_s:
            return False
        pid = int(CHILD.get("pid") or 0)
        killed = self._kill(pid) if pid else False
        self.fired = {"stage": stage, "stalled_s": round(stalled, 1), "child_pid": pid, "killed_child": killed}
        try:
            self.write_state("watchdog_exit", {"watchdog": self.fired})
        except Exception:
            pass
        try:
            self.lock.release()
        except Exception:
            pass
        self._exit(75)
        return True

    def _watch(self) -> None:
        while not self._wd_stop.wait(30.0):
            if self.check_watchdog():
                return

    def start_watchdog(self) -> None:
        if self.watchdog_on:
            threading.Thread(target=self._watch, name="ether-sup-watchdog", daemon=True).start()

    def note_gap(self) -> None:
        """Before the first write: how long nothing ran (previous pid's last heartbeat -> now)."""
        try:
            prev = json.loads(self.p["state"].read_text(encoding="utf-8"))
        except Exception:
            prev = {}
        if not isinstance(prev, dict):
            return
        old = [g for g in (prev.get("gaps") or []) if isinstance(g, dict)][-9:]
        row = gap_row(prev, boot_s=boot_age_s()) if prev.get("pid") != os.getpid() else None
        self.gaps = old + ([row] if row else [])

    def try_takeover(self) -> bool:
        """Batch 22 (ETHER_SUP_TAKEOVER): the lock is held but the holder's heartbeat is stale -> kill, take it."""
        from scripts.host_lock import lock_pid

        stale = _num(self.base, "ETHER_SUP_STALE_S", 5400.0)
        try:
            prev = json.loads(self.p["state"].read_text(encoding="utf-8"))
        except Exception:
            prev = {}
        age = _iso_age(str((prev or {}).get("ts") or ""))
        pid = lock_pid(self.p["lock"])
        if age is None or age < stale or pid <= 0 or pid == os.getpid():
            return False
        killed = self._kill(pid)
        for _ in range(10):
            self._sleep(1.0)
            if self.lock.acquire():
                break
        self.takeover = {"ts": datetime.now(timezone.utc).isoformat(timespec="seconds"), "old_pid": pid,
                         "heartbeat_age_s": round(age, 1), "killed": killed, "acquired": self.lock.held}
        return self.lock.held

    def stop_requested(self) -> bool:
        return self.stopping or self.p["stop"].is_file()

    def write_state(self, state: str, extra: Optional[Dict[str, Any]] = None) -> Dict[str, Any]:
        row: Dict[str, Any] = {
            "ts": datetime.now(timezone.utc).isoformat(),
            "state": state,
            "pid": os.getpid(),
            "started": self.started,
            "cycle": self.cycle,
            "failures": self.failures,
            "pull_failures": self.pull_failures,
            "health": self.health.get("health"),
            "health_worst": self.health.get("worst"),
            "health_signals": self.health.get("signals") or [],
            "sync": getattr(self, "sync", None) or {},
            "quarantined": (getattr(self, "sync", None) or {}).get("quarantined") or [],
            "note": "supervisor heartbeat only; LIVE is judged from app_alive.json; health = worst signal",
        }
        if getattr(self, "watchdog_on", False):
            row["watchdog"] = {"on": True, "stall_s": self.stall_s, "stage": self.beat[1]}
            if self.gaps:
                row["gaps"] = self.gaps
        if getattr(self, "takeover", None):
            row["takeover"] = self.takeover
        if extra:
            row.update(extra)
        self.p["art"].mkdir(parents=True, exist_ok=True)
        tmp = self.p["state"].with_suffix(".tmp")
        tmp.write_text(json.dumps(row, indent=2, default=str) + "\n", encoding="utf-8")
        os.replace(tmp, self.p["state"])
        return row

    def nap(self, secs: float) -> None:
        """Sleep in 1s slices so a stop file is honoured quickly."""
        end = time.monotonic() + max(0.0, secs)
        while not self.stop_requested():
            left = end - time.monotonic()
            if left <= 0:
                return
            self.mark("nap")
            self._sleep(min(1.0, left))

    def _pull_health(self, pull: Dict[str, Any]) -> None:
        """Batch 9: a failed pull counts; a diverged clone gets an actionable (manual) fix. No reset."""
        from scripts.host_signals import write_diverged

        if pull.get("ok", True) or pull.get("note") == "no_git":
            self.pull_failures = 0
            try:
                write_diverged(self.base, None)
            except Exception:
                pass
            return
        self.pull_failures += 1
        try:
            info = self.diverge(self.base)
        except Exception as exc:
            info = {"ok": False, "error": type(exc).__name__}
        pull["diverged"] = info
        try:
            write_diverged(self.base, {"pull": {k: pull.get(k) for k in ("rc", "err", "error", "before")},
                                       "streak": self.pull_failures, **(info or {})})
        except Exception:
            pass

    def _health(self, pull: Dict[str, Any], res: Dict[str, Any]) -> Dict[str, Any]:
        from scripts.host_signals import host_signals, pass_signals, pull_signals, worst

        sigs = pull_signals(pull, self.pull_failures) + pass_signals(res)
        host_path = self.p["art"] / "host_main.json"
        if host_path.is_file():
            try:
                host = json.loads(host_path.read_text(encoding="utf-8"))
            except Exception:
                host = {}
            sigs += host_signals(host if isinstance(host, dict) else {}, base=self.base, check_age=True)
        self.health = worst(sigs)
        return self.health

    def once(self) -> Dict[str, Any]:
        self.cycle += 1
        self.mark("pull")
        pull = self.pull(self.base)
        self._pull_health(pull)
        if pull.get("mode") == "reconcile":  # batch 13: what the self-sync did, top level in supervisor.json
            self.sync = {k: pull.get(k) for k in SYNC_KEYS if pull.get(k) not in (None, [], "")}
            self.sync.update({"ok": pull.get("ok"), "before": pull.get("before"), "after": pull.get("after"),
                              "ts": datetime.now(timezone.utc).isoformat()})
        if pull.get("moved") and os.environ.get("ETHER_SMOKE", "1") != "0" and pull.get("mode") != "reconcile":
            pull.update(after_pull(self.base, pull, self.smoke))
            if (pull.get("rollback") or {}).get("ok"):
                pull["after"] = str(pull["rollback"].get("good") or pull.get("before") or "")
        if pull.get("moved") and self.changed(self.base, str(pull.get("before") or ""), str(pull.get("after") or "")):
            return {"cycle": self.cycle, "pull": pull, "reload": True}
        self.mark("ollama")
        oll = self.ollama()
        os.environ["ETHER_DRY_STREAK"] = str(self.dry)  # batch 11: the pass's self-drive ladder escalates on it
        self.mark("pass")
        res = self.run(self.base)
        self.mark("after_pass")
        self.failures = 0 if res.get("ok") else self.failures + 1
        row = {"cycle": self.cycle, "pull": pull, "ollama": oll, "pass": res,
               "health": self._health(pull, res).get("health")}
        self.history.append(row)
        return row

    def loop(self) -> int:
        if not self.lock.acquire():
            if not (_on(self.base, "ETHER_SUP_TAKEOVER") and self.try_takeover()):
                return 3  # another supervisor owns the writer
        if self.watchdog_on:
            self.note_gap()
        self.start_watchdog()
        try:
            if self.p["stop"].is_file():
                # `host.cmd stop` is sticky: the 5-min ensure trigger must not undo it.
                self.write_state("stopped", {"reason": "stop_file"})
                return 0
            self.write_state("running")
            while not self.stop_requested():
                row = self.once()
                if row.get("reload"):
                    self.write_state("reloading", {"last": row})
                    self.lock.release()
                    self.relaunch(self.base)
                    return 0
                if self.failures:
                    wait = backoff_s(self.failures)
                else:
                    had = self.work(self.base)
                    self.dry = self.dry + 1 if had is False else 0
                    wait = dry_backoff_s(self.dry) if self.dry else self.idle()
                    if had is True:
                        # batch 19: the last pass had work: start the next one sooner
                        wait = min(wait, work_nap_s(wait, self.base))
                self.write_state("backoff" if self.failures else ("idle" if self.dry else "running"),
                                 {"last": row, "next_in_s": wait, "dry_streak": self.dry})
                if self.max_cycles is not None and self.cycle >= self.max_cycles:
                    break
                self.nap(wait)
            self.write_state("stopped")
            return 0
        finally:
            self._wd_stop.set()
            self.lock.release()


def _install_signals(sup: Supervisor) -> None:
    def _h(_sig: int, _frm: object) -> None:
        sup.stopping = True
    for name in ("SIGTERM", "SIGINT", "SIGBREAK"):
        sig = getattr(signal, name, None)
        if sig is not None:
            try:
                signal.signal(sig, _h)
            except (ValueError, OSError):
                pass


def main(argv: Optional[List[str]] = None) -> int:
    args = list(sys.argv[1:] if argv is None else argv)
    base = root()
    os.environ["ETHER_ROOT"] = str(base)
    if "--once" in args:
        print(json.dumps(tick(), default=str))
        return 0
    if os.name != "nt" and "--loop" not in args:
        # Off the 1650 the writer is observe-only: one pass, no loop.
        print(json.dumps(tick(), default=str))
        return 0
    sup = Supervisor(base)
    _install_signals(sup)
    rc = sup.loop()
    if rc == 3:
        print(json.dumps({"ok": True, "note": "keepalive_already"}))
        return 0
    return rc


if __name__ == "__main__":
    raise SystemExit(main())
