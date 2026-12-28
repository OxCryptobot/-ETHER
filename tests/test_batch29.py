"""Batch 29 tests: adaptive exemplar relevance gate, AST type_check context,
grounded test_growth runtime oracle probe, and surgical error-line localization."""
from __future__ import annotations

import ast
import subprocess
from unittest.mock import patch

from core import winhide
from core.agent import agentic_ctx, experience, goal_source, test_growth


# ---------------------------------------------------------------- Pillar 1: ETHER_MEMORY_STRICT_MATCH

def _sample_rows():
    return [
        {
            "id": "lint_SIM103_other_fn",
            "via": "lint",
            "kind": "lint",
            "rule": "SIM103",
            "file": "core/other.py",
            "symbol": "other_fn",
            "tokens": ["return", "cond", "bool", "flag", "check"],
            "diff": "- if cond:\n-     return True\n- return False\n+ return bool(cond)",
            "ts": "2026-12-20T00:00:00Z",
        },
        {
            "id": "lint_F841_unused_var",
            "via": "lint",
            "kind": "lint",
            "rule": "F841",
            "file": "core/other2.py",
            "symbol": "unused_fn",
            "tokens": ["return", "cond", "bool", "flag", "check"],
            "diff": "- x = 1\n+ return cond",
            "ts": "2026-12-21T00:00:00Z",
        },
        {
            "id": "type_union_attr_some_fn",
            "via": "type_check",
            "kind": "lint",
            "rule": "mypy:union-attr",
            "file": "core/other3.py",
            "symbol": "some_fn",
            "tokens": ["return", "cond", "bool", "flag", "check"],
            "diff": "- return x.strip()\n+ return x.strip() if x else ''",
            "ts": "2026-12-22T00:00:00Z",
        },
        {
            "id": "lint_SIM103_low_overlap",
            "via": "lint",
            "kind": "lint",
            "rule": "SIM103",
            "file": "core/unrelated.py",
            "symbol": "unrelated_fn",
            "tokens": ["zzz", "qqq", "www"],
            "diff": "- pass\n+ return True",
            "ts": "2026-12-23T00:00:00Z",
        },
    ]


def test_strict_match_default_off_and_filters_noise(monkeypatch, tmp_path):
    goal = {
        "id": "lint_SIM103_target_fn",
        "via": "lint",
        "kind": "lint",
        "rule": "SIM103",
        "file": "core/target.py",
        "symbol": "target_fn",
        "error": "Return the negated condition directly [SIM103] cond bool flag check",
    }
    rows = _sample_rows()

    monkeypatch.delenv("ETHER_MEMORY_STRICT_MATCH", raising=False)
    assert experience.strict_match_on() is False
    loose = experience.retrieve(tmp_path, goal, kk=3, rows=rows)
    assert len(loose) >= 2

    monkeypatch.setenv("ETHER_MEMORY_STRICT_MATCH", "1")
    monkeypatch.setenv("ETHER_MEMORY_SHARPEN", "1")
    monkeypatch.setenv("ETHER_MEMORY_MIN_SCORE", "0.35")
    assert experience.strict_match_on() is True
    strict = experience.retrieve(tmp_path, goal, kk=3, rows=rows)
    assert [r["id"] for r in strict] == ["lint_SIM103_other_fn"]
    assert experience.LAST_FILTER_STATS["dropped_route"] == 1
    assert experience.LAST_FILTER_STATS["dropped_code"] == 1
    assert experience.LAST_FILTER_STATS["dropped_score"] == 1
    assert experience.LAST_FILTER_STATS["kept"] == 1


# ---------------------------------------------------------------- Pillar 2: ETHER_TYPE_AST_CONTEXT

def test_type_ast_context_extracts_scope_callee_and_class(monkeypatch, tmp_path):
    (tmp_path / "models.py").write_text(
        "class Item:\n"
        "    name: str\n"
        "    count: int\n"
        "    def label(self) -> str:\n"
        "        return self.name\n",
        encoding="utf-8",
    )
    (tmp_path / "worker.py").write_text(
        "from typing import Optional\n"
        "from models import Item\n\n"
        "def fetch_item(key: str) -> Optional[Item]:\n"
        "    return None\n\n"
        "def render(key: str) -> str:\n"
        "    it = fetch_item(key)\n"
        "    return it.label()\n",
        encoding="utf-8",
    )
    goal = {
        "id": "type_union_attr_worker_render",
        "via": "type_check",
        "kind": "lint",
        "checker": "mypy",
        "rule": "mypy:union-attr",
        "file": "worker.py",
        "symbol": "render",
        "line": 9,
        "error": 'worker.py:9: error: Item "None" of "Optional[Item]" has no attribute "label"  [union-attr]',
    }

    monkeypatch.delenv("ETHER_TYPE_AST_CONTEXT", raising=False)
    assert agentic_ctx.type_ast_context_on() is False
    prompt_off = goal_source.build_prompt(tmp_path, goal, code_root=tmp_path)
    assert "Type context:" not in prompt_off

    monkeypatch.setenv("ETHER_TYPE_AST_CONTEXT", "1")
    monkeypatch.setenv("ETHER_TYPE_AST_CHARS", "450")
    assert agentic_ctx.type_ast_context_on() is True
    tctx = agentic_ctx.type_ast_context(tmp_path, goal)
    assert tctx.startswith("Type context:\n")
    assert len(tctx) <= 450
    assert "key: str" in tctx
    assert "def fetch_item(key: str) -> Optional[Item]" in tctx
    assert "class Item:" in tctx

    prompt_on = goal_source.build_prompt(tmp_path, goal, code_root=tmp_path)
    assert "Type context:" in prompt_on

    lint_goal = {**goal, "via": "lint", "checker": "ruff", "rule": "SIM103"}
    assert agentic_ctx.type_ast_context(tmp_path, lint_goal) == ""


# ---------------------------------------------------------------- Pillar 3: ETHER_GROW_ORACLE_PROBE

def test_oracle_safety_skips_unsafe_functions():
    safe_tree = ast.parse("def add(x: int, y: int) -> int:\n    return x + y\n")
    assert test_growth._is_safe_to_probe(safe_tree.body[0]) is True

    for src in (
        "def bad_open(p: str):\n    return open(p).read()\n",
        "def bad_sub(cmd: str):\n    return subprocess.run(cmd)\n",
        "def bad_os(cmd: str):\n    return os.system(cmd)\n",
        "def bad_write(p):\n    p.write_text('x')\n",
        "def bad_root(root):\n    return str(root)\n",
        "def bad_gen(x: int):\n    yield x\n",
    ):
        node = ast.parse(src).body[0]
        assert test_growth._is_safe_to_probe(node) is False, src


def test_oracle_probe_runs_windowless_and_injects_examples(monkeypatch, tmp_path):
    (tmp_path / "pkg").mkdir()
    (tmp_path / "pkg" / "__init__.py").write_text("", encoding="utf-8")
    (tmp_path / "pkg" / "calc.py").write_text(
        "def classify(n: int) -> str:\n"
        "    if n < 0:\n"
        "        return 'neg'\n"
        "    if n == 0:\n"
        "        return 'zero'\n"
        "    return 'pos'\n",
        encoding="utf-8",
    )
    goal = {
        "id": "grow_calc_classify",
        "kind": "grow_test",
        "via": "test_growth",
        "file": "pkg/calc.py",
        "symbol": "classify",
        "test_file": "tests/grown/test_grown_pkg_calc_classify.py",
    }

    monkeypatch.delenv("ETHER_GROW_ORACLE_PROBE", raising=False)
    assert test_growth.oracle_probe_on() is False
    p_off = test_growth.prompt(tmp_path, goal)
    assert "Observed runtime examples" not in p_off

    monkeypatch.setenv("ETHER_GROW_ORACLE_PROBE", "1")
    monkeypatch.setenv("ETHER_GROW_ORACLE_CHARS", "320")
    assert test_growth.oracle_probe_on() is True

    ob = test_growth.probe_oracle(tmp_path, goal)
    assert "Observed runtime examples (verified on current code):" in ob
    assert len(ob) <= 320
    assert "classify(0) == 'zero'" in ob
    assert "classify(1) == 'pos'" in ob
    assert "classify(-1) == 'neg'" in ob

    # Verify Windows path applies winhide.hidden_kwargs (CREATE_NO_WINDOW)
    seen_kw = {}

    def fake_run(*args, **kwargs):
        seen_kw.update(kwargs)
        return subprocess.CompletedProcess(args[0], 0, stdout='[]', stderr='')

    with patch("core.winhide.enabled", return_value=True), \
         patch("core.agent.test_growth.subprocess.run", side_effect=fake_run):
        test_growth.probe_oracle(tmp_path, goal)
    assert seen_kw.get("creationflags", 0) & winhide.CREATE_NO_WINDOW

    p_on = test_growth.prompt(tmp_path, goal)
    assert "Observed runtime examples (verified on current code):" in p_on


# ---------------------------------------------------------------- Pillar 4: ETHER_LOCALIZE_ERROR_SPAN

def test_localize_error_span_prompt_only_and_stripped_on_extract(monkeypatch, tmp_path):
    src = (
        "def is_valid(x: int) -> bool:\n"
        "    if x > 0:\n"
        "        return True\n"
        "    return False\n"
    )
    target = tmp_path / "mod.py"
    target.write_text(src, encoding="utf-8")
    goal = {
        "id": "lint_SIM103_mod_is_valid",
        "kind": "lint",
        "via": "lint",
        "rule": "SIM103",
        "file": "mod.py",
        "symbol": "is_valid",
        "line": 2,
        "error": "mod.py:2:5: SIM103 Return the condition x > 0 directly",
    }

    monkeypatch.delenv("ETHER_LOCALIZE_ERROR_SPAN", raising=False)
    assert goal_source.localize_error_span_on() is False
    p_off = goal_source.build_prompt(tmp_path, goal, code_root=tmp_path)
    assert "# <-- TARGET ERROR:" not in p_off

    monkeypatch.setenv("ETHER_LOCALIZE_ERROR_SPAN", "1")
    assert goal_source.localize_error_span_on() is True
    p_on = goal_source.build_prompt(tmp_path, goal, code_root=tmp_path)
    assert "if x > 0:  # <-- TARGET ERROR: SIM103" in p_on
    assert "Keep your edit minimal and focused on the marked line." in p_on
    assert target.read_text(encoding="utf-8") == src

    echoed = "def is_valid(x: int) -> bool:\n    return x > 0  # <-- TARGET ERROR: SIM103\n"
    extracted = goal_source.extract_function(echoed, "is_valid")
    assert "# <-- TARGET ERROR:" not in extracted
    assert "return x > 0" in extracted
