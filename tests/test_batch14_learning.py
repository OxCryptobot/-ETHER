"""Batch 14 item 3: per-route arm suspension in the bandit, a windowed route cool-off, and the replay that
measures them on the recorded outcomes (951 graded real attempts, 11 kept, 1318 regressions)."""
from __future__ import annotations

import json
import random
from pathlib import Path

import pytest

from core.agent import bandit as B
from core.agent import goal_source as gs
from core.agent import outcome
from scripts import learning_replay as lr

ROOT = Path(__file__).resolve().parents[1]
ROWS = ROOT / "tests" / "fixtures" / "batch14" / "graded_rows.json"
BUCKET = "repair_logic|complex"


@pytest.fixture(autouse=True)
def _env(monkeypatch):
    for k in ("ETHER_BANDIT", "ETHER_BANDIT_ARMS", "ETHER_BANDIT_FACTORED", "ETHER_BANDIT_DEMOTE",
              "ETHER_BANDIT_DEMOTE_MIN_N", "ETHER_BANDIT_ROUTE_SUSPEND", "ETHER_BANDIT_ROUTE_MIN_N",
              "ETHER_BANDIT_ROUTE_REG_RATE", "ETHER_BANDIT_ROUTE_PROBE", "ETHER_ROUTE_COOL_N", "ETHER_ROUTE_CAP_N",
              "ETHER_ROUTE_CAP_MAP", "ETHER_ROUTE_PROBE_EVERY", "ETHER_EXEMPLARS"):
        monkeypatch.delenv(k, raising=False)
    monkeypatch.setenv("ETHER_BANDIT_REG_PENALTY", "1.0")
    gs._ROUTE_CACHE.clear()


def _route(**arms):
    return {"arms": {a: {"n": n, "passes": p, "reg": float(r)} for a, (n, p, r) in arms.items()}, "since_probe": 0}


LIVE_SBFL = dict(no_context=(288, 0, 773), repair_heavy=(92, 0, 78), minimal=(56, 0, 31), default=(19, 0, 18))
LIVE_TEST_IMPORT = dict(no_context=(131, 6, 268), repair_heavy=(62, 1, 10), minimal=(22, 0, 1),
                        repo_map_on=(15, 0, 15))


def test_suspension_is_per_route_and_spares_the_routes_best_keeper():
    sbfl = _route(**LIVE_SBFL)["arms"]
    ti = _route(**LIVE_TEST_IMPORT)["arms"]
    assert B.route_suspended(sbfl, list(sbfl)) == ["no_context"]  # 2.68 broken tests per pull, 0 kept
    assert B.route_suspended(ti, list(ti)) == []  # 2.05 per pull, but 6 of the route's 7 keeps
    assert B.route_suspended({"x": {"n": 19, "passes": 0, "reg": 99.0}}, ["x"]) == []  # too few pulls
    assert B.route_suspended(sbfl, list(sbfl), rate=3.0) == []


def test_route_live_probes_and_never_empties():
    route = _route(**LIVE_SBFL)
    live, sus, probe = B.route_live(route, list(LIVE_SBFL))
    assert "no_context" not in live and sus == ["no_context"] and probe is False
    route["since_probe"] = 30
    live, sus, probe = B.route_live(route, list(LIVE_SBFL))
    assert "no_context" in live and probe is True
    only = _route(no_context=(40, 0, 100))
    assert B.route_live(only, ["no_context"])[0] == ["no_context"]


def _seed(root: Path, via: str, arms: dict) -> None:
    data = B.load(root, "fix_test")
    data["routes"][via] = _route(**arms)
    B.save(root, "fix_test", data)


def test_choose_skips_a_suspended_arm_only_on_its_route(tmp_path, monkeypatch):
    monkeypatch.setenv("ETHER_BANDIT_ROUTE_SUSPEND", "1")
    _seed(tmp_path, "sbfl", LIVE_SBFL)
    rng = random.Random(1)
    sb = [B.choose(tmp_path, "fix_test", BUCKET, goal={"via": "sbfl", "kind": "fix_test"}, rng=rng) for _ in range(60)]
    assert all(arm != "no_context" for arm, *_ in sb)
    assert sb[0][3]["route_suspended"] == ["no_context"] and sb[0][3]["route"] == "sbfl"
    ti = {B.choose(tmp_path, "fix_test", BUCKET, goal={"via": "test_import"}, rng=rng)[0] for _ in range(200)}
    assert "no_context" in ti
    monkeypatch.setenv("ETHER_BANDIT_ROUTE_SUSPEND", "0")  # code default: batch 12 behaviour
    off = {B.choose(tmp_path, "fix_test", BUCKET, goal={"via": "sbfl"}, rng=rng)[0] for _ in range(200)}
    assert "no_context" in off


def test_route_suspension_replaces_bucket_demotion(tmp_path, monkeypatch):
    data = B.load(tmp_path, "fix_test")
    data["buckets"][BUCKET] = {a: {"s": 0.0, "f": 40.0, "n": 40, "passes": 0, "secs": 0.0, "reg": r}
                               for a, r in (("no_context", 120.0), ("minimal", 2.0))}
    B.save(tmp_path, "fix_test", data)
    goal = {"via": "test_import"}
    picks = {B.choose(tmp_path, "fix_test", BUCKET, goal=goal, rng=random.Random(i))[0] for i in range(80)}
    assert "no_context" not in picks  # batch 12 bucket demotion
    monkeypatch.setenv("ETHER_BANDIT_ROUTE_SUSPEND", "1")
    picks = {B.choose(tmp_path, "fix_test", BUCKET, goal=goal, rng=random.Random(i))[0] for i in range(80)}
    assert "no_context" in picks  # no route evidence against it on test_import


def test_record_feeds_route_cells_and_the_probe_window(tmp_path, monkeypatch):
    monkeypatch.setenv("ETHER_BANDIT_ROUTE_SUSPEND", "1")
    monkeypatch.setenv("ETHER_BANDIT_ROUTE_PROBE", "3")
    pick = outcome.Pick(arm="no_context", propensity=0.5, reason="sample", bucket=BUCKET, kind="fix_test",
                        context={"tier": 2, "fail_kind": "tests_failed"})
    pick.trace["goal"] = {"via": "sbfl", "kind": "fix_test"}
    for _ in range(20):
        outcome.record(tmp_path, pick, {"goal": "g", "kind": "fix_test", "ok": False, "regressions": 3})
    route = B.load(tmp_path, "fix_test")["routes"]["sbfl"]
    assert route["arms"]["no_context"] == {"n": 20, "passes": 0, "reg": 60.0}
    assert B.summary(tmp_path)["fix_test_routes"]["sbfl"]["suspended"] == ["no_context"]
    # the probe pull resets the window
    assert route["since_probe"] >= 3
    pick.arm = "minimal"
    outcome.record(tmp_path, pick, {"goal": "g", "kind": "fix_test", "ok": False, "regressions": 0})
    assert B.load(tmp_path, "fix_test")["routes"]["sbfl"]["since_probe"] == 0
    # the keep audit's late penalty carries no route and stays out of the route counts
    B.record(tmp_path, "fix_test", BUCKET, "minimal", 0, regressions=5)
    assert B.load(tmp_path, "fix_test")["routes"]["sbfl"]["arms"]["minimal"]["n"] == 1


def test_route_counts_are_backfilled_from_trajectories(tmp_path):
    path = outcome.traj_path(tmp_path)
    path.parent.mkdir(parents=True)
    rows = [{"arm": "no_context", "bucket": "fix_test:" + BUCKET, "goal_kind": "fix_test", "via": "sbfl",
             "reward01": 0, "regressions": 4}] * 3 + [
        {"arm": "default", "bucket": "lint:gen|simple", "goal_kind": "lint", "via": None, "reward01": 1}]
    path.write_text("".join(json.dumps(r) + "\n" for r in rows))
    assert B.load(tmp_path, "fix_test")["routes"]["sbfl"]["arms"]["no_context"] == {"n": 3, "passes": 0, "reg": 12.0}
    assert B.load(tmp_path, "lint")["routes"]["lint"]["arms"]["default"]["passes"] == 1


def _traj(root: Path, seq):
    path = outcome.traj_path(root)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("".join(json.dumps({"kind": "pass" if k else "fail", "tests_ok": bool(k), "regressions": 0,
                                        "goal_kind": "fix_test", "via": v}) + "\n" for v, k in seq))


def test_windowed_cool_off_recools_a_route_that_kept_long_ago(tmp_path, monkeypatch):
    monkeypatch.setenv("ETHER_ROUTE_CAP_N", "250")
    _traj(tmp_path, [("sbfl", 1)] + [("sbfl", 0)] * 60 + [("frame", 0)] * 3)
    assert gs.throttled_routes(tmp_path) == set()  # batch 12: one lifetime keep never re-cools
    monkeypatch.setenv("ETHER_ROUTE_COOL_N", "60")
    gs._ROUTE_CACHE.clear()
    assert gs.throttled_routes(tmp_path) == {"sbfl"}
    _traj(tmp_path, [("sbfl", 1)] + [("sbfl", 0)] * 60 + [("frame", 0)] * 25)
    gs._ROUTE_CACHE.clear()
    assert gs.throttled_routes(tmp_path) == set()  # probe due after ETHER_ROUTE_PROBE_EVERY (25)


def test_when_every_route_is_cooled_the_oldest_is_released(tmp_path, monkeypatch):
    monkeypatch.setenv("ETHER_ROUTE_CAP_N", "250")
    monkeypatch.setenv("ETHER_ROUTE_COOL_N", "5")
    _traj(tmp_path, [("sbfl", 0)] * 5 + [("frame", 0)] * 5)
    assert gs.throttled_routes(tmp_path) == {"frame"}  # sbfl ran least recently: it gets the next attempt


def test_replay_on_the_recorded_outcomes():
    rows = lr.load_rows(ROWS)
    assert len(rows) == 951
    rec = lr.simulate(rows, lr.POLICIES["recorded"])
    assert (rec["kept"], rec["regressions"], rec["regressions_per_keep"]) == (11.0, 1318.0, 119.8)
    new = lr.simulate(rows, lr.POLICIES["batch14"])
    assert new["kept"] >= 9 and new["regressions_per_keep"] <= 35.0
    assert new["kept_per_attempt"] > 2 * rec["kept_per_attempt"]
    arms_only = lr.simulate(rows, lr.POLICIES["batch14_arms_only"], "dm")
    assert arms_only["kept"] == 11.0 and arms_only["regressions"] < 0.65 * rec["regressions"]
    b12 = lr.simulate(rows, lr.POLICIES["batch12"])
    assert b12["kept"] < new["kept"]  # bucket demotion also drops no_context's test_import keeps


def test_host_defaults_turn_the_rules_on():
    d = json.loads((ROOT / "config" / "host_defaults.json").read_text())["defaults"]
    assert d["ETHER_BANDIT_ROUTE_SUSPEND"] == "1" and d["ETHER_ROUTE_COOL_N"] == "60"
