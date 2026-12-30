import json

import pytest

from core.agent import goal_source as gs
from core.agent import goal_supply as sup
from scripts import pull_recover
from tests.test_batch13_sync import _g, _origin_moves, _runner, _w, clones  # noqa: F401


JOB = "artifacts/jobs/pending/medic_hb_20261229_001500.json"


@pytest.mark.parametrize("mode", ["same", "behind", "diverged", "remote_changed"])
def test_sync_preserves_archived_job_deletion(clones, mode):  # noqa: F811
    _, seed, host = clones
    _origin_moves(seed, {JOB: '{"class": "fast"}\n'})
    _g(host, "pull", "-q", "--ff-only", "origin", "main")
    (host / JOB).unlink()
    _w(host, "artifacts/host_main.json", '{"v": "local"}\n')
    if mode == "behind":
        _origin_moves(seed, {"core/b.py": "B = 1\n"})
    elif mode == "diverged":
        _w(host, "core/local.py", "L = 1\n")
        _g(host, "add", "core/local.py")
        _g(host, "commit", "-q", "-m", "local")
        _origin_moves(seed, {"core/b.py": "B = 1\n"})
    elif mode == "remote_changed":
        _origin_moves(seed, {JOB: '{"class": "live"}\n'})

    row = pull_recover.reconcile(host, _runner(host), "git", allow_push=False)
    assert row["ok"], row
    assert (host / "artifacts/host_main.json").read_text() == '{"v": "local"}\n'
    if mode == "remote_changed":
        assert json.loads((host / JOB).read_text()) == {"class": "live"}
    else:
        assert not (host / JOB).exists()
        assert row["removed"] == [JOB]


def test_reserve_discovers_real_lint_and_does_not_repeat(tmp_path, monkeypatch):
    monkeypatch.delenv("ETHER_SUPPLY_LINT_RULES", raising=False)
    monkeypatch.setenv("ETHER_SUPPLY_AUTOGROW", "1")
    monkeypatch.setenv("ETHER_GOAL_SUPPLY", "1")
    monkeypatch.setenv("ETHER_QUEUE_FLOOR_N", "1")
    monkeypatch.setattr(sup, "variants", lambda root, data: [])
    monkeypatch.setattr(sup, "type_goals_fit", lambda root: [])
    monkeypatch.setattr(sup, "grow_goals", lambda root, data: [])
    _w(tmp_path, "core/sample.py",
       "def filtered(xs):\n"
       "    out = []\n"
       "    for x in xs:\n"
       "        out.append(x * 2)\n"
       "    return out\n")
    _w(tmp_path, "core/types_sample.py",
       "from typing import List\n\n"
       "def typed(a: List[int]):\n"
       "    return list(a)\n")
    (tmp_path / "scripts").mkdir()
    (tmp_path / "gems").mkdir()

    monkeypatch.setenv("ETHER_SUPPLY_AUTOGROW", "0")
    assert sup.generate(tmp_path, force=True)["added"] == 0

    monkeypatch.setenv("ETHER_SUPPLY_AUTOGROW", "1")
    monkeypatch.setenv("ETHER_SUPPLY_LINT_RULES", "")
    assert sup.generate(tmp_path, force=True)["added"] == 0
    monkeypatch.delenv("ETHER_SUPPLY_LINT_RULES")

    first = sup.generate(tmp_path, force=True, cap=20)
    assert first["added"] > 0 and first["reserve_tier"] == 1, first
    assert gs.why_blocked(tmp_path)["selectable"] == first["added"]

    assert sup.generate(tmp_path, force=True, cap=20)["added"] == 0
    data = gs.load_index(tmp_path)
    data["done"].extend(first["ids"])
    gs.save_index(tmp_path, data)

    second = sup.generate(tmp_path, force=True, cap=20)
    assert second["added"] > 0 and second["reserve_tier"] == 2, second
    third = sup.generate(tmp_path, force=True, cap=20)
    assert third["added"] == 0


def test_primary_supply_takes_precedence(tmp_path, monkeypatch):
    monkeypatch.delenv("ETHER_SUPPLY_LINT_RULES", raising=False)
    monkeypatch.setenv("ETHER_SUPPLY_AUTOGROW", "1")
    monkeypatch.setenv("ETHER_GOAL_SUPPLY", "1")
    monkeypatch.setattr(sup, "variants", lambda root, data: [])
    monkeypatch.setattr(sup, "type_goals_fit", lambda root: [])
    monkeypatch.setattr(sup, "grow_goals", lambda root, data: [])
    monkeypatch.setattr(sup, "lint_ext", lambda root: [{"id": "primary"}])
    monkeypatch.setattr(gs, "lint_goals", lambda *a, **kw: pytest.fail("reserve scan should not run"))
    monkeypatch.setattr(gs, "tractability", lambda root, g: 1)
    row = sup.generate(tmp_path, force=True)
    assert row["ids"] == ["primary"]
    assert "reserve_tier" not in row
