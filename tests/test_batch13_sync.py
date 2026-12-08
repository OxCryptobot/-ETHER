"""Batch 13 (b)(c): the supervisor's pull reconciles a diverged, dirty 1650 clone by itself (no reset,
nothing lost), pushes local-only commits, and a canary reverts a pull that regresses (revert commit + pin)."""
from __future__ import annotations

import json
import os
import subprocess
from pathlib import Path

import pytest

from core.agent import attempt_tree
from scripts import host_pin, pull_canary, pull_recover
from scripts import host_supervisor as hs

GIT = "git"
ENV = {**os.environ, "GIT_AUTHOR_NAME": "t", "GIT_AUTHOR_EMAIL": "t@t", "GIT_COMMITTER_NAME": "t",
       "GIT_COMMITTER_EMAIL": "t@t", "GIT_TERMINAL_PROMPT": "0"}


def _g(cwd: Path, *args: str, ok: bool = True) -> str:
    p = subprocess.run([GIT, *args], cwd=str(cwd), capture_output=True, text=True, env=ENV)
    if ok:
        assert p.returncode == 0, (args, p.stderr)
    return p.stdout.strip()


def _w(root: Path, rel: str, text: str) -> None:
    p = root / rel
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(text, encoding="utf-8")


def _runner(base: Path):
    def run(argv):
        return subprocess.run([argv[0], "-C", str(base), *argv[1:]], capture_output=True, text=True, env=ENV)
    return run


TEST_C = "from core.a import A\n\n\ndef test_a():\n    assert A == 1\n"


@pytest.fixture
def clones(tmp_path, monkeypatch):
    origin = tmp_path / "origin.git"
    _g(tmp_path, "init", "-q", "--bare", "-b", "main", str(origin))
    seed = tmp_path / "seed"
    _g(tmp_path, "clone", "-q", str(origin), str(seed))
    _g(seed, "checkout", "-q", "-b", "main")
    for rel, text in {"core/__init__.py": "", "core/a.py": "A = 1\n", "core/kept.py": "K = 1\n",
                      "scripts/__init__.py": "", "scripts/ether_app.py": "APP = 1\n",
                      "artifacts/host_main.json": '{"v": 0}\n', "tests/test_c.py": TEST_C,
                      ".gitignore": "artifacts/recovered/\nartifacts/chat/\n__pycache__/\n"}.items():
        _w(seed, rel, text)
    _g(seed, "add", "-A")
    _g(seed, "commit", "-q", "-m", "seed")
    _g(seed, "push", "-q", "origin", "main")
    host = tmp_path / "host"
    _g(tmp_path, "clone", "-q", str(origin), str(host))
    for k, v in (("user.email", "t@t"), ("user.name", "t")):
        _g(host, "config", k, v)
    monkeypatch.setattr("scripts.host_main._git", lambda: GIT)
    monkeypatch.setenv("ETHER_GATE_SANDBOX_DIR", str(tmp_path / "gate"))
    monkeypatch.setenv("ETHER_GATE_JAIL", "off")
    monkeypatch.setenv("ETHER_CANARY_TESTS", "tests/test_c.py")
    return origin, seed, host


def _origin_moves(seed: Path, files, msg="origin moves"):
    for rel, text in files.items():
        _w(seed, rel, text)
    _g(seed, "add", "-A")
    _g(seed, "commit", "-q", "-m", msg)
    _g(seed, "push", "-q", "origin", "main")


def _sync(host, smoke_ok=True, tests=None):
    kw = {"smoke": lambda b: {"ok": smoke_ok, "error": None if smoke_ok else "ImportError core.a"},
          "push": _runner(host)}
    if tests is not None:
        kw["tests"] = tests
    return hs.git_sync(host, **kw)


def _no_reset(host: Path) -> None:
    # `git merge --abort` logs "reset: moving to HEAD" (it drops the half merge, HEAD does not move)
    lines = [ln for ln in _g(host, "reflog", "--all").splitlines() if "reset: moving to HEAD" not in ln]
    assert not [ln for ln in lines if "reset:" in ln]


def _sup(host, pull):
    return hs.Supervisor(host, pull=pull, run=lambda b: {"ok": True}, ollama=lambda: {"ok": True},
                         changed=lambda *a: False, sleep=lambda s: None, max_cycles=1, work=lambda b: True,
                         diverge=lambda b: {})


def test_diverged_dirty_1650_clone_pulls_clean_and_loses_nothing(clones):
    origin, seed, host = clones
    # local merge commits (the owner's ca7d6d4f43-style merges) carrying an ether_app.py change
    _g(host, "checkout", "-q", "-b", "side")
    _w(host, "scripts/ether_app.py", "APP = 2  # local, committed\n")
    _g(host, "commit", "-q", "-am", "local ether_app change")
    _g(host, "checkout", "-q", "main")
    _w(host, "core/local.py", "L = 1\n")
    _g(host, "add", "-A")
    _g(host, "commit", "-q", "-m", "local code")
    _g(host, "merge", "-q", "--no-ff", "--no-edit", "side")
    local_merge = _g(host, "rev-parse", "HEAD")
    _w(host, "artifacts/host_main.json", '{"v": "attach"}\n')
    _g(host, "commit", "-q", "-am", "1650 app attach")
    # origin moves: new code + the same artifact (conflict -> theirs)
    _origin_moves(seed, {"core/b.py": "B = 1\n", "artifacts/host_main.json": '{"v": "origin"}\n'})
    # dirty host files + an unknown human edit
    _w(host, "artifacts/host_main.json", '{"v": "newest"}\n')
    _w(host, "artifacts/chat/outbox/m1.json", '{"msg": "pending"}\n')
    _w(host, "core/kept.py", "K = 2  # host keep, not committed yet\n")
    attempt_tree.journal_add(host, "fix_test_k", ["core/kept.py"])
    _w(host, "scripts/ether_app.py", "APP = 3  # human edit, uncommitted\n")

    row = _sync(host)
    assert row["ok"] is True, row
    assert row["note"] == "merged_artifacts_theirs" and row["pushed"] is True
    head = _g(host, "rev-parse", "HEAD")
    assert _g(origin, "rev-parse", "main") == head  # local-only commits published
    assert _g(host, "merge-base", "--is-ancestor", local_merge, "origin/main") == ""
    assert _g(host, "show", "origin/main:scripts/ether_app.py") == "APP = 2  # local, committed"
    assert (host / "core/b.py").read_text() == "B = 1\n" and (host / "core/local.py").is_file()
    # the human edit is quarantined in a named stash, not lost
    assert row["quarantined"] == ["scripts/ether_app.py"]
    assert "ether-quarantine" in _g(host, "stash", "list")
    assert "APP = 3  # human edit, uncommitted" in _g(host, "stash", "show", "-p", "stash@{0}")
    # host-owned files: archived as a patch, the host keep re-applied, the newest artifacts back
    patch = (host / row["patch"]).read_text()
    assert "K = 2" in patch and '"newest"' in patch
    assert row["host_reapplied"] is True and (host / "core/kept.py").read_text().startswith("K = 2")
    assert (host / "artifacts/host_main.json").read_text() == '{"v": "newest"}\n'
    assert (host / "artifacts/chat/outbox/m1.json").read_text() == '{"msg": "pending"}\n'
    assert not (host / ".git" / "MERGE_HEAD").exists()
    _no_reset(host)
    assert json.loads((host / "artifacts/recovered/last_sync.json").read_text())["quarantined"] == ["scripts/ether_app.py"]
    st = _sup(host, lambda b: dict(row))
    st.once()
    state = st.write_state("running")
    assert state["quarantined"] == ["scripts/ether_app.py"] and state["sync"]["stash"].startswith("ether-quarantine")


def test_code_conflict_aborts_and_is_reported(clones):
    _, seed, host = clones
    _w(host, "core/a.py", "A = 'host'\n")
    _g(host, "commit", "-q", "-am", "host code")
    _origin_moves(seed, {"core/a.py": "A = 'origin'\n"})
    before = _g(host, "rev-parse", "HEAD")
    row = _sync(host)
    assert row["ok"] is False and row["note"] == "code_conflict" and row["conflicts"] == ["core/a.py"]
    assert _g(host, "rev-parse", "HEAD") == before and not (host / ".git" / "MERGE_HEAD").exists()
    assert _g(host, "status", "--porcelain", "--untracked-files=no") == ""
    _no_reset(host)


def test_half_finished_merge_is_aborted_first_and_untracked_blockers_are_archived(clones):
    _, seed, host = clones
    _g(host, "checkout", "-q", "-b", "x")
    _w(host, "core/a.py", "A = 'x'\n")
    _g(host, "commit", "-q", "-am", "x")
    _g(host, "checkout", "-q", "main")
    _w(host, "core/a.py", "A = 'main'\n")
    _g(host, "commit", "-q", "-am", "main")
    _g(host, "merge", "x", ok=False)  # killed mid-merge: conflict markers + MERGE_HEAD
    assert (host / ".git" / "MERGE_HEAD").exists()
    _w(host, "core/new.py", "untracked = 1\n")
    _origin_moves(seed, {"core/new.py": "N = 1\n"})
    row = _sync(host)
    assert row["aborted"] == ["MERGE_HEAD"] and row["ok"] is True, row
    assert row["untracked_moved"] == ["core/new.py"]
    assert (host / "core/new.py").read_text() == "N = 1\n"
    assert list((host / "artifacts/recovered").glob("*-untracked/core/new.py"))[0].read_text() == "untracked = 1\n"


def test_plain_fast_forward_resets_pull_failures(clones):
    _, seed, host = clones
    _origin_moves(seed, {"artifacts/host_main.json": '{"v": 9}\n'})
    sup = _sup(host, lambda b: _sync(b))
    sup.pull_failures = 4
    row = sup.once()
    assert row["pull"]["note"] == "fast_forward" and sup.pull_failures == 0
    st = sup.write_state("running")
    assert st["sync"]["note"] == "fast_forward" and st["quarantined"] == []


def test_canary_reverts_a_regressing_pull_pins_and_retries_when_origin_moves(clones):
    origin, seed, host = clones
    _origin_moves(seed, {"core/a.py": "A = 2\n"}, "breaks test_c")
    row = _sync(host)
    c = row["canary"]
    assert c["new_failing"] == ["tests/test_c.py::test_a"] and row["rollback"]["ok"] is True, row
    assert (host / "core/a.py").read_text() == "A = 1\n"
    assert _g(host, "log", "--format=%s", "-1").startswith("canary: revert pulled range")
    bad = _g(host, "rev-parse", "origin/main")
    assert host_pin.pin(host)["bad"] == bad and row["pinned"] == bad
    assert _g(origin, "rev-parse", "main") == bad  # the revert is not pushed
    _no_reset(host)
    again = _sync(host)  # origin has not moved: pinned, nothing merged or pushed
    assert again["note"] == "pinned" and again["moved"] is False
    sup = _sup(host, lambda b: dict(row))
    sup.once()
    st = sup.write_state("running")
    assert st["sync"]["rollback"]["ok"] is True and st["sync"]["pinned"] == bad
    # origin fixes it: unrevert (new commit), merge, canary passes, pin cleared
    _origin_moves(seed, {"core/a.py": "A = 1\n", "core/b.py": "B = 1\n"}, "fix")
    third = _sync(host)
    assert third["unrevert"]["ok"] is True and third["ok"] is True, third
    assert third["canary"]["ok"] is True and not host_pin.pinned(host)
    assert (host / "core/a.py").read_text() == "A = 1\n" and (host / "core/b.py").is_file()
    assert third["pushed"] is True and _g(origin, "rev-parse", "main") == _g(host, "rev-parse", "HEAD")
    _no_reset(host)


def test_smoke_failure_rolls_back_and_baseline_is_cached(clones):
    _, seed, host = clones
    calls = []

    def tests(base):
        calls.append(1)
        return {"ok": True, "failing": [], "n": 1}

    _origin_moves(seed, {"core/b.py": "B = 1\n"})
    row = _sync(host, smoke_ok=False, tests=tests)
    assert row["canary"]["smoke_ok"] is False and row["rollback"]["ok"] is True
    assert not (host / "core/b.py").exists()
    assert pull_canary.baseline(host, _runner(host), GIT, row["before"], tests)["cached"] is True
    assert len(calls) == 2  # pre-pull baseline + post-pull run


def test_reconcile_is_off_by_default_and_never_resets(clones, monkeypatch):
    _, seed, host = clones
    monkeypatch.delenv("ETHER_PULL_RECONCILE", raising=False)
    _origin_moves(seed, {"core/b.py": "B = 1\n"})
    assert hs.git_pull(host).get("mode") != "reconcile"
    monkeypatch.setenv("ETHER_PULL_RECONCILE", "1")
    monkeypatch.setattr(hs, "git_sync", lambda b: {"mode": "reconcile", "ok": True})
    assert hs.git_pull(host)["mode"] == "reconcile"
    src = Path(pull_recover.__file__).read_text()
    body = src[src.index("def reconcile("):]
    assert '"reset"' not in body and "reset --" not in body
    assert '"reset"' not in Path(pull_canary.__file__).read_text()
