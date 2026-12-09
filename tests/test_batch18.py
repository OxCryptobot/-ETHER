"""Batch 18: budgeted route shares, reply repair + one bigger-cap retry, resolved-goal prune, lint check before
the baseline, outcome telemetry, replay / benchmark scripts and docs. Tmp repos, real pytest, scripted mock model."""
from __future__ import annotations

import json
import subprocess
import sys
from pathlib import Path

import pytest

from core.agent import goal_source as gs
from core.agent import reply_repair as RR
from core.agent import route_share as RS
from core.agent import span_edit
from tests.test_batch7_exemplars import B_GOOD, _goal, _repo, _run_until

ROOT = Path(__file__).resolve().parents[1]
FIX = ROOT / "tests" / "fixtures" / "batch18"


@pytest.fixture(autouse=True)
def _env(monkeypatch, tmp_path_factory):
    for k in ("ETHER_SAMPLE_TEMP", "ETHER_DEDUP_REPLY", "ETHER_EXEMPLARS", "ETHER_BANDIT", "ETHER_SOTA_EXPLORE",
              "ETHER_REFACTOR", "ETHER_MULTI_EDIT", "ETHER_NEURO_ES", "ETHER_BANDIT_FACTORED", "ETHER_GUARD_SUITE",
              "ETHER_GATE_SANDBOX", "ETHER_ROUTE_SHARE", "ETHER_ROUTE_HALF_LIFE", "ETHER_ROUTE_PRIOR_N",
              "ETHER_ROUTE_PRIOR_MULT", "ETHER_ROUTE_MIN_SHARE", "ETHER_ROUTE_SHARE_WINDOW", "ETHER_REPLY_REPAIR",
              "ETHER_REPLY_RETRY", "ETHER_REPLY_RETRY_MULT", "ETHER_REPLY_RETRY_MAX", "ETHER_PRUNE_RESOLVED",
              "ETHER_PRUNE_EVERY_S"):
        monkeypatch.delenv(k, raising=False)
    monkeypatch.setenv("ETHER_REAL_PER_TICK", "1")
    monkeypatch.setenv("ETHER_BANDIT_ARMS", "default")
    monkeypatch.setenv("ETHER_GATE_SANDBOX_DIR", str(tmp_path_factory.mktemp("gate")))
    RR.LAST.clear()


def _row(via, keep=False, secs=300.0):
    return {"kind": "pass" if keep else "fail", "tests_ok": keep, "regressions": 0, "goal_kind": "fix_test",
            "via": via, "secs": secs}


# ------------------------------------------------------------------ 1. route shares

def test_share_flag_defaults_off_and_host_turns_it_on():
    assert not RS.enabled()
    host = json.loads((ROOT / "config" / "host_defaults.json").read_text(encoding="utf-8"))["defaults"]
    assert host["ETHER_ROUTE_SHARE"] == "1"


def test_allocation_gives_every_route_a_floor_and_more_to_better_routes():
    rows = [_row("sbfl") for _ in range(400)] + [_row("test_import", keep=(i % 30 == 0)) for i in range(200)]
    alloc = RS.allocate(rows, routes={"sbfl", "test_import", "lint"})
    assert set(alloc) == {"sbfl", "test_import", "lint"}
    assert alloc["test_import"]["target"] > alloc["sbfl"]["target"] >= 0.05 - 1e-9
    assert alloc["lint"]["n"] == 0 and alloc["lint"]["p"] > alloc["sbfl"]["p"]  # optimistic prior for the unseen
    assert abs(sum(c["target"] for c in alloc.values()) - 1.0) < 1e-3


def test_a_zero_keep_route_is_not_cut_off_forever():
    """The old rule: >= 250 graded with 0 kept -> one probe per 25. Now its share decays to the floor, not 0."""
    rows = [_row("sbfl") for _ in range(500)] + [_row("test_import") for _ in range(40)]
    assert "sbfl" not in RS.throttled(rows, {"sbfl", "test_import"})  # 0 of the recent window, under budget
    rows += [_row("sbfl") for _ in range(40)]
    assert "sbfl" in RS.throttled(rows, {"sbfl", "test_import"})  # used the whole window: over budget


def test_never_every_route_throttled(monkeypatch):
    monkeypatch.setenv("ETHER_ROUTE_MIN_SHARE", "0")
    rows = [_row("a") for _ in range(100)]
    assert RS.throttled(rows, {"a"}) == set()
    rows = [_row("a") for _ in range(50)] + [_row("b") for _ in range(50)]
    assert RS.throttled(rows, {"a", "b"}) != {"a", "b"}


def test_old_throttle_unchanged_when_share_off(tmp_path, monkeypatch):
    monkeypatch.setattr(RS, "throttled", lambda *a, **k: (_ for _ in ()).throw(AssertionError("used")))
    assert isinstance(gs.throttled_routes(tmp_path), set)


def test_share_on_counts_only_routes_with_runnable_goals(tmp_path, monkeypatch):
    monkeypatch.setenv("ETHER_ROUTE_SHARE", "1")
    rows = [_row("sbfl") for _ in range(300)] + [_row("test_import") for _ in range(40)]
    monkeypatch.setattr(gs, "_graded_rows", lambda root: rows)
    assert gs.throttled_routes(tmp_path, available={"test_import"}) == set()  # alone: never throttled
    assert "test_import" in gs.throttled_routes(tmp_path, available={"test_import", "sbfl"})
    assert gs.throttled_routes(tmp_path, available=set()) == set()


def test_route_share_replay_on_the_recorded_rows():
    # batch 20: pinned to the frozen rows; git-history rows grow with every host commit (failed after df9b5bbded)
    rows = ROOT / "tests" / "fixtures" / "batch18" / "rows.json"
    out = subprocess.run([sys.executable, str(ROOT / "scripts" / "route_share_replay.py"), "--rows", str(rows)],
                         cwd=str(ROOT), capture_output=True, text=True, timeout=300)
    assert out.returncode == 0, out.stderr[-800:]
    rep = json.loads(out.stdout)
    assert rep["old_live"]["runnable_goals"] == 4
    assert rep["new"]["runnable_goals_now"] > rep["old_live"]["runnable_goals"]
    assert set(rep["new"]["routes_with_budget"]) == {"lint", "sbfl", "test_import", "test_import_assign"}
    assert rep["new"]["expected_kph"] > rep["old"]["expected_kph"]
    assert rep["horizon_200"]["new"]["after"]["50"]["expected_keeps"] >= \
        rep["horizon_200"]["old_live"]["after"]["50"]["expected_keeps"]


# ------------------------------------------------------------------ 2. reply repair

def test_close_open_and_candidates():
    assert RR.close_open("x = f(a, [1, 2").strip() == "x = f(a, [1, 2])"
    kinds = dict(RR.candidates("def f(x):\n    return g(x,\n        h(")).keys()
    assert "close" in kinds and len(dict(RR.candidates("y = (1"))) <= RR.MAX_CANDIDATES
    assert RR.is_trunc_msg("'(' was never closed") and not RR.is_trunc_msg("invalid syntax")


def test_stray_and_first_line_indent_variants():
    old = ["        a = 1", "        b = 2"]
    v = dict(RR.indent_variants(["a = 1", "        b = 3"], old))
    assert v["first_only"] == ["        a = 1", "        b = 3"]
    v = dict(RR.indent_variants(["        a = 1", "            b = 3"], old))
    assert v["stray"] == ["        a = 1", "        b = 3"]
    assert "stray" not in dict(RR.indent_variants(["        if a:", "            b = 3"], old))


def test_function_repair_only_when_asked():
    cut = "Sure:\n```python\ndef floor_at(value, floor):\n    return max(value, floor\n"
    assert gs.extract_function(cut, "floor_at") == ""  # default: unchanged batch 17 behaviour
    fixed = gs.extract_function(cut, "floor_at", repair=True)
    assert fixed.strip().endswith("max(value, floor)") and gs.LAST_REPAIR["kind"] == "close"
    assert gs.extract_function("def other(x):\n    return (x\n", "floor_at", repair=True) == ""


def test_function_repair_off_switch(monkeypatch):
    monkeypatch.setenv("ETHER_REPLY_REPAIR", "0")
    assert gs.extract_function("def f(x):\n    return (x\n", "f", repair=True) == ""


def _span_repo(tmp_path):
    src = "def f(x):\n    a = x + 1\n    b = a * 2\n    c = b - 3\n    d = c + 4\n    e = d * 5\n    g = e - 6\n" \
          "    return g\n"
    (tmp_path / "pkg").mkdir()
    (tmp_path / "pkg" / "m.py").write_text(src, encoding="utf-8")
    old = src.splitlines()[1:7]
    goal = {"id": "s", "file": "pkg/m.py", "symbol": "f", "kind": "fix_test",
            "span": {"start": 2, "end": 7, "sha": span_edit.sha("\n".join(old))}}
    return goal, old


def test_span_repair_first_line_and_cut_reply(tmp_path):
    goal, old = _span_repo(tmp_path)
    broken = "\n".join([old[0].lstrip()] + old[1:-1] + ["    g = e - 7"])
    assert span_edit.apply(tmp_path, goal, broken)["reason"].startswith("syntax:")
    res = span_edit.apply(tmp_path, goal, broken, repair=True)
    assert res["ok"] and res["repair"] == "first_only"
    assert "    g = e - 7\n" in (tmp_path / "pkg" / "m.py").read_text(encoding="utf-8")
    (tmp_path / "pkg" / "m.py").write_text(res["original"], encoding="utf-8")
    res = span_edit.apply(tmp_path, goal, "\n".join(old[:5]) + "\n    g = max(e,", repair=True)
    assert res["ok"] and res["repair"]
    compile((tmp_path / "pkg" / "m.py").read_text(encoding="utf-8"), "m.py", "exec")


def test_note_call_and_truncated_since():
    import time

    t0 = time.time() - 1
    assert RR.truncated_since(t0) is None
    RR.note_call("length", 300, 300)
    assert RR.truncated_since(t0) is True
    RR.note_call("stop", 12, 300)
    assert RR.truncated_since(t0) is False
    RR.note_call("", 300, 300)
    assert RR.truncated_since(t0) is True
    assert RR.truncated_since(time.time() + 5) is None


def test_live_edit_tx_reports_the_stop_reason(monkeypatch):
    sys.path.insert(0, str(ROOT / "scripts"))
    import live_edit_tx

    class Resp:
        def __init__(self, body):
            self.body = body

        def read(self):
            return self.body

        def __enter__(self):
            return self

        def __exit__(self, *a):
            return False

    body = json.dumps({"message": {"content": "def f():\n"}, "done_reason": "length", "eval_count": 64}).encode()
    monkeypatch.setattr(live_edit_tx.urllib.request, "urlopen", lambda *a, **k: Resp(body))
    live_edit_tx._ask("p", n=64)
    assert RR.LAST["done_reason"] == "length" and RR.LAST["num_predict"] == 64


def test_sota_retries_a_cut_reply_once_with_a_bigger_cap(tmp_path, monkeypatch):
    root = _repo(tmp_path)
    caps = []

    def ask(p, n=240, temperature=0.0):
        caps.append(n)
        RR.note_call("length" if len(caps) == 1 else "stop", n if len(caps) == 1 else 20, n)
        return "def floor_at(value, floor):\n    if value <" if len(caps) == 1 else B_GOOD

    rows = _run_until(root, ask, "floor_at", n=1)
    assert len(caps) == 2 and caps[1] > caps[0]
    assert rows[-1]["ok"] is True


def test_sota_retry_off_switch(tmp_path, monkeypatch):
    monkeypatch.setenv("ETHER_REPLY_RETRY", "0")
    root = _repo(tmp_path)
    caps = []

    def ask(p, n=240, temperature=0.0):
        caps.append(n)
        RR.note_call("length", n, n)
        return "def floor_at(value, floor):\n    if value <"

    _run_until(root, ask, "floor_at", n=1)
    assert len(set(caps)) == 1


def test_reply_repair_bench_runs_small():
    sys.path.insert(0, str(ROOT / "scripts"))
    import reply_repair_bench as B

    out = B.bench(n=40, seed=3)
    assert out["recorded"]["unexpected_indent"] == 20 and out["recorded"]["no_function"] == 84
    assert 0.0 <= out["span"]["weighted_rate"] <= 1.0


# ------------------------------------------------------------------ 4. prune resolved goals

def test_prune_drops_passing_goals_and_keeps_failing(tmp_path, monkeypatch):
    root = _repo(tmp_path)
    data = gs.load_index(root)
    fixed = _goal(root, "floor_at")
    (root / fixed["file"]).write_text(B_GOOD, encoding="utf-8")  # fixed outside ETHER (a pull, a sibling)
    open_before = set(data["goals"])
    row = gs.prune_resolved(root, force=True)
    assert row["ran"] and row["n_dropped"] == 1
    after = gs.load_index(root)
    assert set(after["goals"]) == open_before - {fixed["id"]} and after["pruned_total"] == 1
    assert gs.prune_resolved(root)["why"] == "recent"


def test_prune_infra_failure_drops_nothing(tmp_path, monkeypatch):
    root = _repo(tmp_path)
    before = set(gs.load_index(root)["goals"])
    monkeypatch.setattr(gs, "run_pytest", lambda *a, **k: {"timeout": True, "status": {}})
    row = gs.prune_resolved(root, force=True)
    assert row.get("infra") and row["n_dropped"] == 0 and set(gs.load_index(root)["goals"]) == before


def test_prune_off_switch(tmp_path, monkeypatch):
    monkeypatch.setenv("ETHER_PRUNE_RESOLVED", "0")
    assert gs.prune_resolved(tmp_path, force=True) == {"ran": False, "why": "off"}


def test_lint_goal_checks_lint_before_the_baseline():
    src = (ROOT / "core" / "agent" / "sota.py").read_text(encoding="utf-8")
    body = src[src.index("def _attempt_real_in("):]
    assert body.index("lint_clear") < body.index("baseline")


# ------------------------------------------------------------------ 3. telemetry + docs

def test_outcome_carries_reply_fields_and_gate_replies_block():
    from core.agent import outcome

    src = (ROOT / "core" / "agent" / "outcome.py").read_text(encoding="utf-8")
    for k in ("reply_truncated", "reply_repair", "reply_retry"):
        assert src.count('"%s"' % k) >= 2, k
    rows = [{"kind": "fail", "note": "no function", "reply_truncated": True, "reply_retry": "cut"},
            {"kind": "pass", "tests_ok": True, "reply_repair": "close", "baseline_cache": "miss", "gate_stage": "full"},
            {"kind": "fail", "note": "tests_failed", "reply_truncated": False, "baseline_cache": "hit"}]
    rep = outcome.gate_metrics(rows)["replies"]
    assert rep["truncated"] == 1 and rep["retried"] == 1 and rep["retried_still_unparsed"] == 1
    assert rep["repair_kinds"] == {"close": 1} and rep["repaired_kept"] == 1 and rep["stop_known"] == 2
    assert outcome.gate_metrics(rows[:1]) == {"replies": outcome.reply_metrics(rows[:1])}


def test_docs_and_flags():
    doc = (ROOT / "docs" / "BATCH18.md").read_text(encoding="utf-8")
    flags = (ROOT / "docs" / "FLAGS.md").read_text(encoding="utf-8")
    assert "\n\n## Batch 18" in flags
    for f in ("ETHER_ROUTE_SHARE", "ETHER_ROUTE_HALF_LIFE", "ETHER_ROUTE_PRIOR_N", "ETHER_ROUTE_PRIOR_MULT",
              "ETHER_ROUTE_MIN_SHARE", "ETHER_ROUTE_SHARE_WINDOW", "ETHER_REPLY_REPAIR", "ETHER_REPLY_RETRY",
              "ETHER_REPLY_RETRY_MULT", "ETHER_REPLY_RETRY_MAX", "ETHER_PRUNE_RESOLVED", "ETHER_PRUNE_EVERY_S"):
        assert f in flags and f in doc, f
    assert (FIX / "rows.json").is_file() and (FIX / "open_goals_by_route.json").is_file()
