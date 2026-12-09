"""Batch 12c: the three edits the honest gate kept on the 1650 (Dec 7-8 2026) are rejected now.

Fixtures (tests/fixtures/batch12c/*.py.txt) are the exact parent / kept texts of
a7424b5a32 core/registry.py, 9ac3bf84e4 scripts/ether_evolve.py, d0ce13e38e core/loop/handlers/verify.py."""
from __future__ import annotations

import json
from pathlib import Path

import pytest

from core.agent import goal_source as gs
from core.agent import keep_guard, outcome, sota

FIX = Path(__file__).resolve().parent / "fixtures" / "batch12c"


def _pair(name):
    return (FIX / f"{name}_parent.py.txt").read_text(encoding="utf-8"), (FIX / f"{name}_kept.py.txt").read_text(encoding="utf-8")


@pytest.fixture
def struct_on(monkeypatch):
    monkeypatch.setenv("ETHER_KEEP_STRUCT", "1")
    monkeypatch.setenv("ETHER_KEEP_F821", "0")  # the ruff check has its own test


def test_registry_kept_edit_is_a_dropped_state_write(struct_on):
    o, a = _pair("registry")
    res = keep_guard.structural(o, a, {"id": "fix_test_pipeline_plan_failure"}, rel="core/registry.py")
    assert not res["ok"]
    assert any("no longer updates self._gems" in r and "get" in r for r in res["reasons"])


def test_evolve_kept_edit_is_a_constant_return_stub(struct_on):
    o, a = _pair("ether_evolve")
    res = keep_guard.structural(o, a, {"id": "fix_test_evolve_cycle_does_not_write_attach"}, rel="scripts/ether_evolve.py")
    assert not res["ok"] and any(r.startswith("cycle() is now a constant return") for r in res["reasons"])


def test_verify_kept_edit_deletes_most_of_the_file(struct_on):
    o, a = _pair("verify")
    res = keep_guard.structural(o, a, {"id": "lint_F821_verify_VerificationHandler_run"}, rel="core/loop/handlers/verify.py")
    assert not res["ok"]
    assert any(r.startswith("deletes 69%") for r in res["reasons"])
    assert any("VerificationHandler.run() shrinks" in r for r in res["reasons"])


def test_registry_new_undefined_name_via_ruff(monkeypatch):
    if keep_guard.undefined_names("x = 1\n") is None:
        pytest.skip("ruff not installed")
    o, a = _pair("registry")
    res = keep_guard.structural(o, a, {"id": "g"}, rel="core/registry.py")
    assert any(r == "adds undefined name Plan" for r in res["reasons"])


def test_ordinary_fixes_pass_and_an_asked_deletion_is_allowed(struct_on):
    for name in ("registry", "ether_evolve", "verify"):
        o, _ = _pair(name)
        assert keep_guard.structural(o, o.replace("\n\n\n", "\n\n\n# note\n", 1), {"id": "g"}, rel="m.py")["ok"]
    small = "def f(a):\n    x = a + 1\n    y = x * 2\n    return y\n"
    assert keep_guard.structural(small, small.replace("* 2", "* 3"), {"id": "g"}, rel="m.py")["ok"]
    o, a = _pair("ether_evolve")
    res = keep_guard.structural(o, a, {"id": "g", "task": "replace cycle() with a stub for now"}, rel="m.py")
    assert res["ok"] and res["asked"] and res["reasons"]


def test_stub_kinds():
    import ast

    for body, kind in (("pass", "pass"), ("...", "..."), ("return {'ok': True}", "a constant return"),
                       ("raise NotImplementedError()", "raise NotImplementedError"), ("return x", "")):
        fn = ast.parse(f"def f():\n    '''doc'''\n    {body}\n").body[0]
        assert keep_guard.stub_kind(fn) == kind


def _write(root: Path, files):
    for rel, text in files.items():
        p = root / rel
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(text, encoding="utf-8")


def test_dependents_finds_imports_package_imports_path_refs_and_names(tmp_path):
    _write(tmp_path, {
        "core/__init__.py": "", "core/loop/__init__.py": "", "core/loop/handlers/__init__.py": "",
        "core/loop/handlers/verify.py": "X = 1\n",
        "tests/test_a.py": "from core.loop.handlers.verify import X\n",
        "tests/test_b.py": "from core.loop.handlers import (\n    other,\n    verify,\n)\n",
        "tests/test_c.py": "MOD = 'core.loop.handlers.verify'\n",
        "tests/test_d.py": "P = 'core/loop/handlers/verify.py'\n",
        "tests/test_loop_verify.py": "# named after the module\n",
        "tests/test_e.py": "import json\n",
        "tests/test_verifyx.py": "# token verifyx is not verify\n",
    })
    got = keep_guard.dependents(tmp_path, "core/loop/handlers/verify.py")
    assert sorted(got) == ["tests/test_a.py", "tests/test_b.py", "tests/test_c.py", "tests/test_d.py", "tests/test_loop_verify.py"]


def test_new_failures_counts_new_fails_and_vanished_ids_only():
    before = {"t::a": "pass", "t::b": "fail", "t::c": "pass", "t::d": "skip"}
    after = {"t::a": "fail", "t::b": "fail", "t::d": "skip", "t::e": "fail"}
    assert keep_guard.new_failures(before, after) == ["t::a", "t::c", "t::e"]


SCHEMAS = ("class Envelope:\n    pass\n\n\nclass ResponseEnvelope:\n    def __init__(self, **kw):\n        self.__dict__.update(kw)\n\n\n"
           "class GemError:\n    def __init__(self, **kw):\n        self.__dict__.update(kw)\n\n\nclass GemErrorType:\n    NOT_FOUND = 'nf'\n    RUNTIME = 'rt'\n")


def _registry_repo(root: Path) -> Path:
    parent, _ = _pair("registry")
    _write(root, {
        "core/__init__.py": "", "core/schemas.py": SCHEMAS, "core/registry.py": parent,
        # the PC blind spot: a host flag in the environment makes the gate's own baseline see this as failing
        "tests/test_registry.py": ("import os\nfrom core.registry import GemRegistry\n\n\n"
                                   "def test_list_gems_after_register():\n"
                                   "    assert not os.environ.get('ETHER_HOSTFLAG_12C')\n"
                                   "    reg = GemRegistry()\n    reg.register('clear-quartz', object())\n"
                                   "    assert 'clear-quartz' in reg.list_gems()\n\n\n"
                                   "def test_missing():\n    assert GemRegistry().get('nope') is None\n"),
        "tests/test_pipeline_errors.py": ("from core.registry import GemRegistry\n\n\n"
                                          "def test_pipeline_plan_failure():\n    reg = GemRegistry()\n"
                                          "    reg.register('selenite', object())\n    assert reg.get('selenite') is None\n"),
    })
    (root / "artifacts").mkdir(exist_ok=True)
    return root


@pytest.fixture
def real_runs(monkeypatch, tmp_path_factory):
    monkeypatch.setenv("ETHER_GATE_SANDBOX_DIR", str(tmp_path_factory.mktemp("gate12c")))
    monkeypatch.setenv("ETHER_GATE_JAIL", "off")
    monkeypatch.setenv("ETHER_KEEP_SMOKE", "")
    keep_guard._BEFORE_CACHE.clear()


def test_registry_case_gate_blind_with_host_env_keep_guard_rejects(tmp_path, monkeypatch, real_runs):
    root = _registry_repo(tmp_path)
    parent, kept = _pair("registry")
    goal = {"id": "fix_test_pipeline_plan_failure", "kind": "fix_test", "file": "core/registry.py",
            "test_file": "tests/test_pipeline_errors.py", "nodeid": "tests/test_pipeline_errors.py::test_pipeline_plan_failure"}
    suite = ["tests/test_pipeline_errors.py", "tests/test_registry.py"]
    monkeypatch.setenv("ETHER_HOSTFLAG_12C", "1")  # a user-wide host flag (setx) reaches the gate run
    base = gs.run_pytest(root, suite, timeout=120)["status"]
    assert base["tests/test_registry.py::test_list_gems_after_register"] == "fail"  # baseline already "failing"
    (root / "core/registry.py").write_text(kept, encoding="utf-8")
    verdict = gs.gate(root, goal, base, suite)
    assert verdict["ok"] is True and verdict["n_regressions"] == 0  # how the 1650 kept it
    kg = keep_guard.check(root, goal, {"core/registry.py": parent})
    assert kg["ok"] is False
    assert kg["new"] == ["tests/test_registry.py::test_list_gems_after_register"]
    assert (root / "core/registry.py").read_text(encoding="utf-8") == kept  # the edit is still on disk after the parent run


def test_keep_guard_passes_a_real_fix_and_caches_the_parent_run(tmp_path, monkeypatch, real_runs):
    root = _registry_repo(tmp_path)
    parent, _ = _pair("registry")
    goal = {"id": "g", "file": "core/registry.py", "test_file": "tests/test_pipeline_errors.py"}
    fixed = parent.replace("    def get(self, name: str):", "    def get(self, name: str):\n        if name == 'selenite':\n            return None", 1)
    assert fixed != parent
    (root / "core/registry.py").write_text(fixed, encoding="utf-8")
    calls = []
    real = keep_guard._run
    monkeypatch.setattr(keep_guard, "_run", lambda r, s: calls.append(1) or real(r, s))
    assert keep_guard.check(root, goal, {"core/registry.py": parent})["ok"] is True
    assert keep_guard.check(root, goal, {"core/registry.py": parent})["ok"] is True
    assert len(calls) == 3  # parent once, edited twice


@pytest.mark.parametrize("res,why", [({"rc": -9, "timeout": True, "status": {}}, "timeout"),
                                     ({"rc": 0, "status": {}}, "no test results")])
def test_timeout_or_empty_run_is_a_reject(tmp_path, monkeypatch, res, why):
    _write(tmp_path, {"pkg/__init__.py": "", "pkg/m.py": "X = 1\n", "tests/test_m.py": "from pkg.m import X\n"})
    keep_guard._BEFORE_CACHE.clear()
    monkeypatch.setattr(keep_guard, "_run", lambda r, s: dict(res))
    kg = keep_guard.check(tmp_path, {"id": "g", "file": "pkg/m.py"}, {"pkg/m.py": "X = 0\n"})
    assert kg["ok"] is False and kg["why"].endswith(why)


def test_dependent_without_results_and_too_many_dependents_reject(tmp_path, monkeypatch):
    _write(tmp_path, {"pkg/__init__.py": "", "pkg/m.py": "X = 1\n", "tests/test_m.py": "from pkg.m import X\n",
                      "tests/test_n.py": "from pkg.m import X\n"})
    keep_guard._BEFORE_CACHE.clear()
    monkeypatch.setenv("ETHER_KEEP_SMOKE", "")
    monkeypatch.setattr(keep_guard, "_run", lambda r, s: {"rc": 0, "status": {"tests/test_m.py::t": "pass"}})
    kg = keep_guard.check(tmp_path, {"id": "g", "file": "pkg/m.py"}, {"pkg/m.py": "X = 0\n"})
    assert kg["ok"] is False and kg["why"] == "no results for tests/test_n.py"
    monkeypatch.setenv("ETHER_KEEP_DEPS_MAX", "1")
    assert "exceed ETHER_KEEP_DEPS_MAX=1" in keep_guard.check(tmp_path, {"id": "g", "file": "pkg/m.py"}, {"pkg/m.py": ""})["why"]


def test_clean_env_drops_host_flags_but_keeps_test_state(monkeypatch, tmp_path):
    monkeypatch.setenv("ETHER_SWARM", "1")
    env = gs.test_env(tmp_path, tmp_path / "s", clean=True)
    assert "ETHER_SWARM" not in env and env["ETHER_TEST_STATE_ROOT"] == str(tmp_path / "s")
    assert gs.test_env(tmp_path, tmp_path / "s")["ETHER_SWARM"] == "1"  # the gate run as before


# ---------------------------------------------------------------- wired into sota._attempt_real

GOAL = {"id": "fix_test_m", "kind": "fix_test", "file": "pkg/m.py", "symbol": "f", "symbol_kind": "function",
        "test_file": "tests/test_m.py", "nodeid": "tests/test_m.py::test_f"}
BODY = "def f():\n    a = 1\n    b = a + 1\n    c = b * 2\n    return c\n"


def _sota_repo(tmp_path: Path) -> Path:
    _write(tmp_path, {"pkg/__init__.py": "", "pkg/m.py": BODY,
                      "tests/test_m.py": "from pkg.m import f\n\ndef test_f():\n    assert f() == 5\n"})
    (tmp_path / "artifacts").mkdir(exist_ok=True)
    return tmp_path


def _attempt(root, monkeypatch, reply, gate_ok=True):
    runs = []
    monkeypatch.setattr(gs, "guard_suite", lambda r, g: ["tests/test_m.py"])
    monkeypatch.setattr(gs, "run_pytest", lambda r, a, **k: {"ok": False, "rc": 1, "status": {GOAL["nodeid"]: "fail"},
                                                             "fail": {}, "secs": 1.0})
    monkeypatch.setattr(gs, "gate", lambda *a, **k: runs.append("GATE") or {
        "ok": gate_ok, "target_ok": gate_ok, "regressions": [], "n_regressions": 0, "tail": "", "suite_n": 3,
        "siblings_failing": []})
    pick = outcome.Pick(arm="minimal", propensity=1.0, reason="t", context={}, bucket="b", kind="fix_test")
    res = sota._attempt_real(root, lambda p, **k: reply, dict(GOAL), pick, {})
    return res, pick, runs


def test_attempt_blocks_a_stub_before_the_gate(tmp_path, monkeypatch):
    root = _sota_repo(tmp_path)
    monkeypatch.setenv("ETHER_KEEP_STRUCT", "1")
    monkeypatch.setenv("ETHER_KEEP_F821", "0")
    res, pick, runs = _attempt(root, monkeypatch, "```python\ndef f():\n    return 5\n```\n")
    assert res["ok"] is False and res["note"].startswith("structure blocked: f() is now a constant return")
    assert "GATE" not in runs and (root / "pkg/m.py").read_text() == BODY
    row = outcome.record(root, pick, res)
    assert row["keep_struct"].startswith("f() is now a constant return")


def test_attempt_rejects_when_the_keep_guard_finds_new_failures(tmp_path, monkeypatch):
    root = _sota_repo(tmp_path)
    monkeypatch.setenv("ETHER_KEEP_GUARD", "1")
    monkeypatch.setattr(keep_guard, "check", lambda r, g, o: {"ok": False, "why": "1 new failing: tests/test_x.py::t",
                                                             "new": ["tests/test_x.py::t"], "n_new": 1})
    res, pick, runs = _attempt(root, monkeypatch, "```python\ndef f():\n    a = 2\n    b = a + 1\n    c = b + 2\n    return c\n```\n")
    assert "GATE" in runs and res["ok"] is False and res["note"] == "keep guard: 1 new failing: tests/test_x.py::t"
    assert (root / "pkg/m.py").read_text() == BODY
    assert keep_guard.summary(root)["totals"]["rejected_dependents"] == 1


def test_attempt_keeps_and_ledgers_when_everything_passes(tmp_path, monkeypatch):
    root = _sota_repo(tmp_path)
    for k in ("ETHER_KEEP_STRUCT", "ETHER_KEEP_GUARD", "ETHER_KEEP_AUDIT"):
        monkeypatch.setenv(k, "1")
    monkeypatch.setenv("ETHER_KEEP_F821", "0")
    monkeypatch.setattr(keep_guard, "check", lambda r, g, o: {"ok": True, "why": "", "new": [], "n_new": 0,
                                                             "suite": ["tests/test_m.py"], "parent_fail": [GOAL["nodeid"]]})
    res, pick, _ = _attempt(root, monkeypatch, "```python\ndef f():\n    a = 2\n    b = a + 1\n    c = b + 2\n    return c\n```\n")
    assert res["ok"] is True
    led = json.loads((root / keep_guard.LEDGER).read_text())
    e = led["keeps"][-1]
    assert e["goal"] == "fix_test_m" and e["arm"] == "minimal" and e["parent_known"] and e["suite"] == ["tests/test_m.py"]
    assert (root / keep_guard.BLOBS / e["files"][0]["blob"]).read_text() == BODY
    assert "_keep_guard_full" not in pick.trace


def test_flags_docs_and_host_defaults():
    import re

    root = Path(__file__).resolve().parents[1]
    table = (root / "docs/FLAGS.md").read_text(encoding="utf-8")
    flags = set(re.findall(r"\"(ETHER_KEEP_[A-Z0-9_]*)\"", (root / "core/agent/keep_guard.py").read_text(encoding="utf-8")))
    assert flags and not sorted(f for f in flags if f not in table)
    d = json.loads((root / "config/host_defaults.json").read_text())["defaults"]
    assert d["ETHER_KEEP_STRUCT"] == d["ETHER_KEEP_GUARD"] == d["ETHER_KEEP_AUDIT"] == "1"
    assert (root / "docs/BATCH12C.md").is_file()
