"""Batch 22: hang-proof supervisor, route retirement, type_check route split, file-level baseline cache,
adaptive memory A/B split and learn_stats (docs/BATCH22.md)."""
from __future__ import annotations

import json
import os
import sys
import time
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from core.agent import experience, gate_stages, goal_source, learn_stats  # noqa: E402
from scripts import host_supervisor as hs  # noqa: E402


# ---------------------------------------------------------------- routes

def _rows(spec):
    out = []
    for via, n, k in spec:
        for i in range(n):
            keep = i < k
            r = {"via": via, "goal_kind": "fix_test", "kind": "pass" if keep else "fail", "secs": 60.0}
            if keep:
                r.update({"tests_ok": True, "regressions": 0})
            out.append(r)
    return out


def test_type_goals_get_their_own_route_only_with_the_flag(monkeypatch):
    g = {"id": "type_x", "kind": "lint", "via": "type_check", "file": "core/x.py"}
    lint = {"id": "lint_F841_x", "kind": "lint", "file": "core/x.py"}
    assert goal_source.route_of(g) == "lint"
    monkeypatch.setenv("ETHER_ROUTE_TYPE_SPLIT", "1")
    assert goal_source.route_of(g) == "type_check"
    assert goal_source.route_of(lint) == "lint"
    assert goal_source.route_of({"id": "s", "kind": "fix_test", "via": "sbfl"}) == "sbfl"


def test_retire_report_retires_dead_routes_and_probes():
    rows = _rows([("sbfl", 300, 0), ("test_import", 50, 2)])
    rep = goal_source.retire_report(rows, n_min=300, probe=200)
    assert rep["sbfl"]["retired"] is True and rep["sbfl"]["probe_due"] is False  # last sbfl row was 50 ago
    rows2 = _rows([("sbfl", 300, 0)]) + _rows([("test_import", 30, 1)])
    rep2 = goal_source.retire_report(rows2, n_min=300, probe=200)
    assert rep2["sbfl"]["retired"] is True and rep2["test_import"]["retired"] is False
    rows3 = rows2 + _rows([("lint", 200, 0)])  # 230 rows on other routes since sbfl's last try -> one probe
    rep3 = goal_source.retire_report(rows3, n_min=300, probe=200)
    assert rep3["sbfl"]["retired"] is False and rep3["sbfl"]["probe_due"] is True
    one_keep = _rows([("sbfl", 1, 1)]) + _rows([("sbfl", 400, 0)])
    assert goal_source.retire_report(one_keep, n_min=300, probe=0)["sbfl"]["retired"] is False
    assert goal_source.retire_report(_rows([("sbfl", 299, 0)]), n_min=300, probe=0)["sbfl"]["retired"] is False


def test_blocked_says_route_retired(monkeypatch, tmp_path):
    (tmp_path / "core").mkdir()
    (tmp_path / "core" / "x.py").write_text("def f():\n    return 1\n")
    g = {"id": "fix_x", "kind": "fix_test", "via": "sbfl", "file": "core/x.py", "test_file": "tests/test_x.py"}
    monkeypatch.setattr(goal_source, "retired_routes", lambda root: {"sbfl"})
    data = {"tries": {}, "aborts": {}, "goals": {}}
    assert goal_source._blocked(tmp_path, g, data, time.time(), thr=set()) == ""
    monkeypatch.setenv("ETHER_ROUTE_RETIRE", "1")
    assert goal_source._blocked(tmp_path, g, data, time.time(), thr=set()) == "route_retired"
    assert goal_source._sbfl_off(tmp_path) is True
    monkeypatch.setattr(goal_source, "retired_routes", lambda root: set())
    assert goal_source._sbfl_off(tmp_path) is False


# ---------------------------------------------------------------- learn_stats / memory A/B

def test_p_better_is_deterministic_and_sane():
    assert learn_stats.p_better(20, 100, 5, 100) > 0.99
    assert learn_stats.p_better(5, 100, 20, 100) < 0.01
    p = learn_stats.p_better(2, 51, 2, 68)
    assert 0.5 < p < 0.8 and p == learn_stats.p_better(2, 51, 2, 68)
    assert learn_stats.p_better(0, 0, 1, 2) is None


def test_filler_window_counts_only_recent_rows():
    from datetime import datetime, timedelta, timezone

    now = datetime(2026, 12, 12, tzinfo=timezone.utc)
    old = (now - timedelta(days=30)).isoformat()
    new = (now - timedelta(days=1)).isoformat()
    rows = [{"ts": old, "kind": "pass", "goal": "describe_foo"}] * 5 + [
        {"ts": new, "kind": "pass", "goal": "type_index_main"}, {"ts": new, "kind": "fail", "goal": "lint_F841_x"}]
    w = learn_stats.filler_window(rows, 7, now=now)
    assert w["kept"] == 1 and w["filler_rate"] == 0.0 and w["attempts"] == 2


def test_arm_for_keeps_the_old_split_at_half_and_shifts_with_share(monkeypatch):
    ids = [{"id": f"g{i}"} for i in range(2000)]
    old = [experience.arm_for(g, 0) for g in ids]
    assert old == [experience.arm_for(g, 0, 0.5) for g in ids]
    m8 = sum(1 for g in ids if experience.arm_for(g, 0, 0.8) == "mem") / len(ids)
    m2 = sum(1 for g in ids if experience.arm_for(g, 0, 0.2) == "mem") / len(ids)
    assert 0.75 < m8 < 0.85 and 0.15 < m2 < 0.25


def test_mem_share_needs_evidence(monkeypatch):
    def rows(km, nm, kc, nc):
        out = []
        for arm, k, n in (("mem", km, nm), ("ctl", kc, nc)):
            out += [{"mem_ab": arm, "kind": "pass" if i < k else "fail", "tests_ok": i < k} for i in range(n)]
        return out
    assert experience.mem_share(rows(2, 51, 2, 68)) == 0.5  # live: too few, too close
    assert experience.mem_share(rows(20, 100, 3, 100)) == 0.8
    assert experience.mem_share(rows(3, 100, 20, 100)) == 0.2
    assert experience.mem_share(rows(9, 59, 0, 100)) == 0.5  # under ETHER_MEMORY_AB_MIN_N
    monkeypatch.setenv("ETHER_MEMORY_AB_ADAPT", "1")
    sel = experience.select(Path("/nonexistent"), {"id": "g1"}, 0, trajectories=rows(20, 100, 3, 100))
    assert sel["arm"] in ("mem", "ctl")


# ---------------------------------------------------------------- file-level baseline cache

def _repo(tmp_path: Path) -> Path:
    for d in ("core", "tests", "scripts"):
        (tmp_path / d).mkdir()
    (tmp_path / "core" / "__init__.py").write_text("")
    (tmp_path / "core" / "a.py").write_text("def a():\n    return 1\n")
    (tmp_path / "core" / "b.py").write_text("def b():\n    return 2\n")
    (tmp_path / "tests" / "test_a.py").write_text("from core.a import a\n\ndef test_a():\n    assert a() == 1\n")
    (tmp_path / "tests" / "test_b.py").write_text("from core.b import b\n\ndef test_b():\n    assert b() == 2\n")
    (tmp_path / "tests" / "test_dyn.py").write_text(
        "import subprocess, sys\n\ndef test_dyn():\n    subprocess.run([sys.executable, 'scripts/x.py'])\n")
    (tmp_path / "tests" / "test_red.py").write_text("from core.a import a\n\ndef test_red():\n    assert a() == 9\n")
    return tmp_path


def test_file_cache_reuses_only_all_pass_files_with_unchanged_closures(monkeypatch, tmp_path):
    repo = _repo(tmp_path)
    cache = tmp_path / "fc.json"
    monkeypatch.setattr(gate_stages, "_fpath", lambda root: cache)
    monkeypatch.setattr(gate_stages, "_HASHES", {})
    runs = []
    truth = {"tests/test_a.py::test_a": "pass", "tests/test_b.py::test_b": "pass",
             "tests/test_dyn.py::test_dyn": "pass", "tests/test_red.py::test_red": "fail"}

    def fake_run(croot, args, aborts=0, **kw):
        runs.append(list(args))
        st = {n: v for n, v in truth.items() if n.split("::")[0] in args}
        return {"ok": all(v == "pass" for v in st.values()), "rc": 0, "status": st, "fail": {}, "secs": 1.0}

    monkeypatch.setattr(goal_source, "run_pytest", fake_run)
    suite = ["tests/test_a.py", "tests/test_b.py", "tests/test_dyn.py", "tests/test_red.py"]
    tr: dict = {}
    r1 = gate_stages.file_baseline(repo, repo, suite, trace=tr)
    assert r1["status"] == truth and r1["file_cache"]["stored"] == 2  # a, b (dyn uncertain, red failing)
    tr2: dict = {}
    r2 = gate_stages.file_baseline(repo, repo, suite, trace=tr2)
    assert runs[-1] == ["tests/test_dyn.py", "tests/test_red.py"] and r2["status"] == truth
    assert tr2["baseline_cache"] == "file_partial" and r2["file_cache"]["hit"] == 2
    time.sleep(0.01)
    (repo / "core" / "b.py").write_text("def b():\n    return 2  # changed\n")
    gate_stages.file_baseline(repo, repo, suite)
    assert runs[-1] == ["tests/test_b.py", "tests/test_dyn.py", "tests/test_red.py"]  # only b's closure moved
    truth["tests/test_a.py::test_a"] = "fail"  # a stale cache could only say "passed": the gate gets stricter
    r4 = gate_stages.file_baseline(repo, repo, suite)
    assert r4["status"]["tests/test_a.py::test_a"] == "pass"
    monkeypatch.setenv("ETHER_BASELINE_CACHE_TTL_S", "0")
    gate_stages.file_baseline(repo, repo, suite, now=time.time() + 5)
    assert "tests/test_a.py" in runs[-1]


def test_file_cache_is_off_by_default_and_skips_nodeid_suites(monkeypatch, tmp_path):
    assert gate_stages.file_cache_on() is False
    assert gate_stages.file_baseline(tmp_path, tmp_path, ["tests"]) is None
    assert gate_stages.file_baseline(tmp_path, tmp_path, ["tests/test_a.py::test_a"]) is None


# ---------------------------------------------------------------- supervisor

def _sup(tmp_path, monkeypatch, **kw):
    monkeypatch.setenv("ETHER_SUP_WATCHDOG", "1")
    return hs.Supervisor(tmp_path, pull=lambda b: {"ok": True}, run=lambda b: {"ok": True},
                         ollama=lambda: {"ok": True}, sleep=lambda s: None, idle=lambda: 0.0,
                         diverge=lambda b: {}, **kw)


def test_gap_row_says_whether_the_os_rebooted():
    prev = {"ts": "2026-12-10T04:42:59+00:00", "pid": 7908, "state": "running", "cycle": 70}
    now = hs.datetime(2026, 12, 12, 13, 31, 2, tzinfo=hs.timezone.utc).timestamp()
    row = hs.gap_row(prev, now=now, boot_s=60.0)
    assert row["rebooted"] is True and row["gap_s"] > 50 * 3600 and row["prev_pid"] == 7908
    assert hs.gap_row(prev, now=now, boot_s=10 * 86400.0)["rebooted"] is False
    assert hs.gap_row({}, now=now) is None


def test_watchdog_kills_the_pass_tree_and_exits(tmp_path, monkeypatch):
    exits, kills = [], []
    sup = _sup(tmp_path, monkeypatch, exit_fn=exits.append, kill=lambda pid: kills.append(pid) or True)
    assert sup.lock.acquire()
    sup.stall_s = 100.0
    sup.mark("pass")
    assert sup.check_watchdog() is False
    hs.CHILD["pid"] = 4242
    try:
        assert sup.check_watchdog(now=time.monotonic() + 101) is True
    finally:
        hs.CHILD.clear()
    st = json.loads((tmp_path / "artifacts" / "supervisor.json").read_text())
    assert exits == [75] and kills == [4242] and st["state"] == "watchdog_exit"
    assert st["watchdog"]["stage"] == "pass" and not sup.lock.held


def test_loop_records_the_gap_and_marks_progress(tmp_path, monkeypatch):
    art = tmp_path / "artifacts"
    art.mkdir()
    (art / "supervisor.json").write_text(json.dumps({"ts": "2026-12-10T04:42:59+00:00", "pid": 1, "cycle": 70,
                                                     "state": "running"}))
    sup = _sup(tmp_path, monkeypatch, max_cycles=1, work=lambda b: True)
    assert sup.loop() == 0
    st = json.loads((art / "supervisor.json").read_text())
    assert st["gaps"][-1]["prev_cycle"] == 70 and st["gaps"][-1]["gap_s"] > 3600
    assert st["watchdog"]["on"] is True


def test_takeover_only_when_the_holder_is_stale(tmp_path, monkeypatch):
    from scripts.host_lock import HostLock, pid_path

    art = tmp_path / "artifacts"
    art.mkdir()
    holder = HostLock(art / "host.lock")
    assert holder.acquire()
    pid_path(art / "host.lock").write_text("999999\n")
    killed = []

    def kill(pid):
        killed.append(pid)
        holder.release()
        return True

    monkeypatch.setenv("ETHER_SUP_TAKEOVER", "1")
    fresh = {"ts": hs.datetime.now(hs.timezone.utc).isoformat(), "pid": 999999}
    (art / "supervisor.json").write_text(json.dumps(fresh))
    sup = _sup(tmp_path, monkeypatch, kill=kill)
    assert sup.try_takeover() is False and killed == []
    (art / "supervisor.json").write_text(json.dumps({"ts": "2026-12-10T04:42:59+00:00", "pid": 999999}))
    assert sup.try_takeover() is True and killed == [999999] and sup.takeover["acquired"] is True
    sup.lock.release()


@pytest.mark.skipif(os.name == "nt", reason="posix shell fixture")
def test_tree_kill_returns_on_time_when_a_grandchild_holds_the_pipes(tmp_path, monkeypatch):
    fake = tmp_path / "fakepy"
    gpid = tmp_path / "grandchild.pid"
    fake.write_text(f"#!/bin/sh\nsleep 30 &\necho $! > {gpid}\nsleep 30\n")
    fake.chmod(0o755)
    monkeypatch.setattr(hs, "venv_python", lambda base, windowless=False: str(fake))
    monkeypatch.setattr(hs, "_quiet_env", lambda base: dict(os.environ))
    t0 = time.monotonic()
    row = hs.run_pass_tree(tmp_path, timeout=1)
    new_s = time.monotonic() - t0
    assert row["rc"] == -9 and row["tree"] is True and new_s < 4.5
    gp = int(gpid.read_text().strip())
    time.sleep(0.2)
    try:  # the grandchild died with the tree (or is a zombie of the killed child)
        with open(f"/proc/{gp}/stat") as fh:
            state = fh.read().split()[2]
        assert state == "Z"
    except FileNotFoundError:
        pass


def test_host_defaults_turn_batch22_on_and_flags_are_documented():
    d = json.loads((ROOT / "config" / "host_defaults.json").read_text())["defaults"]
    flags = (ROOT / "docs" / "FLAGS.md").read_text()
    for k in ("ETHER_PASS_TREEKILL", "ETHER_SUP_WATCHDOG", "ETHER_SUP_TAKEOVER", "ETHER_ROUTE_RETIRE",
              "ETHER_ROUTE_TYPE_SPLIT", "ETHER_BASELINE_FILE_CACHE", "ETHER_MEMORY_AB_ADAPT", "ETHER_LEARN_STATS"):
        assert d.get(k) == "1" and k in flags
