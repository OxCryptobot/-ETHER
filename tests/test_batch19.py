"""Batch 19: lazy baseline for every goal kind, change-gated prune, self-growing goal supply, shorter supervisor nap,
known-failure tracking, replay script and docs. Tmp repos, real pytest / ruff, scripted mock model."""
from __future__ import annotations

import json
import subprocess
import sys
from pathlib import Path

import pytest

from core.agent import gate_stages as G
from core.agent import goal_source as gs
from core.agent import goal_supply as S
from tests.test_batch7_exemplars import B_BUG, B_GOOD, B_WRONG, _goal, _repo, _run_until

ROOT = Path(__file__).resolve().parents[1]


@pytest.fixture(autouse=True)
def _env(monkeypatch, tmp_path_factory):
    for k in ("ETHER_SAMPLE_TEMP", "ETHER_DEDUP_REPLY", "ETHER_EXEMPLARS", "ETHER_BANDIT", "ETHER_SOTA_EXPLORE",
              "ETHER_REFACTOR", "ETHER_MULTI_EDIT", "ETHER_NEURO_ES", "ETHER_BANDIT_FACTORED", "ETHER_GUARD_SUITE",
              "ETHER_GATE_SANDBOX", "ETHER_LAZY_BASELINE", "ETHER_GATE_STAGED", "ETHER_BASELINE_CACHE",
              "ETHER_REGRESSION_RETRY", "ETHER_LAZY_BASELINE_ALL", "ETHER_PRUNE_RESOLVED", "ETHER_PRUNE_EVERY_S",
              "ETHER_PRUNE_MAX_NODES", "ETHER_PRUNE_CHANGED_ONLY", "ETHER_GOAL_SUPPLY", "ETHER_SUPPLY_MAX_NEW",
              "ETHER_SUPPLY_EVERY_S", "ETHER_SUPPLY_LINT_RULES", "ETHER_WORK_NAP_S", "ETHER_ROUTE_SHARE"):
        monkeypatch.delenv(k, raising=False)
    monkeypatch.setenv("ETHER_REAL_PER_TICK", "1")
    monkeypatch.setenv("ETHER_BANDIT_ARMS", "default")
    monkeypatch.setenv("ETHER_ABORT_BACKOFF_S", "0")
    monkeypatch.setenv("ETHER_GATE_SANDBOX_DIR", str(tmp_path_factory.mktemp("gate")))


def _count_runs(monkeypatch):
    real = gs.run_pytest
    calls = []

    def run(root, args, **kw):
        calls.append(list(args))
        return real(root, args, **kw)

    monkeypatch.setattr(gs, "run_pytest", run)
    return calls


def _is_node(a):
    return all("::" in x for x in a)


# ------------------------------------------------------------------ a. lazy baseline for every goal

def test_lazy_applies_matrix(monkeypatch):
    ft = {"kind": "fix_test", "nodeid": "tests/t.py::test_x"}
    lint = {"kind": "lint", "rule": "F841"}
    assert G.lazy_applies(ft, ["tests/t.py"], 0)
    assert not G.lazy_applies(ft, ["tests/t.py"], 1) and not G.lazy_applies(ft, ["tests"], 0)
    assert not G.lazy_applies(lint, ["tests/t.py"], 0)
    monkeypatch.setenv("ETHER_LAZY_BASELINE_ALL", "1")
    assert G.lazy_applies(ft, ["tests/t.py"], 2) and G.lazy_applies(ft, ["tests"], 0) and G.lazy_applies(lint, [], 0)
    assert not G.lazy_applies({"kind": "fix_test"}, ["tests/t.py"], 0)  # no node id: no target stage
    monkeypatch.setenv("ETHER_LAZY_BASELINE", "0")
    assert not G.lazy_applies(ft, ["tests/t.py"], 0) and not G.lazy_applies(lint, [], 0)


def test_host_turns_the_batch19_flags_on():
    d = json.loads((ROOT / "config" / "host_defaults.json").read_text(encoding="utf-8"))["defaults"]
    assert d["ETHER_LAZY_BASELINE_ALL"] == "1" and d["ETHER_GOAL_SUPPLY"] == "1" and d["ETHER_WORK_NAP_S"] == "10"
    assert not G.lazy_all_on() and not S.enabled()


@pytest.mark.parametrize("lazy_all", ["0", "1"])
def test_a_goal_with_an_abort_on_record_calls_the_model_first_only_with_lazy_all(tmp_path, monkeypatch, lazy_all):
    monkeypatch.setenv("ETHER_LAZY_BASELINE_ALL", lazy_all)
    root = _repo(tmp_path)
    gid = _goal(root, "floor_at")["id"]
    gs.mark_abort(root, gid, "baseline timeout", {"timeout_s": 60, "secs": 60})
    calls = _count_runs(monkeypatch)
    rows = _run_until(root, lambda p, n=240: B_WRONG, "floor_at", n=1)
    assert rows[-1]["ok"] is False, rows
    if lazy_all == "1":
        assert calls and all(_is_node(a) for a in calls), calls  # target stage only, no guard-suite baseline
    else:
        assert any(not _is_node(a) for a in calls)  # batch 17 behaviour: the baseline ran before the model
    assert (root / "pkg/b.py").read_text(encoding="utf-8") == B_BUG


def test_a_good_edit_on_an_aborted_goal_still_needs_the_full_gate(tmp_path, monkeypatch):
    monkeypatch.setenv("ETHER_LAZY_BASELINE_ALL", "1")
    root = _repo(tmp_path)
    gid = _goal(root, "floor_at")["id"]
    gs.mark_abort(root, gid, "baseline timeout", {"timeout_s": 60, "secs": 60})
    calls = _count_runs(monkeypatch)
    rows = _run_until(root, lambda p, n=240: B_GOOD, "floor_at", n=1)
    assert rows[-1]["ok"] is True, rows
    assert any(not _is_node(a) for a in calls)  # the baseline + full suite still decide the keep
    assert gid in gs.load_index(root)["done"]


LINT_SRC = "def f(x):\n    y = x + 1\n    return x\n"
LINT_FIX = "def f(x):\n    return x\n"


def _lint_repo(tmp_path):
    (tmp_path / "core").mkdir()
    (tmp_path / "core" / "m.py").write_text(LINT_SRC, encoding="utf-8")
    return {"id": "lint_F841_m_f", "kind": "lint", "rule": "F841", "file": "core/m.py", "symbol": "f"}


def test_lint_target_stage_rejects_a_reply_that_keeps_the_finding(tmp_path):
    if not gs.ruff_bin():
        pytest.skip("ruff not installed")
    goal = _lint_repo(tmp_path)
    state, verdict = G.lint_target_stage(tmp_path, goal)
    assert state == "reject" and verdict["stage"] == "target" and verdict["regressions_unknown"] is True
    (tmp_path / "core" / "m.py").write_text(LINT_FIX, encoding="utf-8")
    assert G.lint_target_stage(tmp_path, goal)[0] == "pass"


def test_lazy_gate_for_lint_never_runs_the_baseline_on_a_reject(tmp_path):
    if not gs.ruff_bin():
        pytest.skip("ruff not installed")
    goal = _lint_repo(tmp_path)

    class NoBaseline:
        def get(self):
            raise AssertionError("baseline ran")

    got = G.lazy_gate(tmp_path, goal, ["tests"], NoBaseline())
    assert got[0] == "verdict" and got[1]["ok"] is False and got[1]["stage"] == "target"


# ------------------------------------------------------------------ c. change-gated prune

def _git(root, *args):
    subprocess.run(["git", "-C", str(root), *args], check=True, capture_output=True,
                   env={"GIT_AUTHOR_NAME": "t", "GIT_AUTHOR_EMAIL": "t@t", "GIT_COMMITTER_NAME": "t",
                        "GIT_COMMITTER_EMAIL": "t@t", "PATH": "/usr/bin:/bin"})


def test_prune_checks_each_goal_once_per_code_tree(tmp_path, monkeypatch):
    root = _repo(tmp_path)
    _git(root, "init", "-q")
    _git(root, "add", "-A")
    _git(root, "commit", "-qm", "x")
    calls = _count_runs(monkeypatch)
    first = gs.prune_resolved(root, force=True)
    assert first["ran"] and first["nodes"] == 2 and first["n_dropped"] == 0
    second = gs.prune_resolved(root, force=True)
    assert second == {"ran": False, "why": "unchanged", "open": 2}
    n = len(calls)
    (root / "pkg" / "b.py").write_text(B_GOOD, encoding="utf-8")  # the code changed: b's goal is re-checked
    third = gs.prune_resolved(root, force=True)
    assert third["ran"] and third["n_dropped"] == 1 and len(calls) == n + 1
    assert _goal(root, "clamp_low")  # the failing goal stays


def test_prune_node_cap_and_old_behaviour_switch(tmp_path, monkeypatch):
    root = _repo(tmp_path)
    _git(root, "init", "-q")
    _git(root, "add", "-A")
    _git(root, "commit", "-qm", "x")
    monkeypatch.setenv("ETHER_PRUNE_MAX_NODES", "1")
    row = gs.prune_resolved(root, force=True)
    assert row["nodes"] == 1 and row["pending"] == 1
    assert gs.prune_resolved(root, force=True)["nodes"] == 1  # the other goal next
    assert gs.prune_resolved(root, force=True)["why"] == "unchanged"
    monkeypatch.setenv("ETHER_PRUNE_CHANGED_ONLY", "0")
    assert gs.prune_resolved(root, force=True)["nodes"] == 2  # batch 18: every open node every run


# ------------------------------------------------------------------ b. goal supply

C_SRC = "def fmt(v):\n    return str(v)\n"
TEST_V = ("from pkg.b import floor_at\nfrom pkg.c import fmt\n\n\n"
          "def test_floor_fmt():\n    assert fmt(floor_at(1, 5)) == '5'\n")


def _supply_repo(tmp_path):
    root = _repo(tmp_path)
    (root / "pkg" / "c.py").write_text(C_SRC, encoding="utf-8")
    (root / "tests" / "test_v.py").write_text(TEST_V, encoding="utf-8")
    gs.scan(root, files=["tests/test_v.py"])
    data = gs.load_index(root)
    gid = next(g for g, row in data["goals"].items() if row.get("nodeid", "").endswith("test_floor_fmt"))
    return root, gid


def test_supply_is_off_by_default(tmp_path):
    assert S.generate(tmp_path) == {"ran": False, "why": "off"}


def test_variants_only_for_exhausted_goals_and_deduped(tmp_path, monkeypatch):
    monkeypatch.setenv("ETHER_GOAL_SUPPLY", "1")
    monkeypatch.setenv("ETHER_SUPPLY_LINT_RULES", "")
    root, gid = _supply_repo(tmp_path)
    assert S.generate(root, force=True)["added"] == 0  # not exhausted: nothing
    data = gs.load_index(root)
    data.setdefault("tries", {})[gid] = gs.MAX_TRIES
    gs.save_index(root, data)
    row = S.generate(root, force=True)
    assert row["added"] == 1 and row["by_source"] == {"variant": 1}, row
    v = gs.load_index(root)["goals"][row["ids"][0]]
    parent = gs.load_index(root)["goals"][gid]
    assert v["parent"] == gid and v["nodeid"] == parent["nodeid"] and v["via"] == "variant"
    assert (v["file"], v["symbol"]) != (parent["file"], parent["symbol"])
    assert S.generate(root, force=True)["added"] == 0  # deduped
    assert S.generate(root)["why"] == "recent"


def test_supply_cap(tmp_path, monkeypatch):
    monkeypatch.setenv("ETHER_GOAL_SUPPLY", "1")
    monkeypatch.setenv("ETHER_SUPPLY_MAX_NEW", "0")
    root, gid = _supply_repo(tmp_path)
    data = gs.load_index(root)
    data.setdefault("tries", {})[gid] = gs.MAX_TRIES
    gs.save_index(root, data)
    assert S.generate(root, force=True)["added"] == 0


def test_lint_ext_finds_only_real_findings(tmp_path, monkeypatch):
    if not gs.ruff_bin():
        pytest.skip("ruff not installed")
    monkeypatch.setenv("ETHER_GOAL_SUPPLY", "1")
    (tmp_path / "core").mkdir()
    (tmp_path / "core" / "m.py").write_text("def f(x, acc=[]):\n    acc.append(x)\n    return acc\n"
                                           "\n\ndef g(x):\n    return x\n", encoding="utf-8")
    row = S.generate(tmp_path, force=True)
    assert row["by_source"] == {"lint_ext": 1}, row
    goal = gs.load_index(tmp_path)["goals"][row["ids"][0]]
    assert goal["rule"] == "B006" and goal["symbol"] == "f" and goal["kind"] == "lint"
    assert not gs.lint_clear(tmp_path, goal)


# ------------------------------------------------------------------ c. supervisor nap

def test_work_nap(monkeypatch, tmp_path):
    from scripts import host_supervisor as hs

    assert hs.work_nap_s(60.0) == 60.0
    assert hs.work_nap_s(60.0, ROOT) == 10.0  # committed host default
    monkeypatch.setenv("ETHER_WORK_NAP_S", "5")
    assert hs.work_nap_s(60.0) == 5.0
    naps = []
    sup = hs.Supervisor(tmp_path, pull=lambda b: {"ok": True}, run=lambda b: {"ok": True},
                        ollama=lambda: {"ok": True}, changed=lambda *a: False, sleep=naps.append,
                        idle=lambda: 60.0, max_cycles=1, work=lambda b: True, smoke=lambda b: {"ok": True},
                        diverge=lambda b: {"ok": True})
    seen = []
    real = sup.write_state
    sup.write_state = lambda state, extra=None: (seen.append(dict(extra or {})), real(state, extra))[1]
    sup.loop()
    assert [e["next_in_s"] for e in seen if "next_in_s" in e] == [5.0]


# ------------------------------------------------------------------ d. known failures, replay, docs

def test_known_failures_tracking(tmp_path):
    from scripts import known_failures as K

    known = K.load_known()
    assert len(known) == 68
    rep = tmp_path / "out.txt"
    some = sorted(known)[:3]
    rep.write_text("\n".join("FAILED " + n + " - boom" for n in some + ["tests/test_x.py::test_new"]) + "\n")
    res = K.compare(K.failures_from(rep), known)
    assert res["new"] == ["tests/test_x.py::test_new"] and len(res["fixed"]) == 65 and res["still_known"] == 3


def test_batch19_replay_numbers():
    out = subprocess.run([sys.executable, str(ROOT / "scripts" / "batch19_replay.py")], cwd=str(ROOT),
                         capture_output=True, text=True, timeout=120)
    assert out.returncode == 0, out.stderr[-500:]
    d = json.loads(out.stdout)
    assert d["prune"]["before_s_per_run"] == 518 and d["prune"]["after_s_per_day"] < d["prune"]["before_s_per_day"]
    assert d["lazy_all"]["baseline_s_saved"] > 0 and d["pass_breakdown"]["covered_passes"] >= 5


def test_docs_and_flags():
    doc = (ROOT / "docs" / "BATCH19.md").read_text(encoding="utf-8")
    flags = (ROOT / "docs" / "FLAGS.md").read_text(encoding="utf-8")
    road = (ROOT / "docs" / "ROADMAP.md").read_text(encoding="utf-8")
    assert "\n\n## Batch 19" in flags and "keeps/GPU-hour" in road
    for f in ("ETHER_LAZY_BASELINE_ALL", "ETHER_PRUNE_CHANGED_ONLY", "ETHER_PRUNE_MAX_NODES", "ETHER_GOAL_SUPPLY",
              "ETHER_SUPPLY_MAX_NEW", "ETHER_SUPPLY_EVERY_S", "ETHER_SUPPLY_LINT_RULES", "ETHER_WORK_NAP_S"):
        assert f in flags and f in doc, f
