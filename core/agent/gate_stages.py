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

Batch 17 (live data after batch 16: 12 attempts, 0 baseline cache hits, median attempt 397 s; already-present rows,
which are a baseline and nothing else, took a median 127 s on the 1650):
4. Lazy baseline (ETHER_LAZY_BASELINE=1). The baseline is the pre-edit guard-suite run, and it is only needed to
   count regressions. It used to run before every model call. Now, for fix_test goals on the staged gate, the
   model is asked first, the edit goes through the cheap pre-gates and the target stage, and the baseline is
   computed only when the target (and its siblings) pass. It is computed on the pre-edit code: the edited files are
   put back to their exact original bytes for the run, then the edit is put back. The verdict is unchanged: the
   full guard suite still runs in one process and a keep still needs target pass + siblings pass + 0 regressions
   against that baseline. "Already present" (target passing before the edit) and baseline aborts are still found
   from the same full baseline, after the model call instead of before it. A goal with an earlier baseline abort
   stays eager, so its backoff and longer timeout apply before a model call is spent.
5. Code-only cache key (ETHER_BASELINE_CODE_KEY=1). The tree key used HEAD's tree id, which includes artifacts/;
   the host commits artifacts every cycle, so the 6 h cache could never live past the next host commit. The key
   now hashes the HEAD listing with artifacts/ and memory/ left out, like the diff and untracked parts already did.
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


def lazy_on() -> bool:
    return _on("ETHER_LAZY_BASELINE")


def code_key_on() -> bool:
    return _on("ETHER_BASELINE_CODE_KEY")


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


def target_stage(root: Path, goal: Dict[str, Any], aborts: int = 0, stages: Optional[List[Dict[str, Any]]] = None,
                 sibs: Optional[List[str]] = None) -> tuple:
    """Stage "target": the target node + its open siblings alone, on the edited code. It needs no baseline.
    ("reject", verdict) | ("pass", None) | ("infra", None). An infra failure never rejects."""
    from core.agent import goal_source as gs

    stages = stages if stages is not None else []
    sibs = gs.siblings(root, goal) if sibs is None else sibs
    res = gs.run_pytest(root, target_nodes(goal, sibs), timeout=gs.gate_timeout(root, 1, aborts), aborts=aborts)
    stages.append({"stage": "target", "secs": res.get("secs"), "n": len(res.get("status") or {})})
    if _infra(res):
        stages[-1]["infra"] = True
        return "infra", None
    st = res["status"]
    target_pass = st.get(goal["nodeid"]) == "pass"
    sib_fail = [n for n in sibs if n in st and st.get(n) not in ("pass", "skip")]
    if not target_pass or sib_fail:
        tail = res["fail"].get(goal["nodeid"], "") or (res["fail"].get(sib_fail[0], "") if sib_fail else "")
        return "reject", _reject("target", res, target_pass=target_pass, sibs=sibs, sib_fail=sib_fail, regs=None,
                                 tail=tail)
    return "pass", None


def prestage(root: Path, goal: Dict[str, Any], baseline: Dict[str, str], suite: List[str],
             aborts: int = 0, trace: Optional[Dict[str, Any]] = None,
             target_done: bool = False) -> Optional[Dict[str, Any]]:
    """None: go on to the full run. A dict: an early REJECT verdict (never an accept).
    target_done: the lazy gate already ran (and passed) the target stage on this edit."""
    from core.agent import goal_source as gs

    if not staged_on() or goal.get("kind") != "fix_test" or not goal.get("nodeid") or suite == ["tests"]:
        return None
    stages: List[Dict[str, Any]] = (trace.get("gate_stages") if trace is not None and target_done else None) or []
    if trace is not None:
        trace["gate_stages"] = stages
    sibs = gs.siblings(root, goal)
    if not target_done:
        state, early = target_stage(root, goal, aborts=aborts, stages=stages, sibs=sibs)
        if state == "reject":
            return early
        if state == "infra":
            return None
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
    from core.agent import impact

    if trace is not None and impact.reuse_on():
        trace["_core_res"] = {"files": list(core), "status": dict(after), "fail": dict(res2.get("fail") or {}),
                              "tamper": list(res2.get("tamper") or [])}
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
    if code_key_on():
        # batch 17: HEAD's code listing without artifacts/ + memory/ (the host commits telemetry every cycle)
        head = _git(croot, "ls-tree", "-r", "--full-tree", "HEAD", "--", *_ls_tree_paths(croot))
        if head.returncode != 0:
            return ""
        h = hashlib.sha1(b"code\0" + hashlib.sha1(head.stdout).digest())
    else:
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


def _ls_tree_paths(croot: Path) -> List[str]:
    """Top-level entries of HEAD except artifacts/ and memory/ (ls-tree takes no exclude pathspecs)."""
    top = _git(croot, "ls-tree", "--name-only", "--full-tree", "HEAD")
    names = [x for x in top.stdout.decode("utf-8", "replace").splitlines() if x]
    return [x for x in names if x not in ("artifacts", "memory")] or ["."]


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
    if file_cache_on():  # batch 22: per test file, keyed on that file's import closure
        res = file_baseline(root, croot, suite, aborts=aborts, trace=trace)
        if res is not None:
            if not gs.baseline_abort(res) and not res.get("file_cache", {}).get("hit"):
                cache_put(root, key, res)
            return res
    res = gs.run_pytest(croot, suite, aborts=aborts)
    stored = cache_put(root, key, res)
    if trace is not None:
        trace["baseline_cache"] = "stored" if stored else ("off" if not key else "miss")
    return res


# ---------------------------------------------------------------- file-level baseline cache (batch 22)
#
# ETHER_BASELINE_FILE_CACHE (code default off, host on). The tree cache above keys the WHOLE code tree + the exact
# suite, so every keep (and every goal's own guard list) is a miss: live 8 hits, 25 full baselines (median 180.5 s).
# Here each test FILE of the suite is keyed on what it can see: the sha1 of every repo file in its static import
# closure (core/agent/impact.graph), the source files it names as path literals, every conftest.py, the pytest
# config files, config/ and the gate flags. A file whose closure holds an unresolved dynamic import (impact
# "uncertain") is never cached. Only a file whose cached nodes ALL passed is served from the cache; a file with any
# fail / skip / error always re-runs. So a cache entry can only claim "this passed before the edit": if that is
# stale, the after-run failure counts as a regression and the edit is rejected. The cache can make the gate
# stricter by mistake, never more lenient. TTL = ETHER_BASELINE_CACHE_TTL_S.

FILE_CACHE = "ether_baseline_files.json"
FILE_CACHE_MAX = 600
GLOBAL_FILES = ("conftest.py", "pytest.ini", "pyproject.toml", "setup.cfg", "tox.ini")
_HASHES: Dict[str, tuple] = {}
FILE_LAST: Dict[str, Any] = {}


def file_cache_on() -> bool:
    return _on("ETHER_BASELINE_FILE_CACHE", "0")


def dynamic_cache_on() -> bool:
    """Batch 26 (ETHER_BASELINE_DYNAMIC_CACHE, code default off, host on): safely cache script-run / glob /
    uncertain test files that have NO live network or live-artifact dependencies by fingerprinting every
    explicitly referenced repo file and repo subtree (core/, scripts/, docs/, config/, gems/) into the key."""
    return _on("ETHER_BASELINE_DYNAMIC_CACHE", "0") and file_cache_on()


_DYN_BLOCKERS = ("http://", "https://", "ollama", "urllib", "requests.", "socket.",
                 "artifacts/learning_summary", "artifacts/supervisor", "artifacts/host_main")
_DYN_SUBTREES = ("core", "scripts", "docs", "config", "gems")
_DYN_EXTS = (".py", ".json", ".md", ".txt", ".toml", ".cfg", ".ini")


def _dynamic_deps(croot: Path, g: Dict[str, Any], t: str) -> Optional[List[str]]:
    """None = stays uncacheable (external network / live artifacts); else sorted repo files to fingerprint."""
    croot = Path(croot)
    closure = _closure(g, t)
    try:
        test_txt = (croot / t).read_text(encoding="utf-8", errors="ignore")
    except OSError:
        return None
    if any(b in test_txt for b in _DYN_BLOCKERS):
        return None
    extra: set = set(closure)
    for sub_dir in _DYN_SUBTREES:
        if (sub_dir + "/") in test_txt or f'"{sub_dir}"' in test_txt or f"'{sub_dir}'" in test_txt:
            d = croot / sub_dir
            if d.is_dir():
                for q in d.rglob("*"):
                    if q.is_file() and q.suffix in _DYN_EXTS and "__pycache__" not in q.parts:
                        extra.add(q.relative_to(croot).as_posix())
    return sorted(extra)


def _fhash(p: Path) -> str:
    try:
        st = p.stat()
    except OSError:
        return "-"
    k = str(p)
    hit = _HASHES.get(k)
    if hit and hit[0] == st.st_mtime_ns and hit[1] == st.st_size:
        return hit[2]
    try:
        h = hashlib.sha1(p.read_bytes()).hexdigest()
    except OSError:
        return "-"
    if len(_HASHES) > 20000:
        _HASHES.clear()
    _HASHES[k] = (st.st_mtime_ns, st.st_size, h)
    return h


def _global_hash(croot: Path) -> str:
    h = hashlib.sha1(b"glob")
    names = [n for n in GLOBAL_FILES if (croot / n).is_file()]
    for d in ("tests", "core", "scripts", "gems", "dashboard"):
        if (croot / d).is_dir():
            names += sorted(str(q.relative_to(croot)).replace("\\", "/") for q in (croot / d).rglob("conftest.py"))
    cfg = croot / "config"
    if cfg.is_dir():
        names += sorted(str(q.relative_to(croot)).replace("\\", "/") for q in cfg.rglob("*") if q.is_file())
    for n in names:
        h.update(n.encode("utf-8") + b"\0" + _fhash(croot / n).encode() + b"\0")
    from core.agent import gate_sandbox

    flags = [sys.version.split()[0], os.getenv("ETHER_GATE_JAIL", "auto"), str(gate_sandbox.enabled()),
             os.getenv("ETHER_GUARD_SUITE", "")]
    h.update(json.dumps(flags).encode("utf-8"))
    return h.hexdigest()


def _closure(g: Dict[str, Any], t: str) -> List[str]:
    seen, stack = {t}, [t]
    while stack:
        cur = stack.pop()
        for d in g["deps"].get(cur, ()):
            if d not in seen:
                seen.add(d)
                stack.append(d)
    for src, tests in g["text"].items():  # source files the test reads by path
        if t in tests:
            seen.add(src)
    return sorted(seen)


def file_key(croot: Path, g: Dict[str, Any], t: str, glob_h: str) -> str:
    """'' = not cacheable (not a test file in the graph, or uncacheable dynamic import)."""
    if t not in g["files"] or not t.startswith("tests/"):
        return ""
    if t in g["uncertain"]:
        if not dynamic_cache_on():
            return ""
        deps = _dynamic_deps(Path(croot), g, t)
        if deps is None:
            return ""
    else:
        deps = _closure(g, t)
    h = hashlib.sha1(b"file\0" + t.encode("utf-8") + b"\0" + glob_h.encode())
    for f in deps:
        h.update(f.encode("utf-8") + b"\0" + _fhash(Path(croot) / f).encode() + b"\0")
    return h.hexdigest()


def _fpath(root: Path) -> Optional[Path]:
    p = _path(root)
    return p.with_name(FILE_CACHE) if p else None


def _fload(root: Path) -> Dict[str, Any]:
    p = _fpath(root)
    try:
        data = json.loads(p.read_text(encoding="utf-8")) if p and p.is_file() else {}
        return data if isinstance(data, dict) else {}
    except (OSError, ValueError):
        return {}


def file_baseline(root: Path, croot: Path, suite: List[str], aborts: int = 0,
                  trace: Optional[Dict[str, Any]] = None, now: Optional[float] = None) -> Optional[Dict[str, Any]]:
    """The baseline from cached all-pass test files + one pytest run of the rest. None = not applicable
    (no plain test files in the suite, or the import graph failed): the caller runs the whole suite."""
    from core.agent import goal_source as gs
    from core.agent import impact

    croot = Path(croot)
    files = [x for x in suite if x.endswith(".py") and "::" not in x]
    other = [x for x in suite if x not in files]
    if not files:
        return None
    try:
        g = impact.graph(croot)
        glob_h = _global_hash(croot)
    except Exception:
        return None
    now = time.time() if now is None else now
    keys = {t: file_key(croot, g, t, glob_h) for t in files}
    data = _fload(root)
    entries = data.get("entries") or {}
    ttl = cache_ttl()
    hits: Dict[str, Dict[str, str]] = {}
    for t, k in keys.items():
        row = entries.get(k) if k else None
        st = (row or {}).get("status") if isinstance(row, dict) else None
        if st and now - float(row.get("t") or 0) <= ttl and all(v == "pass" for v in st.values()):
            hits[t] = {str(n): "pass" for n in st}
    run = [t for t in files if t not in hits] + other
    stored = 0
    parts = shards(root, run) if run and shard_on() else ([run] if run else [])
    if len(parts) > 1:  # batch 23: checkpointed shards; every finished shard's all-pass files are stored at once
        res, stored = _run_shards(root, croot, parts, keys, entries, data, now, aborts, trace)
        if gs.baseline_abort(res):
            if trace is not None:
                trace["baseline_cache"] = "file_miss"
            return res
    elif run:
        res = gs.run_pytest(croot, run, aborts=aborts)
        if gs.baseline_abort(res):
            if trace is not None:
                trace["baseline_cache"] = "file_miss"
            return res
        stored = _store_files(root, data, entries, keys, run, res, now)
    else:
        res = {"ok": True, "rc": 0, "status": {}, "fail": {}, "secs": 0.0}
    status = dict(res.get("status") or {})
    for t, st in hits.items():
        status.update(st)
    saved = round(sum(float((entries.get(keys[t]) or {}).get("secs") or 0.0) for t in hits), 1)
    info = {"hit": len(hits), "run": len(run), "stored": stored, "uncacheable": sum(1 for k in keys.values() if not k)}
    FILE_LAST.clear()
    FILE_LAST.update(info)
    if trace is not None:
        trace["baseline_cache"] = "file_hit" if not run else ("file_partial" if hits else "file_stored")
        trace["baseline_files"] = info
        if saved:
            trace["baseline_saved_s"] = saved
    out = {**res, "status": status, "file_cache": info}
    if hits and not run:
        out["cached"] = True
    return out


def _store_files(root: Path, data: Dict[str, Any], entries: Dict[str, Any], keys: Dict[str, str],
                 run: List[str], res: Dict[str, Any], now: float) -> int:
    """Store the cacheable all-pass files of one finished pytest run; write the cache file. Returns how many."""
    stored = 0
    fsecs = res.get("file_secs") or {}
    for t in [x for x in run if x in keys and keys[x]]:
        st = {n: v for n, v in (res.get("status") or {}).items() if n.split("::", 1)[0] == t}
        if st and all(v == "pass" for v in st.values()):
            entries[keys[t]] = {"t": now, "file": t, "status": st, "secs": round(float(fsecs.get(t) or 0.0), 2)}
            stored += 1
    if stored:
        data["entries"] = dict(sorted(entries.items(), key=lambda kv: kv[1].get("t", 0))[-FILE_CACHE_MAX:])
        p = _fpath(root)
        if p is not None:
            try:
                tmp = p.with_suffix(".tmp")
                tmp.write_text(json.dumps(data) + "\n", encoding="utf-8")
                os.replace(tmp, p)
            except OSError:
                pass
    return stored


# ---------------------------------------------------------------- sharded, checkpointed baseline (batch 23)
#
# ETHER_BASELINE_SHARD (code default off, host on). Live 12-12 10:32 AM Bogota: one attempt spent 824 s, 603.7 of
# them on a baseline that hit the 600 s cap (ETHER_GATE_TIMEOUT_MAX_S) in ONE pytest run: every file's result was
# lost, the goal took an abort, and the next try started from zero. Here the files the per-file cache could not
# serve run in shards of about ETHER_BASELINE_SHARD_S measured seconds (a file slower than that runs alone), each
# with its own measured timeout. After each finished shard its all-pass files go into the per-file cache at once,
# so an abort keeps the finished work and the retry only runs what is left. The verdict is unchanged: any shard
# that does not finish is still a baseline abort (no comparison, no keep). Separate processes isolate tests more,
# never less: a test that only passes next to others shows as a regression after the edit (stricter).


def shard_on() -> bool:
    return _on("ETHER_BASELINE_SHARD", "0") and file_cache_on()


def shard_s() -> float:
    try:
        return max(30.0, float(os.getenv("ETHER_BASELINE_SHARD_S", "180")))
    except ValueError:
        return 180.0


def shards(root: Path, run: List[str], target_s: Optional[float] = None) -> List[List[str]]:
    """Consecutive groups of about target_s measured seconds (goal_source timing; unknown files count the average).
    One group when the whole run is estimated under target_s."""
    from core.agent import goal_source as gs

    target = shard_s() if target_s is None else float(target_s)
    timing = gs.load_timing(root)
    known = timing.get("files") or {}
    per = float(timing.get("secs_per_file") or 0.0) or 10.0
    est = {x: float(known.get(x.split("::", 1)[0]) or per) for x in run}
    if sum(est.values()) <= target:
        return [list(run)]
    out: List[List[str]] = []
    cur: List[str] = []
    tot = 0.0
    for x in run:
        if cur and (tot + est[x] > target or tot >= target):
            out.append(cur)
            cur, tot = [], 0.0
        cur.append(x)
        tot += est[x]
    if cur:
        out.append(cur)
    return out


def _merge(acc: Dict[str, Any], res: Dict[str, Any]) -> None:
    acc["status"].update(res.get("status") or {})
    acc["fail"].update(res.get("fail") or {})
    acc["secs"] = round(float(acc["secs"]) + float(res.get("secs") or 0.0), 1)
    acc["timeout_s"] = int(acc.get("timeout_s") or 0) + int(res.get("timeout_s") or 0)
    if res.get("file_secs"):
        acc.setdefault("file_secs", {}).update(res["file_secs"])
    if res.get("rc") not in (0, None) and acc["rc"] == 0:
        acc["rc"] = res["rc"]
    acc["ok"] = bool(acc["ok"] and res.get("ok"))
    for k in ("jail", "sandbox"):
        if k in res:
            acc[k] = res[k]
    if res.get("tamper"):
        acc.setdefault("tamper", [])
        acc["tamper"] += [t for t in res["tamper"] if t not in acc["tamper"]]


def _run_shards(root: Path, croot: Path, parts: List[List[str]], keys: Dict[str, str], entries: Dict[str, Any],
                data: Dict[str, Any], now: float, aborts: int,
                trace: Optional[Dict[str, Any]]) -> tuple:
    from core.agent import goal_source as gs

    acc: Dict[str, Any] = {"ok": True, "rc": 0, "status": {}, "fail": {}, "secs": 0.0, "spectra": {}}
    stored = 0
    info: Dict[str, Any] = {"n": len(parts), "done": 0, "stored": 0}
    for part in parts:
        res = gs.run_pytest(croot, part, aborts=aborts)
        if gs.baseline_abort(res):
            info["aborted_at"] = info["done"]
            info["aborted_files"] = len(part)
            info["stored"] = stored
            if trace is not None:
                trace["baseline_shards"] = info
            return {**res, "secs": round(float(acc["secs"]) + float(res.get("secs") or 0.0), 1),
                    "shards": info}, stored
        _merge(acc, res)
        stored += _store_files(root, data, entries, keys, part, res, now)  # checkpoint
        info["done"] += 1
    info["stored"] = stored
    acc["shards"] = info
    if trace is not None:
        trace["baseline_shards"] = info
    return acc, stored


# ---------------------------------------------------------------- lazy baseline (batch 17)

def lazy_all_on() -> bool:
    """Batch 19 (ETHER_LAZY_BASELINE_ALL, code default off, host on): the lazy baseline also for the goals batch 17
    left baseline-first: a goal with a baseline abort on record, a whole-suite guard (["tests"]) and lint goals."""
    return _on("ETHER_LAZY_BASELINE_ALL", "0")


def lazy_applies(goal: Dict[str, Any], suite: List[str], aborts: int = 0) -> bool:
    """Batch 17: lazy only where the staged gate has a target stage, and never for a goal with a baseline abort on
    record. Batch 19 (lazy_all_on): every fix_test goal with a node id, and lint goals (their target stage is the
    lint check). The baseline keeps its abort backoff (longer timeout, trimmed suite, parking) when it does run."""
    if not (lazy_on() and staged_on()):
        return False
    if goal.get("kind") == "lint":
        return lazy_all_on()
    if goal.get("kind") != "fix_test" or not goal.get("nodeid"):
        return False
    if suite != ["tests"] and int(aborts or 0) == 0:
        return True
    return lazy_all_on()


def lint_target_stage(root: Path, goal: Dict[str, Any], stages: Optional[List[Dict[str, Any]]] = None) -> tuple:
    """Batch 19: the target stage of a lint goal is the lint check of the edited file (no tests, no baseline).
    ("reject", verdict) when the finding is still there, else ("pass", None)."""
    from core.agent import goal_source as gs

    stages = stages if stages is not None else []
    t0 = time.monotonic()
    clear = gs.lint_clear(root, goal)
    stages.append({"stage": "target", "secs": round(time.monotonic() - t0, 2), "n": 0, "lint": True})
    if clear:
        return "pass", None
    return "reject", {"ok": False, "target_ok": False, "regressions": [], "n_regressions": 0,
                      "regressions_unknown": True, "suite_n": 0, "secs": stages[-1]["secs"], "target_pass": False,
                      "siblings": 0, "siblings_failing": [], "stage": "target", "partial": True,
                      "regression_tails": {},
                      "tail": "the " + str(goal.get("rule") or "lint") + " finding is still there after the edit"}


def _drop_pyc(path: Path) -> None:
    try:
        import importlib.util

        pyc = Path(importlib.util.cache_from_source(str(path)))
        if pyc.is_file():
            pyc.unlink()
    except (OSError, ValueError, NotImplementedError):
        pass


def _write_distinct(path: Path, data: bytes) -> None:
    """Write bytes and make sure the mtime moved. The gate sandbox re-copies a file only when (size, mtime_ns)
    changed; an original and an edit of the same size written inside one coarse clock tick would otherwise look
    unchanged, and the baseline (or the after-run) would see the wrong code."""
    try:
        before = path.stat().st_mtime_ns if path.exists() else None
    except OSError:
        before = None
    path.write_bytes(data)
    try:
        st = path.stat()
        if before is not None and st.st_mtime_ns <= before:
            os.utime(path, ns=(st.st_atime_ns, before + 1_000_000))
    except OSError:
        pass
    _drop_pyc(path)


class LazyBaseline:
    """The pre-edit baseline, computed at most once per attempt and only when the gate needs it.

    originals: rel -> exact pre-edit bytes of every file the current edit wrote. get() puts those bytes back,
    runs (or reuses from the cache) the baseline, then restores the edited bytes, whatever happens."""

    def __init__(self, root: Path, croot: Path, suite: List[str], aborts: int = 0,
                 trace: Optional[Dict[str, Any]] = None) -> None:
        self.root, self.croot, self.suite, self.aborts = Path(root), Path(croot), list(suite), aborts
        self.trace = trace if trace is not None else {}
        self.originals: Dict[str, bytes] = {}
        self.res: Optional[Dict[str, Any]] = None
        self._view = {"@tree": tree_key(self.croot) or "?"}
        self.trace["baseline_cache"] = "lazy_skip"  # overwritten by baseline() if the gate ever needs it

    def view(self) -> Dict[str, str]:
        """A stand-in for the baseline status in the duplicate-edit hash: the pre-edit code tree key
        (a kept edit elsewhere changes it, as it changed the baseline)."""
        return dict(self._view)

    def snapshot(self, rels: List[str]) -> None:
        """Called right before an edit is applied: remember the exact bytes it will replace."""
        self.originals = {}
        for rel in rels:
            p = self.croot / rel
            if p.is_file():
                self.originals[rel] = p.read_bytes()

    def get(self) -> Dict[str, Any]:
        if self.res is not None:
            return self.res
        t0 = time.monotonic()
        edited: Dict[str, Optional[bytes]] = {}
        try:
            for rel, data in self.originals.items():
                p = self.croot / rel
                edited[rel] = p.read_bytes() if p.is_file() else None
                _write_distinct(p, data)
            self.res = baseline(self.root, self.croot, self.suite, aborts=self.aborts, trace=self.trace)
        finally:
            for rel, data in edited.items():
                p = self.croot / rel
                if data is None:
                    try:
                        p.unlink()
                    except OSError:
                        pass
                else:
                    _write_distinct(p, data)
        self.trace["t_baseline_s"] = round(time.monotonic() - t0, 2)
        self.trace["baseline_lazy"] = True
        return self.res


def lazy_gate(root: Path, goal: Dict[str, Any], suite: List[str], lazy: LazyBaseline, aborts: int = 0,
              trace: Optional[Dict[str, Any]] = None) -> tuple:
    """Target stage first, the baseline only after it passes.

    ("verdict", v): a final verdict for this try (target reject, baseline abort, already present).
    ("go", before, target_done): the baseline result; the regular gate runs next (core + full stages)."""
    from core.agent import goal_source as gs

    stages: List[Dict[str, Any]] = []
    if trace is not None:
        trace["gate_stages"] = stages
    if goal.get("kind") == "lint":
        state, early = lint_target_stage(root, goal, stages=stages)  # batch 19
    else:
        state, early = target_stage(root, goal, aborts=aborts, stages=stages)
    if state == "reject":
        return "verdict", early
    before = lazy.get()
    why = gs.baseline_abort(before)
    if why:
        return "verdict", {"ok": False, "target_ok": False, "regressions": [], "n_regressions": 0, "suite_n": 0,
                           "secs": before.get("secs", 0.0), "target_pass": state == "pass", "siblings": 0,
                           "siblings_failing": [], "tail": why, "abort": why, "baseline_abort": why}
    if goal.get("nodeid") and (before.get("status") or {}).get(goal["nodeid"]) == "pass":
        return "verdict", {"ok": False, "target_ok": False, "regressions": [], "n_regressions": 0, "suite_n": 0,
                           "secs": 0.0, "target_pass": True, "siblings": 0, "siblings_failing": [], "tail": "",
                           "already_present": True}
    return "go", before, state == "pass"
