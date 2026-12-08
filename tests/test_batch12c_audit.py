"""Batch 12c fix 3: the next pass re-runs the dependents of the last K keeps and reverts a keep
its own edit broke, with a new commit (never a reset)."""
from __future__ import annotations

import json
import subprocess

import pytest

from core.agent import goal_source as gs
from core.agent import keep_guard, pass_budget

GOOD = "def f():\n    return 1\n\n\ndef g():\n    return 2\n"
BAD = "def f():\n    return 1\n\n\ndef g():\n    return 3\n"


def _git(root, *a):
    return subprocess.run(["git", "-c", "user.email=t@t", "-c", "user.name=t", *a], cwd=root, capture_output=True, text=True)


@pytest.fixture
def repo(tmp_path, monkeypatch, tmp_path_factory):
    for rel, text in {"pkg/__init__.py": "", "pkg/m.py": GOOD,
                      "tests/test_m.py": "from pkg.m import f, g\n\ndef test_f():\n    assert f() == 1\n\ndef test_g():\n    assert g() == 2\n"}.items():
        p = tmp_path / rel
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(text, encoding="utf-8")
    (tmp_path / ".gitignore").write_text("memory/\nartifacts/\n__pycache__/\n")
    _git(tmp_path, "init", "-q", "-b", "main")
    _git(tmp_path, "add", "-A")
    _git(tmp_path, "commit", "-qm", "base")
    monkeypatch.setenv("ETHER_KEEP_AUDIT", "1")
    monkeypatch.setenv("ETHER_KEEP_SMOKE", "")
    monkeypatch.setenv("ETHER_GATE_SANDBOX_DIR", str(tmp_path_factory.mktemp("gateaudit")))
    monkeypatch.setenv("ETHER_GATE_JAIL", "off")
    keep_guard._BEFORE_CACHE.clear()
    pass_budget.stop()
    return tmp_path


def _keep(root, new_text, parent_known=True):
    (root / "pkg/m.py").write_text(new_text, encoding="utf-8")
    _git(root, "commit", "-qam", "1650 host_main")  # the publish commit that carried the keep
    guard = {"suite": ["tests/test_m.py"], "parent_fail": []} if parent_known else None
    return keep_guard.record_keep(root, {"id": "fix_test_m", "kind": "fix_test", "file": "pkg/m.py"},
                                  {"pkg/m.py": GOOD}, None, guard)


def test_audit_reverts_a_keep_that_broke_a_dependent_with_a_new_commit(repo, monkeypatch):
    _keep(repo, BAD)
    entry_data = json.loads((repo / keep_guard.LEDGER).read_text())
    entry_data["keeps"][-1].update({"kind": "fix_test", "arm": "minimal", "bucket": "b"})
    (repo / keep_guard.LEDGER).write_text(json.dumps(entry_data))
    data = gs.load_index(repo)
    data["done"].append("fix_test_m")
    gs.save_index(repo, data)
    credited = []
    from core.agent import bandit

    monkeypatch.setattr(bandit, "record", lambda *a, **k: credited.append((a, k)))
    head_before = _git(repo, "rev-parse", "HEAD").stdout.strip()
    row = keep_guard.audit(repo)
    assert row["reverted"] == ["fix_test_m"]
    assert (repo / "pkg/m.py").read_text() == GOOD
    log = _git(repo, "log", "--format=%s", "-2").stdout.splitlines()
    assert log[0].startswith("keep-audit: revert fix_test_m (1 new failing tests)") and log[1] == "1650 host_main"
    assert _git(repo, "rev-parse", "HEAD~1").stdout.strip() == head_before  # a new commit on top, no reset
    assert _git(repo, "status", "--porcelain", "--", "pkg").stdout == ""
    assert credited and credited[0][0][3] == "minimal" and credited[0][0][4] == 0 and credited[0][1]["regressions"] == 1
    idx = gs.load_index(repo)
    assert "fix_test_m" not in idx["done"] and "fix_test_m" in idx["reverted"]
    s = keep_guard.summary(repo)
    assert s["totals"]["reverted"] == 1 and s["pending"] == 0 and s["events"][-1]["result"] == "reverted"
    assert keep_guard.audit(repo)["why"] == "nothing to audit"  # each keep once


def test_audit_runs_the_parent_when_the_ledger_has_no_parent_failures(repo):
    _keep(repo, BAD, parent_known=False)
    assert keep_guard.audit(repo)["reverted"] == ["fix_test_m"]


def test_clean_keep_changed_file_and_budget(repo):
    _keep(repo, GOOD.replace("return 1", "return  1"))
    assert keep_guard.audit(repo)["events"][0]["result"] == "clean"
    _keep(repo, BAD)
    (repo / "pkg/m.py").write_text(BAD + "\n# later edit\n")
    ev = keep_guard.audit(repo)["events"][0]
    assert ev["result"] == "changed since keep" and (repo / "pkg/m.py").read_text().endswith("# later edit\n")
    _keep(repo, BAD)
    pass_budget.start(now=0.0)  # long past the budget
    try:
        assert keep_guard.audit(repo)["why"] == "pass budget"
    finally:
        pass_budget.stop()
    assert keep_guard.summary(repo)["pending"] == 1


def test_audit_off_by_default(repo, monkeypatch):
    monkeypatch.delenv("ETHER_KEEP_AUDIT")
    assert keep_guard.audit(repo) == {"ran": False, "audited": 0, "reverted": [], "events": [], "why": "off"}


def test_learning_summary_publishes_keep_audit(repo):
    from core.agent import outcome

    _keep(repo, BAD)
    keep_guard.audit(repo)
    doc = outcome.summary_doc(repo)
    assert doc["keep_audit"]["totals"]["reverted"] == 1
    assert "blob" not in json.dumps(doc["keep_audit"])
