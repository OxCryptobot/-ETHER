"""Batch 12 items 2, 4, 6: sbfl route throttle, autopilot needs a real baseline, a pass never meets the 1800 s kill.

Live evidence (origin artifacts 2026-12-03 .. 12-06): sbfl 0 kept / 274 attempts vs test_import 6 / 172;
autopilot promoted and confirmed the swarm on baseline_kpgh 0.0 (0.0 vs 0.0 after 19.8 GPU-hours, 0 keeps);
secs_per_file 24.5, gate timeout 782 s, abort reasons baseline timeout 12 + no test results 10, and the
writer pass was killed at the supervisor's 1800 s timeout.
"""
from __future__ import annotations

import json
import os
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest

from core.agent import goal_source as gs
from core.agent import outcome, pass_budget


@pytest.fixture(autouse=True)
def _env(monkeypatch):
    for k in list(os.environ):
        if k.startswith(("ETHER_ROUTE_", "ETHER_QUARANTINE_", "ETHER_PASS_", "ETHER_AUTOPILOT", "ETHER_TIMING_",
                         "ETHER_GATE_TIMEOUT", "ETHER_ABORT_", "ETHER_GOAL_", "ETHER_TICK_TIMEOUT_S")):
            monkeypatch.delenv(k, raising=False)
    monkeypatch.setenv("ETHER_SWARM", "record")  # registers an undo: autopilot.step writes os.environ directly
    monkeypatch.delenv("ETHER_SWARM")
    monkeypatch.delenv("ETHER_EXPLICIT_KEYS", raising=False)
    gs._ROUTE_CACHE.clear()
    pass_budget.stop()
    yield
    pass_budget.stop()


def _repo(tmp_path: Path) -> Path:
    for rel, text in {"pkg/__init__.py": "", "pkg/m.py": "def f():\n    return 1\n",
                      "tests/test_m.py": "from pkg.m import f\n\ndef test_f():\n    assert f() == 2\n",
                      "tests/test_n.py": "def test_n():\n    assert True\n"}.items():
        p = tmp_path / rel
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(text, encoding="utf-8")
    (tmp_path / "artifacts").mkdir(exist_ok=True)
    return tmp_path


def _goal(i: int, via: str, test_file: str = "tests/test_m.py") -> dict:
    return {"id": f"fix_{via}_{i}", "kind": "fix_test", "file": "pkg/m.py", "symbol": "f", "via": via,
            "nodeid": f"{test_file}::t{i}", "test_file": test_file, "tractability": 0.9 if via == "sbfl" else 0.5}


def _traj(root: Path, rows: list) -> None:
    p = outcome.traj_path(root)
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text("".join(json.dumps(r) + "\n" for r in rows), encoding="utf-8")
    gs._ROUTE_CACHE.clear()


def _row(via: str, kept: bool = False) -> dict:
    return {"kind": "pass" if kept else "fail", "tests_ok": kept, "regressions": 0, "goal_kind": "fix_test",
            "via": via, "secs": 300.0, "ts": datetime.now(timezone.utc).isoformat()}


# ------------------------------------------------------------------ item 2: route throttle

def test_sbfl_route_is_throttled_after_n_attempts_with_zero_kept(tmp_path, monkeypatch):
    root = _repo(tmp_path)
    gs.save_index(root, {"goals": {g["id"]: g for g in (_goal(0, "sbfl"), _goal(1, "test_import"))},
                         "done": [], "dropped": {}, "cursor": 0})
    assert gs.next_real(root)["via"] == "sbfl"  # no history: highest tractability first (batch 11)
    _traj(root, [_row("sbfl") for _ in range(274)] + [_row("test_import", kept=True)])
    assert gs.throttled_routes(root) == {"sbfl"}
    assert gs.next_real(root)["via"] == "test_import"  # the budget moves to the route that keeps
    why = gs.why_blocked(root)
    assert why["blocked"] == {"route_throttled": 1} and why["throttled_routes"] == ["sbfl"]
    monkeypatch.setenv("ETHER_ROUTE_CAP_N", "0")  # off
    gs._ROUTE_CACHE.clear()
    assert gs.throttled_routes(root) == set()


def test_throttled_route_gets_a_probe_and_a_keep_lifts_it(tmp_path, monkeypatch):
    root = _repo(tmp_path)
    monkeypatch.setenv("ETHER_ROUTE_CAP_N", "10")
    monkeypatch.setenv("ETHER_ROUTE_PROBE_EVERY", "5")
    rows = [_row("sbfl") for _ in range(10)]
    _traj(root, rows + [_row("test_import") for _ in range(4)])
    assert gs.throttled_routes(root) == {"sbfl"}
    _traj(root, rows + [_row("test_import") for _ in range(5)])
    assert gs.throttled_routes(root) == set()  # probe due
    _traj(root, rows + [_row("test_import") for _ in range(5)] + [_row("sbfl")])
    assert gs.throttled_routes(root) == {"sbfl"}  # probe spent
    _traj(root, rows + [_row("sbfl", kept=True)])
    assert gs.throttled_routes(root) == set()  # one keep: not a dead route any more


def test_route_cap_is_in_the_committed_host_defaults():
    d = json.loads((Path(__file__).resolve().parents[1] / "config/host_defaults.json").read_text())["defaults"]
    assert d["ETHER_ROUTE_CAP_N"] == "250" and d["ETHER_ROUTE_PROBE_EVERY"] == "25"
    for k in ("ETHER_BANDIT_REG_PENALTY", "ETHER_EXEMPLAR_SHOW", "ETHER_GATE_TIMEOUT_MAX_S", "ETHER_ABORT_MAX",
              "ETHER_TIMING_TIMEOUT_STEP", "ETHER_QUARANTINE_K"):
        assert k in d


# ------------------------------------------------------------------ item 4: autopilot

def _art(root: Path, signals, kept: float, gpu: float) -> None:
    (root / "artifacts").mkdir(parents=True, exist_ok=True)
    (root / "artifacts/host_main.json").write_text(json.dumps({"health_signals": signals}), encoding="utf-8")
    (root / "artifacts/learning_summary.json").write_text(
        json.dumps({"metrics": {"kept": kept, "gpu_hours": gpu, "attempts": 10}}), encoding="utf-8")


def test_autopilot_never_promotes_on_a_zero_baseline(tmp_path):
    from scripts import autopilot

    t0 = 1_800_000_000.0
    _art(tmp_path, [], 8, 28.0)
    autopilot.step(tmp_path, now=t0)
    _art(tmp_path, [], 8, 34.0)  # 6 healthy hours, 6 GPU-hours, 0 keeps (the host on Dec 1)
    st = autopilot.step(tmp_path, now=t0 + 7 * 3600)
    assert st["phase"] == "A" and st["swarm"] == "record" and "no_baseline" in st["note_baseline"]
    _art(tmp_path, [], 9, 36.0)  # a keep arrives: baseline 1 / 8 GPU-h > 0
    st = autopilot.step(tmp_path, now=t0 + 8 * 3600)
    assert st["phase"] == "B" and st["baseline_kpgh"] == 0.125


def test_autopilot_rolls_back_the_live_zero_baseline_state(tmp_path):
    from scripts import autopilot

    now = 1_800_000_000.0
    _art(tmp_path, [], 8, 48.264)
    state = {"phase": "B", "swarm": "1", "baseline_kpgh": 0.0, "judged": True, "b_start": {"kept": 8, "gpu_hours": 28.4},
             "events": [{"event": "promote", "baseline_kpgh": 0.0}, {"event": "confirm", "b_kpgh": 0.0}]}
    (tmp_path / autopilot.STATE).write_text(json.dumps(state), encoding="utf-8")
    st = autopilot.step(tmp_path, now=now)
    assert st["phase"] == "A" and st["swarm"] == "record" and os.environ["ETHER_SWARM"] == "record"
    ev = st["events"][-1]
    assert ev["event"] == "rollback" and ev["why"] == "no_baseline" and ev["b_kept"] == 0
    assert st["no_promote_until"] > now


def test_autopilot_rolls_back_zero_keeps_even_with_a_real_baseline(tmp_path):
    from scripts import autopilot

    t0 = 1_800_000_000.0
    _art(tmp_path, [], 2, 10)
    autopilot.step(tmp_path, now=t0)
    _art(tmp_path, [], 4, 14)
    assert autopilot.step(tmp_path, now=t0 + 7 * 3600)["phase"] == "B"
    _art(tmp_path, [], 4, 16)  # 2 GPU-h, 0 keeps: not yet
    assert autopilot.step(tmp_path, now=t0 + 9 * 3600)["phase"] == "B"
    _art(tmp_path, [], 4, 17.5)  # 3.5 GPU-h, 0 keeps -> back to record
    st = autopilot.step(tmp_path, now=t0 + 11 * 3600)
    assert st["phase"] == "A" and st["events"][-1]["why"] == "zero_keeps"


def test_autopilot_confirm_needs_keeps(tmp_path, monkeypatch):
    from scripts import autopilot

    monkeypatch.setenv("ETHER_AUTOPILOT_ZERO_KEEP_GPU_H", "100")  # isolate the judge rule
    monkeypatch.setenv("ETHER_AUTOPILOT_DROP", "1.0")  # any rate passes the ratio test
    t0 = 1_800_000_000.0
    _art(tmp_path, [], 2, 10)
    autopilot.step(tmp_path, now=t0)
    _art(tmp_path, [], 4, 14)
    autopilot.step(tmp_path, now=t0 + 7 * 3600)
    _art(tmp_path, [], 4, 21)  # 7 GPU-h in B, 0 keeps: 0.0 >= 0.5 x 0 used to confirm
    st = autopilot.step(tmp_path, now=t0 + 20 * 3600)
    assert st["phase"] == "A" and st["events"][-1]["why"] == "below_baseline"


# ------------------------------------------------------------------ item 6: pass budget, timeouts, quarantine

def test_pass_stops_starting_attempts_near_the_deadline(tmp_path, monkeypatch):
    from core.agent import sota

    root = _repo(tmp_path)
    _traj(root, [_row("test_import") for _ in range(5)])  # 300 s per attempt
    assert pass_budget.can_start(root)[0]  # no start(): tests / CLI have no deadline
    pass_budget.start(now=1000.0)
    assert pass_budget.budget_s() == 1440.0  # 0.8 x the supervisor's 1800 s
    ok, why = pass_budget.can_start(root, now=1000.0 + 900)  # 540 s left < 300 + 180? no: 540 >= 480
    assert ok
    ok, why = pass_budget.can_start(root, now=1000.0 + 1000)  # 440 s left < 480 s
    assert not ok and why["need_s"] == 480.0
    calls = []
    monkeypatch.setattr(sota, "_maybe_scan", lambda r: None)
    monkeypatch.setattr(sota, "_one", lambda r, a, skip=(): calls.append(1) or {"kind": "fix_test", "goal": "g"})
    pass_budget.start(now=__import__("time").time() - 1100)
    res = sota.run(root, lambda *a, **k: "")
    assert not calls and res["note"].startswith("pass budget") and res["budget_stop"]["remaining_s"] < 480


def test_run_pytest_timeout_is_clipped_to_the_pass_and_not_learned(tmp_path, monkeypatch):
    from core.agent import gate_jail

    root = _repo(tmp_path)
    gs.record_timing(root, 1, 100.0)
    seen = {}

    def fake(argv, cwd, env, timeout=None, writable=()):
        seen["timeout"] = timeout
        return gate_jail.Result(returncode=-9, timed_out=True, jail="none")

    monkeypatch.setattr(gate_jail, "run", fake)
    pass_budget.start(now=__import__("time").time() - 1440 + 300)  # 300 s left, 180 s reserve
    res = gs.run_pytest(root, ["tests/test_m.py", "tests/test_n.py"], sandbox=False)
    assert seen["timeout"] <= 120 and res["deadline"] and gs.baseline_abort(res) == gs.DEADLINE_ABORT
    assert gs.load_timing(root)["secs_per_file"] == 100.0  # a deadline cut is not a speed sample


def test_deadline_abort_does_not_count_against_the_goal(tmp_path, monkeypatch):
    monkeypatch.setenv("ETHER_LAZY_BASELINE", "0")  # batch 17: this pins the eager-baseline contract
    from core.agent import sota

    root = _repo(tmp_path)
    g = _goal(0, "test_import")
    gs.save_index(root, {"goals": {g["id"]: g}, "done": [], "dropped": {}, "cursor": 0})
    monkeypatch.setattr(gs, "guard_suite", lambda r, goal: ["tests/test_m.py"])
    monkeypatch.setattr(gs, "run_pytest", lambda *a, **k: {"ok": False, "rc": -9, "status": {}, "fail": {}, "secs": 5.0,
                                                           "timeout": True, "deadline": True})
    res = sota._attempt_real(root, lambda *a, **k: "", g, None, {})
    assert res["gate_abort"] == gs.DEADLINE_ABORT
    assert not (gs.load_index(root).get("aborts") or {}).get(g["id"])


def test_timeout_no_longer_ratchets_secs_per_file(tmp_path, monkeypatch):
    root = _repo(tmp_path)
    monkeypatch.setenv("ETHER_TIMING_TIMEOUT_STEP", "1.1")
    monkeypatch.setenv("ETHER_GATE_TIMEOUT_MAX_S", "600")
    gs.record_timing(root, 16, 16 * 15.3)  # the Dec 1 estimate
    for _ in range(3):  # each timeout ran for the whole 2 x 15.3 x 16 s budget
        to = gs.gate_timeout(root, 16)
        gs.record_timing(root, 16, float(to), timed_out=True)
    per = gs.load_timing(root)["secs_per_file"]
    assert per == pytest.approx(15.3 * 1.1 ** 3, rel=1e-3)  # batch 11 would be 15.3 x 2.5^3 = 239
    assert gs.gate_timeout(root, 16) <= 600 and gs.gate_timeout(root, 16, aborts=6) == 600


def test_test_file_is_quarantined_after_k_baseline_failures_across_goals(tmp_path, monkeypatch):
    root = _repo(tmp_path)
    now = datetime.now(timezone.utc)
    goals = {g["id"]: g for g in (_goal(0, "test_import"), _goal(1, "frame"), _goal(2, "lint", "tests/test_n.py"))}
    goals["fix_lint_2"]["kind"] = "fix_test"
    aborts = {"fix_test_import_0": {"n": 2, "ts": (now - timedelta(hours=3)).isoformat(), "reason": "baseline timeout"},
              "fix_frame_1": {"n": 1, "ts": (now - timedelta(hours=3)).isoformat(),
                              "reason": "baseline produced no test results"}}
    gs.save_index(root, {"goals": goals, "done": [], "dropped": {}, "cursor": 0, "aborts": aborts})
    monkeypatch.setenv("ETHER_ABORT_BACKOFF_S", "0")
    assert gs.quarantine_report(root) == {"tests/test_m.py": 3}
    why = gs.why_blocked(root)
    assert why["blocked"] == {"file_quarantined": 2} and why["selectable"] == 1
    assert why["quarantined_files"] == {"tests/test_m.py": 3}
    assert gs.next_real(root)["test_file"] == "tests/test_n.py"
    # one goal alone keeps the batch 10 per-goal rule; an old quarantine expires
    aborts["fix_frame_1"]["n"] = 0
    gs.save_index(root, {"goals": goals, "done": [], "dropped": {}, "cursor": 0, "aborts": aborts})
    assert gs.quarantine_report(root) == {}
    monkeypatch.setenv("ETHER_QUARANTINE_S", "3600")
    aborts["fix_frame_1"]["n"] = 1
    gs.save_index(root, {"goals": goals, "done": [], "dropped": {}, "cursor": 0, "aborts": aborts})
    assert gs.quarantine_report(root) == {}


def test_mark_abort_stores_the_test_file(tmp_path):
    root = _repo(tmp_path)
    g = _goal(0, "sbfl")
    gs.save_index(root, {"goals": {g["id"]: g}, "done": [], "dropped": {}, "cursor": 0})
    row = gs.mark_abort(root, g["id"], "baseline timeout", {"timeout_s": 600, "secs": 601})
    assert row["test_file"] == "tests/test_m.py"


def test_host_main_starts_the_pass_clock():
    from scripts import host_main

    src = Path(host_main.__file__).read_text(encoding="utf-8")
    assert "pass_budget.start()" in src and 'row["pass_secs"]' in src


def test_batch12_flags_are_documented():
    import re

    root = Path(__file__).resolve().parents[1]
    table = (root / "docs/FLAGS.md").read_text(encoding="utf-8")
    flags = set()
    for rel in ("core/agent/pass_budget.py", "scripts/autopilot.py"):
        flags |= set(re.findall(r"\"(ETHER_[A-Z0-9_]+)\"", (root / rel).read_text(encoding="utf-8")))
    flags |= {"ETHER_BANDIT_REG_PENALTY", "ETHER_BANDIT_DEMOTE", "ETHER_BANDIT_DEMOTE_MIN_N", "ETHER_ROUTE_CAP_N",
              "ETHER_ROUTE_PROBE_EVERY", "ETHER_SOTA_DESCRIBE", "ETHER_EXEMPLAR_SHOW", "ETHER_EXEMPLAR_K",
              "ETHER_TIMING_TIMEOUT_STEP", "ETHER_QUARANTINE_K", "ETHER_QUARANTINE_GOALS", "ETHER_QUARANTINE_S"}
    flags -= {"ETHER_TICK_TIMEOUT_S"}
    assert not sorted(f for f in flags if f not in table)
    assert "BATCH12" in table and (root / "docs/BATCH12.md").is_file()


def test_killed_pass_reports_its_last_stage_in_supervisor_json(tmp_path, monkeypatch):
    import subprocess

    from scripts import host_main, host_supervisor as hs

    (tmp_path / "artifacts").mkdir()
    pass_budget.start()
    row: dict = {}
    for name in ("start", "selfcheck", "ollama_attach", "sota"):
        host_main._stage(tmp_path, row, name)
    assert list(row["stages"]) == ["start", "selfcheck", "ollama_attach", "sota"]

    def hang(argv, **kw):
        raise subprocess.TimeoutExpired(argv, kw.get("timeout"))

    monkeypatch.setattr(hs.subprocess, "run", hang)
    out = hs.run_pass(tmp_path, timeout=1)
    assert out["rc"] == -9 and out["stage"] == "sota" and list(out["stages"])[-1] == "sota"
    assert out["stage_elapsed_s"] is not None and out["stage_elapsed_s"] >= 0
