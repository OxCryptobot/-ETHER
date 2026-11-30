"""Batch 11: the host drives itself (queue refill, pull recovery, committed defaults, swarm autopilot,
publish backoff). Evidence: 2026-11-24..27 the 1650 sat idle 50+ h ('goal queue empty' with 95 open
goals, ETHER_GOAL_LIVE_ONLY=1 leaked from the user env), pull_diverged.json streak 257 on one
artifact-only local commit, and every fix needed a hand-run script."""
from __future__ import annotations

import json
import os
import shutil
import subprocess
import time
from pathlib import Path

import pytest

GIT = shutil.which("git")
pytestmark = pytest.mark.skipif(GIT is None, reason="git not installed")

KEYS = ("ETHER_GOAL_LIVE_ONLY", "ETHER_PLANTED_GOALS", "ETHER_GOAL_SCOUTS", "ETHER_SWARM", "ETHER_EXPLICIT_KEYS",
        "ETHER_SELF_DRIVE", "ETHER_DRY_STREAK", "ETHER_GOAL_RETRY_S", "ETHER_GOAL_MAX_ROUNDS", "ETHER_AUTOPILOT",
        "ETHER_SELF_DRIVE_RESPECT_LIVE_ONLY", "ETHER_SUPERVISOR", "ETHER_GOAL_SCAN", "ETHER_SCOUT_MIN_SELECTABLE")


@pytest.fixture(autouse=True)
def _env(monkeypatch):
    for k in KEYS:
        monkeypatch.delenv(k, raising=False)
    yield
    for k in KEYS:
        os.environ.pop(k, None)


# ------------------------------------------------------------------ committed defaults

def _defaults(root: Path, d: dict) -> None:
    (root / "config").mkdir(parents=True, exist_ok=True)
    (root / "config" / "host_defaults.json").write_text(json.dumps({"defaults": d}), encoding="utf-8")


def test_defaults_fill_missing_and_env_wins(tmp_path):
    from scripts import host_config

    _defaults(tmp_path, {"ETHER_PLANTED_GOALS": "1", "ETHER_GOAL_LIVE_ONLY": "0", "ETHER_SWARM": "record"})
    env = {"ETHER_GOAL_LIVE_ONLY": "1"}
    row = host_config.apply(tmp_path, env)
    assert env["ETHER_PLANTED_GOALS"] == "1" and env["ETHER_SWARM"] == "record"
    assert env["ETHER_GOAL_LIVE_ONLY"] == "1"  # the owner's value wins
    assert env["ETHER_EXPLICIT_KEYS"] == "ETHER_GOAL_LIVE_ONLY"
    assert row["applied"] == {"ETHER_PLANTED_GOALS": "1", "ETHER_SWARM": "record"}
    child = dict(env)  # the writer pass inherits the supervisor env: explicit set must not grow
    host_config.apply(tmp_path, child)
    assert host_config.explicit(child) == {"ETHER_GOAL_LIVE_ONLY"}


def test_repo_defaults_file_is_valid_and_safe():
    from scripts import host_config

    root = Path(__file__).resolve().parents[1]
    d = host_config.load(root)
    assert d["ETHER_PLANTED_GOALS"] == "1" and d["ETHER_GOAL_SCOUTS"] == "1"
    assert d["ETHER_GOAL_LIVE_ONLY"] == "0"
    assert d["ETHER_SWARM"] == "record"  # phase B only via scripts/autopilot.py, from measurement
    assert all(k.startswith("ETHER_") for k in d)


def test_defaults_never_applied_on_import():
    import importlib

    import scripts.host_config as hc

    importlib.reload(hc)
    assert "ETHER_PLANTED_GOALS" not in os.environ


# ------------------------------------------------------------------ pull recovery (real git)

def _g(cwd: Path, *args: str) -> str:
    env = {**os.environ, "GIT_AUTHOR_NAME": "t", "GIT_AUTHOR_EMAIL": "t@t", "GIT_COMMITTER_NAME": "t",
           "GIT_COMMITTER_EMAIL": "t@t", "GIT_TERMINAL_PROMPT": "0"}
    p = subprocess.run([GIT, *args], cwd=str(cwd), capture_output=True, text=True, env=env)
    assert p.returncode == 0, (args, p.stderr)
    return p.stdout.strip()


def _write(root: Path, rel: str, text: str) -> None:
    p = root / rel
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(text, encoding="utf-8")


def _clones(tmp_path: Path):
    """origin (bare), host clone, and an 'owner' clone that pushes new origin commits."""
    origin = tmp_path / "origin.git"
    _g(tmp_path, "init", "-q", "--bare", "-b", "main", str(origin))
    seed = tmp_path / "seed"
    _g(tmp_path, "clone", "-q", str(origin), str(seed))
    _g(seed, "checkout", "-q", "-b", "main")
    _write(seed, "core/a.py", "A = 1\n")
    _write(seed, "artifacts/host_main.json", '{"v": 0}\n')
    _g(seed, "add", "-A")
    _g(seed, "commit", "-q", "-m", "seed")
    _g(seed, "push", "-q", "origin", "main")
    host = tmp_path / "host"
    _g(tmp_path, "clone", "-q", str(origin), str(host))
    return origin, seed, host


def _origin_moves(seed: Path, rel: str = "core/b.py", text: str = "B = 1\n") -> None:
    _write(seed, rel, text)
    _g(seed, "add", "-A")
    _g(seed, "commit", "-q", "-m", "origin moves")
    _g(seed, "push", "-q", "origin", "main")


def _runner(base: Path):
    def run(argv):
        return subprocess.run([argv[0], "-C", str(base), *argv[1:]], capture_output=True, text=True,
                              env={**os.environ, "GIT_TERMINAL_PROMPT": "0"})
    return run


def test_artifact_only_divergence_recovers_and_keeps_newest_artifacts(tmp_path):
    from scripts.pull_recover import recover

    _, seed, host = _clones(tmp_path)
    _write(host, "artifacts/host_main.json", '{"v": "local"}\n')
    _g(host, "commit", "-q", "-am", "1650 app attach")  # the commit that diverged the 1650 for 257 cycles
    _origin_moves(seed)
    row = recover(host, _runner(host), GIT)
    assert row["ok"] and row["note"] == "artifact_only_reset", row
    assert _g(host, "rev-parse", "HEAD") == _g(host, "rev-parse", "origin/main")
    assert (host / "core" / "b.py").is_file()
    assert json.loads((host / "artifacts/host_main.json").read_text())["v"] == "local"  # restored as an edit


def test_dirty_artifacts_not_ahead_fast_forward(tmp_path):
    from scripts.pull_recover import recover

    _, seed, host = _clones(tmp_path)
    _origin_moves(seed, "artifacts/host_main.json", '{"v": "origin"}\n')
    _write(host, "artifacts/host_main.json", '{"v": "dirty"}\n')
    row = recover(host, _runner(host), GIT)
    assert row["ok"] and row["note"] == "ff_after_park", row
    assert _g(host, "rev-parse", "HEAD") == _g(host, "rev-parse", "origin/main")


def test_local_code_commit_is_merged_not_lost(tmp_path):
    from scripts.pull_recover import recover

    _, seed, host = _clones(tmp_path)
    _write(host, "core/kept.py", "K = 1\n")
    _g(host, "add", "-A")
    _g(host, "commit", "-q", "-m", "kept edit")
    _origin_moves(seed)
    row = recover(host, _runner(host), GIT)
    assert row["ok"] and row["note"] == "merged", row
    assert (host / "core/kept.py").is_file() and (host / "core/b.py").is_file()


def test_artifact_conflict_with_code_commit_takes_origin(tmp_path):
    from scripts.pull_recover import recover

    _, seed, host = _clones(tmp_path)
    _write(host, "core/kept.py", "K = 1\n")
    _write(host, "artifacts/host_main.json", '{"v": "host"}\n')
    _g(host, "add", "-A")
    _g(host, "commit", "-q", "-m", "kept edit + heartbeat")
    _origin_moves(seed, "artifacts/host_main.json", '{"v": "origin"}\n')
    row = recover(host, _runner(host), GIT)
    assert row["ok"] and row["note"] == "merged_artifacts_theirs", row
    assert _g(host, "status", "--porcelain", "--untracked-files=no", "--", "core") == ""
    assert (host / "core/kept.py").is_file()


def test_code_conflict_aborts_and_keeps_running_code(tmp_path):
    from scripts.pull_recover import recover

    _, seed, host = _clones(tmp_path)
    _write(host, "core/a.py", "A = 2\n")
    _g(host, "commit", "-q", "-am", "local code")
    before = _g(host, "rev-parse", "HEAD")
    _origin_moves(seed, "core/a.py", "A = 3\n")
    row = recover(host, _runner(host), GIT)
    assert not row["ok"] and row["note"] == "code_conflict"
    assert _g(host, "rev-parse", "HEAD") == before
    assert (host / "core/a.py").read_text() == "A = 2\n"
    assert not (host / ".git" / "MERGE_HEAD").exists()


def test_supervisor_git_pull_recovers_by_itself(tmp_path, monkeypatch):
    from scripts import host_supervisor as hs

    _, seed, host = _clones(tmp_path)
    _write(host, "artifacts/host_main.json", '{"v": "local"}\n')
    _g(host, "commit", "-q", "-am", "1650 app attach")
    _origin_moves(seed)
    monkeypatch.setattr("scripts.host_main._git", lambda: GIT)
    row = hs.git_pull(host)
    assert row["ok"] and row["moved"] and str(row.get("note", "")).startswith("recovered:"), row
    assert row["recover"]["note"] == "artifact_only_reset"


def test_supervisor_pull_recover_can_be_turned_off(tmp_path, monkeypatch):
    from scripts import host_supervisor as hs

    _, seed, host = _clones(tmp_path)
    _write(host, "artifacts/host_main.json", '{"v": "local"}\n')
    _g(host, "commit", "-q", "-am", "1650 app attach")
    _origin_moves(seed)
    monkeypatch.setattr("scripts.host_main._git", lambda: GIT)
    monkeypatch.setenv("ETHER_PULL_RECOVER", "0")
    row = hs.git_pull(host)
    assert not row["ok"] and "recover" not in row


def test_host_main_pull_leaves_git_to_supervisor(monkeypatch, tmp_path):
    from scripts import host_main

    monkeypatch.setattr(host_main.os, "name", "nt")
    monkeypatch.setenv("ETHER_SUPERVISOR", "1")
    called = []
    monkeypatch.setattr("scripts.origin_publish.sync_writer", lambda *a: called.append(a))
    monkeypatch.setattr("scripts.host_pin.pinned", lambda root: False)
    host_main._pull(tmp_path)
    assert called == []


# ------------------------------------------------------------------ queue self-refill

def _repo(tmp_path: Path) -> Path:
    _write(tmp_path, "pkg/__init__.py", "")
    _write(tmp_path, "pkg/m.py", "def f():\n    return 1\n")
    _write(tmp_path, "tests/test_m.py", "from pkg.m import f\n\ndef test_f():\n    assert f() == 2\n")
    (tmp_path / "artifacts").mkdir(exist_ok=True)
    return tmp_path


def _goal(i: int) -> dict:
    return {"id": f"fix_{i}", "kind": "fix_test", "file": "pkg/m.py", "symbol": f"f{i}", "via": "test_import",
            "nodeid": f"tests/test_m.py::t{i}", "test_file": "tests/test_m.py", "tractability": 0.5}


def _no_scouts(monkeypatch):
    from core.agent import scouts

    monkeypatch.setattr(scouts, "refill", lambda root, now=None: {"ran": False, "why": "test"})


def test_refill_noop_when_selectable(tmp_path, monkeypatch):
    from core.agent import goal_source as gs, refill

    root = _repo(tmp_path)
    gs.save_index(root, {"goals": {"fix_0": _goal(0)}, "done": [], "dropped": {}, "cursor": 0})
    row = refill.ensure(root)
    assert row["ran"] is False and row["selectable"] == 1
    assert json.loads((root / refill.STATE).read_text())["dry_passes"] == 0


def test_refill_readmits_exhausted_goals_now(tmp_path, monkeypatch):
    from core.agent import goal_source as gs, refill

    root = _repo(tmp_path)
    _no_scouts(monkeypatch)
    now = time.time()
    ts = gs._now()
    gs.save_index(root, {"goals": {"fix_0": _goal(0), "fix_1": _goal(1)}, "done": [], "dropped": {}, "cursor": 0,
                         "tries": {"fix_0": 3, "fix_1": 3}, "tries_ts": {"fix_0": ts, "fix_1": ts},
                         "rounds": {"fix_0": 2, "fix_1": 2}})
    assert gs.next_real(root) is None  # cooldown 48 h and max rounds reached: the batch 10 queue is dry
    row = refill.ensure(root, now=now)
    steps = [s["step"] for s in row["steps"]]
    assert steps == ["readmit"] and row["selectable"] == 2, row
    assert gs.next_real(root) is not None
    assert "ETHER_PLANTED_GOALS" not in os.environ  # stopped at the first rung that worked


def test_refill_widens_live_only_and_is_sticky(tmp_path, monkeypatch):
    from core.agent import goal_source as gs, planted, refill

    root = _repo(tmp_path)
    _no_scouts(monkeypatch)
    gs.save_index(root, {"goals": {"fix_0": _goal(0)}, "done": [], "dropped": {}, "cursor": 0})
    monkeypatch.setenv("ETHER_GOAL_LIVE_ONLY", "1")
    monkeypatch.setenv("ETHER_EXPLICIT_KEYS", "ETHER_GOAL_LIVE_ONLY")  # leaked user env, as on the 1650
    monkeypatch.setattr(planted, "live_files", lambda root: set())
    assert gs.why_blocked(root)["selectable"] == 0
    row = refill.ensure(root)
    assert row["steps"][0]["step"] == "widen" and row["selectable"] == 1
    os.environ["ETHER_GOAL_LIVE_ONLY"] = "1"  # next pass: fresh process, env var still set
    row2 = refill.ensure(root)
    assert row2["ran"] is False and row2["widened"] is True and os.environ["ETHER_GOAL_LIVE_ONLY"] == "0"


def test_refill_respects_pinned_live_only(tmp_path, monkeypatch):
    from core.agent import goal_source as gs, planted, refill

    root = _repo(tmp_path)
    _no_scouts(monkeypatch)
    gs.save_index(root, {"goals": {"fix_0": _goal(0)}, "done": [], "dropped": {}, "cursor": 0})
    monkeypatch.setenv("ETHER_GOAL_LIVE_ONLY", "1")
    monkeypatch.setenv("ETHER_EXPLICIT_KEYS", "ETHER_GOAL_LIVE_ONLY")
    monkeypatch.setenv("ETHER_SELF_DRIVE_RESPECT_LIVE_ONLY", "1")
    monkeypatch.setattr(planted, "live_files", lambda root: set())
    row = refill.ensure(root)
    assert row["steps"][0].get("skipped") and row["steps"][-1]["step"] == "planted"


def test_refill_ends_with_planted_and_logs_every_rung(tmp_path, monkeypatch):
    from core.agent import goal_source as gs, refill

    root = _repo(tmp_path)
    _no_scouts(monkeypatch)
    gs.save_index(root, {"goals": {}, "done": [], "dropped": {}, "cursor": 0})
    row = refill.ensure(root)
    assert [s["step"] for s in row["steps"]] == ["readmit", "unpark", "scouts", "planted"]
    assert os.environ["ETHER_PLANTED_GOALS"] == "1"
    st = json.loads((root / refill.STATE).read_text())
    assert st["dry_passes"] == 1 and st["planted_on"] and st["history"][-1]["selectable"] == 0
    from core.agent import planted

    assert planted.enabled()


def test_refill_unparks_old_aborts(tmp_path, monkeypatch):
    from core.agent import goal_source as gs, refill

    root = _repo(tmp_path)
    _no_scouts(monkeypatch)
    old = "2026-11-20T00:00:00+00:00"
    gs.save_index(root, {"goals": {"fix_0": _goal(0)}, "done": [], "dropped": {}, "cursor": 0,
                         "aborts": {"fix_0": {"n": 6, "ts": old, "reason": "baseline timeout"}}})
    assert gs.why_blocked(root)["blocked"] == {"abort_parked": 1}
    row = refill.ensure(root)
    assert [s["step"] for s in row["steps"]][-1] == "unpark"
    # parked -> one more backoff round (abort_backoff ts is old, so selectable now)
    assert row["selectable"] == 1


def test_refill_off_switch(tmp_path, monkeypatch):
    from core.agent import refill

    monkeypatch.setenv("ETHER_SELF_DRIVE", "0")
    assert refill.ensure(_repo(tmp_path))["ran"] is False


def test_planted_attempts_never_counted_as_real(tmp_path):
    """The refill may plant; real kept stays the honest gate's real goals only."""
    from core.agent import planted

    src = Path(planted.__file__).read_text(encoding="utf-8")
    assert 'result["planted"] = True' in src


# ------------------------------------------------------------------ swarm autopilot

def _art(root: Path, health_signals, kept: float, gpu: float) -> None:
    (root / "artifacts").mkdir(parents=True, exist_ok=True)
    (root / "artifacts/host_main.json").write_text(json.dumps({"health_signals": health_signals}), encoding="utf-8")
    (root / "artifacts/learning_summary.json").write_text(
        json.dumps({"metrics": {"kept": kept, "gpu_hours": gpu, "attempts": 10}}), encoding="utf-8")


def test_autopilot_promotes_after_six_healthy_hours(tmp_path):
    from scripts import autopilot

    t0 = 1_800_000_000.0
    _art(tmp_path, [], 2, 10)
    assert autopilot.step(tmp_path, now=t0)["swarm"] == "record"
    _art(tmp_path, [], 4, 14)
    st = autopilot.step(tmp_path, now=t0 + 6 * 3600 + 1)
    assert st["phase"] == "B" and os.environ["ETHER_SWARM"] == "1"
    assert st["baseline_kpgh"] == 0.5  # (4-2)/(14-10)
    assert st["events"][-1]["event"] == "promote"


def test_autopilot_unhealthy_resets_the_clock(tmp_path):
    from scripts import autopilot

    t0 = 1_800_000_000.0
    _art(tmp_path, [], 2, 10)
    autopilot.step(tmp_path, now=t0)
    _art(tmp_path, [{"name": "queue", "level": "degraded"}], 2, 11)
    autopilot.step(tmp_path, now=t0 + 3 * 3600)
    _art(tmp_path, [], 3, 12)
    st = autopilot.step(tmp_path, now=t0 + 7 * 3600)
    assert st["phase"] == "A" and st["swarm"] == "record"


def test_autopilot_kill_switch_rolls_back_on_drop(tmp_path):
    from scripts import autopilot

    t0 = 1_800_000_000.0
    _art(tmp_path, [], 2, 10)
    autopilot.step(tmp_path, now=t0)
    _art(tmp_path, [], 4, 14)
    autopilot.step(tmp_path, now=t0 + 7 * 3600)  # promoted, baseline 0.5 kept / GPU-h
    _art(tmp_path, [], 6, 20.5)  # 2 kept in 6.5 GPU-h = 0.31 < 0.45
    st = autopilot.step(tmp_path, now=t0 + 20 * 3600)
    assert st["phase"] == "A" and os.environ["ETHER_SWARM"] == "record"
    assert st["events"][-1]["event"] == "rollback" and st["no_promote_until"] > t0 + 20 * 3600


def test_autopilot_confirms_when_not_worse(tmp_path):
    from scripts import autopilot

    t0 = 1_800_000_000.0
    _art(tmp_path, [], 2, 10)
    autopilot.step(tmp_path, now=t0)
    _art(tmp_path, [], 4, 14)
    autopilot.step(tmp_path, now=t0 + 7 * 3600)
    _art(tmp_path, [], 8, 20)  # 4 kept / 6 GPU-h = 0.67 >= 0.45
    st = autopilot.step(tmp_path, now=t0 + 20 * 3600)
    assert st["phase"] == "B" and st["judged"] and st["events"][-1]["event"] == "confirm"


def test_autopilot_respects_owner_swarm(tmp_path, monkeypatch):
    from scripts import autopilot

    monkeypatch.setenv("ETHER_SWARM", "0")
    monkeypatch.setenv("ETHER_EXPLICIT_KEYS", "ETHER_SWARM")
    _art(tmp_path, [], 2, 10)
    st = autopilot.step(tmp_path, now=1_800_000_000.0)
    assert os.environ["ETHER_SWARM"] == "0" and "owner override" in st["note"]


# ------------------------------------------------------------------ publish never blocks

def test_publish_backoff_after_failures(tmp_path):
    from datetime import datetime, timedelta, timezone

    from scripts import origin_publish as op

    art = tmp_path
    row = {"ok": False, "ts": "x"}
    op._backoff_mark(art, row)
    assert row["fail_streak"] == 1
    (art / "git_push.json").write_text(json.dumps(row), encoding="utf-8")
    assert op.in_backoff(art, urgent=False)
    assert not op.in_backoff(art, urgent=True)  # a kept edit goes out anyway
    later = datetime.now(timezone.utc) + timedelta(hours=2)
    assert not op.in_backoff(art, urgent=False, now=later)
    row2 = {"ok": False}
    op._backoff_mark(art, row2)
    assert row2["fail_streak"] == 2
    ok = {"ok": True, "push_rc": 0}
    op._backoff_mark(art, ok)
    assert ok["fail_streak"] == 0


def test_git_runner_timeout_is_a_failed_step_not_a_crash(tmp_path, monkeypatch):
    from scripts import origin_publish as op

    def boom(argv, **kw):
        raise subprocess.TimeoutExpired(argv, kw.get("timeout"))

    monkeypatch.setattr(op, "_token", lambda run: "")
    monkeypatch.setattr(op.subprocess, "run", boom)
    _git, run, _tok = op.make_runner(tmp_path)
    p = run(["git", "push", "origin", "main"])
    assert p.returncode == 124 and "timeout" in p.stderr


def test_self_drive_reaches_origin_inside_host_main_without_growing_the_whitelist():
    from scripts import host_main
    from scripts import origin_publish as op

    assert len(op.TELEMETRY_PATHS) <= 10 and "artifacts/host_main.json" in op.TELEMETRY_PATHS
    src = Path(host_main.__file__).read_text(encoding="utf-8")
    assert 'row["self_drive"] = refill_ensure(root)' in src and 'row["autopilot"]' in src


def test_flags_table_lists_every_batch11_flag():
    import re

    root = Path(__file__).resolve().parents[1]
    table = (root / "docs/FLAGS.md").read_text(encoding="utf-8")
    mods = ["core/agent/refill.py", "scripts/autopilot.py", "scripts/pull_recover.py", "scripts/host_config.py"]
    flags = {"ETHER_PULL_RECOVER", "ETHER_DRY_STREAK", "ETHER_GIT_NET_TIMEOUT_S", "ETHER_PUSH_BACKOFF_S",
             "ETHER_PUSH_BACKOFF_MAX_S", "ETHER_HOST_DEFAULTS", "ETHER_SELF_DRIVE_EXTRA_ROUNDS"}
    for rel in mods:
        flags |= set(re.findall(r"\"(ETHER_[A-Z0-9_]+)\"", (root / rel).read_text(encoding="utf-8")))
    flags -= {"ETHER_ROOT", "ETHER_SUPERVISOR", "ETHER_TEST_STATE_ROOT"}
    assert not sorted(f for f in flags if f not in table)
