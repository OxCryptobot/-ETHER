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


# ---------------------------------------------------------------- batch 13 (b): self-reconciling pull
#
# reconcile() replaces "ff-only, then recover()" when ETHER_PULL_RECONCILE=1 (host default). It never
# resets the live branch:
#   1. abort a half-finished merge / rebase / cherry-pick / revert;
#   2. dirty host-owned files (artifacts/**, incl. the chat outbox, and code files whose content is exactly
#      what the host last wrote, per core/agent/attempt_tree's journal) go to a timestamped patch under
#      artifacts/recovered/ (gitignored), then are restored to HEAD; artifacts get the host's newest bytes
#      back after the merge (they are host state, regenerated every pass);
#   3. any other dirty tracked file is a human edit: `git stash push -m "ether-quarantine <ts> ..."` keeps it
#      (reported as `quarantined` in supervisor.json) and the pull proceeds;
#   4. fetch, then fast-forward or merge origin/main: artifact conflicts take origin's copy, a code conflict
#      aborts the merge and is reported (`code_conflict`); untracked files the merge would overwrite are
#      moved into the recovered archive first;
#   5. push local-only commits (HEAD:main, fast-forward only) unless pinned or ETHER_PULL_PUSH=0.

import json as _json  # noqa: E402
import os as _os  # noqa: E402
import shutil as _shutil  # noqa: E402
from datetime import datetime as _dt, timezone as _tz  # noqa: E402
from typing import Any, Optional  # noqa: E402

RECOVERED = "artifacts/recovered"
IDENT = ["-c", "user.email=ether@local", "-c", "user.name=ether-host"]


def _gitdir(base: Path, run: Runner, git: str) -> Path:
    p = run([git, "rev-parse", "--git-dir"])
    d = Path((p.stdout or ".git").strip() or ".git")
    return d if d.is_absolute() else Path(base) / d


def abort_half(base: Path, run: Runner, git: str) -> List[str]:
    """Abort whatever git operation a killed process left half done."""
    d = _gitdir(base, run, git)
    out = []
    for marker, argv in (("rebase-merge", ["rebase", "--abort"]), ("rebase-apply", ["rebase", "--abort"]),
                         ("MERGE_HEAD", ["merge", "--abort"]), ("CHERRY_PICK_HEAD", ["cherry-pick", "--abort"]),
                         ("REVERT_HEAD", ["revert", "--abort"])):
        if (d / marker).exists():
            run([git, *argv])
            out.append(marker)
    return out


def _owned(base: Path, rel: str) -> bool:
    if rel.startswith(ART):
        return True
    try:
        from core.agent.attempt_tree import host_owned

        return host_owned(base, rel)
    except Exception:
        return False


def _untracked(run: Runner, git: str) -> List[str]:
    return [x for x in (run([git, "ls-files", "--others", "--exclude-standard", "-z"]).stdout or "").split("\0") if x]


def _stamp() -> str:
    return _dt.now(_tz.utc).strftime("%Y%m%dT%H%M%SZ")


def _restore_deleted_jobs(base: Path, run: Runner, git: str, deleted: Dict[str, str]) -> List[str]:
    """Preserve archived pending jobs across a sync unless the incoming tree changed that job."""
    removed: List[str] = []
    for rel, before in deleted.items():
        p = base / rel
        if not p.is_file() or p.is_symlink():
            continue
        current = run([git, "hash-object", f"--path={rel}", "--", rel])
        if current.returncode != 0 or current.stdout.strip() != before:
            continue
        try:
            p.unlink()
            removed.append(rel)
        except OSError:
            continue
    return removed


def reconcile(base: Path, run: Runner, git: str, push: Optional[Runner] = None,
              before_merge: Optional[Callable[[Dict[str, Any]], Any]] = None,
              allow_push: bool = True) -> Dict[str, Any]:
    base = Path(base)
    ts = _stamp()
    row: Dict[str, Any] = {"ok": False, "mode": "reconcile", "ts": ts}
    row["aborted"] = abort_half(base, run, git)
    head0 = (run([git, "rev-parse", "HEAD"]).stdout or "").strip()
    row["before"] = head0
    fetch = (push or run)([git, "fetch", "--quiet", "origin", "main"])
    if fetch.returncode != 0:
        row.update({"note": "fetch_failed", "err": ((fetch.stderr or "") + (fetch.stdout or ""))[-200:]})
        return row
    dirty = _dirty(run, git)
    host = [d for d in dirty if _owned(base, d)]
    human = [d for d in dirty if d not in host]
    rec_dir = base / RECOVERED
    saved_art: Dict[str, bytes] = {}
    deleted_jobs: Dict[str, str] = {}
    if host:
        rec_dir.mkdir(parents=True, exist_ok=True)
        patch = run([git, "diff", "--binary", "HEAD", "--", *host])
        (rec_dir / f"{ts}.patch").write_text(patch.stdout or "", encoding="utf-8")
        row["patch"] = f"{RECOVERED}/{ts}.patch"
        saved_art = _park(base, host)
        for rel in host:
            if rel.startswith("artifacts/jobs/pending/") and rel.endswith(".json"):
                path = base / rel
                if not path.exists() and not path.is_symlink():
                    blob = run([git, "rev-parse", "--verify", "--quiet", f"{head0}:{rel}"])
                    if blob.returncode == 0 and blob.stdout.strip():
                        deleted_jobs[rel] = blob.stdout.strip()
        run([git, "checkout", "HEAD", "--", *host])
        row["host_restored"] = host[:30]
    if human:
        msg = f"ether-quarantine {ts} ({len(human)} files: {', '.join(human[:5])})"
        st = run([git, "stash", "push", "-m", msg, "--", *human])
        if st.returncode == 0:
            row["quarantined"] = human[:30]
            row["stash"] = msg
            row["stash_sha"] = (run([git, "rev-parse", "stash@{0}"]).stdout or "").strip()[:12]
        else:
            row.update({"note": "quarantine_failed", "err": (st.stderr or "")[-200:]})
            _restore(base, saved_art)
            _restore_deleted_jobs(base, run, git, deleted_jobs)
            return row
    ahead = _count(run([git, "rev-list", "--count", "origin/main..HEAD"]))
    behind = _count(run([git, "rev-list", "--count", "HEAD..origin/main"]))
    row.update({"ahead": ahead, "behind": behind})
    step = subprocess.CompletedProcess([], 0, "", "")
    note = "not_behind"
    if behind:
        incoming = run([git, "diff", "--quiet", "HEAD", "origin/main", "--", ".", ":(exclude)artifacts"])
        row["code_incoming"] = incoming.returncode == 1
        if before_merge is not None:
            try:
                row["baseline"] = before_merge(row)
            except Exception as exc:
                row["baseline"] = {"error": type(exc).__name__}
        added = set(_lines(run([git, "diff", "--name-only", "--diff-filter=A", "HEAD...origin/main"])))
        blocking = [u for u in _untracked(run, git) if u in added]
        if blocking:
            arch = rec_dir / f"{ts}-untracked"
            for rel in blocking:
                dst = arch / rel
                dst.parent.mkdir(parents=True, exist_ok=True)
                _shutil.move(str(base / rel), str(dst))
            row["untracked_moved"] = blocking[:20]
        if ahead == 0:
            step = run([git, "merge", "--ff-only", "--quiet", "origin/main"])
            note = "fast_forward"
        else:
            step = run([git, *IDENT, "merge", "--no-edit", "origin/main"])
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
                    step = run([git, *IDENT, "-c", "core.editor=true", "commit", "--no-edit"])
                    note = "merged_artifacts_theirs"
                else:
                    run([git, "merge", "--abort"])
                    note = "code_conflict"
    row["restored"] = _restore(base, saved_art)
    removed = _restore_deleted_jobs(base, run, git, deleted_jobs)
    if removed:
        row["removed"] = removed
    host_code = [h for h in host if not h.startswith(ART)]
    if host_code and row.get("patch"):
        # the host's own uncommitted edits go back on top of the new HEAD when they still apply
        # (plain apply: all or nothing, no conflict markers; a patch that no longer applies stays archived)
        args = [git, "apply"] + [f"--include={h}" for h in host_code] + [str(base / row["patch"])]
        back = run(args)
        row["host_reapplied"] = back.returncode == 0
    row["note"] = note
    row["after"] = (run([git, "rev-parse", "HEAD"]).stdout or "").strip()
    row["moved"] = bool(head0 and row["after"] and head0 != row["after"])
    row["ok"] = step.returncode == 0 and note != "code_conflict"
    if not row["ok"]:
        row["err"] = ((step.stderr or "") + (step.stdout or ""))[-300:]
        return row
    left = _count(run([git, "rev-list", "--count", "origin/main..HEAD"]))
    row["local_only"] = left
    if left and allow_push and _os.environ.get("ETHER_PULL_PUSH", "1") != "0":
        pushed = (push or run)([git, "push", "--quiet", "origin", "HEAD:main"])
        row["pushed"] = pushed.returncode == 0
        if pushed.returncode != 0:
            row["push_err"] = ((pushed.stderr or "") + (pushed.stdout or ""))[-200:]
        else:
            run([git, "fetch", "--quiet", "origin", "main"])
    return row


def write_report(base: Path, row: Dict[str, Any]) -> None:
    """artifacts/recovered/last_sync.json: what the last reconcile did (also in supervisor.json)."""
    try:
        d = Path(base) / RECOVERED
        d.mkdir(parents=True, exist_ok=True)
        (d / "last_sync.json").write_text(_json.dumps(row, indent=1, default=str) + "\n", encoding="utf-8")
    except OSError:
        pass
