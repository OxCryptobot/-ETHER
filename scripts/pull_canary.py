"""Batch 13 (c): canary after every pull that changes code; a regression is reverted by a new commit.

After a reconciled pull that brought in code (anything outside artifacts/), the supervisor runs:
  1. scripts.host_selfcheck --smoke (imports and compile of the writer path), and
  2. the batch test set (ETHER_CANARY_TESTS, default: batch 11 / 12 / 12b / 12c / 13 tests plus
     tests/test_host_supervisor.py) in the gate sandbox with a clean environment.
The pre-pull baseline is the same test set at the pre-pull HEAD, run before the merge and cached per sha in
.git/ether_canary.json. A failing smoke, or any test id failing after the pull that did not fail before,
is a regression. In that case:
  - revert_range(): every code path the pull changed goes back to the pre-pull content (added files are
    removed), committed as `canary: revert pulled range <a>..<b>`. This is a new commit, never a reset.
  - host_pin pins the bad tip (good = pre-pull sha, revert = the revert commit). While pinned the
    supervisor neither merges an origin whose code still equals the bad tip nor pushes.
  - When origin's code moves again, unrevert() reverts the revert commit (a new commit), the pin is
    cleared, the new origin is merged and the canary runs again.
supervisor.json reports `sync.rollback` / `sync.pinned`.
"""
from __future__ import annotations

import json
import os
import subprocess
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional

Runner = Callable[[List[str]], subprocess.CompletedProcess]
CACHE = "ether_canary.json"
DEFAULT_TESTS = ("tests/test_batch11_*.py", "tests/test_batch12_*.py", "tests/test_batch12b_*.py",
                 "tests/test_batch12c_*.py", "tests/test_batch13_*.py", "tests/test_host_supervisor.py")
IDENT = ["-c", "user.email=ether@local", "-c", "user.name=ether-host"]


def enabled() -> bool:
    return os.getenv("ETHER_CANARY", "1") != "0"


def test_files(base: Path) -> List[str]:
    globs = [g.strip() for g in os.getenv("ETHER_CANARY_TESTS", ",".join(DEFAULT_TESTS)).split(",") if g.strip()]
    out: List[str] = []
    for g in globs:
        for p in sorted(Path(base).glob(g)):
            rel = p.relative_to(base).as_posix()
            if p.is_file() and rel not in out:
                out.append(rel)
    return out


def run_tests(base: Path, timeout: Optional[int] = None) -> Dict[str, Any]:
    from core.agent import goal_source as gs

    files = test_files(base)
    if not files:
        return {"ok": True, "failing": [], "n": 0, "files": 0}
    env_timeout: Optional[int] = os.getenv("ETHER_CANARY_TIMEOUT_S")
    if env_timeout is None:
        t = timeout
    else:
        try:
            t = int(env_timeout)
        except ValueError:
            t = timeout
    res = gs.run_pytest(base, files, timeout=t, clean_env=True)
    status = res.get("status") or {}
    ran = bool(status) and not res.get("timeout") and not res.get("sandbox_error")
    return {"ok": ran, "failing": sorted(n for n, s in status.items() if s not in ("pass", "skip")),
            "n": len(status), "files": len(files), "secs": res.get("secs"),
            "why": "" if ran else ("timeout" if res.get("timeout") else "no results")}


def _gitdir(base: Path, run: Runner, git: str) -> Path:
    p = run([git, "rev-parse", "--git-dir"])
    d = Path((p.stdout or ".git").strip() or ".git")
    return d if d.is_absolute() else Path(base) / d


def _load(base: Path, run: Runner, git: str) -> Dict[str, Any]:
    try:
        return json.loads((_gitdir(base, run, git) / CACHE).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}


def _save(base: Path, run: Runner, git: str, data: Dict[str, Any]) -> None:
    keep = dict(list(data.items())[-20:])
    (_gitdir(base, run, git) / CACHE).write_text(json.dumps(keep, indent=1) + "\n", encoding="utf-8")


def baseline(base: Path, run: Runner, git: str, sha: str, tests: Callable[[Path], Dict[str, Any]] = run_tests) -> Dict[str, Any]:
    """The test set at `sha` (the current HEAD, before the merge), cached per sha."""
    data = _load(base, run, git)
    if sha in data:
        return {"cached": True, **data[sha]}
    res = tests(base)
    if res.get("ok"):
        data[sha] = {"failing": res["failing"], "n": res.get("n"), "ts": datetime.now(timezone.utc).isoformat()}
        _save(base, run, git, data)
    return {"cached": False, **res}


def code_changed(run: Runner, git: str, a: str, b: str) -> bool:
    return run([git, "diff", "--quiet", a, b, "--", ".", ":(exclude)artifacts"]).returncode == 1


def revert_range(base: Path, run: Runner, git: str, good: str, bad: str, why: str) -> Dict[str, Any]:
    """Put every code path changed in good..bad back to `good` and commit it. No reset."""
    names = (run([git, "diff", "--name-status", "--no-renames", good, bad, "--", ".", ":(exclude)artifacts"]).stdout or "")
    paths = []
    for ln in names.splitlines():
        parts = ln.split("\t")
        if len(parts) < 2:
            continue
        st, rel = parts[0][:1], parts[-1]
        paths.append(rel)
        if st == "A":
            run([git, "rm", "-q", "-f", "--", rel])
        else:
            run([git, "checkout", good, "--", rel])
    if not paths:
        return {"ok": False, "note": "nothing to revert"}
    msg = f"canary: revert pulled range {good[:10]}..{bad[:10]} ({why})"[:200]
    com = run([git, *IDENT, "commit", "-q", "--no-verify", "-m", msg])
    if com.returncode != 0:
        return {"ok": False, "note": "commit_failed", "err": ((com.stderr or "") + (com.stdout or ""))[-200:]}
    sha = (run([git, "rev-parse", "HEAD"]).stdout or "").strip()
    return {"ok": True, "revert": sha, "good": good, "bad": bad, "paths": paths[:20], "n_paths": len(paths)}


def canary(base: Path, run: Runner, git: str, before: str, after: str,
           smoke: Callable[[Path], Dict[str, Any]], tests: Callable[[Path], Dict[str, Any]] = run_tests,
           base_row: Optional[Dict[str, Any]] = None) -> Dict[str, Any]:
    from scripts import host_pin

    row: Dict[str, Any] = {"before": before, "after": after}
    sm = smoke(base)
    row["smoke_ok"] = bool(sm.get("ok"))
    if not sm.get("ok"):
        row["smoke"] = {k: sm.get(k) for k in ("error", "imports", "compile") if sm.get(k)}
    res = tests(base)
    pre = base_row if base_row is not None else _load(base, run, git).get(before)
    row["tests"] = {"n": res.get("n"), "failing": len(res.get("failing") or []), "ran": bool(res.get("ok"))}
    new: List[str] = []
    if res.get("ok") and pre is not None and pre.get("failing") is not None:
        new = sorted(set(res["failing"]) - set(pre.get("failing") or []))
    elif res.get("ok") and pre is None:
        row["note"] = "no pre-pull baseline: smoke only"
    row["new_failing"] = new[:20]
    bad = (not sm.get("ok")) or bool(new) or not res.get("ok")
    if not res.get("ok"):
        row["tests_why"] = res.get("why")
    if not bad:
        row["ok"] = True
        host_pin.record_good(base, after)
        data = _load(base, run, git)
        data[after] = {"failing": res.get("failing") or [], "n": res.get("n"), "ts": datetime.now(timezone.utc).isoformat()}
        _save(base, run, git, data)
        return row
    why = "smoke failed" if not sm.get("ok") else (f"{len(new)} new failing" if new else "tests did not run")
    rb = revert_range(base, run, git, before, after, why)
    row["ok"] = False
    row["rollback"] = rb
    if rb.get("ok"):
        host_pin.set_pin(base, {"bad": after, "good": before, "revert": rb["revert"], "why": [why] + new[:4],
                                "ts": datetime.now(timezone.utc).isoformat()})
        row["pinned"] = after
    return row


def unrevert(base: Path, run: Runner, git: str, pin: Dict[str, Any]) -> Dict[str, Any]:
    """Origin moved past the pinned tip: revert the canary's revert commit (new commit), clear the pin."""
    from scripts import host_pin

    rev = str(pin.get("revert") or "")
    row: Dict[str, Any] = {"revert": rev}
    if rev and run([git, "merge-base", "--is-ancestor", rev, "HEAD"]).returncode == 0:
        p = run([git, *IDENT, "revert", "--no-edit", rev])
        row["ok"] = p.returncode == 0
        if p.returncode != 0:
            run([git, "revert", "--abort"])
            row["err"] = ((p.stderr or "") + (p.stdout or ""))[-200:]
            return row
    else:
        row["ok"] = True
        row["note"] = "revert not in history"
    host_pin.clear_pin(base)
    return row
