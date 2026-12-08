"""Batch 13 (a): real-goal attempts edit and gate a scratch git worktree, never the live checkout.

Before: sota wrote the candidate into the live file, gated it, and reverted on reject. A pass killed by the
supervisor between apply and revert (the 1800 s kill, a crash, a reboot) left the unkept edit in the live
tree. The next publish then shipped it.

ETHER_ATTEMPT_WORKTREE=1 (host default; code default 0 = old in-place attempts):

- scratch(root) gives a git worktree of the live HEAD under <tmp>/ether_attempt/<id> (ETHER_ATTEMPT_DIR),
  with the live tree's uncommitted tracked changes and untracked .py files copied in. That makes it
  byte-equal to the live code. The attempt reads, edits and gates there. Host state (goal index, bandit,
  ledger, timings) stays in the live root.
- promote(root, wt, rels, goal): on keep only, the changed files are copied into the live checkout and
  committed as one host commit, `ether keep: <goal>`, with only those paths. Every promote is also
  journaled in .git/ether_host_journal.json: path -> content sha. scripts/pull_recover.py uses the journal
  to tell host edits from human edits.
- After every attempt, and at startup through cleanup(), the scratch tree is put back to HEAD
  (checkout --force + clean) and stale worktrees under the scratch dir are removed. A killed attempt
  leaves the live tree clean. Nothing here touches the live branch except promote's commit.
"""
from __future__ import annotations

import contextlib
import hashlib
import json
import os
import shutil
import subprocess
import tempfile
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Dict, Iterable, Iterator, List, Optional

JOURNAL = "ether_host_journal.json"
_ACTIVE: Dict[str, str] = {}  # worktree path -> live root (state, timings)
IDENT = ["-c", "user.email=ether@local", "-c", "user.name=ether-exe"]


def enabled() -> bool:
    return os.getenv("ETHER_ATTEMPT_WORKTREE", "0").strip().lower() in ("1", "on", "true", "yes")


def _git(cwd: Path, *args: str, timeout: int = 120) -> subprocess.CompletedProcess:
    try:
        return subprocess.run(["git", *IDENT, *args], cwd=str(cwd), capture_output=True, text=True, timeout=timeout)
    except Exception as exc:  # git missing / timeout
        return subprocess.CompletedProcess(args, 125, "", type(exc).__name__)


def _z(p: subprocess.CompletedProcess) -> List[str]:
    return [x for x in (p.stdout or "").split("\0") if x]


def live_root(path: Path) -> Path:
    """The live root for host state when `path` is an active scratch tree, else `path`."""
    key = str(Path(path).resolve())
    return Path(_ACTIVE.get(key, str(path)))


def gitdir(root: Path) -> Optional[Path]:
    p = _git(root, "rev-parse", "--git-common-dir")
    if p.returncode != 0:
        return None
    d = Path((p.stdout or "").strip())
    return d if d.is_absolute() else (Path(root) / d).resolve()


def base_dir() -> Path:
    return Path(os.getenv("ETHER_ATTEMPT_DIR") or (Path(tempfile.gettempdir()) / "ether_attempt"))


def tree_path(root: Path) -> Path:
    return base_dir() / hashlib.sha1(str(Path(root).resolve()).encode("utf-8")).hexdigest()[:10]


def _registered(root: Path) -> List[str]:
    out = []
    for ln in (_git(root, "worktree", "list", "--porcelain").stdout or "").splitlines():
        if ln.startswith("worktree "):
            out.append(str(Path(ln[9:].strip()).resolve()))
    return out


def _reset_tree(wt: Path, head: str) -> bool:
    a = _git(wt, "checkout", "-q", "--detach", "--force", head)
    b = _git(wt, "clean", "-fdq")
    return a.returncode == 0 and b.returncode == 0


def cleanup(root: Path) -> Dict[str, Any]:
    """Startup: prune, remove every stale scratch worktree, put ours back to HEAD."""
    root = Path(root)
    row: Dict[str, Any] = {"removed": [], "reset": False}
    if gitdir(root) is None:
        row["note"] = "no_git"
        return row
    _git(root, "worktree", "prune")
    base = base_dir().resolve()
    mine = str(tree_path(root).resolve())
    regs = _registered(root)
    for wt in regs:
        if Path(wt).parent == base and wt != mine:
            _git(root, "worktree", "remove", "--force", wt)
            row["removed"].append(wt)
    if mine in regs and Path(mine).is_dir():
        head = (_git(root, "rev-parse", "HEAD").stdout or "").strip()
        row["reset"] = _reset_tree(Path(mine), head)
    elif Path(mine).exists():
        shutil.rmtree(mine, ignore_errors=True)  # a dir git does not know: leftover of a killed add
        row["removed"].append(mine)
    _git(root, "worktree", "prune")
    return row


def _overlay(root: Path, wt: Path) -> int:
    """Copy the live tree's uncommitted tracked changes and untracked .py files into the scratch tree."""
    n = 0
    tracked = _z(_git(root, "diff", "--name-only", "-z", "HEAD"))
    untracked = [r for r in _z(_git(root, "ls-files", "--others", "--exclude-standard", "-z"))
                 if r.endswith(".py") and not r.startswith(("artifacts/", "memory/"))]
    for rel in dict.fromkeys(tracked + untracked):
        src, dst = Path(root) / rel, Path(wt) / rel
        try:
            if src.is_file():
                dst.parent.mkdir(parents=True, exist_ok=True)
                shutil.copy2(src, dst)
            elif dst.exists():
                dst.unlink()
            n += 1
        except OSError:
            continue
    return n


def prepare(root: Path) -> Optional[Path]:
    root = Path(root)
    if gitdir(root) is None:
        return None
    head = (_git(root, "rev-parse", "HEAD").stdout or "").strip()
    if not head:
        return None
    wt = tree_path(root)
    if str(wt.resolve()) not in _registered(root):
        if wt.exists():
            shutil.rmtree(wt, ignore_errors=True)
        _git(root, "worktree", "prune")
        wt.parent.mkdir(parents=True, exist_ok=True)
        if _git(root, "worktree", "add", "-q", "--detach", "--force", str(wt), head, timeout=600).returncode != 0:
            return None
    elif not _reset_tree(wt, head):
        return None
    _overlay(root, wt)
    return wt


@contextlib.contextmanager
def scratch(root: Path, trace: Optional[Dict[str, Any]] = None) -> Iterator[Path]:
    root = Path(root)
    if not enabled():
        yield root
        return
    wt = prepare(root)
    if wt is None:
        if trace is not None:
            trace["attempt_tree"] = "unavailable: in place"
        yield root
        return
    key = str(wt.resolve())
    _ACTIVE[key] = str(root)
    if trace is not None:
        trace["attempt_tree"] = "worktree"
    try:
        yield wt
    finally:
        _ACTIVE.pop(key, None)
        head = (_git(wt, "rev-parse", "HEAD").stdout or "").strip()
        if head:
            _reset_tree(wt, head)


def _sha_file(p: Path) -> str:
    try:
        return hashlib.sha1(p.read_bytes()).hexdigest()
    except OSError:
        return ""


def journal(root: Path) -> Dict[str, Any]:
    d = gitdir(root)
    try:
        data = json.loads((d / JOURNAL).read_text(encoding="utf-8")) if d else {}
        return data if isinstance(data, dict) else {}
    except (OSError, ValueError):
        return {}


def journal_add(root: Path, goal: str, rels: Iterable[str], commit: str = "") -> None:
    d = gitdir(root)
    if d is None:
        return
    data = journal(root)
    files = data.setdefault("files", {})
    for rel in rels:
        files[rel] = {"sha": _sha_file(Path(root) / rel), "goal": goal, "commit": commit,
                      "ts": datetime.now(timezone.utc).isoformat()}
    data["files"] = dict(list(files.items())[-200:])
    data["last"] = {"goal": goal, "files": list(rels), "commit": commit}
    tmp = d / (JOURNAL + ".tmp")
    tmp.write_text(json.dumps(data, indent=1) + "\n", encoding="utf-8")
    os.replace(tmp, d / JOURNAL)


def host_owned(root: Path, rel: str) -> bool:
    """True when the live file's content is exactly what the host last wrote there."""
    row = (journal(root).get("files") or {}).get(rel)
    return bool(row) and row.get("sha") == _sha_file(Path(root) / rel)


def promote(root: Path, wt: Path, rels: Iterable[str], goal: str) -> Dict[str, Any]:
    """Keep: copy the changed files into the live checkout, one host commit with only those paths."""
    root, wt = Path(root), Path(wt)
    rels = [r.replace("\\", "/") for r in rels]
    if wt.resolve() == root.resolve():
        journal_add(root, goal, rels)  # in-place attempt: the edit is already live (dirty, as before)
        return {"ok": True, "mode": "in_place"}
    for rel in rels:
        src, dst = wt / rel, root / rel
        if src.is_file():
            dst.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(src, dst)
        elif dst.exists():
            dst.unlink()
    row: Dict[str, Any] = {"ok": True, "mode": "worktree", "files": rels}
    add = _git(root, "add", "-A", "--", *rels)
    com = _git(root, "commit", "-q", "--no-verify", "-m", f"ether keep: {goal}", "--", *rels) if add.returncode == 0 else add
    if com.returncode == 0:
        row["commit"] = (_git(root, "rev-parse", "HEAD").stdout or "").strip()[:12]
    else:
        row.update({"commit": "", "commit_error": ((com.stderr or "") + (com.stdout or ""))[-160:]})
    journal_add(root, goal, rels, row.get("commit") or "")
    return row
