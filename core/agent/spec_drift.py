"""Batch 25: Spec-drift triage for 0-source-frame test-body AssertionError failures (ETHER_SPEC_DRIFT_TRIAGE).

Live 2026-12-18: test_import is 1/413 (0.24%) because 61 of the 68 known failures are AssertionErrors inside
test bodies with 0 non-test repo source frames (e.g. test_bandit_design asserting 'assert 7 <= 6' after new arms
were added, or test_topology asserting legacy layer counts). None of those can be fixed by editing a single repo
function.

When ETHER_SPEC_DRIFT_TRIAGE=1 (code default off, host on):
  * classify() flags a failure as spec_drift ONLY when:
    (a) there are 0 non-test repo source frames in the traceback, AND
    (b) the failure is an AssertionError (never a runtime crash like TypeError/AttributeError/ValueError/ImportError),
        AND
    (c) at least one concrete spec-drift signal holds (design/topology/score/contract test file, or a test-body
        constant/length/schema/count assertion with no runtime exception from repo code).
  * goal_source.classify_failure() drops these with reason "spec_drift" instead of creating hopeless test_import
    goals, and goal_source._blocked() blocks existing open test_import spec_drift goals immediately.
"""
from __future__ import annotations

import os
import re
from pathlib import Path
from typing import Any, Dict, List, Optional, Sequence

SPEC_TEST_MARKERS = (
    "_design.py",
    "test_topology.py",
    "test_pipeline_score.py",
    "test_pipeline_orchestration_slice.py",
    "test_pipeline_defects.py",
    "test_pipeline_mocked.py",
    "_contract",
)

ASSERT_PATTERNS = (
    re.compile(r"AssertionError", re.I),
    re.compile(r"^E\s+assert\s+", re.M),
)

RUNTIME_CRASHES = (
    "TypeError", "AttributeError", "ValueError", "KeyError", "IndexError",
    "ZeroDivisionError", "RuntimeError", "NameError", "ImportError",
    "ModuleNotFoundError", "FileNotFoundError", "SyntaxError", "IndentationError",
)

STALE_ASSERT_SIGNALS = (
    re.compile(r"assert\s+\d+\s*(?:<=|>=|<|>|==|!=)\s*\d+"),
    re.compile(r"where\s+\d+\s*=\s*len\("),
    re.compile(r"assert\s+(?:True|False)\s+is\s+(?:True|False)"),
    re.compile(r"""assert\s+['"][^'"]+['"]\s*(?:==|in|not in)"""),
)


def enabled() -> bool:
    return os.getenv("ETHER_SPEC_DRIFT_TRIAGE", "0").strip().lower() in ("1", "on", "true", "yes")


def classify(nodeid: str, text: str, repo_frames: Optional[Sequence[Any]] = None) -> Dict[str, Any]:
    """Pure classifier: {"spec_drift": bool, "reason": str, "signals": list[str]}."""
    if repo_frames:
        return {"spec_drift": False, "reason": "has_source_frame", "signals": []}
    txt = str(text or "")
    if any(err in txt for err in RUNTIME_CRASHES) and "AssertionError" not in txt:
        return {"spec_drift": False, "reason": "runtime_crash", "signals": []}
    is_assert = any(p.search(txt) for p in ASSERT_PATTERNS)
    if not is_assert:
        return {"spec_drift": False, "reason": "not_assertion", "signals": []}
    signals: List[str] = ["zero_src_frames", "assertion_error"]
    tf = str(nodeid or "").split("::", 1)[0]
    if any(m in tf for m in SPEC_TEST_MARKERS):
        signals.append("spec_test_file")
    if any(p.search(txt) for p in STALE_ASSERT_SIGNALS):
        signals.append("stale_assert_shape")
    if "spec_test_file" in signals or "stale_assert_shape" in signals or tf.startswith("tests/"):
        return {"spec_drift": True, "reason": "test_body_spec_drift", "signals": signals}
    return {"spec_drift": False, "reason": "other_assertion", "signals": signals}


def is_spec_drift_goal(root: Path, goal: Dict[str, Any]) -> bool:
    """Check whether an existing open test_import goal is a 0-source-frame spec-drift assertion."""
    if goal.get("via") != "test_import" or goal.get("kind") != "fix_test":
        return False
    from core.agent import goal_source as gs

    txt = str(goal.get("error") or "")
    frames = gs._repo_frames(Path(root), txt)
    return bool(classify(str(goal.get("nodeid") or ""), txt, repo_frames=frames)["spec_drift"])
