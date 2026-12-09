"""Publish 1650 artifacts to origin. Never silent. Never reset --hard."""
from __future__ import annotations
import json, os, shutil, subprocess
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Callable, Dict, List

ORIGIN_URL = "https://github.com/OxCryptobot/-ETHER.git"


def push_url(token: str) -> str:
    """Git does not read GH_TOKEN. Put it on the push URL only."""
    return f"https://x-access-token:{token}@github.com/OxCryptobot/-ETHER.git"


def redact(text: str, token: str) -> str:
    if not token:
        return text
    return text.replace(token, "***")


# Batch 9 (audit W17, W61): git was the telemetry bus, 5,452 commits in 24 h (origin, 2026-11-22).
# Origin now gets an explicit whitelist: what the Matrix read model and the owner need, nothing
# else. Every other artifact stays local. Stale exe_* entries (ETHER.exe is retired) are gone.
# ETHER_PUBLISH_PATHS=legacy restores the batch 8 list (minus exe_*) for one-off debugging.
TELEMETRY_PATHS = [
    "artifacts/app_alive.json",
    "artifacts/host_main.json",
    "artifacts/supervisor.json",
    "artifacts/git_push.json",
    "artifacts/sota.json",
    "artifacts/learning_summary.json",
    "artifacts/unison.json",
    "artifacts/env.json",
    "artifacts/edit_memory.json",
    "artifacts/pull_diverged.json",
]
# Batch 11: artifacts/self_drive.json and artifacts/autopilot.json stay local (whitelist budget, batch 9
# W17); their per-pass summary rides in host_main.json ("self_drive", "autopilot"), which is published.
LEGACY_PATHS = TELEMETRY_PATHS + [
    "artifacts/host_attach.json",
    "artifacts/ollama_probe.json",
    "artifacts/self_heal.json",
    "artifacts/runner_watch.json",
    "artifacts/keepalive_error.json",
    "artifacts/live_generate_probe.json",
    "artifacts/live_edit_tx.json",
    "artifacts/agent.json",
    "artifacts/runtime.json",
    "artifacts/env_history.json",
    "artifacts/growth.json",
    "artifacts/scale.json",
    "artifacts/honest_history.json",
    "artifacts/gem_check.json",
    "artifacts/curriculum.json",
    "artifacts/agent_bench.json",
    "artifacts/repo_fail.json",
    "artifacts/goal_index.json",
    "artifacts/refactor_done.json",
]
PATHS = LEGACY_PATHS if os.environ.get("ETHER_PUBLISH_PATHS") == "legacy" else TELEMETRY_PATHS

Runner = Callable[[List[str]], subprocess.CompletedProcess]


def _git() -> str:
    for p in (r"C:\Program Files\Git\cmd\git.exe", r"C:\Program Files (x86)\Git\cmd\git.exe"):
        if Path(p).is_file():
            return p
    return "git"

def _gh() -> str | None:
    which = shutil.which("gh")
    if which:
        return which
    for p in (r"C:\Program Files\GitHub CLI\gh.exe", r"C:\Program Files (x86)\GitHub CLI\gh.exe"):
        if Path(p).is_file():
            return p
    return None


def journal_only() -> bool:
    return os.environ.get("ETHER_PUBLISH_JOURNAL_ONLY", "1") != "0"


def code_allowed(root: Path, rel: str) -> bool:
    """Batch 16: a code path goes to origin only when its live content is exactly what a gated keep wrote
    (the batch 13 keep journal, .git/ether_host_journal.json: path -> content sha). d0ce13e38e published an
    unkept, half-applied edit of core/loop/handlers/verify.py because sota.json "files" listed the path and the
    live file was copied as it was."""
    if rel.startswith("artifacts/") or not journal_only():
        return True
    try:
        from core.agent.attempt_tree import host_owned

        return host_owned(Path(root), rel)
    except Exception:
        return False


def existing_paths(root: Path, refused: List[str] | None = None) -> List[str]:
    paths = _candidate_paths(root)
    out = []
    for rel in paths:
        if code_allowed(root, rel):
            out.append(rel)
        elif refused is not None:
            refused.append(rel)
    return out


def refused_changed(refused: List[str], run: Runner, git: str = "git") -> List[str]:
    """The refused code paths that are modified or untracked in the work tree (git status). On a git error every
    refused path is kept, so a real leak is never hidden."""
    if not refused:
        return []
    try:
        proc = run([git, "status", "--porcelain", "--untracked-files=all", "--", *refused])
    except Exception:
        return list(refused)
    if getattr(proc, "returncode", 1) != 0:
        return list(refused)
    out = proc.stdout.decode("utf-8", "replace") if isinstance(proc.stdout, bytes) else str(proc.stdout or "")
    dirty = {ln[3:].strip().strip('"') for ln in out.splitlines() if len(ln) > 3}
    return [rel for rel in refused if rel in dirty]


def _candidate_paths(root: Path) -> List[str]:
    paths = [rel for rel in PATHS if (Path(root) / rel).exists()]
    for name in ("runtime.json", "sota.json"):
        path = Path(root) / "artifacts" / name
        if not path.is_file():
            continue
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
        except Exception:
            continue
        last = data.get("last") if isinstance(data, dict) else {}
        kept = last.get("file") if isinstance(last, dict) and last.get("kept") else ""
        if kept and (Path(root) / kept).is_file() and kept not in paths:
            paths.append(kept)
        for rel in data.get("files") or []:
            if isinstance(rel, str) and (Path(root) / rel).is_file() and rel not in paths:
                paths.append(rel)
        budget = "core/kernel/context_budget.py"
        if (Path(root) / budget).is_file() and budget not in paths:
            paths.append(budget)
    return paths


def hard_reset_allowed(*, local_ahead: int, dirty: bool) -> bool:
    """A writer that is ahead or dirty must not be discarded."""
    return int(local_ahead) <= 0 and not dirty


def _int_stdout(proc: subprocess.CompletedProcess) -> int:
    try:
        return int((proc.stdout or "0").strip() or "0")
    except (TypeError, ValueError):
        return 0


def clear_queue_conflicts(git: str, runner: Runner) -> List[str]:
    """Unmerged job files must not freeze the writer. Source files stay untouched."""
    runner([git, "merge", "--abort"])
    runner([git, "rebase", "--abort"])
    unmerged = runner([git, "diff", "--name-only", "--diff-filter=U"])
    names = [n.strip().replace("\\", "/") for n in (unmerged.stdout or "").splitlines() if n.strip()]
    if any(not n.startswith("artifacts/jobs/") for n in names):
        return names
    for name in names:
        ours = runner([git, "checkout", "--ours", "--", name])
        if ours.returncode != 0:
            runner([git, "rm", "-f", "--", name])
        else:
            runner([git, "add", "--", name])
    return []


def sync_writer(root: Path, git: str, runner: Runner) -> Dict[str, Any]:
    """Fetch and rebase onto origin/main. Never reset --hard."""
    del root
    row: Dict[str, Any] = {"ok": False, "hard_reset": False}
    blocked = clear_queue_conflicts(git, runner)
    if blocked:
        row["note"] = "unmerged_source"
        row["unmerged"] = blocked
        return row
    runner([git, "fetch", "origin"])
    ahead = _int_stdout(runner([git, "rev-list", "--count", "origin/main..HEAD"]))
    dirty = bool((runner([git, "status", "--porcelain"]).stdout or "").strip())
    row["ahead"] = ahead
    row["dirty"] = dirty
    stashed = False
    if dirty:
        stash = runner([git, "stash", "push", "-u", "-m", "ether-writer"])
        stashed = stash.returncode == 0
        if not stashed:
            row["note"] = "stash_failed"
            return row
    # No reset_far: a hard reset of a tree >100 ahead discarded kept edits. Rebase only.
    if ahead:
        rebase = runner([git, "rebase", "origin/main"])
        if rebase.returncode != 0:
            runner([git, "rebase", "--abort"])
            if stashed:
                runner([git, "stash", "pop"])
            row["note"] = "rebase_abort"
            return row
        note = "rebase"
    else:
        pull = runner([git, "pull", "--ff-only", "origin", "main"])
        if pull.returncode != 0:
            rebase = runner([git, "rebase", "origin/main"])
            if rebase.returncode != 0:
                runner([git, "rebase", "--abort"])
                if stashed:
                    runner([git, "stash", "pop"])
                row["note"] = "rebase_abort"
                return row
            note = "rebase"
        else:
            note = "ff"
    if stashed:
        pop = runner([git, "stash", "pop"])
        if pop.returncode != 0:
            row["note"] = "stash_pop_conflict"
            return row
        note = "stash_" + note
    row["ok"] = True
    row["note"] = note
    return row


def _blob(runner: Runner, git: str, ref: str, rel: str) -> str:
    proc = runner([git, "rev-parse", "--verify", "--quiet", f"{ref}:{rel}"])
    return (proc.stdout or "").strip() if proc.returncode == 0 else ""


def code_paths_upstream_changed(git: str, runner: Runner, paths: List[str]) -> List[str]:
    """Non-artifact paths origin/main changed since this tree forked from it.

    The worktree publish copies whole files. For those paths that would silently
    revert the upstream change, so they are left for the next rebase instead.
    """
    base = runner([git, "merge-base", "HEAD", "origin/main"])
    mb = (base.stdout or "").strip() if base.returncode == 0 else ""
    out: List[str] = []
    for rel in paths:
        if rel.startswith("artifacts/"):
            continue
        upstream = _blob(runner, git, "origin/main", rel)
        if not upstream:
            continue
        if not mb or _blob(runner, git, mb, rel) != upstream:
            out.append(rel)
    return out


def publish_worktree(root: Path, git: str, runner: Runner, message: str, token: str) -> Dict[str, Any]:
    """Commit the heartbeat files onto origin/main from a clean tree. Never reset --hard."""
    import shutil
    import tempfile

    row: Dict[str, Any] = {"ok": False, "hard_reset": False, "note": "worktree"}
    paths = existing_paths(root)
    if not paths:
        row["note"] = "nothing_to_add"
        return row
    fetched = runner([git, "fetch", "origin"])
    if fetched.returncode != 0:
        row["note"] = "fetch_failed"
        return row
    wt = Path(tempfile.mkdtemp(prefix="ether_pub_"))
    added = runner([git, "worktree", "add", "--detach", str(wt), "origin/main"])
    if added.returncode != 0:
        shutil.rmtree(wt, ignore_errors=True)
        row["note"] = "worktree_failed"
        return row
    try:
        skipped = code_paths_upstream_changed(git, runner, paths)
        if skipped:
            # Copying a whole local file over a newer origin/main version reverted
            # real fixes (heartbeat_plan 2026-11-07, edit_tx 11-04, argv_allow 11-04).
            row["skipped_code"] = skipped
            paths = [rel for rel in paths if rel not in skipped]
        for rel in paths:
            src = root / rel
            dest = wt / rel
            dest.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(src, dest)
        def wtgit(args: List[str]) -> subprocess.CompletedProcess:
            return runner([git, "-C", str(wt), *args])
        wtgit(["add", "-f", "--", *paths])
        quiet = wtgit(["diff", "--cached", "--quiet"])
        if quiet.returncode == 0:
            row.update({"ok": True, "note": "no_change"})
            return row
        commit = wtgit(["-c", "user.email=ether@local", "-c", "user.name=ether-exe", "commit", "-m", message])
        if commit.returncode != 0:
            row["note"] = "commit_failed"
            return row
        url = push_url(token) if token else "origin"
        pushed = runner([git, "-C", str(wt), "push", url, "HEAD:main"])
        row["push_rc"] = pushed.returncode
        row["stderr"] = redact(((pushed.stderr or "") + (pushed.stdout or ""))[-300:], token)
        row["ok"] = pushed.returncode == 0
        if row["ok"]:
            row["note"] = "worktree_push"
    finally:
        runner([git, "worktree", "remove", "--force", str(wt)])
        shutil.rmtree(wt, ignore_errors=True)
    return row


def quiet_env(base: Dict[str, str] | None = None) -> Dict[str, str]:
    env = dict(base or os.environ)
    env["GIT_TERMINAL_PROMPT"] = "0"
    env["GCM_INTERACTIVE"] = "Never"
    return env


def silence_git(root: Path) -> None:
    """Never open Git Credential Manager. Applies to every later git, not just this process."""
    if os.name != "nt":
        return
    git = _git()
    env = quiet_env()
    flags = 0x08000000
    for args in (
        ["config", "--global", "credential.interactive", "never"],
        ["config", "--global", "credential.modalPrompt", "false"],
    ):
        try:
            subprocess.run([git, *args], cwd=str(root), env=env, capture_output=True, text=True, timeout=20, creationflags=flags)
        except Exception:
            return


def remote_argv(argv: List[str], token: str) -> List[str]:
    """Fetch and push with the gh token. Never ask Credential Manager."""
    if not token or len(argv) < 3:
        return list(argv)
    cmd = argv[1]
    if cmd not in {"fetch", "pull", "push"} or "origin" not in argv[2:]:
        return list(argv)
    url = push_url(token)
    if cmd == "fetch":
        return [argv[0], "fetch", url, "+main:refs/remotes/origin/main"]
    if cmd == "push":
        return [argv[0], "push", url, "HEAD:main"]
    out: List[str] = []
    for part in argv:
        out.append(url if part == "origin" else part)
    return out


def _token(run: Callable[..., subprocess.CompletedProcess]) -> str:
    gh = _gh()
    if not gh:
        return ""
    tok = run([gh, "auth", "token"])
    return (tok.stdout or "").strip()


NET_TIMEOUT_S = int(os.environ.get("ETHER_GIT_NET_TIMEOUT_S", "120"))


def make_runner(root: Path) -> tuple:
    """Quiet git runner. Network remotes use the gh token when one exists."""
    git = _git()
    env = quiet_env()
    flags = 0x08000000 if os.name == "nt" else 0

    def run(argv: List[str], extra_env: Dict[str, str] | None = None) -> subprocess.CompletedProcess:
        use_env = dict(env)
        if extra_env:
            use_env.update(extra_env)
        net = len(argv) > 1 and argv[1] in ("push", "fetch", "pull")
        kw: Dict[str, Any] = {
            "cwd": str(root),
            "timeout": NET_TIMEOUT_S if net else 20,
            "capture_output": True,
            "text": True,
            "env": use_env,
        }
        if flags:
            kw["creationflags"] = flags | 0x00000200
            si = subprocess.STARTUPINFO()
            si.dwFlags |= subprocess.STARTF_USESHOWWINDOW
            si.wShowWindow = 0
            kw["startupinfo"] = si
            kw["stdin"] = subprocess.DEVNULL
        try:
            return subprocess.run(argv, **kw)
        except subprocess.TimeoutExpired:
            # batch 11: a slow network is a failed step (rc 124), not an exception that skips the fallbacks
            return subprocess.CompletedProcess(argv, 124, "", "timeout after %ss" % kw["timeout"])

    token = _token(run)

    def authed(argv: List[str]) -> subprocess.CompletedProcess:
        return run(remote_argv(argv, token))

    return git, authed, token


def publish_plan(ahead: int) -> str:
    """A diverged local branch is not rebased. Artifacts go out from origin/main."""
    return "worktree" if ahead > 0 else "local"


def publish(root: Path, *, message: str = "1650 exe pulse") -> Dict[str, Any]:
    root = Path(root)
    art = root / "artifacts"
    art.mkdir(parents=True, exist_ok=True)
    row: Dict[str, Any] = {"ts": datetime.now(timezone.utc).isoformat(), "os": os.name, "ok": False}
    if os.name != "nt" or "Otcde" not in str(root):
        row["note"] = "observe_only"
        (art / "git_push.json").write_text(json.dumps(row, indent=2) + "\n", encoding="utf-8")
        return row
    silence_git(root)
    git, run, token = make_runner(root)
    try:
        refused: List[str] = []
        paths = existing_paths(root, refused)
        if refused:
            # batch 16: not in the keep journal, never published. Batch 17: only the refused paths that really
            # differ from HEAD are reported (sota.json "files" lists 20 untouched files every pass).
            changed = refused_changed(refused, run, git)
            row["refused_code"] = changed[:20]
            row["refused_unchanged"] = len(refused) - len(changed)
        if not paths:
            row["note"] = "nothing_to_add"
            (art / "git_push.json").write_text(json.dumps(row, indent=2) + "\n", encoding="utf-8")
            return row
        prev = _last_push(art)
        code = [p for p in paths if not p.startswith("artifacts/")]
        urgent = bool(publishable_code(root, git, run, code))
        row["urgent"] = urgent
        if in_backoff(art, urgent=urgent):
            row.update({"ok": True, "note": "backoff", "last_push_ts": prev})
            _backoff_mark(art, row)
            (art / "git_push.json").write_text(json.dumps(row, indent=2) + "\n", encoding="utf-8")
            return row
        if throttled(prev, urgent=urgent):
            # Heartbeat-only commits at most every ETHER_PUBLISH_MIN_S; a kept edit goes out now.
            row.update({"ok": True, "note": "throttled", "last_push_ts": prev})
            _backoff_mark(art, row)
            (art / "git_push.json").write_text(json.dumps(row, indent=2) + "\n", encoding="utf-8")
            return row
        run([git, "fetch", "origin", "main"])
        ahead = _int_stdout(run([git, "rev-list", "--count", "origin/main..HEAD"]))
        row["ahead"] = ahead
        try:
            from scripts.host_pin import pinned
            pin_on = pinned(root)
        except Exception:
            pin_on = False
        if pin_on:
            row["pinned"] = True  # rolled back locally: publish from origin/main, never rebase onto bad
        if pin_on or publish_plan(ahead) == "worktree":
            via = publish_worktree(root, git, run, message, token)
            row["worktree"] = via
            row["push_rc"] = via.get("push_rc", 0 if via.get("ok") else 1)
            row["ok"] = bool(via.get("ok"))
            row["note"] = via.get("note") or "worktree"
            if via.get("stderr"):
                row["stderr"] = via["stderr"]
        else:
            run([git, "update-index", "--no-skip-worktree", "--no-assume-unchanged", "--", *paths])
            added = run([git, "add", "-f", "--", *paths])
            row["add_rc"] = added.returncode
            diff = run([git, "diff", "--cached", "--quiet", "--", *paths])
            if diff.returncode == 0 and ahead == 0:
                row.update({"ok": True, "note": "no_change"})
            else:
                if diff.returncode != 0:
                    commit = run([git, "-c", "user.email=ether@local", "-c", "user.name=ether-exe", "commit", "-m", message,
                                  "--", *paths])  # batch 16: only the listed paths, never other staged files
                    row["commit_rc"] = commit.returncode
                synced = sync_writer(root, git, run)
                row["sync"] = synced
                pushed = run([git, "push", "origin", "main"])
                row["via"] = "gh_token_url" if token else "origin"
                row.update({"push_rc": pushed.returncode, "stderr": redact(((pushed.stderr or "") + (pushed.stdout or "") + (commit.stderr if diff.returncode != 0 else ""))[-300:], token)})
                if pushed.returncode == 0:
                    row["ok"] = True
                else:
                    synced = sync_writer(root, git, run)
                    row["sync_retry"] = synced
                    retry = run([git, "push", "origin", "main"])
                    row["push_rc"] = retry.returncode
                    row["ok"] = retry.returncode == 0
                    row["stderr"] = redact(((retry.stderr or "") + (retry.stdout or ""))[-300:], token)
                    if not row["ok"]:
                        via = publish_worktree(root, git, run, message, token)
                        row["worktree"] = via
                        row["ok"] = bool(via.get("ok"))
                        if via.get("stderr"):
                            row["stderr"] = via["stderr"]
    except Exception as exc:
        row["error"] = type(exc).__name__
    if row.get("ok") and row.get("push_rc") == 0:
        row["last_push_ts"] = row["ts"]
    elif "last_push_ts" not in row:
        row["last_push_ts"] = _last_push(art)
    _backoff_mark(art, row)
    (art / "git_push.json").write_text(json.dumps(row, indent=2) + "\n", encoding="utf-8")
    return row


PUSH_BACKOFF_S = float(os.environ.get("ETHER_PUSH_BACKOFF_S", "120"))
PUSH_BACKOFF_MAX_S = float(os.environ.get("ETHER_PUSH_BACKOFF_MAX_S", "3600"))


def _backoff_mark(art: Path, row: Dict[str, Any]) -> None:
    """Batch 11: a failed push never blocks the pass; artifacts stay local and the next push waits
    PUSH_BACKOFF_S x 2^(streak-1) (capped). A kept code edit (urgent) ignores the wait."""
    if row.get("note") in ("throttled", "backoff", "no_change", "observe_only", "nothing_to_add"):
        if row.get("note") == "no_change":
            row["fail_streak"] = 0
        else:
            prev = _read_push(art)
            for k in ("fail_streak", "retry_after_ts"):
                if prev.get(k) is not None and k not in row:
                    row[k] = prev[k]
        return
    if row.get("ok"):
        row["fail_streak"] = 0
        return
    streak = int(_read_push(art).get("fail_streak") or 0) + 1
    wait = min(PUSH_BACKOFF_MAX_S, PUSH_BACKOFF_S * 2 ** (streak - 1))
    row["fail_streak"] = streak
    row["retry_after_ts"] = datetime.fromtimestamp(datetime.now(timezone.utc).timestamp() + wait,
                                                   timezone.utc).isoformat()


def _read_push(art: Path) -> Dict[str, Any]:
    try:
        data = json.loads((art / "git_push.json").read_text(encoding="utf-8"))
        return data if isinstance(data, dict) else {}
    except Exception:
        return {}


def in_backoff(art: Path, *, urgent: bool, now: datetime | None = None) -> bool:
    if urgent:
        return False
    prev = _read_push(art)
    if not int(prev.get("fail_streak") or 0) or not prev.get("retry_after_ts"):
        return False
    try:
        until = datetime.fromisoformat(str(prev["retry_after_ts"]))
    except ValueError:
        return False
    return (now or datetime.now(timezone.utc)) < until


# Batch 9: heartbeat-only commits at most every 30 min (was 5 min): <= 48 a day. A kept code
# edit is still urgent and goes out at once.
PUBLISH_MIN_S = float(os.environ.get("ETHER_PUBLISH_MIN_S", "1800"))


def publishable_code(root: Path, git: str, runner: Runner, code: List[str]) -> List[str]:
    """Code paths a publish would really change on origin (batch 5).

    Batch 2 bypassed the throttle whenever `git status` showed any listed code path
    dirty. A kept file that stays dirty locally (worktree publish, or upstream changed
    it so the copy is skipped) made *every* tick urgent: heartbeat commits every pass
    again. Urgent now means: the local file differs from origin/main's blob and
    origin/main has not changed that path since the merge base (so the copy is allowed)."""
    if not code:
        return []
    dirty = (runner([git, "status", "--porcelain", "--", *code]).stdout or "").strip()
    if not dirty:
        return []
    out = []
    skip = set(code_paths_upstream_changed(git, runner, code))
    for rel in code:
        if rel in skip or not (Path(root) / rel).is_file():
            continue
        local = runner([git, "hash-object", "--", rel])
        mine = (local.stdout or "").strip() if local.returncode == 0 else ""
        if mine and mine != _blob(runner, git, "origin/main", rel):
            out.append(rel)
    return out


def _last_push(art: Path) -> str:
    try:
        data = json.loads((art / "git_push.json").read_text(encoding="utf-8"))
    except Exception:
        return ""
    return str(data.get("last_push_ts") or (data.get("ts") if data.get("push_rc") == 0 else "") or "")


def throttled(last_push_ts: str, *, urgent: bool, now: datetime | None = None,
              min_s: float | None = None) -> bool:
    """True when a heartbeat-only publish should wait (batch artifact commits)."""
    if urgent or not last_push_ts:
        return False
    try:
        last = datetime.fromisoformat(last_push_ts)
    except ValueError:
        return False
    gap = ((now or datetime.now(timezone.utc)) - last).total_seconds()
    return 0 <= gap < (PUBLISH_MIN_S if min_s is None else min_s)
