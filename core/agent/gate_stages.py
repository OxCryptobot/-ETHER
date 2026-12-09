"""Batch 16: a staged honest gate, a baseline cache per code tree, and regression feedback.

Why: on the 1650, 268 of 954 graded real attempts ended "regression" and 153 "tests failed". Each one paid for a
full guard-suite run after the edit (median attempt 359 s / 402 s), and every attempt paid for a full baseline
run first, even when the same goal had just been tried on the same code. 185 attempts were aborted before the
model ran because that baseline timed out.

1. Staged gate (ETHER_GATE_STAGED=1). Before the full after-run:
     stage "target": the target test node and its open siblings alone. A failure rejects at once.
     stage "core":   the target's test file and the tests that import the edited module directly (the batch 8
                     guard core), when that is a strict subset of the suite. A test there that passed in the
                     baseline and fails now rejects at once.
   Only a rejection can come early. ACCEPTANCE IS UNCHANGED: the full guard suite is still run as one pytest
   process, and the verdict is target pass + siblings pass + 0 regressions over the whole baseline. An infra
   failure in a stage (timeout, sandbox error, no results) never rejects: the full run decides. A target reject
   does not know the regression count; it is reported as unknown (regressions_unknown), never as 0 for the
   regression-rate statistics.
2. Baseline cache (ETHER_BASELINE_CACHE=1). The baseline for (code tree, exact suite list, interpreter, gate
   flags) is reused for ETHER_BASELINE_CACHE_TTL_S (6 h). The code tree key is HEAD's tree id plus the
   uncommitted diff and untracked files of the attempt tree, with artifacts/ and memory/ left out (host
   telemetry). Only complete baselines are stored (no timeout, no sandbox error, results present). The cache
   lives in the git dir (.git/ether_baseline_cache.json): never published, never in a commit.
3. Regression feedback: a retry is told which tests the last edit broke, with the last lines of each traceback
   (regression_feedback). ETHER_REGRESSION_RETRY=1 allows one extra try after a regression (bounded, still one
   model call at a time).
"""
from __future__ import annotations

import hashlib
import json
import os
import subprocess
import sys
import time
from pathlib import Path
from typing import Any, Dict, List, Optional

CACHE = "ether_baseline_cache.json"
CACHE_MAX = 48
EXCLUDE = (":(exclude)artifacts", ":(exclude)memory")


def _on(name: str, default: str = "1") -> bool:
    return os.getenv(name, default).strip().lower() not in ("0", "off", "false", "no", "")


def staged_on() -> bool:
    return _on("ETHER_GATE_STAGED")


def cache_on() -> bool:
    return _on("ETHER_BASELINE_CACHE")


def retry_on() -> bool:
    return _on("ETHER_REGRESSION_RETRY")


def cache_ttl() -> float:
    try:
        return max(0.0, float(os.getenv("ETHER_BASELINE_CACHE_TTL_S", "21600")))
    except ValueError:
        return 21600.0


def _file_of(nodeid: str) -> str:
    return str(nodeid or "").split("::", 1)[0]


# ---------------------------------------------------------------- staged gate

def target_nodes(goal: Dict[str, Any], sibs: List[str]) -> List[str]:
    nid = goal.get("nodeid") or ""
    return [nid] + [s for s in sibs if s != nid] if nid else []


def core_files(root: Path, goal: Dict[str, Any], suite: List[str]) -> List[str]:
    """The batch 8 guard core inside the suite: the target's test file + direct importers of the edited file."""
    from core.agent import goal_source as gs

    core = {goal.get("test_file") or _file_of(goal.get("nodeid") or "")}
    files = [goal.get("file")] + [t.get("file") for t in (goal.get("targets") or []) if isinstance(t, dict)]
    for rel in files:
        if rel:
            core.update(gs.affected_tests(root, rel))
    return [t for t in suite if t in core]


def _infra(res: Dict[str, Any]) -> bool:
    return bool(res.get("timeout") or res.get("rc") in (-9, -8, -7) or res.get("sandbox_error") or not res.get("status"))


def _tails(res: Dict[str, Any], names: List[str], n: int = 3, chars: int = 300) -> Dict[str, str]:
    return {k: str((res.get("fail") or {}).get(k, ""))[-chars:] for k in names[:n]}


def _reject(stage: str, res: Dict[str, Any], *, target_pass: bool, sibs: List[str], sib_fail: List[str],
            regs: Optional[List[str]], tail: str) -> Dict[str, Any]:
    return {"ok": False, "target_ok": bool(target_pass and not sib_fail), "regressions": (regs or [])[:20],
            "n_regressions": len(regs or []), "regressions_unknown": regs is None, "suite_n": len(res.get("status") or {}),
            "secs": res.get("secs", 0.0), "target_pass": bool(target_pass), "siblings": len(sibs),
            "siblings_failing": sib_fail[:5], "tail": (tail or "")[-400:], "stage": stage,
            "regression_tails": _tails(res, regs or []), "partial": True}


def prestage(root: Path, goal: Dict[str, Any], baseline: Dict[str, str], suite: List[str],
             aborts: int = 0, trace: Optional[Dict[str, Any]] = None) -> Optional[Dict[str, Any]]:
    """None: go on to the full run. A dict: an early REJECT verdict (never an accept)."""
    from core.agent import goal_source as gs

    if not staged_on() or goal.get("kind") != "fix_test" or not goal.get("nodeid") or suite == ["tests"]:
        return None
    stages: List[Dict[str, Any]] = []
    if trace is not None:
        trace["gate_stages"] = stages
    sibs = gs.siblings(root, goal)
    nodes = target_nodes(goal, sibs)
    res = gs.run_pytest(root, nodes, timeout=gs.gate_timeout(root, 1, aborts), aborts=aborts)
    stages.append({"stage": "target", "secs": res.get("secs"), "n": len(res.get("status") or {})})
    if _infra(res):
        stages[-1]["infra"] = True
        return None
    st = res["status"]
    target_pass = st.get(goal["nodeid"]) == "pass"
    sib_fail = [n for n in sibs if n in st and st.get(n) not in ("pass", "skip")]
    if not target_pass or sib_fail:
        tail = res["fail"].get(goal["nodeid"], "") or (res["fail"].get(sib_fail[0], "") if sib_fail else "")
        return _reject("target", res, target_pass=target_pass, sibs=sibs, sib_fail=sib_fail, regs=None, tail=tail)
    core = core_files(root, goal, suite)
    if not core or len(core) >= len(suite):
        return None
    res2 = gs.run_pytest(root, core, timeout=gs.gate_timeout(root, len(core), aborts, files=core), aborts=aborts)
    stages.append({"stage": "core", "secs": res2.get("secs"), "n": len(res2.get("status") or {}), "files": len(core)})
    if _infra(res2):
        stages[-1]["infra"] = True
        return None
    after = res2["status"]
    base_core = {k: v for k, v in baseline.items() if _file_of(k) in set(core)}
    regs = gs.regressions(base_core, after)
    t_pass = after.get(goal["nodeid"], "pass") == "pass"
    if regs or not t_pass:
        tail = res2["fail"].get(goal["nodeid"], "") or (res2["fail"].get(regs[0], "") if regs else "")
        return _reject("core", res2, target_pass=t_pass, sibs=sibs, sib_fail=[], regs=regs, tail=tail)
    return None


def regression_feedback(verdict: Dict[str, Any], cap: int = 700) -> str:
    """Names + traceback ends of the tests the edit broke, for the retry prompt."""
    regs = list(verdict.get("regressions") or [])
    if not regs:
        return ""
    tails = verdict.get("regression_tails") or {}
    out = [f"Your edit broke {verdict.get('n_regressions') or len(regs)} test(s) that passed before. Keep them passing:"]
    for n in regs[:3]:
        lines = [ln.strip() for ln in str(tails.get(n) or "").splitlines() if ln.strip()]
        out.append(f"- {n}" + ("\n  " + "\n  ".join(lines[-3:]) if lines else ""))
    if len(regs) > 3:
        out.append(f"- and {len(regs) - 3} more")
    text = "\n".join(out)
    return text if len(text) <= cap else text[:cap - 3] + "..."


# ---------------------------------------------------------------- baseline cache

def _git(cwd: Path, *args: str) -> subprocess.CompletedProcess:
    try:
        return subprocess.run(["git", *args], cwd=str(cwd), capture_output=True, timeout=60)
    except Exception as exc:
        return subprocess.CompletedProcess(args, 125, b"", str(exc).encode())


def tree_key(croot: Path) -> str:
    """HEAD tree + uncommitted diff + untracked files of the code tree ('' when it is not a git tree)."""
    croot = Path(croot)
    head = _git(croot, "rev-parse", "HEAD^{tree}")
    if head.returncode != 0:
        return ""
    h = hashlib.sha1(head.stdout.strip())
    diff = _git(croot, "diff", "HEAD", "--binary", "--", ".", *EXCLUDE)
    if diff.returncode != 0:
        return ""
    h.update(b"\0diff\0" + diff.stdout)
    others = _git(croot, "ls-files", "--others", "--exclude-standard", "-z", "--", ".", *EXCLUDE)
    for rel in sorted(x for x in others.stdout.decode("utf-8", "replace").split("\0") if x):
        p = croot / rel
        try:
            st = p.stat()
            blob = p.read_bytes() if st.st_size <= 2_000_000 else f"{st.st_size}:{st.st_mtime_ns}".encode()
        except OSError:
            continue
        h.update(b"\0u\0" + rel.encode("utf-8") + b"\0" + hashlib.sha1(blob).digest())
    return h.hexdigest()


def cache_key(croot: Path, suite: List[str]) -> str:
    tk = tree_key(croot)
    if not tk:
        return ""
    from core.agent import gate_sandbox

    flags = [sys.version.split()[0], os.getenv("ETHER_GATE_JAIL", "auto"), str(gate_sandbox.enabled()),
             os.getenv("ETHER_GUARD_SUITE", "")]
    return hashlib.sha1(json.dumps([tk, list(suite), flags]).encode("utf-8")).hexdigest()


def _path(root: Path) -> Optional[Path]:
    from core.agent import attempt_tree

    d = attempt_tree.gitdir(attempt_tree.live_root(Path(root)))
    return (d / CACHE) if d else None


def _load(root: Path) -> Dict[str, Any]:
    p = _path(root)
    try:
        data = json.loads(p.read_text(encoding="utf-8")) if p else {}
        return data if isinstance(data, dict) else {}
    except (OSError, ValueError):
        return {}


def cache_get(root: Path, key: str) -> Optional[Dict[str, Any]]:
    if not key or not cache_on():
        return None
    row = (_load(root).get("entries") or {}).get(key)
    if not isinstance(row, dict) or time.time() - float(row.get("t") or 0) > cache_ttl():
        return None
    return row.get("res")


def cache_put(root: Path, key: str, res: Dict[str, Any]) -> bool:
    from core.agent import goal_source as gs

    if not key or not cache_on() or gs.baseline_abort(res):
        return False
    p = _path(root)
    if p is None:
        return False
    data = _load(root)
    entries = data.get("entries") or {}
    keep = {k: res.get(k) for k in ("ok", "rc", "status", "fail", "secs", "tamper", "timeout_s", "sandbox", "jail")
            if k in res}
    keep["fail"] = {k: str(v)[-600:] for k, v in (keep.get("fail") or {}).items()}
    entries[key] = {"t": time.time(), "res": keep}
    data["entries"] = dict(sorted(entries.items(), key=lambda kv: kv[1].get("t", 0))[-CACHE_MAX:])
    try:
        tmp = p.with_suffix(".tmp")
        tmp.write_text(json.dumps(data) + "\n", encoding="utf-8")
        os.replace(tmp, p)
    except OSError:
        return False
    return True


def baseline(root: Path, croot: Path, suite: List[str], aborts: int = 0,
             trace: Optional[Dict[str, Any]] = None) -> Dict[str, Any]:
    """The guard-suite baseline for the attempt tree: cached when the same code + suite already ran."""
    from core.agent import goal_source as gs

    key = cache_key(croot, suite) if cache_on() else ""
    hit = cache_get(root, key)
    if hit is not None:
        if trace is not None:
            trace["baseline_cache"] = "hit"
            trace["baseline_saved_s"] = hit.get("secs")
        return {**hit, "cached": True}
    res = gs.run_pytest(croot, suite, aborts=aborts)
    stored = cache_put(root, key, res)
    if trace is not None:
        trace["baseline_cache"] = "stored" if stored else ("off" if not key else "miss")
    return res
