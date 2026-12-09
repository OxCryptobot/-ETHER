"""Batch 20: experience memory v2 + A/B, reply format lock, lint reply fit, route floor. Tmp repos, mock model."""
from __future__ import annotations

import json
from pathlib import Path

import pytest

A_BUG = "def clamp_low(x, lo):\n    return x\n"
B_BUG = "def floor_at(value, floor):\n    return value\n"
A_GOOD = "def clamp_low(x, lo):\n    return max(x, lo)\n"
B_GOOD = "def floor_at(value, floor):\n    return max(value, floor)\n"
B_WRONG = "def floor_at(value, floor):\n    return value + 0\n"
TESTS_A = ("from pkg.a import clamp_low\n\n\ndef test_clamp_low_raises_small_values():\n"
           "    assert clamp_low(1, 5) == 5\n    assert clamp_low(9, 5) == 9\n")
TESTS_B = ("from pkg.b import floor_at\n\n\ndef test_floor_at_raises_small_values():\n"
           "    assert floor_at(1, 5) == 5\n    assert floor_at(9, 5) == 9\n")
ROOT = Path(__file__).resolve().parents[1]


@pytest.fixture(autouse=True)
def _clean_env(monkeypatch):
    for k in ("ETHER_EXEMPLARS", "ETHER_BANDIT_ARMS", "ETHER_BANDIT", "ETHER_SOTA_EXPLORE", "ETHER_REFACTOR",
              "ETHER_MULTI_EDIT", "ETHER_NEURO_ES", "ETHER_BANDIT_FACTORED", "ETHER_MEMORY_V2", "ETHER_MEMORY_AB",
              "ETHER_MEMORY_K", "ETHER_MEMORY_CHARS", "ETHER_MEMORY_AVOID", "ETHER_REPLY_FORMAT",
              "ETHER_ROUTE_MIN_RUNNABLE", "ETHER_LINT_REPLY_FIT", "ETHER_EXEMPLAR_SHOW"):
        monkeypatch.delenv(k, raising=False)
    monkeypatch.setenv("ETHER_REAL_PER_TICK", "1")
    from core.agent import reply_format

    reply_format.clear()


def _repo(tmp_path: Path) -> Path:
    files = {"pkg/__init__.py": "", "pkg/a.py": A_BUG, "pkg/b.py": B_BUG,
             "tests/test_a.py": TESTS_A, "tests/test_b.py": TESTS_B}
    for rel, text in files.items():
        p = tmp_path / rel
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(text, encoding="utf-8")
    (tmp_path / "artifacts").mkdir()
    from core.agent import goal_source as gs

    gs.scan(tmp_path, n_files=10)
    return tmp_path


class MemoryCopier:
    """Mock 4B: fixes clamp_low alone; fixes floor_at only when memory v2 shows the kept max() diff."""

    def __init__(self):
        self.prompts = []

    def __call__(self, prompt: str, n: int = 240) -> str:
        self.prompts.append(prompt)
        if "clamp_low" in prompt.split("Test:")[0]:
            return A_GOOD
        from core.agent.experience import ROW_HEAD

        if ROW_HEAD in prompt and "+    return max(" in prompt:
            return B_GOOD
        return B_WRONG


def _goal(root, symbol):
    from core.agent import goal_source as gs

    return next(g for g in gs.load_index(root)["goals"].values() if g["symbol"] == symbol)


def _run_until(root, ask, symbol, n=4):
    from core.agent import goal_source as gs
    from core.agent import sota

    rows = []
    for _ in range(n):
        g = _goal(root, symbol)
        others = [x["id"] for x in gs.load_index(root)["goals"].values() if x["id"] != g["id"]]
        rows.append(sota._one(root, ask, skip=others))
        if rows[-1].get("ok") or rows[-1].get("note") == "queue empty":
            break
    return rows


# ------------------------------------------------------------------ memory v2

def test_arm_is_deterministic_and_balanced(monkeypatch):
    from core.agent import experience as xp

    arms = [xp.arm_for({"id": f"g{i}"}, i % 5) for i in range(2000)]
    assert arms == [xp.arm_for({"id": f"g{i}"}, i % 5) for i in range(2000)]
    assert 900 < arms.count("mem") < 1100
    monkeypatch.setenv("ETHER_MEMORY_AB", "0")
    assert {xp.arm_for({"id": f"g{i}"}, 0) for i in range(50)} == {"mem"}


def test_retrieve_never_leaks_and_prefers_same_file_and_route():
    from core.agent import experience as xp
    from core.agent import exemplars

    goal = {"id": "fix_test_x", "kind": "fix_test", "via": "test_import", "file": "core/a.py", "symbol": "f",
            "nodeid": "tests/t.py::test_clamp_value", "error": "assert clamp value"}
    toks = exemplars._goal_tokens(goal)
    lib = [{"id": "fix_test_x", "tokens": toks, "diff": "+ x", "kept": True, "kind": "fix_test", "file": "z.py"},
           {"id": "o1", "tokens": toks, "diff": "+ y", "kept": True, "kind": "fix_test", "file": "core/b.py",
            "via": "sbfl", "ts": "1"},
           {"id": "o2", "tokens": toks, "diff": "+ z", "kept": True, "kind": "fix_test", "file": "core/a.py",
            "via": "test_import", "ts": "2"}]
    got = xp.retrieve(ROOT, goal, kk=3, rows=lib)
    assert [r["id"] for r in got] == ["o2", "o1"]  # own goal never shown; same file + route first
    assert got[0]["score"] > got[1]["score"]


def test_avoid_rules_from_this_goals_failures_only(monkeypatch):
    from core.agent import experience as xp

    traj = [{"goal": "g", "kind": "fail", "note": "no_function"},
            {"goal": "other", "kind": "fail", "note": "regression"},
            {"goal": "g", "kind": "fail", "note": "no function"},
            {"goal": "g", "kind": "fail", "note": "structure blocked: deletes"},
            {"goal": "g", "kind": "fail", "note": "tests failed"},
            {"goal": "g", "kind": "fail", "note": "regression"}]
    rules = xp.avoid({"id": "g"}, traj)
    assert len(rules) == 3 and len(set(rules)) == 3
    assert rules[0].startswith("a fix broke other tests")
    assert not any("whole function" in r for r in rules)  # cap 3, newest first
    monkeypatch.setenv("ETHER_MEMORY_AVOID", "0")
    assert xp.avoid({"id": "g"}, traj) == []


def test_block_respects_cap_and_room(monkeypatch):
    from core.agent import experience as xp

    rows = [{"file": "a.py", "error_kind": "AssertionError", "diff": "+    return max(a, b)\n" * 200}]
    b = xp.block(rows, ["rule one"], 5000)
    assert 0 < len(b) <= 900 and xp.ROW_HEAD in b and xp.AVOID_HEAD in b
    assert len(xp.block(rows, [], 300)) <= 300
    assert xp.block(rows, ["r"], 100) == ""
    monkeypatch.setenv("ETHER_MEMORY_CHARS", "400")
    assert len(xp.block(rows, ["rule"], 5000)) <= 400


def test_summary_per_arm():
    from core.agent import experience as xp

    rows = [{"mem_ab": "mem", "kind": "pass", "tests_ok": True, "t_gate_s": 3, "target_pass": True, "mem_shown": 1},
            {"mem_ab": "mem", "kind": "fail", "t_gate_s": 2},
            {"mem_ab": "ctl", "kind": "fail"},
            {"kind": "fail"}]
    s = xp.summary(rows)
    assert s["mem"] == {"n": 2, "kept": 1, "keep_rate": 0.5, "gate_reached": 2, "target_pass": 1, "shown": 1,
                        "avoid_shown": 0}
    assert s["ctl"]["n"] == 1 and s["ctl"]["kept"] == 0


def test_flag_off_prompts_unchanged(tmp_path, monkeypatch):
    from core.agent import goal_source as gs

    monkeypatch.setenv("ETHER_EXEMPLARS", "record")
    root = _repo(tmp_path)
    goal = _goal(root, "floor_at")
    assert gs.build_prompt(root, goal) == gs.build_prompt(root, goal, memory=None)
    assert gs.build_prompt(root, goal) == gs.build_prompt(root, goal, memory={"arm": "ctl", "rows": [], "rules": []})


def test_mock_replay_memory_turns_a_miss_into_a_keep_and_logs_the_arm(tmp_path, monkeypatch):
    from core.agent import experience as xp
    from core.agent.outcome import summary_doc, trajectories

    monkeypatch.setenv("ETHER_EXEMPLARS", "record")
    ctl = _repo(tmp_path / "ctl")
    _run_until(ctl, MemoryCopier(), "clamp_low")
    assert not any(r.get("ok") for r in _run_until(ctl, MemoryCopier(), "floor_at"))
    monkeypatch.setenv("ETHER_MEMORY_V2", "1")
    monkeypatch.setenv("ETHER_MEMORY_AB", "0")  # every attempt in the memory arm
    root = _repo(tmp_path / "trt")
    assert _run_until(root, MemoryCopier(), "clamp_low")[-1]["ok"]
    rows = _run_until(root, MemoryCopier(), "floor_at")
    assert rows[-1]["ok"] and rows[-1]["regressions"] == 0, json.dumps(rows, default=str)[:1500]
    traj = [t for t in trajectories(root) if t.get("goal") == rows[-1]["goal"]]
    assert traj[-1]["mem_ab"] == "mem" and traj[-1]["mem_shown"] >= 1 and traj[-1]["target_pass"] is True
    assert traj[-1]["mem_chars"] <= xp.max_chars()
    doc = summary_doc(root)
    assert doc["memory_ab"]["mem"]["kept"] >= 1
    assert all("mem_ab" in r for r in doc["recent"] if r.get("goal") == rows[-1]["goal"])


def test_control_arm_shows_no_memory_and_wrong_reply_is_reverted(tmp_path, monkeypatch):
    from core.agent import experience as xp
    from core.agent.outcome import trajectories

    monkeypatch.setenv("ETHER_EXEMPLARS", "record")
    monkeypatch.setenv("ETHER_MEMORY_V2", "1")
    monkeypatch.setattr(xp, "arm_for", lambda goal, n: "ctl")
    root = _repo(tmp_path)
    ask = MemoryCopier()
    _run_until(root, ask, "clamp_low")
    rows = _run_until(root, ask, "floor_at", n=2)
    assert not any(r.get("ok") for r in rows)
    assert not any(xp.ROW_HEAD in p or xp.AVOID_HEAD in p for p in ask.prompts)
    assert (root / "pkg/b.py").read_text() == B_BUG  # honest gate: the wrong edit is not kept
    assert {t.get("mem_ab") for t in trajectories(root) if t.get("goal") == rows[-1]["goal"]} == {"ctl"}


# ------------------------------------------------------------------ reply format lock

def test_reply_format_modes(monkeypatch):
    from core.agent import reply_format as rf

    assert rf.mode() == "off"
    rf.set_call({"id": "g"})
    assert rf.ollama_extra() == {} and rf.contract_tail({"symbol": "f"}) == ""
    monkeypatch.setenv("ETHER_REPLY_FORMAT", "contract")
    rf.set_call({"id": "g"})
    assert rf.ollama_extra()["options"]["stop"] == rf.STOPS
    assert "def floor_at(" in rf.contract_tail({"symbol": "pkg.floor_at"})
    assert "window" in rf.contract_tail({"symbol": "f", "span": [1, 3]})
    monkeypatch.setenv("ETHER_REPLY_FORMAT", "json")
    rf.set_call({"id": "g"})
    assert rf.ollama_extra()["format"]["required"] == ["code"]
    assert rf.unwrap('{"code": "def f():\\n    return 1\\n"}') == "def f():\n    return 1\n"
    assert rf.unwrap('{"code": "def f():\\n    return 1') == "def f():\n    return 1"  # cut off: recovered
    assert rf.unwrap("def f():\n    return 2\n") == "def f():\n    return 2\n"  # not JSON: fallback
    rf.clear()
    assert rf.ollama_extra() == {}
    monkeypatch.setenv("ETHER_REPLY_FORMAT", "bogus")
    assert rf.mode() == "off"


def test_ask_sends_stop_or_format_only_for_edit_calls(monkeypatch):
    import io

    from core.agent import reply_format as rf
    from scripts import live_edit_tx

    sent = []

    class Resp(io.BytesIO):
        def __enter__(self):
            return self

        def __exit__(self, *a):
            return False

    def fake(req, timeout=0):
        sent.append(json.loads(req.data.decode()))
        content = '{"code": "def f():\\n    return 1\\n"}' if "format" in sent[-1] else "def f():\n    return 1\n"
        return Resp(json.dumps({"message": {"content": content}, "done_reason": "stop", "eval_count": 9}).encode())

    monkeypatch.setattr(live_edit_tx.urllib.request, "urlopen", fake)
    import scripts.live_generate_probe as probe

    monkeypatch.setattr(probe, "pick_model", lambda: "qwen3.5:4b")
    monkeypatch.setenv("ETHER_REPLY_FORMAT", "contract")
    rf.set_call({"id": "g"})
    live_edit_tx._ask("p", n=100, edit=True)
    assert sent[-1]["options"]["stop"] == rf.STOPS and sent[-1]["options"]["num_predict"] == 100
    live_edit_tx._ask("p", n=100, edit=False)
    assert "stop" not in sent[-1]["options"]
    monkeypatch.setenv("ETHER_REPLY_FORMAT", "json")
    rf.set_call({"id": "g"})
    assert live_edit_tx._ask("p", n=100, edit=True) == "def f():\n    return 1\n"
    assert sent[-1]["format"] == rf.SCHEMA
    rf.clear()
    live_edit_tx._ask("p", n=100, edit=True)
    assert "format" not in sent[-1] and "stop" not in sent[-1]["options"]


def test_stop_sequences_never_cut_a_repo_function():
    import ast

    from core.agent import reply_format as rf

    n = 0
    for f in list((ROOT / "core").rglob("*.py")) + list((ROOT / "scripts").rglob("*.py")):
        src = f.read_text(encoding="utf-8", errors="ignore")
        try:
            tree = ast.parse(src)
        except SyntaxError:
            continue
        for node in ast.walk(tree):
            if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
                seg = ast.get_source_segment(src, node) or ""
                n += 1
                assert not any(s in seg for s in rf.STOPS), f"{f}::{node.name}"
    assert n > 1000


def test_contract_prompt_and_sota_logs_format(tmp_path, monkeypatch):
    from core.agent import goal_source as gs
    from core.agent.outcome import trajectories

    monkeypatch.setenv("ETHER_REPLY_FORMAT", "contract")
    root = _repo(tmp_path)
    p = gs.build_prompt(root, _goal(root, "clamp_low"))
    assert p.rstrip().endswith("No prose, no markdown fences.") and "start with def clamp_low(" in p
    rows = _run_until(root, MemoryCopier(), "clamp_low")
    assert rows[-1]["ok"]
    t = [t for t in trajectories(root) if t.get("goal") == rows[-1]["goal"]]
    assert t[-1]["reply_format"] == "contract"
    from core.agent import reply_format as rf

    assert rf.CALL == {}  # cleared after the call


# ------------------------------------------------------------------ lint fit + route floor

def test_lint_goal_reply_cap_fits_its_function(tmp_path, monkeypatch):
    from core.agent import goal_source as gs

    body = "def big(x):\n" + "".join(f"    v{i} = x + {i}  # padding comment for size\n" for i in range(40)) \
        + "    return undefined_name\n"
    (tmp_path / "m.py").write_text(body, encoding="utf-8")
    goal = {"kind": "lint", "file": "m.py", "symbol": "big"}
    on = gs.reply_tokens(tmp_path, goal)
    assert on > gs.REPLY_MIN and on >= int(gs.est_tokens(body) * 1.25)
    monkeypatch.setenv("ETHER_LINT_REPLY_FIT", "0")
    assert gs.reply_tokens(tmp_path, goal) == gs.REPLY_MIN and gs.fits_reply(tmp_path, goal)


def test_route_floor_releases_closest_route_until_min_runnable(monkeypatch):
    from core.agent import goal_source as gs
    from core.agent import route_share

    per = {"sbfl": 33, "test_import": 16, "lint": 4, "test_import_assign": 1}
    thr = {"sbfl", "test_import", "lint"}
    monkeypatch.setattr(gs, "_graded_rows", lambda root: [])
    monkeypatch.setattr(route_share, "allocate", lambda rows, routes=None: {
        "sbfl": {"recent": 0.0, "target": 0.09}, "test_import": {"recent": 0.96, "target": 0.33},
        "lint": {"recent": 0.0, "target": 0.30}, "test_import_assign": {"recent": 0.04, "target": 0.29}})
    assert gs.release_for_min_runnable(ROOT, set(thr), per) == thr  # code default 0: unchanged
    monkeypatch.setenv("ETHER_ROUTE_MIN_RUNNABLE", "4")
    left = gs.release_for_min_runnable(ROOT, set(thr), per)
    assert left == {"sbfl", "test_import"} and gs.ROUTE_RELEASED["released"] == ["lint"]
    monkeypatch.setenv("ETHER_ROUTE_MIN_RUNNABLE", "20")
    left = gs.release_for_min_runnable(ROOT, set(thr), per)
    assert left == {"test_import"}  # most over budget stays throttled longest


def test_summary_real_queue_reports_runnable_under_budget(tmp_path):
    from core.agent.outcome import summary_doc

    root = _repo(tmp_path)
    rq = summary_doc(root)["real_queue"]
    assert rq["runnable_under_budget"] >= rq["selectable"] and "released_routes" in rq


def test_host_defaults_and_docs():
    d = json.loads((ROOT / "config/host_defaults.json").read_text())["defaults"]
    assert d["ETHER_MEMORY_V2"] == "1" and d["ETHER_MEMORY_AB"] == "1"
    assert d["ETHER_REPLY_FORMAT"] == "contract" and d["ETHER_ROUTE_MIN_RUNNABLE"] == "4"
    flags = (ROOT / "docs/FLAGS.md").read_text()
    for f in ("ETHER_MEMORY_V2", "ETHER_MEMORY_AB", "ETHER_MEMORY_K", "ETHER_MEMORY_CHARS", "ETHER_MEMORY_AVOID",
              "ETHER_REPLY_FORMAT", "ETHER_ROUTE_MIN_RUNNABLE", "ETHER_LINT_REPLY_FIT"):
        assert f"| \x60{f}\x60 |" in flags
    assert (ROOT / "docs/BATCH20.md").is_file()
    assert "Batch 20" in (ROOT / "docs/ROADMAP.md").read_text()


def test_replay_fixture_and_measures():
    from scripts import batch20_replay as b

    keeps = json.loads((ROOT / "tests/fixtures/batch20/kept_edits.json").read_text())
    rows = json.loads((ROOT / "tests/fixtures/batch18/rows.json").read_text())
    m = b.memory(keeps, rows)
    assert m["kept_edits"] == 11 and 0 < m["retrieval_hit_rate"] < 1
    assert m["block_tokens_max_est"] <= 900 / 3.3 + 1
    f = b.fmt_bench()
    assert f["stop_fp_cut"] == 0 and f["contract"] >= f["off"]
