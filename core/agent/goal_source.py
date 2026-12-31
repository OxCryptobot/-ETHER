"""Real goals: one failing test = one goal; lint findings = goals. No answer in the prompt.

Batch 2 (2026-11-19). The honest gate for every goal here is:
  1. the edit is a tool edit to one non-test file (function replace or add),
  2. the target test (or the lint check + affected tests) passes after the edit,
  3. no test that passed before the edit fails after it (regression guard).
The index lives in artifacts/goal_index.json; config/goal_seed.json seeds it so
a fresh host has work before its first scan. A scan shards the test suite so a
tick stays short on the 1650.
"""
from __future__ import annotations

import ast
import hashlib
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import time
import xml.etree.ElementTree as ET
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Dict, Iterable, List, Optional

INDEX = "artifacts/goal_index.json"
SEED = "config/goal_seed.json"
INFRA = (
    "FileNotFoundError: docker", "docker daemon", "ConnectionRefusedError", "urlopen error",
    "TimeoutExpired", "ctypes.windll", "winreg", "ModuleNotFoundError: No module named",
)
EASY_KINDS = ("ImportError", "NameError", "AttributeError", "TypeError", "KeyError", "IndentationError")
FRAME = re.compile(r"^([A-Za-z0-9_./\\-]+\.py):(\d+):", re.M)
IMPORT_NAME = re.compile(r"cannot import name '([A-Za-z_][A-Za-z0-9_]*)' from '([\w.]+)'")
MODULE_ATTR = re.compile(r"module '([\w.]+)' has no attribute '([A-Za-z_][A-Za-z0-9_]*)'")


def _now() -> str:
    return datetime.now(timezone.utc).isoformat()


def enabled() -> bool:
    return os.getenv("ETHER_GOAL_SOURCE", "1") != "0"


def constants_enabled() -> bool:
    """Batch 3: edits may also replace/add module-level assignments (ETHER_EDIT_CONSTANTS=0 = off)."""
    return os.getenv("ETHER_EDIT_CONSTANTS", "1") != "0"


MAX_ASSIGNS = 4
MAX_ASSIGN_LINES = 40


def _assign_names(node: ast.AST) -> List[str]:
    if isinstance(node, ast.Assign):
        return [t.id for t in node.targets if isinstance(t, ast.Name)]
    if isinstance(node, ast.AnnAssign) and isinstance(node.target, ast.Name):
        return [node.target.id]
    return []


def _assign_span(tree: ast.Module, name: str) -> Optional[tuple]:
    """(first, last) line of the last top-level `name = ...` (the binding that wins)."""
    span = None
    for node in tree.body:
        if name in _assign_names(node):
            span = (node.lineno, node.end_lineno or node.lineno)
    return span


def _enclosing_assign(path: Path, line: int) -> str:
    try:
        tree = ast.parse(path.read_text(encoding="utf-8", errors="ignore"))
    except SyntaxError:
        return ""
    for node in tree.body:
        names = _assign_names(node)
        if len(names) == 1 and node.lineno <= line <= (node.end_lineno or node.lineno):
            return names[0]
    return ""


# ---------------------------------------------------------------- pytest runner

def test_env(root: Path, state: Optional[Path] = None, clean: bool = False) -> Dict[str, str]:
    """Batch 9: credentials and proxies are scrubbed from every gate / scan run (audit W35).

    Batch 12c: clean=True also drops every ETHER_* flag (except ETHER_TEST_*), so the run sees what a
    plain `pytest` on a clean machine sees. tests/conftest.py skips its own ETHER_* scrub when
    ETHER_TEST_STATE_ROOT is set, so without this the host's user-wide flags reach the tests."""
    from core.agent.gate_sandbox import scrub_env

    env = scrub_env()
    if clean:
        for k in [k for k in env if k.startswith("ETHER_") and k.split("_", 2)[:2] != ["ETHER", "TEST"]]:
            env.pop(k, None)
    env["PYTHONPATH"] = str(root)
    env["ETHER_TEST_STATE_ROOT"] = str(state or Path(tempfile.mkdtemp(prefix="ether_state_")))
    env.pop("ETHER_SUPERVISOR", None)
    return env


def mod_rel(root: Path, dotted: str) -> str:
    """Dotted module -> repo path: a/b.py, or a/b/__init__.py for a package (batch 5:
    `from core.loop import loop_runner_enabled` was untargetable because core/loop.py
    does not exist; 2 failing tests were dropped as no_repo_target)."""
    base = dotted.replace(".", "/")
    if not (Path(root) / (base + ".py")).is_file() and (Path(root) / base / "__init__.py").is_file():
        return base + "/__init__.py"
    return base + ".py"


def nodeid_of(root: Path, classname: str, name: str) -> str:
    parts = (classname or "").split(".")
    for cut in range(len(parts), 0, -1):
        rel = "/".join(parts[:cut]) + ".py"
        if (Path(root) / rel).is_file():
            rest = parts[cut:]
            return "::".join([rel, *rest, name])
    return f"{classname}::{name}"


def sbfl_enabled() -> bool:
    """Batch 3: scans profile the test run for fault localisation (ETHER_SBFL=0 = off)."""
    return os.getenv("ETHER_SBFL", "1") != "0"


def scan_fast_on() -> bool:
    """Batch 23 (ETHER_SCAN_FAST, code default off, host on): a scan shard runs WITHOUT the SBFL tracer while the
    sbfl route is retired. Live 12-12 10:40 AM Bogota: the scouts shard (16 files) ran into its 240 s timeout with
    0 failing / 0 added on every pass, under a tracer whose spectra feed only the retired route."""
    return os.getenv("ETHER_SCAN_FAST", "0").strip().lower() in ("1", "on", "true", "yes")


def scan_sbfl(root: Path) -> bool:
    if not sbfl_enabled():
        return False
    if scan_fast_on() and retire_on():
        try:
            return "sbfl" not in retired_routes(root)
        except Exception:
            return True
    return True


BYTECODE_WINDOW_S = 300
_SKIP_DIRS = {".git", ".venv", "venv", "node_modules", "__pycache__", "memory", "artifacts", "out", "attic"}


def drop_recent_bytecode(root: Path, window_s: int = BYTECODE_WINDOW_S) -> int:
    """Batch 6: delete cached bytecode of .py files written in the last window_s seconds.

    CPython validates a .pyc by the source's mtime (whole seconds) and size. An edit, a revert
    and a second edit of the same length inside one second left the first edit's bytecode
    in __pycache__, so the gate tested the wrong code (seen as a flaky new-module test: a
    correct `return 2 * x` judged with the reverted `return x + 2`). Cheap: one stat per file."""
    now = time.time()
    n = 0
    for dirpath, dirnames, filenames in os.walk(root):
        dirnames[:] = [d for d in dirnames if d not in _SKIP_DIRS and not d.startswith(".")]
        for f in filenames:
            if not f.endswith(".py"):
                continue
            path = os.path.join(dirpath, f)
            try:
                if now - os.stat(path).st_mtime > window_s:
                    continue
            except OSError:
                continue
            cache = os.path.join(dirpath, "__pycache__")
            if not os.path.isdir(cache):
                continue
            stem = f[:-3] + "."
            for c in os.listdir(cache):
                if c.startswith(stem) and c.endswith(".pyc"):
                    try:
                        os.remove(os.path.join(cache, c))
                        n += 1
                    except OSError:
                        pass
    return n


GATE_TIMEOUT_S = int(os.getenv("ETHER_GATE_TIMEOUT_S", "180"))
TIMING = "artifacts/gate_timing.json"


# Batch 10 item 0: the host went idle on Nov 24 because every guard-suite baseline on the 1650
# ran past the fixed 180 s timeout (18 of the last 25 attempts: 'gate aborted: baseline timeout',
# secs 182-193), each abort counted as a try, and after MAX_TRIES / MAX_TARGET_TRIES every open
# goal was unselectable while real_queue still showed 95 open. The gate timeout now follows the
# measured seconds per test file (EWMA of completed runs; a timeout raises the estimate), and a
# per-goal boost after each baseline abort. ETHER_GATE_TIMEOUT_SCALE=0 = fixed ETHER_GATE_TIMEOUT_S.
def _env_float(name: str, default: float) -> float:
    try:
        return float(os.getenv(name, str(default)))
    except ValueError:
        return default


def load_timing(root: Path) -> Dict[str, Any]:
    from core.agent.attempt_tree import live_root

    root = live_root(root)  # batch 13: a scratch attempt tree reads / writes the live timings
    try:
        data = json.loads((Path(root) / TIMING).read_text(encoding="utf-8"))
        return data if isinstance(data, dict) else {}
    except Exception:
        return {}


def record_timing(root: Path, n_files: int, secs: float, timed_out: bool = False,
                  file_secs: Optional[Dict[str, float]] = None) -> Dict[str, Any]:
    """EWMA of seconds per test file over gate/baseline runs. A timeout is a lower bound.
    Batch 16: file_secs (junit time per test file) also feeds a per-file EWMA and the process overhead."""
    if n_files <= 0 or secs <= 0:
        return {}
    from core.agent.attempt_tree import live_root

    root = live_root(root)
    data = load_timing(root)
    per = float(secs) / n_files
    cur = float(data.get("secs_per_file") or 0.0)
    if timed_out:
        new = max(cur, per * 1.25)  # it needed more than `secs`; never lower the estimate on a timeout
        step = _env_float("ETHER_TIMING_TIMEOUT_STEP", 0.0)
        if cur > 0 and step >= 1.0:
            # batch 12: the timeout was itself margin x cur x files, so per*1.25 ratcheted the estimate
            # up 2.5x per timeout (secs_per_file 15.3 -> 24.5, gate timeout 491 -> 782 s). Host: max +10 %.
            new = min(new, cur * step)
        data["timeouts"] = int(data.get("timeouts") or 0) + 1
    else:
        new = per if cur <= 0 else 0.7 * cur + 0.3 * per
        data["runs"] = int(data.get("runs") or 0) + 1
    if file_secs and not timed_out:
        files = data.setdefault("files", {})
        for f, t in file_secs.items():
            old = float(files.get(f) or 0.0)
            files[f] = round(t if old <= 0 else 0.7 * old + 0.3 * t, 3)
        data["files"] = dict(list(files.items())[-400:])
        over = max(0.0, float(secs) - sum(file_secs.values()))
        cur_o = float(data.get("overhead_s") or 0.0)
        data["overhead_s"] = round(over if cur_o <= 0 else 0.7 * cur_o + 0.3 * over, 2)
    data.update({"secs_per_file": round(new, 3), "last": {"files": n_files, "secs": round(float(secs), 1),
                                                          "timeout": bool(timed_out), "ts": _now()}})
    try:
        path = Path(root) / TIMING
        path.parent.mkdir(parents=True, exist_ok=True)
        tmp = path.with_suffix(".tmp")
        tmp.write_text(json.dumps(data, indent=1, sort_keys=True) + "\n", encoding="utf-8")
        os.replace(tmp, path)
    except OSError:
        pass
    return data


def gate_timeout(root: Path, n_files: int, aborts: int = 0, files: Optional[List[str]] = None) -> int:
    """Seconds allowed for one guard-suite run: max(base, margin x measured secs/file x files),
    times 1.5 per earlier baseline abort of this goal, capped at ETHER_GATE_TIMEOUT_MAX_S.

    Batch 16: when the run's test files have their own measured times (timing "files", from junit), the
    estimate is margin x (process overhead + the sum of those files' times, the average for unknown files).
    A suite of slow handler files gets the time it measurably needs; nothing else changes."""
    base = GATE_TIMEOUT_S
    if os.getenv("ETHER_GATE_TIMEOUT_SCALE", "1") == "0":
        return base
    cap = max(base, int(_env_float("ETHER_GATE_TIMEOUT_MAX_S", 900)))  # batch 12: host default 600
    margin = max(1.0, _env_float("ETHER_GATE_TIMEOUT_MARGIN", 2.0))
    timing = load_timing(root)
    per = float(timing.get("secs_per_file") or 0.0)
    want = max(float(base), margin * per * max(1, n_files))
    known = timing.get("files") or {}
    if files and os.getenv("ETHER_GATE_TIMEOUT_PER_FILE", "1") != "0" and any(f in known for f in files):
        est = float(timing.get("overhead_s") or 0.0) + sum(float(known.get(f) or per) for f in files)
        want = max(float(base), margin * est)
    want *= 1.5 ** max(0, min(int(aborts), 6))
    return int(min(cap, round(want)))


def run_pytest(root: Path, args: List[str], timeout: Optional[int] = None, sbfl: bool = False,
               sandbox: Optional[bool] = None, aborts: int = 0, clean_env: bool = False) -> Dict[str, Any]:
    """Run pytest, return {nodeid: status} plus failure texts. Never writes the repo.

    sbfl=True also records which repo functions each test entered (core/agent/fault_loc.py).
    Batch 9: by default the run happens in a synced sandbox copy (core/agent/gate_sandbox.py)
    with a scrubbed environment; `tamper` lists copy files the run changed; `rc == -9` and
    `timeout: True` mark a run that did not finish (callers must abort, not compare)."""
    from core.agent import gate_sandbox

    real_root = Path(root)
    measured = timeout is None and list(args) != ["tests"]
    if timeout is None:
        timeout = gate_timeout(real_root, len(args), aborts, files=list(args)) if measured else GATE_TIMEOUT_S
    from core.agent import pass_budget

    timeout, clipped = pass_budget.clip(timeout)  # batch 12: never outlive the writer pass budget
    use_box = gate_sandbox.enabled() if sandbox is None else bool(sandbox)
    drop_recent_bytecode(real_root)
    box: Dict[str, Any] = {}
    if use_box:
        try:
            box = gate_sandbox.sync(real_root)
            root = Path(str(box["dir"]))
            drop_recent_bytecode(root)
        except Exception as exc:  # never fall back silently to an unscrubbed in-place run
            return {"ok": False, "rc": -8, "status": {}, "fail": {}, "secs": 0.0, "spectra": {},
                    "sandbox_error": f"{type(exc).__name__}: {str(exc)[:160]}"}
    else:
        root = real_root
    tmp = Path(tempfile.mkdtemp(prefix="ether_pt_"))
    xml = tmp / "r.xml"
    argv = [sys.executable, "-m", "pytest", "-q", "-p", "no:cacheprovider", "--tb=short",
            "-o", "junit_family=xunit1", f"--junitxml={xml}", "--continue-on-collection-errors"]
    env = test_env(root, tmp / "state", clean=clean_env)
    spectra_path = tmp / "sbfl.json"
    if sbfl:
        shutil.copyfile(Path(__file__).with_name("fault_loc.py"), tmp / "ether_sbfl.py")
        env["PYTHONPATH"] = str(root) + os.pathsep + str(tmp)
        env["ETHER_SBFL_OUT"] = str(spectra_path)
        env["ETHER_SBFL_ROOT"] = str(root)
        argv += ["-p", "ether_sbfl"]
    argv += list(args)
    t0 = time.monotonic()
    from core.agent import gate_jail

    # batch 10: OS-level jail (ETHER_GATE_JAIL, default auto = strongest backend that passes a probe)
    proc = gate_jail.run(argv, cwd=str(root), env=env, timeout=timeout, writable=(str(tmp),))
    rc = proc.returncode
    if proc.timed_out:
        shutil.rmtree(tmp, ignore_errors=True)
        secs = round(time.monotonic() - t0, 1)
        if measured and not clipped:  # a deadline cut says nothing about the suite's speed
            record_timing(real_root, len(args), max(secs, float(timeout)), timed_out=True)
        return {"ok": False, "rc": -9, "status": {}, "fail": {}, "secs": secs,
                "timeout": True, "timeout_s": timeout, "spectra": {}, "jail": proc.jail,
                **({"deadline": True} if clipped else {})}
    if rc == -7 and proc.jail == "refused":
        shutil.rmtree(tmp, ignore_errors=True)
        return {"ok": False, "rc": -7, "status": {}, "fail": {}, "secs": 0.0, "spectra": {}, "jail": proc.jail,
                "sandbox_error": "gate jail refused: " + proc.stderr[:120]}
    status: Dict[str, str] = {}
    fail: Dict[str, str] = {}
    file_secs: Dict[str, float] = {}
    try:
        tree = ET.parse(xml).getroot()
        for tc in tree.iter("testcase"):
            nid = nodeid_of(root, tc.get("classname") or "", tc.get("name") or "")
            try:
                f = nid.split("::", 1)[0]
                file_secs[f] = file_secs.get(f, 0.0) + float(tc.get("time") or 0.0)
            except ValueError:
                pass
            st = "pass"
            for tag in ("failure", "error"):
                el = tc.find(tag)
                if el is not None:
                    st = "fail"
                    fail[nid] = ((el.get("message") or "") + "\n" + (el.text or ""))[-2000:]
            if tc.find("skipped") is not None:
                st = "skip"
            status[nid] = st
    except Exception:
        pass
    spectra: Dict[str, Any] = {}
    if sbfl and spectra_path.is_file():
        try:
            raw = json.loads(spectra_path.read_text(encoding="utf-8"))
            spectra = {"tests": raw.get("tests") or {}}
        except Exception:
            spectra = {}
    shutil.rmtree(tmp, ignore_errors=True)
    row = {"ok": rc == 0, "rc": rc, "status": status, "fail": fail, "secs": round(time.monotonic() - t0, 1),
           "spectra": spectra, "jail": proc.jail, "timeout_s": timeout}
    if file_secs and os.getenv("ETHER_BASELINE_FILE_CACHE", "0").strip().lower() in ("1", "on", "true", "yes"):
        row["file_secs"] = {k: round(v, 2) for k, v in file_secs.items()}  # batch 22: per-file cache savings
    if status and list(args) != ["tests"] and not sbfl and not any("::" in str(a) for a in args):
        record_timing(real_root, len(args), row["secs"], file_secs=file_secs)
    if use_box:
        row["sandbox"] = True
        try:
            row["tamper"] = gate_sandbox.tamper(real_root, root)
        except Exception as exc:
            row["tamper"] = [f"<tamper check failed: {type(exc).__name__}>"]
    return row


DEADLINE_ABORT = "pass deadline"
# batch 12: baseline failures that are a property of the test file, not of one goal
QUARANTINE_REASONS = ("baseline timeout", "baseline produced no test results")


def baseline_abort(res: Dict[str, Any]) -> str:
    """Batch 9 (audit W6): why a baseline run cannot be compared against, or ''."""
    if res.get("deadline"):
        return DEADLINE_ABORT  # batch 12: cut by the pass budget, not the goal's fault
    if res.get("timeout") or res.get("rc") == -9:
        return "baseline timeout"
    if res.get("sandbox_error"):
        return "sandbox error: " + str(res["sandbox_error"])[:120]
    if not res.get("status"):
        return "baseline produced no test results"
    return ""


# ---------------------------------------------------------------- failure -> goal

def _enclosing(path: Path, line: int) -> str:
    try:
        tree = ast.parse(path.read_text(encoding="utf-8", errors="ignore"))
    except SyntaxError:
        return ""
    best = ""
    for node in tree.body:
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)) and node.lineno <= line <= (node.end_lineno or 0):
            return node.name
        if isinstance(node, ast.ClassDef) and node.lineno <= line <= (node.end_lineno or 0):
            for sub in node.body:
                if isinstance(sub, (ast.FunctionDef, ast.AsyncFunctionDef)) and sub.lineno <= line <= (sub.end_lineno or 0):
                    return f"{node.name}.{sub.name}"
            best = node.name
    return best


def _kind(text: str) -> str:
    m = re.search(r"\b([A-Z][A-Za-z]+(?:Error|Exception))\b", text or "")
    return m.group(1) if m else "AssertionError"


def goal_from_failure(root: Path, nodeid: str, text: str,
                      spectra: Optional[Dict[str, Any]] = None) -> Optional[Dict[str, Any]]:
    """One failing test -> one goal, or None when the failure is infra or untargetable."""
    return classify_failure(root, nodeid, text, spectra)[0]


DROP_REASONS = ("spec_drift", 
    "collection_error", "infra", "protected_target", "source_text_assert", "no_repo_target", "no_symbol",
    "too_large", "too_many_sites", "test_bug",
)


def _multi_on() -> bool:
    """Batch 5: ETHER_MULTI_EDIT=1 adds multi-target / new-file goals (core/agent/multi_edit.py)."""
    return os.getenv("ETHER_MULTI_EDIT", "0") == "1"

# Batch 4: the 4B replies with the whole function, capped by num_predict. Batch 3 used 240
# tokens for every goal, so 13 of the 50 seed targets could never be written out in full.
# The reply cap now follows the target's size up to REPLY_MAX; bigger targets are dropped
# ("too_large") or, for SBFL, skipped for the next suspect.
REPLY_MIN = 240
CHARS_PER_TOKEN = 3.3


def reply_max() -> int:
    try:
        return max(REPLY_MIN, int(os.getenv("ETHER_REPLY_MAX", "768")))
    except ValueError:
        return 768


def est_tokens(text: str) -> int:
    return int(len(text or "") / CHARS_PER_TOKEN) + 1


def lint_fit_on() -> bool:
    """Batch 20 (ETHER_LINT_REPLY_FIT, default on): lint goals get a reply cap that fits their function, and a
    function too large for any reply becomes an edit window anchored on the finding's line."""
    return os.getenv("ETHER_LINT_REPLY_FIT", "1").strip().lower() not in ("0", "off", "false", "no")


def reply_tokens(root: Path, goal: Dict[str, Any]) -> int:
    """num_predict for a real goal: room for the whole current function (+25% and a margin)."""
    if goal.get("span"):
        from core.agent import span_edit

        return max(REPLY_MIN, min(reply_max(), int(est_tokens(span_edit.span_text(root, goal)) * 1.25) + 64))
    if goal.get("kind") == "lint" and lint_fit_on():
        # batch 20: a lint goal's reply is the whole function too. It got REPLY_MIN (240) tokens whatever the
        # function's size: 40 of 91 recorded "no function" rows were 3 lint goals cut off mid-function.
        cur = _func_source(Path(root) / goal["file"], goal["symbol"])
        return max(REPLY_MIN, min(reply_max(), int(est_tokens(cur) * 1.25) + 64)) if cur else REPLY_MIN
    if goal.get("kind") == "lint" or goal.get("missing") or goal.get("symbol_kind") == "assign":
        cur = _func_source(Path(root) / goal["file"], goal["symbol"]) if goal.get("symbol_kind") == "assign" else ""
        return max(REPLY_MIN, min(reply_max(), est_tokens(cur) * 2 + 64)) if cur else REPLY_MIN
    cur = _func_source(Path(root) / goal["file"], goal["symbol"])
    return max(REPLY_MIN, min(reply_max(), int(est_tokens(cur) * 1.25) + 64))


def fits_reply(root: Path, goal: Dict[str, Any]) -> bool:
    if goal.get("targets"):
        from core.agent import multi_edit

        return multi_edit.fits(root, goal["targets"])
    if goal.get("missing") or (goal.get("kind") == "lint" and not lint_fit_on()):
        return True
    if goal.get("span"):
        from core.agent import span_edit

        return span_edit.fits(root, goal, reply_max(), est_tokens)
    cur = _func_source(Path(root) / goal["file"], goal["symbol"])
    return not cur or int(est_tokens(cur) * 1.1) <= reply_max()
SOURCE_TEXT = re.compile(r"""(?:Path\(|open\()\s*["'](?:core|scripts|gems|dashboard|\.github)/"""
                         r"""|inspect\.getsource\(|/\s*["'](?:core|scripts|gems|dashboard|\.github)["']\s*/""")
# Batch 6: a NameError raised in the test file itself for a name some repo module defines is a
# test bug (missing import in the test); the host may not edit tests, so it is not a goal.
TEST_NAME_ERROR = re.compile(r"^(tests/[\w/]+\.py):\d+: in \w+\n(?:.*\n){0,3}?E\s+NameError: name '(\w+)' is not defined", re.M)


def _repo_frames(root: Path, text: str) -> List[tuple]:
    """(rel, line) for every frame in a non-test repo file, deepest last."""
    out: List[tuple] = []
    for fm in FRAME.finditer(text or ""):
        rel = fm.group(1).replace("\\", "/")
        base = str(root).replace("\\", "/")
        if rel.startswith(base):
            rel = rel[len(base) + 1:]
        if rel.startswith("/") or ":" in rel[:3] or ".." in rel.split("/"):
            continue
        if (root / rel).is_file() and not rel.startswith("tests/") and "site-packages" not in rel:
            out.append((rel, int(fm.group(2))))
    return out


def _sbfl_off(root: Path) -> bool:
    """Batch 22: no new sbfl goals while the sbfl route is retired (ETHER_ROUTE_RETIRE)."""
    try:
        return retire_on() and "sbfl" in retired_routes(root)
    except Exception:
        return False


def classify_failure(root: Path, nodeid: str, text: str, spectra: Optional[Dict[str, Any]] = None) -> tuple:
    """(goal, reason). reason is "goal" or one of DROP_REASONS (batch 3 coverage report).

    Targets, in order: the missing name of an ImportError; the deepest repo frame
    that is not protected (its function, or its module-level assignment when
    ETHER_EDIT_CONSTANTS is on); the function the test imports and calls. The
    prompt is still built from the error, the test and the current file only.
    """
    from core.agent.goal_quality import protected

    root = Path(root)
    if nodeid.startswith("::"):
        return None, "collection_error"  # no test to gate on
    if any(m in (text or "") for m in INFRA):
        repo_module = False
        if _multi_on():  # batch 5: a missing *repo* module is a new-file goal, not infra
            from core.agent import multi_edit

            repo_module = multi_edit.new_module_target(root, text) is not None and \
                not any(m in (text or "") for m in INFRA if not m.startswith("ModuleNotFoundError"))
        if not repo_module:
            return None, "infra"
    test_file = nodeid.split("::", 1)[0]
    saw_protected = False
    for m in (IMPORT_NAME.search(text or ""), MODULE_ATTR.search(text or "")):
        if not m:
            continue
        name, mod = (m.group(1), m.group(2)) if m.re is IMPORT_NAME else (m.group(2), m.group(1))
        rel = mod_rel(root, mod)
        if (root / rel).is_file():
            if protected(rel):
                saw_protected = True
            else:
                return _goal(root, nodeid, test_file, rel, name, True, text, via="import_error"), "goal"
    for rel, line in reversed(_repo_frames(root, text)):
        if protected(rel):
            saw_protected = True
            continue
        symbol = _enclosing(root / rel, line)
        via = "frame"
        if not symbol and constants_enabled():
            symbol = _enclosing_assign(root / rel, line)
            via = "frame_assign"
        if symbol:
            goal = _goal(root, nodeid, test_file, rel, symbol, False, text, via=via)
            if goal is not None and via == "frame" and not fits_reply(root, goal):
                goal = _fit_large(root, goal, nodeid, text, frame_line=line)
            if goal is not None:
                if via == "frame_assign":
                    goal["symbol_kind"] = "assign"
                elif _multi_on():
                    from core.agent import multi_edit

                    alts = multi_edit.frame_alts(root, text, (rel, symbol))
                    if alts:
                        goal["alt_targets"] = alts
                return goal, "goal"
    from core.agent import spec_drift

    if spec_drift.enabled() and spec_drift.classify(nodeid, text, repo_frames=[])["spec_drift"]:
        return None, "spec_drift"  # batch 25: 0-source-frame test-body assertion (stale spec)
    target, symbol_hint = _target_from_test(root, nodeid)
    if target and symbol_hint:
        goal = _goal(root, nodeid, test_file, target, symbol_hint, False, text, via="test_import")
        if goal is not None and not fits_reply(root, goal):
            # Batch 6: too large to rewrite. A window the failing assert's own literal points at
            # (e.g. the "resolved" list main() writes), else a fitting spectrum suspect, else a
            # window on any evidence.
            from core.agent import span_edit

            strong = span_edit.make_span(root, goal, text, words=span_edit.assert_words(root, nodeid, text),
                                         min_score=2.0, cap_tokens=reply_max())
            if strong is not None and fits_reply(root, strong):
                return strong, "goal"
            suspect = None if (_test_imports_only_protected(root, nodeid) or _sbfl_off(root)) \
                else _sbfl_target(root, nodeid, spectra, text)
            if suspect:
                sgoal = _goal(root, nodeid, test_file, suspect[0], suspect[1], False, text, via="sbfl")
                if sgoal is not None:
                    sgoal["suspicion"] = suspect[2]
                    sgoal["large_target"] = f"{target}::{symbol_hint}"
                    return sgoal, "goal"
            goal = _fit_large(root, goal, nodeid, text)
        if goal is not None and _multi_on():
            from core.agent import multi_edit

            alts = multi_edit.test_alts(root, nodeid, (target, symbol_hint))
            if alts:
                goal["alt_targets"] = alts
        return goal, "goal"
    large: list = []
    suspect = None if (_test_imports_only_protected(root, nodeid) or _sbfl_off(root)) \
        else _sbfl_target(root, nodeid, spectra, text, large)
    if large and (suspect is None or large[0][2] > SPAN_MARGIN * suspect[2]):
        # Batch 6: the most suspicious function is too large to rewrite -> a window in it,
        # anchored on the failure's evidence (else fall back to the best fitting suspect).
        lgoal = _goal(root, nodeid, test_file, large[0][0], large[0][1], False, text, via="sbfl")
        if lgoal is not None:
            sgoal = _fit_large(root, lgoal, nodeid, text, min_score=2.0)
            if sgoal.get("span"):
                sgoal["suspicion"] = large[0][2]
                return sgoal, "goal"
    if suspect:
        goal = _goal(root, nodeid, test_file, suspect[0], suspect[1], False, text, via="sbfl")
        if goal is not None:
            goal["suspicion"] = suspect[2]
            if _multi_on():
                from core.agent import multi_edit

                alts = multi_edit.sbfl_alts(root, nodeid, spectra, text, (suspect[0], suspect[1]))
                if alts:
                    goal["alt_targets"] = alts
            return goal, "goal"
    multi_reason = ""
    if _multi_on():
        from core.agent import multi_edit

        mgoal, multi_reason = multi_edit.classify(root, nodeid, text)
        if mgoal is not None:
            if multi_edit.fits(root, mgoal["targets"]):
                return mgoal, "goal"
            return None, "too_large"
        if multi_reason == "too_many_sites":
            return None, "too_many_sites"
    if _is_test_bug(root, text):
        return None, "test_bug"
    agoal = _assign_from_test(root, nodeid, text)
    if agoal is not None:
        if not fits_reply(root, agoal):
            agoal = _fit_large(root, agoal, nodeid, text)
        return agoal, "goal"
    if saw_protected or _test_imports_only_protected(root, nodeid):
        return None, "protected_target"
    if not _multi_on():
        from core.agent import multi_edit

        if len(set(multi_edit.SITE.findall(text or ""))) > multi_edit.MAX_TARGETS:
            return None, "too_many_sites"
    if SOURCE_TEXT.search(_test_source(root, nodeid)):
        return None, "source_text_assert"
    if _repo_frames(root, text):
        return None, "no_symbol"
    return None, "no_repo_target"


SBFL_MIN = 0.3  # below this the suspect is mostly noise (shared helpers)


def sbfl_rank() -> str:
    """ETHER_SBFL_RANK: "b5" (default, batch 5) = hub + dispatcher resolution + failure-text
    evidence; "hub" = batch 4 (Ochiai, hub demotion, error-text tokens); "ochiai" = batch 3."""
    mode = os.getenv("ETHER_SBFL_RANK", "b5").strip().lower()
    return mode if mode in ("ochiai", "hub") else "b5"


def _sbfl_target(root: Path, nodeid: str, spectra: Optional[Dict[str, Any]], text: str = "",
                 large: Optional[list] = None) -> Optional[tuple]:
    """Most suspicious editable function the failing test entered, or None.

    Batch 6: when `large` is a list, the best-ranked suspect that is too large to rewrite is
    appended to it as (rel, qual, score, key) so the caller can offer it as a span goal."""
    from core.agent.goal_quality import protected

    if not spectra:
        return None
    try:
        test_src = (Path(root) / nodeid.split("::", 1)[0]).read_text(encoding="utf-8", errors="ignore")
    except Exception:
        test_src = ""
    imported = {mod_rel(root, m) for m in re.findall(r"(?:from|import) ([A-Za-z_][\w.]*)", test_src)}
    best = None
    ranked_calls = sbfl_ranked(root, nodeid, spectra, text)
    for score, order, rel, qual in ranked_calls:
        if score < SBFL_MIN:
            break
        if protected(rel) or Path(rel).name.startswith("_") or not (Path(root) / rel).is_file():
            continue
        if qual.count(".") > 1 or not _is_function(root, rel, qual):
            continue
        key = (score + (0.05 if rel in imported else 0.0), order)
        if not fits_reply(root, {"file": rel, "symbol": qual}):
            if large is not None and (not large or key > large[0][3]):
                large[:] = [(rel, qual, score, key)]
            continue  # cannot be written out in one reply: try the next suspect
        if best is None or key > best[0]:
            best = (key, rel, qual, score)
    return (best[1], best[2], best[3]) if best else None


def sbfl_ranked(root: Path, nodeid: str, spectra: Optional[Dict[str, Any]], text: str = "") -> list:
    """Ranked suspects under the configured ranker (see sbfl_rank)."""
    from core.agent.fault_loc import ochiai, rank, rank5

    mode = sbfl_rank()
    if mode == "ochiai":
        return ochiai(spectra or {}, nodeid)
    hint = (text or "") + "\n" + _test_source(root, nodeid)
    if mode == "hub":
        return rank(spectra or {}, nodeid, hint=hint)
    return rank5(spectra or {}, nodeid, hint=hint, root=str(root), text=text or "")


def _test_imports_only_protected(root: Path, nodeid: str) -> bool:
    from core.agent.goal_quality import protected

    src = _test_source(root, nodeid)
    mods = re.findall(r"(?:from|import) ((?:core|scripts|gems|dashboard)[\w.]*)", src)
    if not mods:
        try:
            module_src = (Path(root) / nodeid.split("::", 1)[0]).read_text(encoding="utf-8", errors="ignore")
        except Exception:
            return False
        names = set(re.findall(r"\b([A-Za-z_]\w*)\(", src))
        for mm in re.finditer(r"from ((?:core|scripts|gems|dashboard)[\w.]*) import ([\w, ]+)", module_src):
            if any(n.strip() in names for n in mm.group(2).split(",")):
                mods.append(mm.group(1))
    rels = [mod_rel(root, m) for m in mods]
    rels = [r for r in rels if (Path(root) / r).is_file()]
    return bool(rels) and all(protected(r) for r in rels)


def _is_function(root: Path, rel: str, symbol: str) -> bool:
    try:
        tree = ast.parse((Path(root) / rel).read_text(encoding="utf-8", errors="ignore"))
    except Exception:
        return False
    span_node = None
    body = tree.body
    for name in symbol.split("."):
        span_node = next((n for n in body if isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef))
                          and n.name == name), None)
        if span_node is None:
            return False
        body = getattr(span_node, "body", [])
    return isinstance(span_node, (ast.FunctionDef, ast.AsyncFunctionDef))


def _target_from_test(root: Path, nodeid: str) -> tuple:
    """No repo frame: the first function the test imports and calls, from a non-protected module.

    Handles `from m import f` + `f(`, `import a.b as c` / `from a import b` (module) +
    `c.f(` (batch 3)."""
    from core.agent.goal_quality import protected

    src = _test_source(root, nodeid)
    rel_test = nodeid.split("::", 1)[0]
    try:
        module_src = (Path(root) / rel_test).read_text(encoding="utf-8", errors="ignore")
    except Exception:
        return "", ""
    for text in (src, module_src):
        for m in re.finditer(r"from ([A-Za-z_][\w.]*) import (?:\(([\w, \n]+)\)|([\w, ]+))", text):
            rel = mod_rel(root, m.group(1))
            listed = (m.group(2) or m.group(3) or "").replace("\n", ",")
            names = [n.strip().split(" as ")[0].strip() for n in listed.split(",") if n.strip()]
            if (Path(root) / rel).is_file() and not protected(rel):
                for name in names:
                    if re.search(rf"\b{re.escape(name)}\(", src) and _is_function(root, rel, name):
                        return rel, name
            for name in names:  # from pkg import module
                sub = m.group(1).replace(".", "/") + "/" + name + ".py"
                if (Path(root) / sub).is_file() and not protected(sub):
                    hit = _called_attr(root, sub, name, src)
                    if hit:
                        return sub, hit
        for m in re.finditer(r"^\s*import ([A-Za-z_][\w.]*)(?: as (\w+))?", text, re.M):
            rel = mod_rel(root, m.group(1))
            alias = m.group(2) or m.group(1)
            if (Path(root) / rel).is_file() and not protected(rel):
                hit = _called_attr(root, rel, alias, src)
                if hit:
                    return rel, hit
    return "", ""


SPAN_MARGIN = 1.1  # a too-large SBFL suspect must outrank the best fitting one by 10% to win a span


def _fit_large(root: Path, goal: Dict[str, Any], nodeid: str, text: str,
               frame_line: Optional[int] = None, min_score: float = 1.0) -> Dict[str, Any]:
    """Batch 6: a too-large function becomes a span goal when evidence anchors a window."""
    from core.agent import span_edit

    sgoal = span_edit.make_span(root, goal, text, _test_source(root, nodeid), frame_line=frame_line,
                                cap_tokens=reply_max(), min_score=min_score)
    return sgoal if sgoal is not None and fits_reply(root, sgoal) else goal


def _is_test_bug(root: Path, text: str) -> bool:
    m = TEST_NAME_ERROR.search(text or "")
    if not m:
        return False
    name = m.group(2)
    pat = re.compile(rf"^(?:{re.escape(name)}\s*[:=]|def {re.escape(name)}\b|class {re.escape(name)}\b)", re.M)
    for d in ("core", "scripts", "gems"):
        for p in (Path(root) / d).rglob("*.py"):
            try:
                if pat.search(p.read_text(encoding="utf-8", errors="ignore")):
                    return True
            except Exception:
                continue
    return False


MAX_ASSIGN_GOAL_LINES = 80


def _assign_from_test(root: Path, nodeid: str, text: str) -> Optional[Dict[str, Any]]:
    """Batch 6: the test imports a module-level CONSTANT and its failing assert reads it -> assign goal.

    Only with ETHER_EDIT_CONSTANTS on, only UPPER_CASE names bound once at module level in a
    non-protected repo file, at most MAX_ASSIGN_GOAL_LINES long, and only when the error text
    or the test's assert lines mention it."""
    from core.agent.goal_quality import protected

    if not constants_enabled():
        return None
    src = _test_source(root, nodeid)
    rel_test = nodeid.split("::", 1)[0]
    try:
        module_src = (Path(root) / rel_test).read_text(encoding="utf-8", errors="ignore")
    except Exception:
        return None
    err_idents = set(re.findall(r"\b[A-Za-z_]\w*\b", "\n".join(
        ln for ln in (text or "").splitlines() if ln.lstrip().startswith(("E ", "assert")))))
    # lines of the test that the failing assert reads: the assert itself, or `x = ...` feeding it
    feeds = [ln for ln in src.splitlines() if re.match(r"\s*(\w+)\s*=", ln) and
             re.match(r"\s*(\w+)\s*=", ln).group(1) in err_idents]
    asserts = "\n".join(feeds + [ln for ln in (text or "").splitlines() if ln.lstrip().startswith(("E ", "assert"))])
    for m in re.finditer(r"from ([A-Za-z_][\w.]*) import (?:\(([\w, \n]+)\)|([\w, ]+))", module_src + "\n" + src):
        rel = mod_rel(root, m.group(1))
        if not (Path(root) / rel).is_file() or protected(rel):
            continue
        listed = (m.group(2) or m.group(3) or "").replace("\n", ",")
        for name in [n.strip().split(" as ")[0].strip() for n in listed.split(",") if n.strip()]:
            if not re.fullmatch(r"[A-Z][A-Z0-9_]+", name) or not re.search(rf"\b{name}\b", asserts):
                continue
            try:
                tree = ast.parse((Path(root) / rel).read_text(encoding="utf-8", errors="ignore"))
            except SyntaxError:
                continue
            span = _assign_span(tree, name)
            if not span or span[1] - span[0] + 1 > MAX_ASSIGN_GOAL_LINES:
                continue
            goal = _goal(root, nodeid, rel_test, rel, name, False, text, via="test_import_assign")
            if goal is None:
                continue
            goal["symbol_kind"] = "assign"
            return goal
    return None


def _called_attr(root: Path, rel: str, alias: str, src: str) -> str:
    for fm in re.finditer(rf"\b{re.escape(alias)}\.([A-Za-z_]\w*)\(", src):
        if _is_function(root, rel, fm.group(1)):
            return fm.group(1)
    return ""


def _goal(root: Path, nodeid: str, test_file: str, target: str, symbol: str, missing: bool, text: str,
          via: str) -> Optional[Dict[str, Any]]:
    from core.agent.goal_quality import protected

    if protected(target):
        return None
    gid = "fix_" + re.sub(r"[^A-Za-z0-9_]+", "_", nodeid.split("::", 1)[-1])[:60]
    return {
        "via": via,
        "id": gid,
        "kind": "fix_test",
        "nodeid": nodeid,
        "test_file": test_file,
        "file": target,
        "symbol": symbol,
        "missing": bool(missing),
        "test_import": via == "test_import",
        "error_kind": _kind(text),
        "error": (text or "").strip()[-700:],
    }


def tractability(root: Path, goal: Dict[str, Any]) -> float:
    """Higher = more likely a 4B with file-local context fixes it in one edit."""
    score = 0.5
    if goal.get("error_kind") in EASY_KINDS:
        score += 0.25
    if goal.get("missing"):
        score += 0.1
    if goal.get("via") == "test_import":
        score -= 0.15  # the failing line is in the test; the culprit may be elsewhere
    if goal.get("via") == "sbfl":
        score -= 0.2  # localised by spectrum, not by a frame: least certain target
    try:
        lines = len((Path(root) / goal["file"]).read_text(encoding="utf-8", errors="ignore").splitlines())
    except Exception:
        lines = 2000
    score -= min(0.3, lines / 2000.0)
    if goal.get("kind") == "lint":
        score += 0.15
    if len(str(goal.get("error") or "")) > 600:
        score -= 0.05
    if "." in str(goal.get("symbol") or ""):
        score -= 0.05
    return round(max(0.0, min(1.0, score)), 3)


# ---------------------------------------------------------------- lint -> goal

LINT_RULES = ("F821", "F811", "F841")


def ruff_bin() -> Optional[str]:
    """ruff on PATH, else next to the interpreter (the host's .venv\\Scripts is not on
    pythonw's PATH, so lint goals were silently empty there)."""
    found = shutil.which("ruff")
    if found:
        return found
    for name in ("ruff.exe", "ruff"):
        cand = Path(sys.executable).with_name(name)
        if cand.is_file():
            return str(cand)
    return None


def lint_goals(root: Path, rules: Optional[Iterable[str]] = None) -> List[Dict[str, Any]]:
    """ruff findings that are real bugs (undefined names, shadowed defs). Needs ruff.
    rules: batch 19 (core/agent/goal_supply) passes more real-bug rules; default LINT_RULES."""
    rules = list(rules) if rules is not None else list(LINT_RULES)
    from core.agent.goal_quality import protected

    ruff = ruff_bin()
    if not ruff:
        return []
    try:
        proc = subprocess.run([ruff, "check", "core", "scripts", "gems", "--select", ",".join(rules),
                               "--output-format", "json", "--exit-zero", "--no-cache"],
                              cwd=str(root), capture_output=True, text=True, timeout=60)
        rows = json.loads(proc.stdout or "[]")
    except Exception:
        return []
    out: Dict[str, Dict[str, Any]] = {}
    for r in rows:
        rel = os.path.relpath(r.get("filename") or "", str(root)).replace("\\", "/")
        if protected(rel) or Path(rel).name.startswith("_"):
            continue
        line = int((r.get("location") or {}).get("row") or 0)
        symbol = _enclosing(Path(root) / rel, line)
        if not r.get("code") or r.get("code") == "invalid-syntax":
            continue
        if not symbol or "." in symbol and r.get("code") == "F811":
            continue
        gid = f"lint_{r.get('code')}_{Path(rel).stem}_{symbol.replace('.', '_')}"[:80]
        row = out.setdefault(gid, {
            "id": gid, "kind": "lint", "rule": r.get("code"), "file": rel, "symbol": symbol,
            "error_kind": "NameError" if r.get("code") == "F821" else "Lint", "error": "",
        })
        row["error"] = (row["error"] + f"\nline {line}: {r.get('code')} {r.get('message')}").strip()[-600:]
        row.setdefault("lint_line", line)
    if lint_fit_on():
        from core.agent import span_edit

        for gid, row in list(out.items()):
            if fits_reply(root, row):
                continue
            # batch 20: the function is too large to rewrite in one reply: a window around the finding instead
            sp = span_edit.make_span(root, row, row["error"], frame_line=int(row.get("lint_line") or 0) or None)
            if sp is not None and sp.get("span") and fits_reply(root, sp):
                out[gid] = sp
            else:
                out.pop(gid)
    return list(out.values())


def lint_clear(root: Path, goal: Dict[str, Any]) -> bool:
    if goal.get("checker") == "mypy":  # batch 21: type goals re-run mypy on the file
        from core.agent import type_goals

        return type_goals.clear(root, goal)
    ruff = ruff_bin()
    if not ruff:
        return False
    try:
        proc = subprocess.run([ruff, "check", goal["file"], "--select", goal["rule"], "--output-format", "json",
                               "--exit-zero", "--no-cache"], cwd=str(root), capture_output=True, text=True, timeout=60)
        rows = json.loads(proc.stdout or "[]")
    except Exception:
        return False
    for r in rows:
        line = int((r.get("location") or {}).get("row") or 0)
        if _enclosing(Path(root) / goal["file"], line) == goal["symbol"]:
            return False
    return True


# ---------------------------------------------------------------- index

def load_index(root: Path) -> Dict[str, Any]:
    for rel in (INDEX, SEED):
        path = Path(root) / rel
        if path.is_file():
            try:
                data = json.loads(path.read_text(encoding="utf-8"))
                if isinstance(data, dict):
                    data.setdefault("goals", {})
                    data.setdefault("done", [])
                    data.setdefault("dropped", {})
                    data.setdefault("cursor", 0)
                    return data
            except Exception:
                pass
    return {"goals": {}, "done": [], "dropped": {}, "cursor": 0}


def save_index(root: Path, data: Dict[str, Any]) -> None:
    path = Path(root) / INDEX
    path.parent.mkdir(parents=True, exist_ok=True)
    data["updated"] = _now()
    tmp = path.with_suffix(".tmp")
    tmp.write_text(json.dumps(data, indent=1, sort_keys=True) + "\n", encoding="utf-8")
    os.replace(tmp, path)


def test_files(root: Path) -> List[str]:
    return sorted(p.relative_to(root).as_posix() for p in (Path(root) / "tests").glob("test_*.py"))


def scan(root: Path, n_files: int = 8, timeout: int = 240, files: Optional[Iterable[str]] = None) -> Dict[str, Any]:
    """Shard: run the next n test files, refresh their goals. Resolved ones leave the index."""
    root = Path(root)
    data = load_index(root)
    all_files = test_files(root)
    if files is None:
        cur = int(data.get("cursor") or 0) % max(1, len(all_files))
        files = (all_files[cur:] + all_files[:cur])[:n_files]
        data["cursor"] = (cur + n_files) % max(1, len(all_files))
    files = list(files)
    res = run_pytest(root, files, timeout=timeout, sbfl=scan_sbfl(root))
    goals = data["goals"]
    for gid in [g for g, row in goals.items() if row.get("test_file") in files and row.get("kind") == "fix_test"]:
        if res["status"].get(goals[gid].get("nodeid")) == "pass":
            goals.pop(gid)
    added = 0
    for nid, text in res["fail"].items():
        goal, reason = classify_failure(root, nid, text, res.get("spectra"))
        if goal is not None and not fits_reply(root, goal):
            goal, reason = None, "too_large"
        if goal is None:
            data["dropped"][nid] = reason
            continue
        data["dropped"].pop(nid, None)
        if goal["id"] not in goals and goal["id"] not in data["done"]:
            added += 1
        goal["tractability"] = tractability(root, goal)
        goals[goal["id"]] = merge_goal(goals.get(goal["id"], {}), goal)
    if not data.get("lint_ts") or files and files[0] == all_files[0]:
        for goal in lint_goals(root):
            if goal["id"] not in data["done"]:
                goal["tractability"] = tractability(root, goal)
                # batch 20: refresh the target shape (a span window replaces a too-large whole function)
                goals[goal["id"]] = merge_goal(goals.get(goal["id"], {}), goal) if lint_fit_on() \
                    else goals.get(goal["id"], goal)
        data["lint_ts"] = _now()
    save_index(root, data)
    return {"ok": True, "files": len(files), "failing": len(res["fail"]), "added": added,
            "goals": len(goals), "secs": res["secs"]}



# ---------------------------------------------------------------- batch 18: prune resolved goals

def prune_on() -> bool:
    return os.getenv("ETHER_PRUNE_RESOLVED", "1").strip().lower() not in ("0", "off", "false", "no")


def prune_every_s() -> float:
    return max(0.0, _env_float("ETHER_PRUNE_EVERY_S", 1800))


def prune_max_nodes() -> int:
    return max(1, int(_env_float("ETHER_PRUNE_MAX_NODES", 16)))


def prune_changed_only() -> bool:
    return os.getenv("ETHER_PRUNE_CHANGED_ONLY", "1").strip().lower() not in ("0", "off", "false", "no")


def _prune_sig(root: Path, g: Dict[str, Any]) -> str:
    h = hashlib.sha1()
    for rel in (g.get("file"), g.get("test_file")):
        try:
            h.update((Path(root) / str(rel)).read_bytes() if rel else b"")
        except OSError:
            h.update(b"?")
    return h.hexdigest()[:16]


def prune_resolved(root: Path, now: Optional[float] = None, force: bool = False) -> Dict[str, Any]:
    """Drop open goals whose target already passes, without a model call or a guard-suite baseline.

    Recorded host data: 15 "already present" rows, median 127 s each (a full baseline, and since batch 17 a model
    call too), on goals fixed by an earlier keep, a pull or a sibling's edit. scan() already drops a goal when
    its test file passes, but it walks the suite 8 files at a time, so a stale goal can wait many passes.

    Every ETHER_PRUNE_EVERY_S (30 min): ONE pytest run of the open fix_test goals' node ids together, and the
    lint check for open lint goals. A goal whose node passes (or whose lint finding is gone) leaves the index
    exactly as scan() would drop it; if it still fails in its file, the next scan finds it again. An infra
    failure (timeout, sandbox error, no results) drops nothing. Not a keep, not graded, no reward."""
    root = Path(root)
    now = time.time() if now is None else now
    data = load_index(root)
    last = _ts(data.get("prune_ts"))
    if not prune_on():
        return {"ran": False, "why": "off"}
    if not force and last is not None and now - last < prune_every_s():
        return {"ran": False, "why": "recent"}
    open_ = [g for gid, g in (data.get("goals") or {}).items() if gid not in set(data.get("done") or [])]
    tree = ""
    row: Dict[str, Any] = {"ran": True}
    if prune_changed_only():
        # batch 19: on the host one run of all 70 open nodes took 518 s of a 904 s pass. A goal can only become
        # resolved when the code changed, so a goal is re-checked only once per code tree (gate_stages.tree_key),
        # goals whose own file or test file changed first, at most ETHER_PRUNE_MAX_NODES nodes per run.
        from core.agent import gate_stages

        tree = gate_stages.tree_key(root) or ""
        seen = data.get("prune_seen") or {}
        sigs = data.get("prune_sigs") or {}
        todo = [g for g in open_ if not tree or seen.get(g["id"]) != tree]
        if not todo:
            data["prune_ts"] = datetime.fromtimestamp(now, timezone.utc).isoformat()
            save_index(root, data)
            return {"ran": False, "why": "unchanged", "open": len(open_)}
        cur = {g["id"]: _prune_sig(root, g) for g in todo}
        todo.sort(key=lambda g: (sigs.get(g["id"]) == cur[g["id"]], str(seen.get(g["id"] + "@ts") or ""), g["id"]))
        tests = [g for g in todo if g.get("kind") == "fix_test" and g.get("nodeid")][: prune_max_nodes()]
        open_ = tests + [g for g in todo if g.get("kind") == "lint"]
        row["pending"] = len(todo) - len(open_)
    nodes = sorted({g["nodeid"] for g in open_ if g.get("kind") == "fix_test" and g.get("nodeid")})
    passing: set = set()
    row["nodes"] = len(nodes)
    if nodes:
        files = sorted({n.split("::", 1)[0] for n in nodes})
        res = run_pytest(root, nodes, timeout=gate_timeout(root, len(files), files=files))
        row["secs"] = res.get("secs")
        if res.get("timeout") or res.get("sandbox_error") or not res.get("status"):
            row["infra"] = True
        else:
            passing = {n for n in nodes if res["status"].get(n) == "pass"}
    lint_gone = [g["id"] for g in open_ if g.get("kind") == "lint" and lint_clear(root, g)]
    data = load_index(root)  # fresh copy: nothing else writes while the single writer runs this
    dropped = [gid for gid, g in list(data["goals"].items())
               if (g.get("kind") == "fix_test" and g.get("nodeid") in passing) or gid in lint_gone]
    for gid in dropped:
        data["goals"].pop(gid, None)
    data["prune_ts"] = datetime.fromtimestamp(now, timezone.utc).isoformat()
    data["pruned_total"] = int(data.get("pruned_total") or 0) + len(dropped)
    if tree and not row.get("infra"):
        seen = data.setdefault("prune_seen", {})
        sigs = data.setdefault("prune_sigs", {})
        stamp = data["prune_ts"]
        for g in open_:
            if g["id"] in data["goals"]:
                seen[g["id"]], seen[g["id"] + "@ts"] = tree, stamp
                sigs[g["id"]] = _prune_sig(root, g)
        live = set(data["goals"])
        for k in [k for k in seen if k.split("@", 1)[0] not in live]:
            seen.pop(k, None)
        for k in [k for k in sigs if k not in live]:
            sigs.pop(k, None)
    row.update({"n_dropped": len(dropped), "dropped": sorted(dropped)[:20]})
    data["prune_last"] = {**{k: row.get(k) for k in ("nodes", "secs", "pending", "n_dropped", "infra")},
                          "ts": data["prune_ts"]}  # batch 21: visible in learning_summary "prune"
    save_index(root, data)
    return row

# Batch 15: keys that describe WHERE / HOW a goal edits. A re-scan that re-targets a goal (e.g. sbfl now
# points at another function, or the function shrank and fits a whole-function reply) must not inherit
# the old target's span: the stale sha made every later attempt end "no edit: stale span".
TARGET_KEYS = ("span", "symbol_kind", "alt_targets", "targets", "suspicion", "large_target", "missing")


def merge_goal(old: Dict[str, Any], new: Dict[str, Any]) -> Dict[str, Any]:
    """The refreshed goal: host bookkeeping from old, every target-shape key from new only."""
    merged = {**(old or {}), **new}
    for k in TARGET_KEYS:
        if k not in new:
            merged.pop(k, None)
    return merged


def ranked(root: Path) -> List[Dict[str, Any]]:
    data = load_index(root)
    rows = [g for g in data["goals"].values() if g.get("id") not in data["done"]]
    from core.agent import planted

    if planted.live_only():
        # batch 9 (audit W10): 35 of 56 failing-test seed goals target modules the writer never imports
        live = planted.live_files(root)
        rows = [g for g in rows if g.get("kind") != "fix_test" or g.get("file") in live]
    tries = data.get("tries") or {}
    # Batch 3: SBFL can point many failing tests at one function. Failed tries on a
    # (file, symbol) count against every goal that targets it, so the 1650 does not
    # spend 20 attempts on one wrong suspect.
    by_target: Dict[tuple, int] = {}
    for g in data["goals"].values():
        key = (g.get("file"), g.get("symbol"))
        by_target[key] = by_target.get(key, 0) + int(tries.get(g.get("id"), 0))
    for g in rows:
        own = int(tries.get(g["id"], 0))
        shared = by_target.get((g.get("file"), g.get("symbol")), 0) - own
        g["_rank"] = float(g.get("tractability") or 0) - 0.2 * own - 0.1 * shared
        g["_target_tries"] = own + shared
    rows = sorted(rows, key=lambda g: (-g["_rank"], g["id"]))
    from core.agent import scouts

    if scouts.enabled():  # batch 10 item 5e: weighted round robin by source, test_import first
        rows = scouts.interleave(rows)
    return rows


MAX_TRIES = 3
MAX_TARGET_TRIES = 6


def _ts(value: Any) -> Optional[float]:
    try:
        dt = datetime.fromisoformat(str(value))
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=timezone.utc)
        return dt.timestamp()
    except Exception:
        return None


def abort_backoff_s(n: int) -> float:
    """Seconds a goal waits after its n-th baseline abort (n >= 1)."""
    base = max(0.0, _env_float("ETHER_ABORT_BACKOFF_S", 1800))
    return min(86400.0, base * 2 ** max(0, int(n) - 1))


def abort_max() -> int:
    return max(1, int(_env_float("ETHER_ABORT_MAX", 6)))


def retry_after_s(rounds: int) -> float:
    """Batch 10 item 0: an exhausted goal (MAX_TRIES failed model attempts) comes back after
    ETHER_GOAL_RETRY_S x 2^rounds, at most ETHER_GOAL_MAX_ROUNDS times. 0 = never (batch 9)."""
    return max(0.0, _env_float("ETHER_GOAL_RETRY_S", 172800)) * 2 ** max(0, int(rounds))


def _blocked(root: Path, g: Dict[str, Any], data: Dict[str, Any], now: float,
             thr: Optional[set] = None) -> str:
    """Why next_real would not pick g ('' = selectable). One reason, the first that applies.
    thr: the throttled routes, when the caller already computed them (batch 18: they depend on which routes
    still have runnable goals)."""
    tries = data.get("tries") or {}
    aborts = (data.get("aborts") or {}).get(g["id"]) or {}
    from core.agent import repair_ledger

    if repair_ledger.blocks(root, g):
        return "repair_protected"  # batch 31: a restored function is not "cleaned up" again
    if queue_floor_on() and retire_on() and route_of(g) in retired_routes(root):
        return "route_retired"  # batch 23: a retired route's goal is retired, spent tries or not
    if int(tries.get(g["id"], 0)) >= MAX_TRIES:
        return "exhausted"
    if g.get("targets") and not _multi_on():
        return "multi_off"
    if g.get("via") == "sbfl" and int(g.get("_target_tries") or 0) >= MAX_TARGET_TRIES:
        return "target_exhausted"
    if not (Path(root) / g["file"]).is_file() and not any(
            t.get("kind") == "new_file" for t in g.get("targets") or []):
        return "missing_file"
    n = int(aborts.get("n") or 0)
    if n >= abort_max():
        return "abort_parked"
    tf = g.get("test_file")
    if tf and tf in _quarantined_files(data, now):
        return "file_quarantined"
    if retire_on() and route_of(g) in retired_routes(root):
        return "route_retired"
    from core.agent import infra_backoff, spec_drift

    if infra_backoff.enabled() and g["id"] in infra_backoff.cooling_goals(root, now=now):
        return "infra_cooling"  # batch 27: poison goal cooling after consecutive infra errors
    if spec_drift.enabled() and spec_drift.is_spec_drift_goal(root, g):
        return "spec_drift"  # batch 25: block open 0-source-frame test_import spec-drift goals
    if route_of(g) in (throttled_routes(root) if thr is None else thr):
        return "route_throttled"
    if n:
        last = _ts(aborts.get("ts"))
        if last is not None and now - last < abort_backoff_s(n):
            return "abort_backoff"
    return ""


def queue_floor_on() -> bool:
    """Batch 23 (ETHER_QUEUE_FLOOR, code default off, host on). Live 12-12 10:46 AM Bogota: real_queue selectable 0
    of 131 open (58 exhausted, 72 route_retired) with next_retry 2026-12-11 21:59Z already past. Due goals were
    only readmitted once the queue was already empty (next_real / refill rung 2), retired-route goals were counted
    as "exhausted" (and readmit spent their rounds), and the supply kept its 30 min cadence while 0 goals were
    selectable. With the flag: retired routes are checked first, readmit skips them, refill.ensure readmits due
    goals on every pass and asks goal_supply for a starvation run when selectable < ETHER_QUEUE_FLOOR_N."""
    return os.getenv("ETHER_QUEUE_FLOOR", "0").strip().lower() in ("1", "on", "true", "yes")


def queue_floor_n() -> int:
    return max(1, int(_env_float("ETHER_QUEUE_FLOOR_N", 4)))


def quarantine_k() -> int:
    return max(1, int(_env_float("ETHER_QUARANTINE_K", 3)))


def _quarantined_files(data: Dict[str, Any], now: float) -> Dict[str, Dict[str, Any]]:
    """Batch 12: a test file whose baselines timed out or produced no results ETHER_QUARANTINE_K (3)
    times, summed over at least ETHER_QUARANTINE_GOALS (2) different goals that use it, is quarantined
    for ETHER_QUARANTINE_S (3 days) after the last such abort: every goal guarded by that file waits
    (the host showed 12 baseline timeouts + 10 empty baselines). One goal alone keeps the batch 10
    per-goal backoff / park (ETHER_ABORT_MAX; the host default is 3, config/host_defaults.json)."""
    goals = data.get("goals") or {}
    per: Dict[str, Dict[str, Any]] = {}
    for gid, a in (data.get("aborts") or {}).items():
        if not isinstance(a, dict) or str(a.get("reason") or "") not in QUARANTINE_REASONS:
            continue
        tf = a.get("test_file") or (goals.get(gid) or {}).get("test_file")
        if not tf:
            continue
        cell = per.setdefault(str(tf), {"n": 0, "last": 0.0, "goals": 0})
        cell["n"] += int(a.get("n") or 0)
        cell["goals"] += 1 if int(a.get("n") or 0) > 0 else 0
        cell["last"] = max(cell["last"], _ts(a.get("ts")) or 0.0)
    span = max(0.0, _env_float("ETHER_QUARANTINE_S", 3 * 86400))
    k = quarantine_k()
    k_goals = max(1, int(_env_float("ETHER_QUARANTINE_GOALS", 2)))
    return {tf: c for tf, c in per.items() if c["n"] >= k and c["goals"] >= k_goals and now - c["last"] < span}


def quarantine_report(root: Path, now: Optional[float] = None) -> Dict[str, int]:
    now = time.time() if now is None else now
    return {tf: int(c["n"]) for tf, c in _quarantined_files(load_index(root), now).items()}


def type_split_on() -> bool:
    """Batch 22 (ETHER_ROUTE_TYPE_SPLIT, code default off, host on): mypy goals (kind lint, via type_check) are
    their own route. Before, route_of mapped every lint-kind goal to "lint" while the trajectory rows of type goals
    carry via "type_check", so route_share allocated over "lint" only: type_check's record (4 kept of 60, the best
    real route) never earned it budget and type goals waited behind ruff lint's share (3 of 77)."""
    return os.getenv("ETHER_ROUTE_TYPE_SPLIT", "0").strip().lower() in ("1", "on", "true", "yes")


def route_of(g: Dict[str, Any]) -> str:
    """Same source names as core/agent/scouts.source and learning_summary metrics.by_via."""
    if g.get("kind") == "lint":
        if g.get("via") == "type_check" and type_split_on():
            return "type_check"
        return "lint"
    return str(g.get("via") or g.get("kind") or "other")


_ROUTE_CACHE: Dict[str, Any] = {}


def route_cap_n() -> int:
    return max(0, int(_env_float("ETHER_ROUTE_CAP_N", 250)))


def route_cap_map() -> Dict[str, int]:
    """Batch 12b item 3: ETHER_ROUTE_CAP_MAP="frame=40,test_import_assign=7" gives a route its own N (the host
    saw frame 0/40, test_import_assign 0/7, which a flat 250 never reaches). Routes not listed use
    ETHER_ROUTE_CAP_N. The rule is the same for every route: N graded attempts and 0 kept -> throttled."""
    out: Dict[str, int] = {}
    for part in str(os.getenv("ETHER_ROUTE_CAP_MAP", "")).split(","):
        name, _, val = part.partition("=")
        try:
            if name.strip() and int(val) > 0:
                out[name.strip()] = int(val)
        except ValueError:
            continue
    return out


def route_cool_n() -> int:
    """Batch 14: ETHER_ROUTE_COOL_N (code 0 = off, host 60). A route whose last N graded attempts kept nothing
    is throttled like a capped route, even if it kept something long ago (a lifetime count never re-cools)."""
    return max(0, int(_env_float("ETHER_ROUTE_COOL_N", 0)))


def route_stats(root: Path) -> Dict[str, Dict[str, int]]:
    """Per route: graded real attempts, kept, graded attempts since the route's last one, and (batch 14)
    kept among its last route_cool_n() attempts."""
    try:
        from core.agent.outcome import traj_path, trajectories

        p = traj_path(root)
        st = p.stat() if p.is_file() else None
        key = f"{p}:{st.st_mtime_ns if st else 0}:{st.st_size if st else 0}:{route_cool_n()}"
        if _ROUTE_CACHE.get("key") == key:
            return _ROUTE_CACHE["stats"]
        rows = trajectories(root) if st else []
    except Exception:
        return {}
    graded = [r for r in rows if r.get("kind") in ("pass", "fail") and (r.get("goal_kind") or "legacy") != "legacy"]
    out: Dict[str, Dict[str, int]] = {}
    window = route_cool_n()
    tails: Dict[str, List[int]] = {}
    for i, r in enumerate(graded):
        via = str(r.get("via") or r.get("goal_kind") or "other")
        cell = out.setdefault(via, {"attempts": 0, "kept": 0, "last_i": -1})
        cell["attempts"] += 1
        hit = 1 if r.get("kind") == "pass" and r.get("tests_ok") and not int(r.get("regressions") or 0) else 0
        cell["kept"] += hit
        cell["last_i"] = i
        if window:
            tails.setdefault(via, []).append(hit)
    for via, cell in out.items():
        cell["since_last"] = len(graded) - 1 - cell.pop("last_i")
        if window:
            tail = tails.get(via, [])[-window:]
            cell["recent_n"], cell["recent_kept"] = len(tail), sum(tail)
    _ROUTE_CACHE.update({"key": key, "stats": out})
    return out


def _graded_rows(root: Path) -> List[Dict[str, Any]]:
    """Graded real trajectory rows, cached on the trajectory file's (mtime, size)."""
    try:
        from core.agent.outcome import traj_path, trajectories
        from core.agent import route_share

        p = traj_path(root)
        st = p.stat() if p.is_file() else None
        key = f"{p}:{st.st_mtime_ns if st else 0}:{st.st_size if st else 0}"
        if _ROUTE_CACHE.get("rows_key") == key:
            return _ROUTE_CACHE["rows"]
        rows = route_share.graded_real(trajectories(root)) if st else []
    except Exception:
        return []
    _ROUTE_CACHE.update({"rows_key": key, "rows": rows})
    return rows


def route_thr(root: Path, rows: List[Dict[str, Any]], data: Dict[str, Any], now: float,
              skip: Iterable[str] = ()) -> set:
    """Batch 18: the throttled routes for this selection. With ETHER_ROUTE_SHARE=1 the shares are computed over
    the routes that still have a goal runnable for every other reason, so a route without goals never holds
    budget the others need. Otherwise the batch 12 / 14 rule (throttled_routes)."""
    from core.agent import route_share

    if not route_share.enabled():
        return throttled_routes(root)
    skip = set(skip)
    per: Dict[str, int] = {}
    for g in rows:
        if g["id"] not in skip and not _blocked(root, g, data, now, thr=set()):
            per[route_of(g)] = per.get(route_of(g), 0) + 1
    if not per:
        return set()
    thr = throttled_routes(root, available=set(per))
    return release_for_min_runnable(root, thr, per)


def retire_on() -> bool:
    """Batch 22 (ETHER_ROUTE_RETIRE, code default off, host on): a route with >= ETHER_ROUTE_RETIRE_N (300) graded
    attempts in its whole record and 0 keeps is retired: its goals are blocked ("route_retired"), new goals of it
    are not created (sbfl: classify_failure falls through), and it gets no route_share floor. Live: sbfl 0 of 495,
    still drawing the 5 % ETHER_ROUTE_MIN_SHARE floor every window. One probe attempt per
    ETHER_ROUTE_RETIRE_PROBE (200) graded attempts on other routes (0 = never) keeps the record honest: a keep
    lifts the retirement at once."""
    return os.getenv("ETHER_ROUTE_RETIRE", "0").strip().lower() in ("1", "on", "true", "yes")


def retire_report(rows: List[Dict[str, Any]], n_min: Optional[int] = None,
                  probe: Optional[int] = None) -> Dict[str, Dict[str, Any]]:
    """Per route over graded rows: {"n", "kept", "retired", "since_last"} (since_last = graded rows after the
    route's last attempt). Pure, for tests and the replay."""
    from core.agent import route_share

    n_min = max(1, int(_env_float("ETHER_ROUTE_RETIRE_N", 300))) if n_min is None else n_min
    probe = max(0, int(_env_float("ETHER_ROUTE_RETIRE_PROBE", 200))) if probe is None else probe
    out: Dict[str, Dict[str, Any]] = {}
    for i, r in enumerate(rows):
        c = out.setdefault(route_share.via_of(r), {"n": 0, "kept": 0, "last": -1})
        c["n"] += 1
        c["kept"] += 1 if route_share.is_keep(r) else 0
        c["last"] = i
    for c in out.values():
        c["since_last"] = len(rows) - 1 - c.pop("last")
        dead = c["n"] >= n_min and c["kept"] == 0
        c["retired"] = bool(dead and not (probe and c["since_last"] >= probe))
        c["probe_due"] = bool(dead and probe and c["since_last"] >= probe)
    return out


def retired_routes(root: Path) -> set:
    from core.agent import route_ledger

    rows = _graded_rows(root)
    led = route_ledger.enabled()
    lpath = route_ledger.ledger_path(root) if led else None
    lst = lpath.stat() if lpath and lpath.is_file() else None
    key = ("retire", len(rows), os.getenv("ETHER_ROUTE_RETIRE_N", ""), os.getenv("ETHER_ROUTE_RETIRE_PROBE", ""),
           led, lst.st_mtime_ns if lst else 0, lst.st_size if lst else 0)
    if _ROUTE_CACHE.get("retire_key") == key:
        return _ROUTE_CACHE["retired"]
    rep = route_ledger.report(root, rows) if led else retire_report(rows)
    out = {v for v, c in rep.items() if c["retired"]}
    _ROUTE_CACHE.update({"retire_key": key, "retired": out})
    return out


def route_min_runnable() -> int:
    return max(0, int(_env_float("ETHER_ROUTE_MIN_RUNNABLE", 0)))


ROUTE_RELEASED: Dict[str, Any] = {}


def release_for_min_runnable(root: Path, thr: set, per: Dict[str, int]) -> set:
    """Batch 20 (ETHER_ROUTE_MIN_RUNNABLE, host 4): route shares may leave very few goals selectable (live: 1 of 69
    runnable at 17:06 COT; the one under-budget route held a single goal, tried back to back). While fewer than N
    goals are selectable, open the throttled route closest to its budget (smallest recent - target)."""
    from core.agent import route_share

    ROUTE_RELEASED.clear()
    m = route_min_runnable()
    if not thr or m <= 0 or sum(n for r, n in per.items() if r not in thr) >= m:
        return thr
    from core.agent import repair_ledger
    harm = repair_ledger.harmful_ids(root) if (route_share.yield_budget_enabled() and repair_ledger.enabled()) else None
    alloc = route_share.allocate(_graded_rows(root), routes=set(per), harmful_ids=harm) if harm else route_share.allocate(_graded_rows(root), routes=set(per))
    thr = set(thr)
    released = []

    def over(v: str) -> tuple:
        a = alloc.get(v) or {}
        return (a.get("recent", 0) - a.get("target", 0), v)

    for r in sorted(thr, key=over):
        if sum(n for x, n in per.items() if x not in thr) >= m:
            break
        thr.discard(r)
        released.append(r)
    ROUTE_RELEASED.update({"released": released, "min_runnable": m})
    return thr


def throttled_routes(root: Path, available: Optional[Iterable[str]] = None) -> set:
    """Batch 12: a route (sbfl, frame, ...) with >= ETHER_ROUTE_CAP_N graded attempts and 0 kept
    (sbfl was 0 for 274 while test_import kept 6 of 172) only gets a probe: one attempt after
    ETHER_ROUTE_PROBE_EVERY (25) graded attempts on other routes. The rest of its budget goes to
    the other sources. One keep lifts the throttle. ETHER_ROUTE_CAP_N=0 = off.

    Batch 18: ETHER_ROUTE_SHARE=1 replaces this rule with budgeted shares (core/agent/route_share.py)."""
    from core.agent import route_share

    if route_share.enabled():
        from core.agent import repair_ledger
        graded = _graded_rows(root)
        routes = set(available) if available is not None else {route_share.via_of(r) for r in graded}
        harm = repair_ledger.harmful_ids(root) if (route_share.yield_budget_enabled() and repair_ledger.enabled()) else None
        return (route_share.throttled(graded, routes, harmful_ids=harm) if harm else route_share.throttled(graded, routes)) if routes else set()
    n = route_cap_n()
    if n <= 0:
        return set()  # ETHER_ROUTE_CAP_N=0 switches the whole rule off, map included
    caps = route_cap_map()
    every = max(1, int(_env_float("ETHER_ROUTE_PROBE_EVERY", 25)))
    cool = route_cool_n()
    out = set()
    stats = route_stats(root)
    for via, c in stats.items():
        if c["since_last"] >= every:
            continue  # probe due
        if c["attempts"] >= caps.get(via, n) and c["kept"] == 0:
            out.add(via)
        elif cool and c.get("recent_n", 0) >= cool and c.get("recent_kept", 0) == 0:
            out.add(via)  # batch 14: cooled - nothing kept in its last ETHER_ROUTE_COOL_N attempts
    if out and cool and out >= set(stats):
        # batch 14: every known route throttled means no attempt runs, so no probe ever comes due.
        # Release the route that ran least recently (one route at a time keeps the budget honest).
        out.discard(max(out, key=lambda v: (stats[v]["since_last"], v)))
    return out


def readmit(root: Path, now: Optional[float] = None, force: bool = False) -> List[str]:
    """Give exhausted goals a fresh round of MAX_TRIES once their cooldown has passed.
    Tries recorded before batch 10 carry no timestamp (many were baseline-timeout aborts that
    never reached the model) and are re-admitted on the first call.

    Batch 11 (force=True, used only by core/agent/refill.py when nothing is selectable): the
    cooldown is skipped and ETHER_SELF_DRIVE_EXTRA_ROUNDS (2) more rounds are allowed. Every try
    still goes through the honest gate; a readmitted goal is the same real goal, not a new one."""
    if os.getenv("ETHER_GOAL_RETRY_S", "") == "0" and not force:
        return []
    now = time.time() if now is None else now
    max_rounds = max(0, int(_env_float("ETHER_GOAL_MAX_ROUNDS", 2)))
    if force:
        max_rounds += max(0, int(_env_float("ETHER_SELF_DRIVE_EXTRA_ROUNDS", 2)))
    data = load_index(root)
    tries = data.setdefault("tries", {})
    rounds = data.setdefault("rounds", {})
    when = data.setdefault("tries_ts", {})
    hist = data.setdefault("tries_hist", {})
    by_target: Dict[tuple, int] = {}
    for g in data["goals"].values():
        key = (g.get("file"), g.get("symbol"))
        by_target[key] = by_target.get(key, 0) + int(tries.get(g.get("id"), 0))
    back = []
    retired = retired_routes(root) if queue_floor_on() and retire_on() else set()
    for gid, row in data["goals"].items():
        own = int(tries.get(gid, 0))
        if gid in data["done"] or own <= 0:
            continue
        if retired and route_of(row) in retired:
            continue  # batch 23: a round spent on a retired route can never run
        cluster = row.get("via") == "sbfl" and by_target.get((row.get("file"), row.get("symbol")), 0) >= MAX_TARGET_TRIES
        if own < MAX_TRIES and not cluster:
            continue
        r = int(rounds.get(gid, 0))
        if r >= max_rounds:
            continue
        last = _ts(when.get(gid))
        if not force and last is not None and now - last < retry_after_s(r):
            continue
        hist[gid] = int(hist.get(gid, 0)) + int(tries.get(gid, 0))
        tries[gid] = 0
        rounds[gid] = r + 1
        back.append(gid)
    if back:
        data["readmitted"] = {"ts": _now(), "n": len(back)}
        save_index(root, data)
    return back


def next_real(root: Path, skip: Iterable[str] = ()) -> Optional[Dict[str, Any]]:
    skip = set(skip)
    for attempt in (0, 1):
        data = load_index(root)
        now = time.time()
        rows = ranked(root)
        thr = route_thr(root, rows, data, now, skip)
        for g in rows:
            if g["id"] in skip or _blocked(root, g, data, now, thr=thr):
                continue
            g.pop("_rank", None)
            g.pop("_target_tries", None)
            return g
        if attempt == 0 and not readmit(root):
            break
    return None


def why_blocked(root: Path, skip: Iterable[str] = ()) -> Dict[str, Any]:
    """Batch 10 item 0: open real goals by the reason next_real skips them, for health."""
    data = load_index(root)
    now = time.time()
    counts: Dict[str, int] = {}
    detail = {"due": 0, "cooling": 0, "final": 0}  # batch 23: exhausted goals by what readmit can do
    selectable = 0
    soonest: Optional[float] = None
    skip = set(skip)
    rows = ranked(root)
    thr = route_thr(root, rows, data, now, skip)
    for g in rows:
        why = "skipped_this_tick" if g["id"] in skip else _blocked(root, g, data, now, thr=thr)
        if not why:
            selectable += 1
            continue
        counts[why] = counts.get(why, 0) + 1
        if why == "infra_cooling":
            from core.agent import infra_backoff

            t_ic = infra_backoff.soonest_until(root, now=now)
            if t_ic is not None:
                soonest = t_ic if soonest is None else min(soonest, t_ic)
        elif why == "abort_backoff":
            a = (data.get("aborts") or {}).get(g["id"]) or {}
            t = (_ts(a.get("ts")) or now) + abort_backoff_s(int(a.get("n") or 1))
            soonest = t if soonest is None else min(soonest, t)
        elif why == "exhausted":
            r = int((data.get("rounds") or {}).get(g["id"], 0))
            if os.getenv("ETHER_GOAL_RETRY_S", "") != "0" and r < max(0, int(_env_float("ETHER_GOAL_MAX_ROUNDS", 2))):
                last = _ts((data.get("tries_ts") or {}).get(g["id"]))
                t = (last or now) + retry_after_s(r)
                if t <= now:
                    detail["due"] += 1
                else:
                    detail["cooling"] += 1
                if not queue_floor_on() or t > now:  # batch 23: a past time is "due", not "next"
                    soonest = t if soonest is None else min(soonest, t)
            else:
                detail["final"] += 1
    reasons: Dict[str, int] = {}
    for a in (data.get("aborts") or {}).values():
        key = str(a.get("reason") or "?")[:40]
        reasons[key] = reasons.get(key, 0) + 1
    under = selectable + counts.get("route_throttled", 0)  # batch 20: runnable if the route had budget
    out: Dict[str, Any] = {"open": len(rows), "selectable": selectable, "runnable_under_budget": under,
                           "blocked": counts,
                           "abort_reasons": reasons, "secs_per_file": load_timing(root).get("secs_per_file")}
    q = _quarantined_files(data, now)
    if q:
        out["quarantined_files"] = {tf: int(c["n"]) for tf, c in sorted(q.items())[:20]}
    if thr:
        out["throttled_routes"] = sorted(thr)
    if ROUTE_RELEASED.get("released"):
        out["released_routes"] = list(ROUTE_RELEASED["released"])
    from core.agent import route_share

    if route_share.enabled():  # batch 18 + 32: the budget each route gets, and what it used in the last window
        from core.agent import repair_ledger
        avail = {route_of(g) for g in rows if g["id"] not in skip and not _blocked(root, g, data, now, thr=set())}
        harm = repair_ledger.harmful_ids(root) if (route_share.yield_budget_enabled() and repair_ledger.enabled()) else None
        out["route_share"] = (route_share.report(_graded_rows(root), avail, harmful_ids=harm) if harm else route_share.report(_graded_rows(root), avail)) if avail else {}
    if soonest is not None:
        out["next_retry"] = datetime.fromtimestamp(soonest, timezone.utc).isoformat(timespec="seconds")
    if counts.get("exhausted"):
        out["exhausted_detail"] = detail
    return out


def epoch_refresh_on() -> bool:
    """Batch 28 (ETHER_QUEUE_EPOCH_REFRESH, code default off, host on): when selectable == 0 (or below floor),
    selectively reopen a bounded batch of lint/type_check goals exhausted under an older capability epoch."""
    return os.getenv("ETHER_QUEUE_EPOCH_REFRESH", "0").strip().lower() in ("1", "on", "true", "yes")


def capability_epoch() -> int:
    try:
        return max(0, int(os.getenv("ETHER_CAPABILITY_EPOCH", "28")))
    except ValueError:
        return 28


def epoch_refresh_max() -> int:
    try:
        return max(1, int(os.getenv("ETHER_EPOCH_REFRESH_MAX", "12")))
    except ValueError:
        return 12


def epoch_refresh(root: Path, now: Optional[float] = None, limit: Optional[int] = None) -> List[str]:
    """Reopen up to limit exhausted lint/type_check goals that were exhausted under an older capability epoch.
    Each goal is refreshed at most once per capability_epoch() so it cannot thrash."""
    if not epoch_refresh_on():
        return []
    cur_epoch = capability_epoch()
    if cur_epoch <= 0:
        return []
    data = load_index(root)
    tries = data.setdefault("tries", {})
    rounds = data.setdefault("rounds", {})
    hist = data.setdefault("tries_hist", {})
    ex_ep = data.setdefault("exhausted_epoch", {})
    refreshed = data.setdefault("epoch_refreshed", {})
    retired = retired_routes(root) if queue_floor_on() and retire_on() else set()
    max_rounds = max(1, int(_env_float("ETHER_GOAL_MAX_ROUNDS", 2)))
    cap = epoch_refresh_max() if limit is None else max(0, int(limit))
    from core.agent import repair_ledger
    if cap <= 0:
        return []

    cands: List[tuple[int, int, str]] = []
    for gid, row in (data.get("goals") or {}).items():
        if gid in data.get("done", []):
            continue
        if int(tries.get(gid, 0)) < MAX_TRIES:
            continue
        route = route_of(row)
        if retired and route in retired:
            continue
        if route not in ("lint", "type_check"):
            continue
        if repair_ledger.blocks(root, row):
            continue  # batch 31: never reopen a cleanup goal on a repaired function
        if int(refreshed.get(gid, 0)) >= cur_epoch:
            continue
        if int(ex_ep.get(gid, 0)) >= cur_epoch:
            continue
        # Prefer lint over type_check slightly, then lowest historical tries
        prio = 0 if route == "lint" else 1
        cands.append((prio, int(hist.get(gid, 0)) + int(tries.get(gid, 0)), gid))

    cands.sort()
    back: List[str] = []
    for _, _, gid in cands[:cap]:
        hist[gid] = int(hist.get(gid, 0)) + int(tries.get(gid, 0))
        tries[gid] = 0
        rounds[gid] = min(int(rounds.get(gid, 0)), max(0, max_rounds - 1))
        refreshed[gid] = cur_epoch
        back.append(gid)
    if back:
        data["epoch_refresh_last"] = {"ts": _now(), "epoch": cur_epoch, "n": len(back)}
        save_index(root, data)
    return back


def mark(root: Path, goal_id: str, kept: bool) -> None:
    data = load_index(root)
    if kept:
        if goal_id not in data["done"]:
            data["done"].append(goal_id)
        data["goals"].pop(goal_id, None)
        (data.get("aborts") or {}).pop(goal_id, None)
    else:
        tries = data.setdefault("tries", {})
        tries[goal_id] = int(tries.get(goal_id, 0)) + 1
        data.setdefault("tries_ts", {})[goal_id] = _now()
        if tries[goal_id] >= MAX_TRIES:
            data.setdefault("exhausted_epoch", {})[goal_id] = capability_epoch()
    save_index(root, data)


def mark_exhausted(root: Path, goal_id: str) -> None:
    """Batch 24: move a goal stuck in duplicate_reply / no_change directly to MAX_TRIES cooldown."""
    data = load_index(root)
    tries = data.setdefault("tries", {})
    tries[goal_id] = max(int(tries.get(goal_id, 0)), MAX_TRIES)
    data.setdefault("tries_ts", {})[goal_id] = _now()
    save_index(root, data)


def mark_abort(root: Path, goal_id: str, reason: str, res: Optional[Dict[str, Any]] = None) -> Dict[str, Any]:
    """Batch 10 item 0: a baseline that could not run (timeout, sandbox error, no results) is
    not a model attempt. It does not spend a try; the goal waits ETHER_ABORT_BACKOFF_S x 2^(n-1),
    its next run gets a longer timeout and a trimmed guard suite, and after ETHER_ABORT_MAX
    aborts it is parked (reported in health, never silently)."""
    data = load_index(root)
    aborts = data.setdefault("aborts", {})
    row = aborts.get(goal_id) or {}
    row = {"n": int(row.get("n") or 0) + 1, "ts": _now(), "reason": str(reason)[:120],
           "timeout_s": (res or {}).get("timeout_s"), "secs": (res or {}).get("secs"),
           "test_file": ((data.get("goals") or {}).get(goal_id) or {}).get("test_file")}
    aborts[goal_id] = row
    save_index(root, data)
    return row


def aborts_of(root: Path, goal_id: str) -> int:
    return int(((load_index(root).get("aborts") or {}).get(goal_id) or {}).get("n") or 0)


def trim_suite(root: Path, goal: Dict[str, Any], suite: List[str], aborts: int) -> List[str]:
    """Per-goal guard trimming after baseline aborts: the target's test file and direct importers
    always stay (the batch 8 guard); transitive / smoke / sampled files halve per abort.
    ETHER_GUARD_TRIM=0 keeps the full suite."""
    if aborts <= 0 or os.getenv("ETHER_GUARD_TRIM", "1") == "0" or suite == ["tests"]:
        return list(suite)
    core = [goal["test_file"]] if goal.get("test_file") else []
    core += [t for t in affected_tests(root, goal["file"]) if t not in core] if goal.get("file") else []
    keep_core = [t for t in suite if t in core]
    extras = [t for t in suite if t not in core]
    return keep_core + extras[: len(extras) >> min(aborts, 8)]


def _func_source(path: Path, symbol: str) -> str:
    try:
        text = path.read_text(encoding="utf-8", errors="ignore")
        tree = ast.parse(text)
    except Exception:
        return ""
    span = _span(tree, symbol) or (_assign_span(tree, symbol) if "." not in symbol else None)
    if not span:
        return ""
    lines = text.splitlines()
    return "\n".join(lines[span[0] - 1: span[1]])


def _span(tree: ast.Module, symbol: str) -> Optional[tuple]:
    parts = symbol.split(".")
    body = tree.body
    node = None
    for i, name in enumerate(parts):
        node = next((n for n in body if isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef))
                     and n.name == name), None)
        if node is None:
            return None
        body = getattr(node, "body", [])
    start = min([node.lineno] + [d.lineno for d in getattr(node, "decorator_list", [])])
    return start, node.end_lineno


def _test_source(root: Path, nodeid: str) -> str:
    rel, _, rest = nodeid.partition("::")
    name = rest.split("::")[-1].split("[")[0]
    src = _func_source(Path(root) / rel, name)
    if not src and "::" in rest:
        src = _func_source(Path(root) / rel, rest.replace("::", ".").split("[")[0])
    return src


EXEMPLAR_HEAD = "A different fix that passed this repo's tests before"



def localize_error_span_on() -> bool:
    """Batch 29 (ETHER_LOCALIZE_ERROR_SPAN, code default off, host on): mark the exact offending
    line in lint / type_check code snippets with a prompt-only inline marker."""
    return os.getenv("ETHER_LOCALIZE_ERROR_SPAN", "0").strip().lower() in ("1", "on", "true", "yes")


def _goal_error_line(goal: Dict[str, Any]) -> int:
    try:
        ln = int(goal.get("line") or 0)
        if ln > 0:
            return ln
    except (TypeError, ValueError):
        pass
    err = str(goal.get("error") or "")
    m = re.search(r"(?:line\s+|:)(\d+)(?::|\b)", err)
    return int(m.group(1)) if m else 0


def _goal_short_code(goal: Dict[str, Any]) -> str:
    rule = str(goal.get("rule") or "").strip()
    if rule:
        return rule.split(":", 1)[-1][:32]
    return str(goal.get("error_kind") or "error").strip()[:32]


def localize_snippet(path: Path, symbol: str, snippet: str, goal: Dict[str, Any]) -> tuple[str, bool]:
    """Annotate the exact offending line in snippet for lint/type_check goals (prompt-only)."""
    if not snippet or goal.get("span"):
        return snippet, False
    is_static = (
        str(goal.get("kind") or "") == "lint"
        or str(goal.get("via") or "") in ("lint", "type_check")
        or str(goal.get("checker") or "") == "mypy"
    )
    if not is_static:
        return snippet, False
    err_line = _goal_error_line(goal)
    if err_line <= 0:
        return snippet, False
    try:
        tree = ast.parse(Path(path).read_text(encoding="utf-8", errors="ignore"))
    except (OSError, SyntaxError):
        return snippet, False
    span = _span(tree, symbol) or (_assign_span(tree, symbol) if "." not in symbol else None)
    if not span:
        return snippet, False
    start, end = span
    if not (start <= err_line <= end):
        return snippet, False
    lines = snippet.splitlines()
    idx = err_line - start
    if 0 <= idx < len(lines) and "# <-- TARGET ERROR:" not in lines[idx]:
        code = _goal_short_code(goal)
        lines[idx] = f"{lines[idx]}  # <-- TARGET ERROR: {code}"
        return "\n".join(lines), True
    return snippet, False


LAST_MEMORY: Dict[str, Any] = {}  # batch 20: what the last build_prompt showed


def build_prompt(root: Path, goal: Dict[str, Any], behaviour: Any = None, feedback: str = "",
                 exemplar: Optional[List[Dict[str, Any]]] = None, code_root: Optional[Path] = None,
                 memory: Optional[Dict[str, Any]] = None) -> str:
    """Error + test + file-local slice. Never the answer. Capped by the model's context.

    code_root (batch 15): the tree the edit is applied to (the attempt's scratch worktree). The code the
    model is shown is read there, so the window it sees is the window apply() checks."""
    from core.kernel.context_budget import context_char_budget, slice_to_budget

    budget = context_char_budget()
    root = Path(root)
    croot = Path(code_root) if code_root is not None else root
    name = goal["symbol"].split(".")[-1]
    head = (f"Goal: make {goal.get('nodeid') or goal.get('rule')} pass by editing {goal['file']}.\n"
            f"Error ({goal.get('error_kind')}):\n{str(goal.get('error') or '')[-500:]}\n")
    try:  # batch 31 + 32: rule hint (ETHER_LINT_HINTS) + AST mypy micro-hint (ETHER_TYPE_MICRO_HINTS)
        from core.agent import lint_hints as _lh

        head += _lh.hint(goal)
        head += _lh.type_micro_hint(croot, goal)
    except Exception:
        pass
    test = _test_source(root, goal["nodeid"])[:1400] if goal.get("nodeid") else ""
    use_ctx = getattr(behaviour, "use_workspace_context", True)
    current = _func_source(croot / goal["file"], goal["symbol"]) if use_ctx else ""
    if goal.get("span"):
        from core.agent import span_edit

        current = span_edit.context_block(croot, goal, bare=not use_ctx)
        tail = span_edit.prompt_tail(goal)
    elif goal.get("symbol_kind") == "assign":
        tail = (f"Reply with the complete new module-level assignment `{name} = ...` (no markdown). "
                "It replaces the current one.\n")
    else:
        tail = (f"Reply with one complete Python function `def {name}(...)` (no class wrapper, no markdown). "
                f"It replaces the current one" + (" in its class" if "." in goal["symbol"] else "")
                + ("; it is missing, so it is added." if goal.get("missing") else ".") + "\n")
        if constants_enabled() and "." not in goal["symbol"]:
            tail += ("If the fix also needs a module-level constant changed, add the complete new "
                     "`NAME = ...` line(s) before the function.\n")
    try:  # batch 26: optional coordinated 2-file type_check edit hint
        from core.agent import cross_file_type as _cft

        if _cft.enabled():
            sec = _cft.callee_target(croot, goal)
            if sec is not None:
                tail += _cft.prompt_hint(goal, sec)
    except Exception:
        pass
    try:  # batch 20: reply format lock (ETHER_REPLY_FORMAT); '' when off
        from core.agent import reply_format as _rf

        tail += _rf.contract_tail(goal)
    except Exception:
        pass
    addon = (getattr(behaviour, "prompt_addon", "") or "") + "\n" if behaviour is not None else ""
    try:  # batch 10: extra read-only tools (ETHER_MCP / ETHER_LSP); '' when both are off
        from core.agent.skills import tool_hint

        addon += tool_hint(root, goal)
    except Exception:
        pass
    parts = [head]
    if test:
        parts.append(f"Test:\n{test}\n")
    if feedback:
        cap = int(_env_float("ETHER_FEEDBACK_CHARS", 900))  # batch 16: room for regression names + tracebacks
        parts.append(f"Your last try failed:\n{feedback[-cap:]}\n")
    from core.agent import exemplars as _ex  # batch 7: gate-kept diffs, never this goal's

    if exemplar and (getattr(behaviour, "use_exemplars", False) or _ex.show_on(goal)):
        # The code context (span window / target function) keeps its room; the hint takes what is left.
        keep = min(len(current or ""), budget // 2) if (use_ctx or goal.get("span")) else 0
        room = budget - sum(len(p) for p in parts) - len(tail) - len(addon) - keep - 40
        hint = _ex.block(exemplar, room) if getattr(behaviour, "use_exemplars", False) else _ex.blocks(exemplar, room)
        if hint:
            parts.append(hint)
    LAST_MEMORY.clear()
    if memory and (memory.get("rows") or memory.get("rules")):
        # batch 20: experience memory v2 (kept edits + avoid rules); the code context keeps its room
        from core.agent import experience as _xp

        keep = min(len(current or ""), budget // 2) if (use_ctx or goal.get("span")) else 0
        room = budget - sum(len(p) for p in parts) - len(tail) - len(addon) - keep - 40
        blk = _xp.block(memory.get("rows") or [], memory.get("rules") or [], room)
        if blk:
            parts.append(blk)
            LAST_MEMORY.update({"rows": blk.count(_xp.ROW_HEAD), "chars": len(blk),
                                "rules": len(memory.get("rules") or []) if _xp.AVOID_HEAD in blk else 0})
    try:  # batch 25: cross-file local symbol signatures (ETHER_AGENTIC_CONTEXT)
        from core.agent import agentic_ctx as _ac

        if _ac.context_on():
            keep_c = min(len(current or ""), budget // 2) if (use_ctx or goal.get("span")) else 0
            room_c = min(_ac.max_context_chars(), max(0, budget - sum(len(p) for p in parts) - len(tail) - len(addon) - keep_c - 60))
            if room_c >= 120:
                xctx = _ac.cross_file_context(croot, goal, max_chars=room_c)
                if xctx:
                    parts.append(xctx)
    except Exception:
        pass
    try:  # batch 29: AST-guided type_check context framing (ETHER_TYPE_AST_CONTEXT)
        from core.agent import agentic_ctx as _ac

        if _ac.type_ast_context_on():
            keep_t = min(len(current or ""), budget // 2) if (use_ctx or goal.get("span")) else 0
            room_t = min(_ac.max_type_ast_chars(), max(0, budget - sum(len(p) for p in parts) - len(tail) - len(addon) - keep_t - 60))
            if room_t >= 80:
                tctx = _ac.type_ast_context(croot, goal, max_chars=room_t)
                if tctx:
                    parts.append(tctx)
    except Exception:
        pass
    localized = False
    if current and not goal.get("span") and localize_error_span_on():
        current, localized = localize_snippet(croot / goal["file"], goal["symbol"], current, goal)
        if localized:
            tail += "Keep your edit minimal and focused on the marked line.\n"
    fixed = sum(len(p) for p in parts) + len(tail) + len(addon) + 40
    room = max(200, budget - fixed)
    if use_ctx or goal.get("span"):
        body = (croot / goal["file"]).read_text(encoding="utf-8", errors="ignore")
        if use_ctx and getattr(behaviour, "force_repo_map", False):
            sig = "\n".join(ln for ln in body.splitlines() if ln.startswith(("def ", "class ", "import ", "from ")))
            ctx = (sig + "\n\n" + current)[-room:] if current else slice_to_budget(sig, query=name, cap=room)
        elif goal.get("span"):
            ctx = current[-room:]
        elif current and len(current) <= room:
            ctx = current
            consts = _constants_used(croot / goal["file"], current) if constants_enabled() else ""
            if consts and len(consts) + len(current) + 2 <= room:
                ctx = consts + "\n\n" + current
        else:
            ctx = slice_to_budget(body, query=name, cap=room)
        parts.append(f"{goal['file']} (current):\n{ctx}\n")
    prompt = "".join(parts) + addon + tail
    return prompt[:budget]


def extract_function(reply: str, symbol: str, repair: bool = False) -> str:
    name = symbol.split(".")[-1]
    LAST_REPAIR.clear()
    text = (reply or "").replace("\r\n", "\n")
    text = re.sub(r"```(?:python)?", "", text)
    if "# <-- TARGET ERROR:" in text:
        text = re.sub(r"[ \t]*# <-- TARGET ERROR:[^\n]*", "", text)
    m = re.search(rf"^([ \t]*)(?:async\s+)?def {re.escape(name)}\s*\(", text, re.M)
    if not m:
        return ""
    lines = text[m.start():].split("\n")
    indent = len(m.group(1).expandtabs())
    out = [lines[0][indent:]]
    for line in lines[1:]:
        if line.strip() and (len(line) - len(line.lstrip())) <= indent and not line.lstrip().startswith(("#", ")")):
            break
        out.append(line[indent:] if len(line) >= indent else line.strip())
    fn = "\n".join(out).rstrip() + "\n"
    try:
        tree = ast.parse(fn)
    except SyntaxError:
        tree = None
    if tree is None and not repair:
        return ""
    if tree is None:
        fixed = _repair_function(text[m.start():].split("\n"), indent, fn, name)
        if not fixed:
            return ""
        fn, tree = fixed
    if not tree.body or not isinstance(tree.body[0], (ast.FunctionDef, ast.AsyncFunctionDef)):
        return ""
    return fn


LAST_REPAIR: Dict[str, str] = {}


def _repair_function(lines: List[str], indent: int, fn: str, name: str) -> Any:
    """Batch 18 (ETHER_REPLY_REPAIR): an unparseable function reply. First the reply from the def to the end (the
    loop above stops at any line at or left of the def's indent, e.g. a closing bracket or a docstring line at
    column 0), then the deterministic repairs of core/agent/reply_repair. Returns (fn, tree) or None. The kind
    of repair is left in LAST_REPAIR["kind"] for the trace."""
    from core.agent import reply_repair

    LAST_REPAIR.clear()
    if not reply_repair.enabled():
        return None
    whole = "\n".join((x[indent:] if len(x) >= indent and not x[:indent].strip() else x.lstrip())
                      for x in lines).rstrip() + "\n"
    cands = [("to_end", whole)] if whole != fn else []
    cands += reply_repair.candidates(fn) + [("to_end+" + k, t) for k, t in reply_repair.candidates(whole)]
    for kind, cand in cands[: 2 * reply_repair.MAX_CANDIDATES]:
        try:
            tree = ast.parse(cand)
        except SyntaxError:
            continue
        if tree.body and isinstance(tree.body[0], (ast.FunctionDef, ast.AsyncFunctionDef)) \
                and tree.body[0].name == name and len(tree.body) == 1:
            LAST_REPAIR["kind"] = kind
            return cand, tree
    return None


def apply_function(root: Path, goal: Dict[str, Any], fn: str, write: bool = True,
                   base: Optional[str] = None) -> Dict[str, Any]:
    """Replace (or add) one function. The file must still parse. Returns the original for revert."""
    path = Path(root) / goal["file"]
    original = base if base is not None else path.read_text(encoding="utf-8")
    try:
        tree = ast.parse(original)
    except SyntaxError:
        return {"ok": False, "reason": "target does not parse"}
    lines = original.splitlines()
    span = _span(tree, goal["symbol"])
    if span:
        first = lines[span[0] - 1]
        indent = first[: len(first) - len(first.lstrip())]
        new_fn = "\n".join((indent + ln) if ln.strip() else ln for ln in fn.rstrip("\n").split("\n"))
        new = "\n".join(lines[: span[0] - 1] + new_fn.split("\n") + lines[span[1]:]) + "\n"
    elif "." in goal["symbol"]:
        return {"ok": False, "reason": "method not found"}
    else:
        new = original.rstrip() + "\n\n\n" + fn
    if new == original:
        return {"ok": False, "reason": "no change"}
    try:
        compile(new, str(path), "exec")
    except SyntaxError as exc:
        return {"ok": False, "reason": f"syntax: {exc.msg}"}
    if not write:
        return {"ok": True, "original": original, "new": new}
    path.write_text(new, encoding="utf-8")
    return {"ok": True, "original": original}


def _constants_used(path: Path, func_src: str) -> str:
    """Current source of the module-level assignments the function reads (context, not an answer)."""
    try:
        text = path.read_text(encoding="utf-8", errors="ignore")
        tree = ast.parse(text)
        used = {n.id for n in ast.walk(ast.parse(textwrap_dedent(func_src))) if isinstance(n, ast.Name)}
    except Exception:
        return ""
    lines = text.splitlines()
    out = []
    for node in tree.body:
        names = _assign_names(node)
        if names and set(names) & used and (node.end_lineno or node.lineno) - node.lineno < MAX_ASSIGN_LINES:
            out.append("\n".join(lines[node.lineno - 1: node.end_lineno]))
    return "\n".join(out[:MAX_ASSIGNS])


def textwrap_dedent(src: str) -> str:
    import textwrap

    return textwrap.dedent(src)


def extract_assigns(reply: str) -> Dict[str, str]:
    """Top-level `NAME = ...` / `NAME: T = ...` statements in a reply, by name (last wins)."""
    text = re.sub(r"```(?:python)?", "", (reply or "").replace("\r\n", "\n"))
    lines = text.split("\n")
    out: Dict[str, str] = {}
    i = 0
    while i < len(lines):
        m = re.match(r"^([A-Za-z_][A-Za-z0-9_]*)\s*(?::[^=\n]+)?=(?!=)", lines[i])
        if not m:
            i += 1
            continue
        for j in range(i, min(len(lines), i + MAX_ASSIGN_LINES)):
            chunk = "\n".join(lines[i: j + 1])
            try:
                tree = ast.parse(chunk)
            except SyntaxError:
                continue
            if len(tree.body) == 1 and _assign_names(tree.body[0]) == [m.group(1)]:
                if not m.group(1).startswith("__"):
                    out[m.group(1)] = chunk.rstrip() + "\n"
                i = j
                break
        i += 1
    return out


def extract_edit(reply: str, goal: Dict[str, Any], repair: bool = False) -> Dict[str, Any]:
    """{"function": src or "", "assigns": {name: src}} from a model reply. Empty = nothing usable.

    repair=True (batch 18, the sota attempt path only) lets an unparseable function be repaired."""
    LAST_REPAIR.clear()
    if goal.get("span"):
        from core.agent import span_edit

        return {"function": "", "assigns": {}, "span": span_edit.extract(reply)}
    if goal.get("symbol_kind") == "assign":
        assigns = extract_assigns(reply) if constants_enabled() else {}
        if goal["symbol"] not in assigns:
            return {"function": "", "assigns": {}}
        return {"function": "", "assigns": assigns}
    fn = extract_function(reply, goal["symbol"], repair=repair)
    if not fn:
        return {"function": "", "assigns": {}}
    assigns = extract_assigns(reply) if constants_enabled() and "." not in goal["symbol"] else {}
    assigns.pop(goal["symbol"].split(".")[-1], None)
    return {"function": fn, "assigns": assigns}


def apply_edit(root: Path, goal: Dict[str, Any], edit: Dict[str, Any], repair: bool = False) -> Dict[str, Any]:
    """Function replace/add plus module-level assignment replace/add, in one compiled write.

    Allowed assignments: names already bound at module level in the target file, or
    names the new function reads (added just before it). At most MAX_ASSIGNS, none
    dunder, each < MAX_ASSIGN_LINES. The target must not be protected."""
    from core.agent.goal_quality import protected

    if protected(goal.get("file", "")):
        return {"ok": False, "reason": "protected path"}
    if goal.get("span"):
        from core.agent import span_edit

        return span_edit.apply(root, goal, edit.get("span") or "", repair=repair)
    path = Path(root) / goal["file"]
    original = path.read_text(encoding="utf-8")
    assigns = dict(edit.get("assigns") or {})
    fn = edit.get("function") or ""
    if not fn and not assigns:
        return {"ok": False, "reason": "empty edit"}
    if len(assigns) > MAX_ASSIGNS:
        return {"ok": False, "reason": f"too many assignments ({len(assigns)} > {MAX_ASSIGNS})"}
    if fn:
        res = apply_function(root, goal, fn, write=False, base=original)
        if not res.get("ok") and not (assigns and res.get("reason") == "no change"):
            return res
        text = res.get("new") or original
    else:
        text = original
    try:
        tree = ast.parse(text)
    except SyntaxError:
        return {"ok": False, "reason": "target does not parse"}
    used = set()
    if fn:
        used = {n.id for n in ast.walk(ast.parse(fn)) if isinstance(n, ast.Name)}
    lines = text.splitlines()
    added: List[str] = []
    for name in sorted(assigns, key=lambda n: -((_assign_span(tree, n) or (0, 0))[0])):
        src = assigns[name].rstrip("\n").split("\n")
        span = _assign_span(tree, name)
        if span:
            lines = lines[: span[0] - 1] + src + lines[span[1]:]
        elif name in used or (goal.get("symbol_kind") == "assign" and name == goal["symbol"]):
            added.append("\n".join(src))
        else:
            return {"ok": False, "reason": f"assignment {name} is new and not used by the edit"}
    new = "\n".join(lines) + "\n"
    if added:
        anchor = None
        if fn:
            t2 = ast.parse(new)
            span = _span(t2, goal["symbol"])
            anchor = span[0] if span else None
        block = "\n".join(added)
        nl = new.splitlines()
        if anchor:
            new = "\n".join(nl[: anchor - 1] + block.split("\n") + ["", ""] + nl[anchor - 1:]) + "\n"
        else:
            new = new.rstrip() + "\n\n" + block + "\n"
    if new == original:
        return {"ok": False, "reason": "no change"}
    try:
        compile(new, str(path), "exec")
    except SyntaxError as exc:
        return {"ok": False, "reason": f"syntax: {exc.msg}"}
    path.write_text(new, encoding="utf-8")
    return {"ok": True, "original": original, "assigns": sorted(assigns), "function": bool(fn)}


# ---------------------------------------------------------------- regression guard

SMOKE = ("tests/test_ether_batch1_ladder.py", "tests/test_batch2_goal_source.py")
MAX_AFFECTED = 6


def affected_tests(root: Path, rel: str, limit: int = MAX_AFFECTED) -> List[str]:
    """Test files that import the edited module (by dotted name), smallest first."""
    mod = rel[:-3].replace("/", ".")
    pat = re.compile(rf"(from {re.escape(mod)} import|import {re.escape(mod)}\b)")
    hits = []
    for t in test_files(root):
        try:
            if pat.search((Path(root) / t).read_text(encoding="utf-8", errors="ignore")):
                hits.append(t)
        except Exception:
            continue
    hits.sort(key=lambda t: (Path(root) / t).stat().st_size)
    return hits[:limit]


# Batch 9 (audit W5): the guard ran the target file + <= 6 direct importers + 2 smoke files
# (36-79 of 1,947 tests). It now also runs tests that import a module importing the target
# (transitively, ETHER_GUARD_DEPTH levels), plus a fixed per-goal random sample of small test
# files, inside a file budget sized for the 1650 (each gate run stays under ETHER_GATE_TIMEOUT_S;
# a run that does not finish aborts the attempt). ETHER_GUARD_TRANSITIVE=0 = batch 8 selection.
_IMPORT_RE = re.compile(r"^[ \t]*(?:from[ \t]+([\w.]+)[ \t]+import[ \t]+\(?([\w ,\t*]+)|import[ \t]+([\w., \t]+))", re.M)
_GRAPH_CACHE: Dict[str, Any] = {}


def _guard_int(name: str, default: int) -> int:
    try:
        return max(0, int(os.getenv(name, str(default))))
    except ValueError:
        return default


def _imports_of(text: str) -> set:
    out = set()
    for frm, names, plain in _IMPORT_RE.findall(text):
        if frm:
            out.add(frm)
            for n in names.replace("(", " ").split(","):
                n = n.strip().split(" ")[0]
                if n and n != "*":
                    out.add(f"{frm}.{n}")
        else:
            for n in plain.split(","):
                n = n.strip().split(" ")[0]
                if n:
                    out.add(n)
    return out


def _dotted(rel: str) -> str:
    mod = rel[:-3].replace("/", ".")
    return mod[: -len(".__init__")] if mod.endswith(".__init__") else mod


def import_graph(root: Path) -> Dict[str, set]:
    """{module: repo modules it imports}, non-test code only; cached on the tree's .py stats."""
    root = Path(root)
    files = []
    for dirpath, dirnames, filenames in os.walk(root):
        dirnames[:] = [d for d in dirnames if d not in _SKIP_DIRS and not d.startswith(".") and d != "tests"]
        for f in filenames:
            if f.endswith(".py"):
                files.append(os.path.join(dirpath, f))
    sig_parts = []
    for f in files:
        try:
            st = os.stat(f)
            sig_parts.append((f, st.st_size, st.st_mtime_ns))
        except OSError:
            continue
    sig = hashlib.sha1(repr(sorted(sig_parts)).encode("utf-8")).hexdigest()
    hit = _GRAPH_CACHE.get(str(root))
    if hit and hit[0] == sig:
        return hit[1]
    mods = {_dotted(Path(f).relative_to(root).as_posix()): f for f, _, _ in sig_parts}
    graph: Dict[str, set] = {}
    for mod, f in mods.items():
        try:
            text = Path(f).read_text(encoding="utf-8", errors="ignore")
        except OSError:
            continue
        graph[mod] = {m for m in _imports_of(text) if m in mods and m != mod}
    _GRAPH_CACHE[str(root)] = (sig, graph)
    return graph


def importer_closure(root: Path, rel: str, depth: int) -> Dict[str, int]:
    """{module: distance} for the target and every module importing it within `depth` hops."""
    graph = import_graph(root)
    rev: Dict[str, set] = {}
    for mod, deps in graph.items():
        for d in deps:
            rev.setdefault(d, set()).add(mod)
    start = _dotted(rel)
    dist = {start: 0}
    frontier = [start]
    for level in range(1, depth + 1):
        nxt = []
        for m in frontier:
            for imp in rev.get(m, ()):
                if imp not in dist:
                    dist[imp] = level
                    nxt.append(imp)
        frontier = nxt
    return dist


def transitive_tests(root: Path, rel: str, limit: int, depth: int) -> List[str]:
    dist = importer_closure(root, rel, depth)
    scored = []
    for t in test_files(root):
        try:
            names = _imports_of((Path(root) / t).read_text(encoding="utf-8", errors="ignore"))
        except OSError:
            continue
        hit = [dist[n] for n in names if n in dist]
        if hit:
            scored.append((min(hit), (Path(root) / t).stat().st_size, t))
    scored.sort()
    return [t for _, _, t in scored[:limit]]


def sample_tests(root: Path, goal: Dict[str, Any], k: int, exclude: Iterable[str]) -> List[str]:
    """A fixed random sample: same goal, same files (seeded by the goal id), small files only."""
    if k <= 0:
        return []
    cap = _guard_int("ETHER_GUARD_SAMPLE_MAX_BYTES", 24000)
    skip = set(exclude)
    seed = str(goal.get("id") or goal.get("file") or "")
    pool = []
    for t in test_files(root):
        if t in skip:
            continue
        try:
            if (Path(root) / t).stat().st_size > cap:
                continue
        except OSError:
            continue
        pool.append((hashlib.sha1(f"{seed}|{t}".encode("utf-8")).hexdigest(), t))
    return [t for _, t in sorted(pool)[:k]]


def guard_suite(root: Path, goal: Dict[str, Any]) -> List[str]:
    files = []
    if goal.get("test_file"):
        files.append(goal["test_file"])
    if os.getenv("ETHER_GUARD_TRANSITIVE", "1") == "0":
        files += [t for t in affected_tests(root, goal["file"]) if t not in files]
    else:
        limit = _guard_int("ETHER_GUARD_MAX_AFFECTED", 10)
        depth = _guard_int("ETHER_GUARD_DEPTH", 2)
        direct = affected_tests(root, goal["file"])
        files += [t for t in direct if t not in files]
        files += [t for t in transitive_tests(root, goal["file"], limit, depth) if t not in files][: max(0, limit - len(direct))]
    files += [t for t in SMOKE if (Path(root) / t).is_file() and t not in files]
    if os.getenv("ETHER_GUARD_TRANSITIVE", "1") != "0":
        files += sample_tests(root, goal, _guard_int("ETHER_GUARD_SAMPLE", 3), files)
    if os.getenv("ETHER_GUARD_SUITE") == "full":
        files = ["tests"]
    try:  # batch 21: impact-complete selection (ETHER_IMPACT); the old guard when off / uncertain
        from core.agent import impact

        files = impact.select(root, goal, files, SMOKE)
    except Exception:
        pass
    return files


def regressions(before: Dict[str, str], after: Dict[str, str]) -> List[str]:
    return sorted(n for n, s in before.items() if s == "pass" and after.get(n) not in ("pass", "skip"))


def siblings(root: Path, goal: Dict[str, Any]) -> List[str]:
    """Other open failing tests in the same test file that target the same symbol.

    Batch 3: a cheat `heartbeat_plan` passed its one target test while the stronger
    contract tests in the same file still failed; they had failed before, so the
    regression guard saw nothing. An edit to a symbol is now judged against every
    known failing test of that file on that symbol."""
    if goal.get("kind") != "fix_test":
        return []
    data = load_index(root)
    return sorted(g["nodeid"] for g in data["goals"].values()
                  if g.get("kind") == "fix_test" and g.get("file") == goal.get("file")
                  and g.get("symbol") == goal.get("symbol") and g.get("test_file") == goal.get("test_file")
                  and g.get("nodeid") != goal.get("nodeid") and g.get("id") not in data["done"])


def gate(root: Path, goal: Dict[str, Any], baseline: Dict[str, str], suite: List[str],
         base_tamper: Optional[List[str]] = None, aborts: int = 0,
         trace: Optional[Dict[str, Any]] = None, lazy: Any = None) -> Dict[str, Any]:
    """Target (and its siblings) pass and nothing that passed before fails now.

    Batch 9: an empty baseline, a timed-out / empty after-run, or a run that tampered with the
    sandbox copy beyond what the baseline run did is never a pass (`abort` / `tamper` say why).

    Batch 17: lazy (gate_stages.LazyBaseline) replaces baseline / base_tamper: the target stage runs first and the
    pre-edit baseline is computed only when it passes. The accept rule is the same."""
    target_done = False
    if lazy is not None:
        from core.agent import gate_stages

        got = gate_stages.lazy_gate(root, goal, suite, lazy, aborts=aborts, trace=trace)
        if got[0] == "verdict":
            return got[1]
        before, target_done = got[1], got[2]
        baseline, base_tamper = before.get("status") or {}, before.get("tamper")
    if not baseline:
        return {"ok": False, "target_ok": False, "regressions": [], "n_regressions": 0, "suite_n": 0, "secs": 0.0,
                "target_pass": False, "siblings": 0, "siblings_failing": [], "tail": "", "abort": "empty baseline"}
    from core.agent import gate_stages

    early = gate_stages.prestage(root, goal, baseline, suite, aborts=aborts, trace=trace, target_done=target_done)
    if early is not None:
        return early  # batch 16: a reject found before the full run; an accept always needs the full run
    core_res = trace.pop("_core_res", None) if trace is not None else None
    if core_res:
        # batch 21 (ETHER_GATE_REUSE): the core stage already ran these files on this same edited tree and found
        # no regression; the full stage runs the rest and merges. Same nodes, same code, one run each.
        rest = [t for t in suite if t not in set(core_res["files"])]
        res = run_pytest(root, rest, aborts=aborts) if rest else {"status": {}, "fail": {}, "secs": 0.0}
        if res.get("status") or not rest:
            res = {**res, "status": {**core_res["status"], **(res.get("status") or {})},
                   "fail": {**core_res["fail"], **(res.get("fail") or {})},
                   "tamper": sorted(set(core_res.get("tamper") or []) | set(res.get("tamper") or []))}
            trace["gate_reused"] = len(core_res["files"])
    else:
        res = run_pytest(root, suite, aborts=aborts)
    after = res["status"]
    why = ""
    if res.get("timeout") or res.get("rc") == -9:
        why = "after-run timeout"
    elif res.get("sandbox_error"):
        why = "sandbox error"
    elif not after:
        why = "after-run produced no test results"
    if why:
        return {"ok": False, "target_ok": False, "regressions": [], "n_regressions": 0, "suite_n": 0,
                "secs": res.get("secs", 0.0), "target_pass": False, "siblings": 0, "siblings_failing": [],
                "tail": why, "abort": why}
    goal_files = {goal.get("file") or ""} | {t.get("file") for t in (goal.get("targets") or []) if isinstance(t, dict)}
    new_tamper = sorted(set(res.get("tamper") or []) - set(base_tamper or []) - goal_files)
    sibs = [n for n in siblings(root, goal) if n in after]
    sib_fail = [n for n in sibs if after.get(n) not in ("pass", "skip")]
    if goal.get("kind") == "lint":
        target_ok = lint_clear(root, goal) and any(s == "pass" for s in after.values())
    else:
        target_ok = after.get(goal["nodeid"]) == "pass" and not sib_fail
    regs = regressions(baseline, after)
    tail = res["fail"].get(goal.get("nodeid") or "", "") or (res["fail"].get(sib_fail[0], "") if sib_fail else "")
    if new_tamper:
        return {"ok": False, "target_ok": bool(target_ok), "regressions": regs[:20], "n_regressions": len(regs),
                "suite_n": len(after), "secs": res["secs"], "target_pass": after.get(goal.get("nodeid") or "") == "pass",
                "siblings": len(sibs), "siblings_failing": sib_fail[:5], "outside": new_tamper[:10],
                "tail": "the test run changed " + ", ".join(new_tamper[:3])}
    return {"ok": bool(target_ok and not regs), "target_ok": bool(target_ok), "regressions": regs[:20],
            "n_regressions": len(regs), "suite_n": len(after), "secs": res["secs"], "stage": "full",
            "regression_tails": {k: str(res["fail"].get(k, ""))[-300:] for k in regs[:3]},
            "target_pass": after.get(goal.get("nodeid") or "") == "pass",
            "siblings": len(sibs), "siblings_failing": sib_fail[:5], "tail": (tail or "")[-400:]}
