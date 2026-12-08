"""Batch 12b items 1 and 3: temperature policy (and swarm candidate 0 at T=0.0), per-route zero-yield caps.

Live evidence (origin 5:07 PM Bogota Dec 6): T=0.0 8 kept / 236, T=0.7 0 / 183; swarm 236 attempts 0 kept;
frame 0/40, test_import_assign 0/7, sbfl 0/316.
"""
from __future__ import annotations

import json
import random
from datetime import datetime, timezone
from pathlib import Path

import pytest

from core.agent import goal_source as gs
from core.agent import outcome, sampling, swarm, temp_policy

GOAL = {"id": "g", "kind": "fix_test", "file": "pkg/m.py", "symbol": "f"}


@pytest.fixture(autouse=True)
def _env(monkeypatch):
    import os

    for k in list(os.environ):
        if k.startswith(("ETHER_TEMP_", "ETHER_ROUTE_", "ETHER_SWARM", "ETHER_SAMPLE_TEMP")):
            monkeypatch.delenv(k, raising=False)
    gs._ROUTE_CACHE.clear()


def _traj(root: Path, rows: list) -> None:
    p = outcome.traj_path(root)
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text("".join(json.dumps(r) + "\n" for r in rows), encoding="utf-8")
    gs._ROUTE_CACHE.clear()


def _row(temp: float, kept: bool = False, via: str = "test_import") -> dict:
    return {"kind": "pass" if kept else "fail", "tests_ok": kept, "regressions": 0, "goal_kind": "fix_test",
            "reward01": 1 if kept else 0, "temp": temp, "via": via, "secs": 100.0,
            "ts": datetime.now(timezone.utc).isoformat()}


def test_off_by_default_leaves_the_schedule_alone(tmp_path, monkeypatch):
    monkeypatch.setenv("ETHER_SAMPLE_TEMP", "0,0.7")
    assert temp_policy.apply(tmp_path, GOAL, 0.7) == 0.7
    assert swarm.plan_temps(tmp_path, GOAL, 0.7, 2) == [0.7, swarm.swarm_temp()]  # batch 10 shape


def test_live_state_closes_the_hot_lane(tmp_path, monkeypatch):
    monkeypatch.setenv("ETHER_TEMP_POLICY", "1")
    _traj(tmp_path, [_row(0.0, kept=i < 8) for i in range(236)] + [_row(0.7) for _ in range(183)])
    st = temp_policy.stats(tmp_path)
    assert (st["hot_n"], st["hot_kept"], st["cold_n"], st["cold_kept"]) == (183, 0, 236, 8)
    assert temp_policy.hot_share(st) == 0.0
    rng = random.Random(1)
    assert {temp_policy.apply(tmp_path, GOAL, 0.7, rng=rng) for _ in range(200)} == {0.0}
    assert temp_policy.apply(tmp_path, GOAL, 0.0) == 0.0  # never raised
    assert temp_policy.apply(tmp_path, {**GOAL, "kind": "legacy"}, 0.7) == 0.7  # only real goal kinds
    t: dict = {}
    temp_policy.apply(tmp_path, GOAL, 0.7, t)
    assert t["temp_policy"]["ran"] == 0.0 and t["temp_policy"]["hot_kept"] == 0


def test_probe_share_is_bounded_then_keeps_decide(tmp_path, monkeypatch):
    monkeypatch.setenv("ETHER_TEMP_POLICY", "1")
    _traj(tmp_path, [_row(0.0, kept=i % 20 == 0) for i in range(100)] + [_row(0.7) for _ in range(5)])
    st = temp_policy.stats(tmp_path)
    assert temp_policy.hot_share(st) == 0.10  # fewer than 30 hot attempts: a bounded probe
    rng = random.Random(7)
    hot = sum(temp_policy.apply(tmp_path, GOAL, 0.7, rng=rng) > 0 for _ in range(1000))
    assert 60 < hot < 140
    # 30+ hot attempts with a keep at parity: the hot lane earns a bigger share
    _traj(tmp_path, [_row(0.0, kept=i % 20 == 0) for i in range(100)] + [_row(0.7, kept=i % 10 == 0) for i in range(40)])
    assert temp_policy.hot_share(temp_policy.stats(tmp_path)) == 0.30
    # 30+ hot attempts, a keep but far below the T=0 rate: closed
    _traj(tmp_path, [_row(0.0, kept=i % 5 == 0) for i in range(100)] + [_row(0.7, kept=i == 0) for i in range(60)])
    assert temp_policy.hot_share(temp_policy.stats(tmp_path)) == 0.0


def test_dead_hot_lane_reprobes_once_per_n_attempts(tmp_path, monkeypatch):
    monkeypatch.setenv("ETHER_TEMP_POLICY", "1")
    monkeypatch.setenv("ETHER_TEMP_REPROBE_EVERY", "50")
    rows = [_row(0.7) for _ in range(40)]
    _traj(tmp_path, rows + [_row(0.0) for _ in range(49)])
    assert temp_policy.hot_share(temp_policy.stats(tmp_path)) == 0.0
    _traj(tmp_path, rows + [_row(0.0) for _ in range(50)])
    assert temp_policy.hot_share(temp_policy.stats(tmp_path)) == 1.0
    assert temp_policy.apply(tmp_path, GOAL, 0.7) == 0.7  # the re-probe runs hot ...
    _traj(tmp_path, rows + [_row(0.0) for _ in range(50)] + [_row(0.7)])
    assert temp_policy.hot_share(temp_policy.stats(tmp_path)) == 0.0  # ... and resets the clock


def test_swarm_always_has_a_zero_temperature_candidate(tmp_path, monkeypatch):
    monkeypatch.setenv("ETHER_TEMP_POLICY", "1")
    monkeypatch.setenv("ETHER_SWARM_TEMP", "0.7")
    _traj(tmp_path, [_row(0.7) for _ in range(183)])  # hot lane closed
    assert swarm.plan_temps(tmp_path, GOAL, 0.0, 2) == [0.0]  # no wasted identical greedy call
    assert swarm.plan_temps(tmp_path, GOAL, 0.0, 3) == [0.0]
    _traj(tmp_path, [_row(0.0, kept=i % 20 == 0) for i in range(100)] + [_row(0.7, kept=i % 10 == 0) for i in range(40)])
    monkeypatch.setattr(temp_policy, "allow_hot", lambda *a, **k: True)
    assert swarm.plan_temps(tmp_path, GOAL, 0.0, 2) == [0.0, 0.7]
    t = swarm.plan_temps(tmp_path, GOAL, 0.7, 2)  # the attempt itself drew a hot probe: greedy still rides along
    assert t[0] == 0.0 and 0.7 in t


def test_propose_calls_the_model_at_zero_first_and_records_temps(tmp_path, monkeypatch):
    monkeypatch.setenv("ETHER_TEMP_POLICY", "1")
    _traj(tmp_path, [_row(0.7) for _ in range(183)])
    seen = []

    def ask(prompt, n=240, temperature=0.0):
        seen.append(temperature)
        return "no code here"

    monkeypatch.setattr(swarm, "screen", lambda *a, **k: {"ok": False, "why": "no edit", "hash": ""})
    out = swarm.propose(tmp_path, {**GOAL}, ask, "p", 50, 0.0, "", {})
    assert seen == [0.0] and out["trace"]["temps"] == [0.0] and out["trace"]["k"] == 1


# ------------------------------------------------------------------ item 3: per-route caps

def _routes(root: Path, **counts) -> None:
    rows = []
    for via, (n, kept) in counts.items():
        rows += [{**_row(0.0, kept=i < kept, via=via)} for i in range(n)]
    _traj(root, rows)


def test_frame_and_test_import_assign_are_throttled_by_their_own_caps(tmp_path, monkeypatch):
    monkeypatch.setenv("ETHER_ROUTE_CAP_MAP", "frame=40,test_import_assign=7")
    monkeypatch.setenv("ETHER_ROUTE_PROBE_EVERY", "300")  # order in this synthetic history decides the probe clock
    _routes(tmp_path, test_import=(172, 6), lint=(38, 1), sbfl=(316, 0), frame=(40, 0), test_import_assign=(7, 0))
    assert gs.throttled_routes(tmp_path) == {"sbfl", "frame", "test_import_assign"}
    monkeypatch.setenv("ETHER_ROUTE_PROBE_EVERY", "25")  # 47 attempts since sbfl's last: its probe is due
    assert gs.throttled_routes(tmp_path) == {"frame", "test_import_assign"}
    monkeypatch.setenv("ETHER_ROUTE_PROBE_EVERY", "300")
    # below their caps (39 / 6) they are not throttled; an unlisted route uses the flat 250
    _routes(tmp_path, frame=(39, 0), test_import_assign=(6, 0), import_error=(100, 0), test_import=(50, 3))
    assert gs.throttled_routes(tmp_path) == set()
    # a keep lifts a mapped route
    _routes(tmp_path, frame=(40, 1), test_import_assign=(7, 1), test_import=(172, 6))
    assert gs.throttled_routes(tmp_path) == set()


def test_route_cap_off_switch_covers_the_map(tmp_path, monkeypatch):
    monkeypatch.setenv("ETHER_ROUTE_CAP_MAP", "frame=40")
    monkeypatch.setenv("ETHER_ROUTE_CAP_N", "0")
    _routes(tmp_path, frame=(40, 0))
    assert gs.throttled_routes(tmp_path) == set()


def test_route_map_parsing_and_host_defaults():
    import os

    os.environ["ETHER_ROUTE_CAP_MAP"] = "frame=40, bad, x=0, y=z, test_import_assign=7"
    try:
        assert gs.route_cap_map() == {"frame": 40, "test_import_assign": 7}
    finally:
        del os.environ["ETHER_ROUTE_CAP_MAP"]
    d = json.loads((Path(__file__).resolve().parents[1] / "config/host_defaults.json").read_text())["defaults"]
    assert d["ETHER_ROUTE_CAP_MAP"] == "frame=40,test_import_assign=7"
    assert d["ETHER_TEMP_POLICY"] == "1" and d["ETHER_SWARM_GATE"] == "1"
    assert d["ETHER_SAMPLE_TEMP"] == "0,0.7"  # the schedule is gated by the policy, not removed


def test_throttled_goals_are_not_selected_and_reported(tmp_path, monkeypatch):
    monkeypatch.setenv("ETHER_ROUTE_CAP_MAP", "frame=40")
    (tmp_path / "pkg").mkdir()
    (tmp_path / "pkg/m.py").write_text("def f():\n    return 1\n", encoding="utf-8")
    goals = {f"fix_{v}": {"id": f"fix_{v}", "kind": "fix_test", "file": "pkg/m.py", "symbol": "f", "via": v,
                          "nodeid": f"t::{v}", "test_file": "t.py", "tractability": t}
             for v, t in (("frame", 0.9), ("test_import", 0.5))}
    gs.save_index(tmp_path, {"goals": goals, "done": [], "dropped": {}, "cursor": 0})
    _routes(tmp_path, frame=(40, 0), test_import=(10, 1))
    assert gs.next_real(tmp_path)["via"] == "test_import"
    why = gs.why_blocked(tmp_path)
    assert why["blocked"] == {"route_throttled": 1} and why["throttled_routes"] == ["frame"]
