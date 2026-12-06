"""Batch 12 items 1, 3, 5: regression-aware bandit, no describe_* filler, exemplars in fix_test prompts.

Live evidence (origin artifacts 2026-12-03, learning_summary.json): fix_test no_context 5/251 passes with
483 regressed tests, yet p_best 0.757 in repair_logic|complex; 76 of the 101 sota.json ids are describe_*;
exemplar library 9, shown 0.
"""
from __future__ import annotations

import json
import random
from pathlib import Path

import pytest

from core.agent import bandit as B
from core.agent import outcome

BUCKET = "repair_logic|complex"


@pytest.fixture(autouse=True)
def _env(monkeypatch):
    for k in ("ETHER_BANDIT", "ETHER_BANDIT_ARMS", "ETHER_BANDIT_FACTORED", "ETHER_BANDIT_DEMOTE",
              "ETHER_BANDIT_DEMOTE_MIN_N", "ETHER_SOTA_LEGACY", "ETHER_SOTA_DESCRIBE", "ETHER_EXEMPLARS",
              "ETHER_EXEMPLAR_SHOW", "ETHER_EXEMPLAR_K", "ETHER_GOAL_GUARD"):
        monkeypatch.delenv(k, raising=False)
    monkeypatch.setenv("ETHER_BANDIT_REG_PENALTY", "1.0")  # the host default (config/host_defaults.json)


def _host_stats() -> dict:
    """The live repair_logic|complex bucket, with the regression counts the batch 11 bandit never saw."""
    def cell(n, s, reg, reg_pulls):
        return {"s": float(s), "f": float(n - s), "n": n, "passes": s, "secs": 300.0 * n,
                "reg": float(reg), "reg_pulls": reg_pulls}
    return {"default": cell(23, 0, 10, 8), "minimal": cell(18, 0, 5, 4), "no_context": cell(238, 5, 470, 90),
            "repair_heavy": cell(111, 1, 22, 15), "repo_map_on": cell(22, 0, 8, 7)}


def test_regressing_pull_is_negative_evidence():
    stats: dict = {}
    B.update(stats, "a", 0, secs=10, regressions=0)
    B.update(stats, "b", 0, secs=10, regressions=7)
    assert stats["a"]["f"] == 1.0 and stats["b"]["f"] == 2.0  # one plain miss vs miss + penalty
    assert stats["b"]["reg"] == 7 and stats["b"]["reg_pulls"] == 1 and stats["b"]["n"] == 1
    B.update(stats, "c", 1, regressions=3)  # a keep is never penalised (reward stays the gate's 0/1)
    assert stats["c"]["s"] == 1.0 and stats["c"]["f"] == 0.0 and "reg" not in stats["c"]


def test_no_context_is_demoted_and_stops_dominating():
    stats = _host_stats()
    arms = list(stats)
    assert B.demoted(stats["no_context"]) and not B.demoted(stats["repair_heavy"])
    assert "no_context" not in B.eligible_arms(stats, arms)
    rng = random.Random(3)
    picks = [B.select("thompson", stats, B.eligible_arms(stats, arms), rng)[0] for _ in range(300)]
    assert "no_context" not in picks
    # every arm demoted -> nothing is dropped (the selector always has arms)
    assert B.eligible_arms({"x": {"n": 30, "reg": 40}}, ["x"]) == ["x"]


def test_demote_can_be_switched_off(monkeypatch):
    monkeypatch.setenv("ETHER_BANDIT_DEMOTE", "0")
    assert "no_context" in B.eligible_arms(_host_stats(), list(_host_stats()))


def _pick(arm="no_context"):
    p = outcome.Pick(arm=arm, propensity=0.5, reason="sample", context={"tier": 2, "fail_kind": "tests_failed"},
                     bucket=BUCKET, kind="fix_test")
    p.trace["secs"] = 30.0
    return p


def test_record_passes_regressions_and_summary_shows_demotion(tmp_path):
    for _ in range(25):
        outcome.record(tmp_path, _pick(), {"goal": "g", "kind": "fix_test", "ok": False, "note": "regression",
                                           "regressions": 3})
    cell = B.load(tmp_path, "fix_test")["buckets"][BUCKET]["no_context"]
    assert cell["n"] == 25 and cell["reg"] == 75 and cell["f"] == 50.0
    outcome.record(tmp_path, _pick("minimal"), {"goal": "h", "kind": "fix_test", "ok": False, "note": "tests failed"})
    row = B.summary(tmp_path)["fix_test"][BUCKET]
    assert row["demoted"] == ["no_context"] and row["p_best"]["no_context"] == 0.0
    assert row["arms"]["no_context"]["regressions"] == 75


def test_backfill_replays_regressions_from_trajectories_once(tmp_path):
    state = B.state_path(tmp_path, "fix_test")
    state.parent.mkdir(parents=True, exist_ok=True)
    stats = {"no_context": {"s": 1.0, "f": 29.0, "n": 30, "passes": 1, "secs": 0.0},
             "minimal": {"s": 0.0, "f": 5.0, "n": 5, "passes": 0, "secs": 0.0}}
    state.write_text(json.dumps({"schema": 1, "buckets": {BUCKET: stats}, "lin": {}, "fact": {}}), encoding="utf-8")
    rows = [{"bucket": "fix_test:" + BUCKET, "arm": "no_context", "reward01": 0, "regressions": 2, "kind": "fail"}
            for _ in range(20)]
    rows.append({"bucket": "fix_test:" + BUCKET, "arm": "minimal", "reward01": 0, "regressions": 0, "kind": "fail"})
    outcome.traj_path(tmp_path).write_text("\n".join(json.dumps(r) for r in rows) + "\n", encoding="utf-8")
    data = B.load(tmp_path, "fix_test")
    c = data["buckets"][BUCKET]["no_context"]
    assert c["reg"] == 40 and c["reg_pulls"] == 20 and c["f"] == 49.0 and c["n"] == 30
    assert B.demoted(c) and data["reg_backfill"] == 1
    B.save(tmp_path, "fix_test", data)
    again = B.load(tmp_path, "fix_test")["buckets"][BUCKET]["no_context"]
    assert again["reg"] == 40  # saved once, never replayed twice


# ------------------------------------------------------------------ item 3: describe_* filler

def test_describe_filler_is_never_generated_even_with_legacy(tmp_path, monkeypatch):
    from core.agent import sota

    pkg = tmp_path / "core/kernel"
    pkg.mkdir(parents=True)
    (pkg / "alpha.py").write_text("X = 1\n", encoding="utf-8")
    monkeypatch.setenv("ETHER_SOTA_LEGACY", "1")
    monkeypatch.setenv("ETHER_SOTA_DESCRIBE", "0")  # the host default
    assert sota.generate(tmp_path, set(), set()) is None
    assert sota.seed_depth(tmp_path) == 0
    assert sota._requeue(tmp_path, "describe_alpha") is None
    monkeypatch.delenv("ETHER_SOTA_DESCRIBE")  # unset: batch 1-11 legacy seeding (tests/test_sota*.py)
    assert sota.generate(tmp_path, set(), set())["id"] == "describe_alpha"
    d = json.loads((Path(__file__).resolve().parents[1] / "config/host_defaults.json").read_text())["defaults"]
    assert d["ETHER_SOTA_DESCRIBE"] == "0"


def test_sota_state_reports_retired_filler(tmp_path, monkeypatch):
    from core.agent import sota

    sota.save(tmp_path, {"day": "x", "goals": ["describe_a", "describe_loop_b", "fix_real"], "lessons": []})
    monkeypatch.setattr(sota, "_maybe_scan", lambda root: None)
    monkeypatch.setattr(sota, "_one", lambda root, ask, skip=(): {"note": "queue empty", "ok": False})
    sota.run(tmp_path, lambda *a, **k: "")
    st = sota.load(tmp_path)
    assert st["filler_retired"] == 2 and st["goals_real"] == ["fix_real"]
    assert st["goals"] == ["describe_a", "describe_loop_b", "fix_real"]  # history is kept, not rewritten


# ------------------------------------------------------------------ item 5: exemplars shown

def _repo(tmp_path: Path) -> Path:
    for rel, text in {"pkg/__init__.py": "", "pkg/m.py": "def area(w, h):\n    return w + h\n",
                      "tests/test_m.py": "from pkg.m import area\n\ndef test_area():\n    assert area(2, 3) == 6\n"}.items():
        p = tmp_path / rel
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(text, encoding="utf-8")
    return tmp_path


GOAL = {"id": "fix_area", "kind": "fix_test", "file": "pkg/m.py", "symbol": "area", "nodeid": "tests/test_m.py::test_area",
        "test_file": "tests/test_m.py", "error_kind": "AssertionError", "error": "assert 5 == 6 area multiply"}


def _library(root: Path) -> None:
    rows = []
    for i, name in enumerate(("volume", "perimeter", "scale")):
        rows.append({"id": f"fix_{name}", "kind": "fix_test", "file": f"pkg/o{i}.py", "symbol": name,
                     "nodeid": f"tests/test_o{i}.py::t", "error_kind": "AssertionError",
                     "error": "assert multiply area", "span": False,
                     "tokens": ["assertionerror", "multiply", "area", name], "kept": True, "uses": 0,
                     "diff": f"@@\n def {name}(a, b):\n-    return a + b\n+    return a * b", "ts": f"2026-12-0{i + 1}"})
    p = root / "memory/learning/exemplars.json"
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(json.dumps(rows), encoding="utf-8")


def test_exemplars_injected_into_fix_test_prompts_within_budget(tmp_path, monkeypatch):
    from core.agent import exemplars
    from core.agent import goal_source as gs
    from core.kernel.context_budget import context_char_budget
    from core.learning import arm_behaviour

    root = _repo(tmp_path)
    _library(root)
    shown = exemplars.retrieve(root, GOAL, k=2)
    beh = arm_behaviour("no_context")
    off = gs.build_prompt(root, GOAL, beh, exemplar=shown)
    assert gs.EXEMPLAR_HEAD not in off  # flag off: batch 11 prompt, byte for byte
    monkeypatch.setenv("ETHER_EXEMPLAR_SHOW", "1")
    assert exemplars.show_on(GOAL) and exemplars.show_k() == 2
    assert not exemplars.show_on({**GOAL, "kind": "lint"})
    on = gs.build_prompt(root, GOAL, beh, exemplar=shown)
    assert on.count(gs.EXEMPLAR_HEAD) == 2 and len(on) <= context_char_budget()
    assert "def area" not in "".join(r["diff"] for r in shown)  # never the goal's own answer
    assert len(exemplars.blocks(shown, 300)) <= 300 and exemplars.blocks(shown, 100) == ""


def test_attempt_records_which_exemplar_was_shown(tmp_path, monkeypatch):
    from core.agent import goal_source as gs
    from core.agent import sota

    root = _repo(tmp_path)
    _library(root)
    monkeypatch.setenv("ETHER_EXEMPLAR_SHOW", "1")
    monkeypatch.setattr(gs, "guard_suite", lambda r, g: ["tests/test_m.py"])
    monkeypatch.setattr(gs, "run_pytest", lambda *a, **k: {"ok": False, "rc": 1, "status": {GOAL["nodeid"]: "fail"},
                                                           "fail": {}, "secs": 1.0})
    prompts = []
    pick = _pick("minimal")
    sota._attempt_real(root, lambda p, **k: prompts.append(p) or "no code here", dict(GOAL), pick, {})
    assert prompts and gs.EXEMPLAR_HEAD in prompts[0]
    assert pick.trace["exemplar"] in ("fix_volume", "fix_perimeter", "fix_scale") and pick.trace["exemplar_n"] == 2
