"""Batch 11: the supervisor recovers a pull that cannot fast-forward, without a human.

Live evidence (artifacts/pull_diverged.json, 2026-11-25): `git pull --ff-only` failed 257 cycles in a row
because one local-only artifact commit ("1650 app attach", left behind by a failed push) sat on top of an
old origin tip. Batch 9 only reported it; every code update then needed a manual reset on the 1650.

recover() runs after a failed fast-forward:
  1. nothing behind origin           -> nothing to do (publish pushes what is ahead).
  2. not ahead, worktree dirty       -> park dirty artifacts, fast-forward, put the host's newest artifacts back.
  3. ahead with artifact-only commits -> park artifacts, `reset --keep origin/main`, put them back as edits
                                       (artifacts are regenerated every pass; nothing is lost, code is never
                                       discarded: --keep refuses if a dirty code file would be touched).
  4. ahead with code commits         -> merge origin/main; conflicts only under artifacts/ take origin's copy;
                                       a conflict in code aborts the merge and the host keeps running its
                                       current code (reported in health, never blocks the learning loop).
"""
from __future__ import annotations

import subprocess
from pathlib import Path
from typing import Callable, Dict, List

Runner = Callable[[List[str]], subprocess.CompletedProcess]
ART = "artifacts/"


def _lines(p: subprocess.CompletedProcess) -> List[str]:
    return [ln.strip().replace("\\", "/") for ln in (p.stdout or "").splitlines() if ln.strip()]


def _count(p: subprocess.CompletedProcess) -> int:
    try:
        return int((p.stdout or "0").strip() or "0")
    except ValueError:
        return 0


def _dirty(run: Runner, git: str) -> List[str]:
    out = []
    for ln in (run([git, "status", "--porcelain", "--untracked-files=no"]).stdout or "").splitlines():
        if len(ln) > 3:
            out.append(ln[3:].strip().strip('"').split(" -> ")[-1].replace("\\", "/"))
    return out


def _park(base: Path, rels: List[str]) -> Dict[str, bytes]:
    saved: Dict[str, bytes] = {}
    for rel in rels:
        p = Path(base) / rel
        if rel.startswith(ART) and p.is_file():
            try:
                saved[rel] = p.read_bytes()
            except OSError:
                pass
    return saved


def _restore(base: Path, saved: Dict[str, bytes]) -> int:
    n = 0
    for rel, body in saved.items():
        p = Path(base) / rel
        try:
            p.parent.mkdir(parents=True, exist_ok=True)
            p.write_bytes(body)
            n += 1
        except OSError:
            pass
    return n


def recover(base: Path, run: Runner, git: str) -> Dict[str, object]:
    base = Path(base)
    row: Dict[str, object] = {"ok": False}
    fetch = run([git, "fetch", "--quiet", "origin", "main"])
    if fetch.returncode != 0:
        row.update({"note": "fetch_failed", "err": (fetch.stderr or "")[-200:]})
        return row
    ahead = _count(run([git, "rev-list", "--count", "origin/main..HEAD"]))
    behind = _count(run([git, "rev-list", "--count", "HEAD..origin/main"]))
    row.update({"ahead": ahead, "behind": behind})
    if behind == 0:
        row.update({"ok": True, "note": "not_behind"})
        return row
    dirty = _dirty(run, git)
    dirty_code = [d for d in dirty if not d.startswith(ART)]
    row["dirty_code"] = dirty_code[:20]
    local = _lines(run([git, "diff", "--name-only", "origin/main...HEAD"])) if ahead else []
    local_code = [f for f in local if not f.startswith(ART)]
    row["local_code"] = local_code[:20]
    saved = _park(base, sorted(set(dirty) | set(local)))
    run([git, "checkout", "--", "artifacts"])  # dirty artifacts would block ff / reset / merge
    if ahead == 0:
        step = run([git, "merge", "--ff-only", "--quiet", "origin/main"])
        note = "ff_after_park"
    elif not local_code:
        step = run([git, "reset", "--keep", "origin/main"])
        note = "artifact_only_reset"
    else:
        step = run([git, "-c", "user.email=ether@local", "-c", "user.name=ether-host",
                    "merge", "--no-edit", "origin/main"])
        note = "merged"
        if step.returncode != 0:
            conflicts = _lines(run([git, "diff", "--name-only", "--diff-filter=U"]))
            row["conflicts"] = conflicts[:20]
            if conflicts and all(c.startswith(ART) for c in conflicts):
                for c in conflicts:
                    if run([git, "checkout", "--theirs", "--", c]).returncode != 0:
                        run([git, "rm", "-f", "--quiet", "--", c])
                    else:
                        run([git, "add", "--", c])
                step = run([git, "-c", "user.email=ether@local", "-c", "user.name=ether-host",
                            "-c", "core.editor=true", "commit", "--no-edit"])
                note = "merged_artifacts_theirs"
            else:
                run([git, "merge", "--abort"])
                note = "code_conflict"
    row["restored"] = _restore(base, saved)
    row["note"] = note
    row["ok"] = step.returncode == 0 and note != "code_conflict"
    if not row["ok"]:
        row["err"] = ((step.stderr or "") + (step.stdout or ""))[-300:]
    return row
