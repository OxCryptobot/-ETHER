"""Batch 15: stale-span fix. Spans are re-anchored on the code the attempt edits right before the prompt,
a re-scan never inherits an old target's span, apply() relocates the shown text only on a unique match, and
the replay of the host's 70 recorded "no edit: stale span" attempts turns every reproduced one applicable."""
from __future__ import annotations

import json
import subprocess
from pathlib import Path

import pytest

from core.agent import goal_source as gs
from core.agent import span_edit as se

ROOT = Path(__file__).resolve().parents[1]
REL = "pkg/big.py"


def _src(n_body: int = 60, pre: str = "") -> str:
    body = "\n".join(f"    v{i} = x + {i}" for i in range(n_body))
    return pre + "import os\n\n\ndef big(x):\n" + body + "\n    return v0\n\n\ndef other():\n    return 1\n"


def _goal(root: Path, anchor: int = 30) -> dict:
    g = {"id": "fix_test_big", "kind": "fix_test", "file": REL, "symbol": "big", "nodeid": "tests/test_big.py::t"}
    sp = se.make_span(root, g, "", frame_line=anchor)
    assert sp and sp.get("span")
    return sp


@pytest.fixture
def tree(tmp_path, monkeypatch):
    monkeypatch.delenv("ETHER_SPAN_REBASE", raising=False)
    monkeypatch.setenv("ETHER_SPAN_EDIT", "1")
    (tmp_path / "pkg").mkdir()
    (tmp_path / REL).write_text(_src(), encoding="utf-8")
    return tmp_path


def _write(root: Path, text: str) -> None:
    (root / REL).write_text(text, encoding="utf-8")




def test_fresh_span_is_kept_and_carries_the_shown_text(tree):
    g = _goal(tree)
    g2, info = se.rebase(tree, g, fits=lambda _g: False)
    assert info["rebase"] == "fresh"
    assert (g2["span"]["start"], g2["span"]["end"], g2["span"]["sha"]) == (g["span"]["start"], g["span"]["end"],
                                                                           g["span"]["sha"])
    assert g2["span"]["text"] == se.span_text(tree, g)
    assert "rebased" not in g2["span"]


def test_lines_added_above_relocate_the_window_exactly(tree):
    g = _goal(tree)
    _write(tree, _src(pre="# a\n# b\n# c\n"))
    old = se.apply(tree, g, se.span_text(tree, g) + "  # edit")  # batch 14 behaviour: refused
    assert old == {"ok": False, "reason": "stale span"}
    g2, info = se.rebase(tree, g, fits=lambda _g: False)
    assert info["rebase"] == "relocated" and g2["span"]["start"] == g["span"]["start"] + 3
    shown = g2["span"]["text"]
    res = se.apply(tree, g2, shown.replace("v20 = x + 20", "v20 = x + 200"))
    assert res["ok"]
    assert "v20 = x + 200" in (tree / REL).read_text()


def test_target_that_now_fits_drops_the_span(tree):
    g = _goal(tree)
    _write(tree, _src(n_body=5))
    g2, info = se.rebase(tree, g, fits=lambda _g: True)
    assert info["rebase"] == "whole_function" and "span" not in g2
    assert g2["symbol"] == "big" and g2["id"] == g["id"]


def test_changed_window_is_rewindowed_on_current_text(tree):
    g = _goal(tree)
    _write(tree, _src().replace("x + 2", "x * 2"))  # every v2*, v2x line changed: no exact relocation
    g2, info = se.rebase(tree, g, fits=lambda _g: False)
    assert info["rebase"] == "rewindowed"
    sp = g2["span"]
    assert sp["sha"] == se.sha(se.span_text(tree, g2)) and sp["text"] == se.span_text(tree, g2)
    assert sp["end"] - sp["start"] == g["span"]["end"] - g["span"]["start"]
    assert sp["func_start"] < sp["start"] <= sp["end"] <= sp["func_end"]
    assert se.apply(tree, g2, sp["text"] + "  # edit")["ok"]


def test_apply_relocates_when_the_file_moves_after_the_prompt(tree):
    g2, _ = se.rebase(tree, _goal(tree), fits=lambda _g: False)
    _write(tree, _src(pre="# moved\n"))
    res = se.apply(tree, g2, g2["span"]["text"].replace("v22 = x + 22", "v22 = 0"))
    assert res["ok"] and res["relocated"] == "exact"
    lines = (tree / REL).read_text().splitlines()
    assert "    v22 = 0" in lines and "    v22 = x + 22" not in lines


def test_apply_relocates_whitespace_normalised(tree):
    g2, _ = se.rebase(tree, _goal(tree), fits=lambda _g: False)
    _write(tree, _src().replace(" = x + ", " =  x + "))
    res = se.apply(tree, g2, g2["span"]["text"] + "  # edit")
    assert res["ok"] and res["relocated"] == "normalised"


def test_ambiguous_relocation_is_refused(tree):
    g2, _ = se.rebase(tree, _goal(tree), fits=lambda _g: False)
    text = (tree / REL).read_text()
    block = g2["span"]["text"]
    # the shown block now appears twice inside big() and nowhere at its old place
    dup = text.replace("    return v0\n", block + "\n" + block + "\n    return v0\n", 1)
    _write(tree, "# shift\n" + dup.replace(block, "    pass  # gone", 1))
    assert (tree / REL).read_text().count(block) == 2
    assert se.apply(tree, g2, block + "  # edit") == {"ok": False, "reason": "stale span"}


def test_relocation_outside_the_target_is_refused(tree):
    g2, _ = se.rebase(tree, _goal(tree), fits=lambda _g: False)
    block = g2["span"]["text"]
    text = (tree / REL).read_text().replace(block, "    pass  # rewritten", 1)
    _write(tree, text + "\n\ndef elsewhere(x):\n" + block + "\n    return 0\n")
    assert se.apply(tree, g2, block + "  # edit") == {"ok": False, "reason": "stale span"}


def test_missing_target_is_not_rebased(tree):
    g = _goal(tree)
    _write(tree, "def other():\n    return 1\n")
    g2, info = se.rebase(tree, g, fits=lambda _g: True)
    assert info["rebase"] == "no_target" and g2 is g


def test_rebase_off_switch(tree, monkeypatch):
    monkeypatch.setenv("ETHER_SPAN_REBASE", "0")
    g = _goal(tree)
    _write(tree, _src(pre="# a\n"))
    g2, info = se.rebase(tree, g, fits=lambda _g: False)
    assert info["rebase"] == "off" and g2 is g


def test_merge_goal_drops_an_inherited_span():
    old = {"id": "g", "file": "core/pipeline.py", "symbol": "Pipeline.run", "via": "sbfl", "first_seen": "t0",
           "span": {"start": 1, "end": 30, "sha": "x"}, "suspicion": 0.9, "large_target": "a::b"}
    new = {"id": "g", "file": "core/registry.py", "symbol": "GemRegistry.register", "via": "sbfl"}
    m = gs.merge_goal(old, new)
    assert "span" not in m and "suspicion" not in m and "large_target" not in m
    assert m["file"] == "core/registry.py" and m["first_seen"] == "t0"
    again = gs.merge_goal(old, {**new, "span": {"start": 5, "end": 9, "sha": "y"}})
    assert again["span"]["sha"] == "y"
    # batch 14 merge kept it: that is the bug
    assert {**old, **new}["span"]["sha"] == "x"


def test_build_prompt_reads_code_from_the_attempt_tree(tmp_path, monkeypatch):
    live, scratch = tmp_path / "live", tmp_path / "scratch"
    for r, tag in ((live, "LIVE"), (scratch, "SCRATCH")):
        (r / "pkg").mkdir(parents=True)
        (r / REL).write_text(_src().replace("v5 = x + 5", f"v5 = '{tag}'"), encoding="utf-8")
    monkeypatch.setattr(gs, "_test_source", lambda root, nodeid: "")
    g = _goal(scratch, anchor=10)
    prompt = gs.build_prompt(live, g, None, code_root=scratch)
    assert "SCRATCH" in prompt and "LIVE" not in prompt


def test_sota_rebases_every_try_and_reprompts_once_on_stale():
    src = (ROOT / "core" / "agent" / "sota.py").read_text(encoding="utf-8")
    loop = src[src.index("reprompted = False"): src.index("lsp_block = _lsp_pregate(croot, goal, applied, trace)")]
    assert "span_edit.rebase(croot, goal" in loop
    assert "code_root=croot" in loop
    assert loop.count("tries += 1") == 1 and "not reprompted" in loop
    assert "CREATE_NEW_CONSOLE" not in src


def _has(rev: str) -> bool:
    return subprocess.run(["git", "-C", str(ROOT), "cat-file", "-e", rev], capture_output=True).returncode == 0


@pytest.mark.skipif(not _has("d0ce13e38e"), reason="needs the host commit history")
def test_replay_recorded_stale_rows_become_applicable():
    from scripts import span_replay as sr

    goals = json.loads(sr.FIXTURE.read_text(encoding="utf-8"))["goals"]
    rows = [  # three recorded host rows (artifacts/learning_summary.json history)
        {"ts": "2026-12-08T13:07:03.000000_00:00", "goal": "fix_test_handler_critique_recorded",
         "note": "no_edit:_stale_span", "reward01": 0, "via": "frame"},
        {"ts": "2026-12-08T14:08:37.193287_00:00", "goal": "fix_test_handler_scan_dirty_and_audit_rejected_clamps",
         "note": "no_edit:_stale_span", "reward01": 0, "via": "frame"},
        {"ts": "2026-12-08T13:00:00.000000_00:00", "goal": "fix_test_handler_audit_approved",
         "note": "regression", "reward01": 0, "via": "test_import"},
    ]
    rep = sr.replay(rows, goals)
    assert rep["stale_rows_recorded"] == 2
    assert rep["reproduced_stale_before"] == 2
    assert rep["after_applicable"] == 2 and rep["after_stale"] == 0


def test_fixture_covers_every_recorded_stale_goal():
    data = json.loads((ROOT / "tests" / "fixtures" / "batch15" / "stale_goals.json").read_text(encoding="utf-8"))
    assert len(data["goals"]) == 20
    rec = [g for g, e in data["goals"].items() if e.get("prior_reconstructed")]
    assert all(data["goals"][g]["prior"]["span"]["sha"] for g in rec)
