"""Batch 23: queue floor, tracer-free scans, scout backoff, extended mypy codes, decaying hot re-probe, sharded
checkpointed baseline and pending-job pruning (docs/BATCH23.md)."""
from __future__ import annotations

import json
import random
import sys
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from core.agent import gate_stages, goal_source, goal_supply, jobs_prune, learn_stats  # noqa: E402
from core.agent import refill, scouts, swarm, temp_policy, type_goals  # noqa: E402


def _iso(t: float) -> str:
    return datetime.fromtimestamp(t, timezone.utc).isoformat()


def _queue_repo(tmp_path: Path, now: float) -> Path:
    (tmp_path / "core").mkdir()
    (tmp_path / "core" / "x.py").write_text("def f():\n    return 1\n")
    goals = {
        "fix_sbfl": {"id": "fix_sbfl", "kind": "fix_test", "via": "sbfl", "file": "core/x.py", "symbol": "f"},
        "fix_due": {"id": "fix_due", "kind": "fix_test", "via": "test_import", "file": "core/x.py", "symbol": "g"},
        "fix_cool": {"id": "fix_cool", "kind": "fix_test", "via": "test_import", "file": "core/x.py", "symbol": "h"},
        "fix_final": {"id": "fix_final", "kind": "fix_test", "via": "test_import", "file": "core/x.py", "symbol": "k"},
    }
    old, recent = _iso(now - 3 * 86400), _iso(now - 3600)
    data = {"goals": goals, "done": [], "dropped": {}, "cursor": 0,
            "tries": {k: 3 for k in goals},
            "tries_ts": {"fix_sbfl": old, "fix_due": old, "fix_cool": recent, "fix_final": old},
            "rounds": {"fix_final": 2}}
    (tmp_path / "artifacts").mkdir()
    (tmp_path / "artifacts" / "goal_index.json").write_text(json.dumps(data))
    return tmp_path


def _queue_env(monkeypatch):
    monkeypatch.setenv("ETHER_GOAL_LIVE_ONLY", "0")
    monkeypatch.setenv("ETHER_ROUTE_CAP_N", "0")
    monkeypatch.setenv("ETHER_ROUTE_RETIRE", "1")
    monkeypatch.setattr(goal_source, "retired_routes", lambda root: {"sbfl"})


# ---------------------------------------------------------------- queue floor

def test_retired_route_is_reported_before_exhausted_only_with_the_flag(monkeypatch, tmp_path):
    now = time.time()
    root = _queue_repo(tmp_path, now)
    _queue_env(monkeypatch)
    data = goal_source.load_index(root)
    g = data["goals"]["fix_sbfl"]
    assert goal_source._blocked(root, g, data, now, thr=set()) == "exhausted"
    monkeypatch.setenv("ETHER_QUEUE_FLOOR", "1")
    assert goal_source._blocked(root, g, data, now, thr=set()) == "route_retired"


def test_why_blocked_splits_exhausted_and_never_reports_a_past_next_retry(monkeypatch, tmp_path):
    now = time.time()
    root = _queue_repo(tmp_path, now)
    _queue_env(monkeypatch)
    old = goal_source.why_blocked(root)
    assert old["blocked"]["exhausted"] == 4 and goal_source._ts(old["next_retry"]) < now  # the live symptom
    monkeypatch.setenv("ETHER_QUEUE_FLOOR", "1")
    new = goal_source.why_blocked(root)
    assert new["blocked"] == {"route_retired": 1, "exhausted": 3}
    assert new["exhausted_detail"] == {"due": 1, "cooling": 1, "final": 1}
    assert goal_source._ts(new["next_retry"]) > now


def test_readmit_skips_retired_routes_with_the_flag(monkeypatch, tmp_path):
    now = time.time()
    root = _queue_repo(tmp_path, now)
    _queue_env(monkeypatch)
    monkeypatch.setenv("ETHER_QUEUE_FLOOR", "1")
    back = goal_source.readmit(root, now=now)
    assert back == ["fix_due"]  # cooldown kept for fix_cool, rounds spent for fix_final, sbfl retired
    assert goal_source.load_index(root)["rounds"].get("fix_sbfl") is None


def test_keep_floor_readmits_due_goals_and_asks_for_a_starvation_supply(monkeypatch, tmp_path):
    now = time.time()
    root = _queue_repo(tmp_path, now)
    _queue_env(monkeypatch)
    monkeypatch.setenv("ETHER_QUEUE_FLOOR", "1")
    called = []
    monkeypatch.setattr(goal_supply, "starve", lambda r, now=None: called.append(1) or {"ran": True, "added": 0})
    out = refill.keep_floor(root, now, 0)
    assert out["readmit_due"] == 1 and out["selectable"] == 1 and called == [1]
    assert out["supply"] == {"ran": True, "added": 0}
    monkeypatch.setenv("ETHER_QUEUE_FLOOR_N", "1")
    called.clear()
    assert "supply" not in refill.keep_floor(root, now, 1) and called == []


def _supply_env(monkeypatch, n=20):
    monkeypatch.setenv("ETHER_GOAL_SUPPLY", "1")
    fake = [{"id": f"type_x_{i}", "kind": "lint", "via": "type_check", "file": "core/x.py", "symbol": "f"}
            for i in range(n)]
    monkeypatch.setattr(goal_supply, "variants", lambda root, data: [])
    monkeypatch.setattr(goal_supply, "lint_ext", lambda root: [])
    monkeypatch.setattr(goal_supply, "grow_goals", lambda root, data: [])
    monkeypatch.setattr(goal_supply, "type_goals_fit", lambda root: [dict(g) for g in fake])
    monkeypatch.setattr(goal_source, "tractability", lambda root, g: 0.5)


def test_starvation_supply_skips_the_cadence_and_adds_more(monkeypatch, tmp_path):
    _supply_env(monkeypatch)
    now = time.time()
    assert goal_supply.generate(tmp_path, now=now)["added"] == 6
    assert goal_supply.generate(tmp_path, now=now + 60)["why"] == "recent"  # 30 min cadence
    row = goal_supply.starve(tmp_path, now=now + 60)
    assert row["ran"] and row["added"] == 12 and row["starve"] is True
    assert goal_supply.starve(tmp_path, now=now + 120)["why"] == "recent"
    assert goal_supply.starve(tmp_path, now=now + 700)["added"] == 2  # 20 distinct findings in all
    monkeypatch.setenv("ETHER_GOAL_SUPPLY", "0")
    assert goal_supply.starve(tmp_path, now=now + 2000) == {"ran": False, "why": "off"}


# ---------------------------------------------------------------- scans / scouts

def test_scan_runs_without_the_tracer_while_sbfl_is_retired(monkeypatch, tmp_path):
    monkeypatch.setattr(goal_source, "retired_routes", lambda root: {"sbfl"})
    assert goal_source.scan_sbfl(tmp_path) is True
    monkeypatch.setenv("ETHER_SCAN_FAST", "1")
    monkeypatch.setenv("ETHER_ROUTE_RETIRE", "1")
    assert goal_source.scan_sbfl(tmp_path) is False
    monkeypatch.setattr(goal_source, "retired_routes", lambda root: set())
    assert goal_source.scan_sbfl(tmp_path) is True
    monkeypatch.setenv("ETHER_SBFL", "0")
    assert goal_source.scan_sbfl(tmp_path) is False


def test_scout_cooldown_doubles_per_dry_shard_and_is_capped(monkeypatch):
    assert scouts.cooldown_s({"scout_dry": 5}) == 600
    monkeypatch.setenv("ETHER_SCOUT_BACKOFF", "1")
    assert [scouts.cooldown_s({"scout_dry": k}) for k in (0, 1, 2, 3)] == [600, 1200, 2400, 4800]
    assert scouts.cooldown_s({"scout_dry": 9}) == 14400


def test_scouts_refill_counts_dry_shards_and_resets_on_a_find(monkeypatch, tmp_path):
    monkeypatch.setenv("ETHER_SCOUT_BACKOFF", "1")
    (tmp_path / "artifacts").mkdir()
    found = {"added": 0}
    monkeypatch.setattr(goal_source, "why_blocked", lambda root, skip=(): {"selectable": 0})
    monkeypatch.setattr(goal_source, "scan", lambda root, n_files=16: {"files": 16, "failing": 0,
                                                                       "added": found["added"], "goals": 1})
    monkeypatch.setattr(goal_source, "lint_goals", lambda root: [])
    now = time.time()
    assert scouts.refill(tmp_path, now=now)["dry"] == 1
    assert scouts.refill(tmp_path, now=now + 700)["why"] == "cooldown"  # 1200 s now
    assert scouts.refill(tmp_path, now=now + 1300)["dry"] == 2
    found["added"] = 1
    assert scouts.refill(tmp_path, now=now + 1300 + 2500)["dry"] == 0


# ---------------------------------------------------------------- mypy codes

def test_extended_type_codes_only_with_the_flag(monkeypatch):
    monkeypatch.delenv("ETHER_TYPE_CODES", raising=False)
    assert "union-attr" not in type_goals.codes()
    monkeypatch.setenv("ETHER_TYPE_CODES_EXT", "1")
    c = type_goals.codes()
    assert c[:len(type_goals.REAL_CODES)] == list(type_goals.REAL_CODES) and "union-attr" in c and "arg-type" in c


def test_type_clear_always_checks_the_goals_own_code(monkeypatch, tmp_path):
    (tmp_path / "core").mkdir()
    (tmp_path / "core" / "x.py").write_text("def f(a):\n    return a.b\n")
    seen = []

    def fake_run(root, targets, timeout=240, want_codes=None):
        seen.append(want_codes)
        rows = [{"file": "core/x.py", "line": 2, "code": "union-attr", "msg": "Item None has no attribute b"}]
        return [r for r in rows if want_codes is None or r["code"] in want_codes]

    monkeypatch.setattr(type_goals, "run", fake_run)
    goal = {"id": "type_union_attr_x_f", "rule": "mypy:union-attr", "file": "core/x.py", "symbol": "f"}
    assert type_goals.clear(tmp_path, goal) is False  # flag off: the code is not in codes(), still not "fixed"
    assert seen == [["union-attr"]]


def test_type_goals_offer_core_codes_first(monkeypatch, tmp_path):
    (tmp_path / "core").mkdir()
    (tmp_path / "core" / "x.py").write_text("def f():\n    return 1\n\n\ndef g():\n    return 2\n")
    rows = [{"file": "core/x.py", "line": 2, "code": "union-attr", "msg": "m"},
            {"file": "core/x.py", "line": 6, "code": "name-defined", "msg": "n"}]
    monkeypatch.setattr(type_goals, "run", lambda root, targets, timeout=240, want_codes=None: list(rows))
    ids = [g["id"] for g in type_goals.goals(tmp_path, dirs=("core",))]
    assert ids == ["type_name_defined_x_g", "type_union_attr_x_f"]


# ---------------------------------------------------------------- temperature

def _trows(spec):
    out = []
    for temp, kept in spec:
        r = {"kind": "pass" if kept else "fail", "goal_kind": "fix_test", "temp": temp}
        if kept:
            r["reward01"] = 1
        out.append(r)
    return out


def test_reprobe_interval_doubles_per_hot_miss_since_the_last_hot_keep(monkeypatch):
    rows = _trows([(0.7, 0)] * 40 + [(0.7, 1)] + [(0.7, 0)] * 3 + [(0.0, 1)] * 20 + [(0.0, 0)] * 180)
    st = temp_policy.stats(None, rows)
    assert st["hot_since_keep"] == 3 and st["since_hot"] == 200
    assert temp_policy.reprobe_every(st) == 100 and temp_policy.hot_share(st) == 1.0
    monkeypatch.setenv("ETHER_TEMP_REPROBE_DECAY", "1")
    assert temp_policy.reprobe_every(st) == 800 and temp_policy.hot_share(st) == 0.0
    st["hot_since_keep"] = 40
    assert temp_policy.reprobe_every(st) == 1600


def test_hot_cap_applies_to_the_attempt_and_the_swarm(monkeypatch):
    monkeypatch.setenv("ETHER_TEMP_POLICY", "1")
    monkeypatch.setattr(temp_policy, "stats", lambda root, rows=None: {"hot_n": 0, "hot_kept": 0, "cold_n": 0,
                                                                       "cold_kept": 0, "since_hot": 0,
                                                                       "hot_since_keep": 0})
    monkeypatch.setenv("ETHER_TEMP_PROBE_SHARE", "1.0")
    goal = {"kind": "fix_test"}
    assert temp_policy.apply(None, goal, 0.7, rng=random.Random(1)) == 0.7
    monkeypatch.setenv("ETHER_TEMP_HOT_MAX", "0.3")
    tr: dict = {}
    assert temp_policy.apply(None, goal, 0.7, tr, rng=random.Random(1)) == 0.3 and tr["temp_policy"]["ran"] == 0.3
    assert temp_policy.apply(None, goal, 0.0) == 0.0
    monkeypatch.setenv("ETHER_SWARM_K", "3")
    assert swarm.plan_temps(None, goal, 0.0, 3) == [0.0, 0.3, 0.3]


def test_temp_window_counts_only_recent_graded_rows():
    now = datetime(2026, 12, 12, 15, 0, tzinfo=timezone.utc)
    rows = [{"kind": "fail", "goal_kind": "fix_test", "temp": 0.7, "ts": (now - timedelta(days=9)).isoformat()},
            {"kind": "pass", "goal_kind": "lint", "temp": 0.0, "tests_ok": True, "regressions": 0,
             "ts": (now - timedelta(days=1)).isoformat()},
            {"kind": "fail", "goal_kind": "lint", "temp": 0.0, "ts": (now - timedelta(days=2)).isoformat()},
            {"kind": "fail", "goal_kind": "legacy", "temp": 0.7, "ts": now.isoformat()}]
    assert learn_stats.temp_window(rows, now=now) == {"0.0": {"attempts": 2, "kept": 1}}


# ---------------------------------------------------------------- sharded baseline

def test_shards_follow_measured_seconds_and_isolate_slow_files(monkeypatch, tmp_path):
    monkeypatch.setattr(goal_source, "load_timing", lambda root: {"secs_per_file": 10.0, "files": {
        "tests/test_slow.py": 400.0, "tests/test_a.py": 50.0, "tests/test_b.py": 60.0, "tests/test_c.py": 90.0}})
    run = ["tests/test_a.py", "tests/test_b.py", "tests/test_slow.py", "tests/test_c.py", "tests/test_new.py"]
    assert gate_stages.shards(tmp_path, run, 180) == [["tests/test_a.py", "tests/test_b.py"], ["tests/test_slow.py"],
                                                      ["tests/test_c.py", "tests/test_new.py"]]
    assert gate_stages.shards(tmp_path, run[:2], 180) == [run[:2]]


def _brepo(tmp_path: Path) -> Path:
    for d in ("core", "tests"):
        (tmp_path / d).mkdir()
    (tmp_path / "core" / "__init__.py").write_text("")
    for n in ("a", "b", "c"):
        (tmp_path / "core" / f"{n}.py").write_text(f"def {n}():\n    return 1\n")
        (tmp_path / "tests" / f"test_{n}.py").write_text(
            f"from core.{n} import {n}\n\ndef test_{n}():\n    assert {n}() == 1\n")
    return tmp_path


def test_a_timed_out_shard_keeps_the_finished_shards_and_the_retry_runs_the_rest(monkeypatch, tmp_path):
    repo = _brepo(tmp_path)
    cache = tmp_path / "fc.json"
    monkeypatch.setenv("ETHER_BASELINE_FILE_CACHE", "1")
    monkeypatch.setenv("ETHER_BASELINE_SHARD", "1")
    monkeypatch.setattr(gate_stages, "_fpath", lambda root: cache)
    monkeypatch.setattr(gate_stages, "_HASHES", {})
    monkeypatch.setattr(goal_source, "load_timing", lambda root: {"secs_per_file": 100.0, "files": {}})
    runs, slow = [], {"on": True}

    def fake_run(croot, args, aborts=0, **kw):
        runs.append(list(args))
        if "tests/test_c.py" in args and slow["on"]:
            return {"ok": False, "rc": -9, "status": {}, "fail": {}, "secs": 600.0, "timeout": True}
        st = {f"{a}::test_{a[11]}": "pass" for a in args}
        return {"ok": True, "rc": 0, "status": st, "fail": {}, "secs": 100.0 * len(args)}

    monkeypatch.setattr(goal_source, "run_pytest", fake_run)
    suite = ["tests/test_a.py", "tests/test_b.py", "tests/test_c.py"]
    tr: dict = {}
    r1 = gate_stages.file_baseline(repo, repo, suite, trace=tr)
    assert goal_source.baseline_abort(r1) == "baseline timeout"  # still an abort: no verdict from a partial run
    assert runs == [["tests/test_a.py"], ["tests/test_b.py"], ["tests/test_c.py"]]
    assert tr["baseline_shards"] == {"n": 3, "done": 2, "stored": 2, "aborted_at": 2, "aborted_files": 1}
    slow["on"] = False
    runs.clear()
    r2 = gate_stages.file_baseline(repo, repo, suite, trace={})
    assert runs == [["tests/test_c.py"]] and r2["file_cache"]["hit"] == 2
    assert set(r2["status"].values()) == {"pass"} and len(r2["status"]) == 3 and not goal_source.baseline_abort(r2)


def test_shards_merge_fail_status_and_rc(monkeypatch, tmp_path):
    repo = _brepo(tmp_path)
    monkeypatch.setenv("ETHER_BASELINE_FILE_CACHE", "1")
    monkeypatch.setenv("ETHER_BASELINE_SHARD", "1")
    monkeypatch.setattr(gate_stages, "_fpath", lambda root: tmp_path / "fc.json")
    monkeypatch.setattr(gate_stages, "_HASHES", {})
    monkeypatch.setattr(goal_source, "load_timing", lambda root: {"secs_per_file": 100.0, "files": {}})

    def fake_run(croot, args, aborts=0, **kw):
        bad = "tests/test_b.py" in args
        st = {f"{a}::test_{a[11]}": ("fail" if a == "tests/test_b.py" else "pass") for a in args}
        return {"ok": not bad, "rc": 1 if bad else 0, "status": st,
                "fail": {"tests/test_b.py::test_b": "boom"} if bad else {}, "secs": 1.0}

    monkeypatch.setattr(goal_source, "run_pytest", fake_run)
    res = gate_stages.file_baseline(repo, repo, ["tests/test_a.py", "tests/test_b.py", "tests/test_c.py"])
    assert res["rc"] == 1 and res["ok"] is False and res["fail"] == {"tests/test_b.py::test_b": "boom"}
    assert res["status"]["tests/test_b.py::test_b"] == "fail" and res["file_cache"]["stored"] == 2


# ---------------------------------------------------------------- jobs

def _job(d: Path, name: str, klass: str = "fast") -> None:
    (d / f"{name}.json").write_text(json.dumps({"id": name, "class": klass, "steps": [{"argv": ["python", "x.py"]}]}))


def test_jobs_prune_moves_answered_heartbeats_and_superseded_publishes(tmp_path):
    pend = tmp_path / "artifacts" / "jobs" / "pending"
    pend.mkdir(parents=True)
    for n in ("medic_hb_20261211_151714", "medic_hb_20261212_050942", "gem_energy_publish_20261012",
              "gem_energy_publish_20261212", "p3_31_skip_llm", "live_probe_20261201"):
        _job(pend, n)
    _job(pend, "gem_energy_publish_20261101", klass="live")
    out = jobs_prune.prune(tmp_path, alive=True)
    assert out["moved"] == {"gem_energy_publish": 1, "medic_hb": 2} and out["live_kept"] == 1
    left = sorted(p.stem for p in pend.glob("*.json"))
    assert left == ["gem_energy_publish_20261101", "gem_energy_publish_20261212", "live_probe_20261201",
                    "p3_31_skip_llm"]
    done = json.loads((tmp_path / "artifacts/jobs/done/medic_hb_20261212_050942.json").read_text())
    assert done["report"]["skipped"] is True and "host alive" in done["report"]["pruned"]
    _job(pend, "medic_hb_20261213_000000")
    assert jobs_prune.prune(tmp_path, alive=False)["moved"] == {}  # a dead host does not answer a heartbeat


def test_host_defaults_turn_batch23_on_and_flags_are_documented():
    d = json.loads((ROOT / "config" / "host_defaults.json").read_text())["defaults"]
    flags = (ROOT / "docs" / "FLAGS.md").read_text()
    for k in ("ETHER_QUEUE_FLOOR", "ETHER_SCAN_FAST", "ETHER_SCOUT_BACKOFF", "ETHER_TYPE_CODES_EXT",
              "ETHER_TEMP_REPROBE_DECAY", "ETHER_BASELINE_SHARD", "ETHER_JOBS_PRUNE"):
        assert d.get(k) == "1" and f"| `{k}` |" in flags
    assert d["ETHER_TEMP_HOT_MAX"] == "0.3"
    for k in ("ETHER_QUEUE_FLOOR_N", "ETHER_SUPPLY_STARVE_EVERY_S", "ETHER_SUPPLY_STARVE_MAX_NEW",
              "ETHER_SCOUT_BACKOFF_MAX_S", "ETHER_TEMP_REPROBE_MAX_DOUBLINGS", "ETHER_BASELINE_SHARD_S",
              "ETHER_JOBS_PRUNE_HEARTBEAT", "ETHER_JOBS_PRUNE_SUPERSEDE", "ETHER_JOBS_PRUNE_MAX"):
        assert f"| `{k}` |" in flags
    assert (ROOT / "docs" / "BATCH23.md").is_file() and "Batch 23" in (ROOT / "docs" / "ROADMAP.md").read_text()
