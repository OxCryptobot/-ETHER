"""Batch 14 item 4: filler (describe_* and constant ids) and the legacy ladder cannot dominate the SOTA score;
the five stub keeps the keep audit traced are not counted."""
from __future__ import annotations

import json
from pathlib import Path

import pytest

from core.agent import sota

ROOT = Path(__file__).resolve().parents[1]
LIVE = json.loads((ROOT / "tests" / "fixtures" / "batch14" / "sota_goals.json").read_text())


@pytest.fixture(autouse=True)
def _env(monkeypatch):
    for k in ("ETHER_SOTA_FILLER_SHARE", "ETHER_SOTA_DESCRIBE", "ETHER_SOTA_LEGACY"):
        monkeypatch.delenv(k, raising=False)


def test_live_composition_and_capped_score():
    assert len(LIVE) == 104
    old = sota.score(LIVE)  # code default: uncapped, the batch 1-13 count
    assert old["score"] == 104 and (old["filler"], old["ladder"], old["real"], old["reverted"]) == (80, 12, 7, 5)
    new = sota.score(LIVE, share=0.2)
    assert new["score"] == 8 and new["nonreal_counted"] == 1 and new["real_share"] == 0.875
    assert new["nonreal_counted"] <= 0.2 * new["score"]


def test_more_filler_never_raises_the_capped_score():
    real = [f"fix_test_r{i}" for i in range(10)]
    base = sota.score(real + [f"describe_m{i}" for i in range(2)], share=0.2)["score"]
    flood = sota.score(real + [f"describe_m{i}" for i in range(200)], share=0.2)["score"]
    assert base == 12 and flood == 12
    assert sota.score([f"describe_m{i}" for i in range(50)], share=0.2)["score"] == 0


def test_describe_seeding_stops_at_the_cap(tmp_path, monkeypatch):
    monkeypatch.setenv("ETHER_SOTA_FILLER_SHARE", "0.2")
    (tmp_path / "artifacts").mkdir()
    state = {"goals": [f"fix_test_r{i}" for i in range(8)] + ["describe_a"]}
    (tmp_path / "artifacts" / "sota.json").write_text(json.dumps(state))
    assert sota.describe_allowed(tmp_path) is True  # 1 non-real of 2 allowed
    state["goals"].append("describe_b")
    (tmp_path / "artifacts" / "sota.json").write_text(json.dumps(state))
    assert sota.describe_allowed(tmp_path) is False
    monkeypatch.setenv("ETHER_SOTA_FILLER_SHARE", "1.0")
    assert sota.describe_allowed(tmp_path) is True
    monkeypatch.setenv("ETHER_SOTA_DESCRIBE", "0")
    assert sota.describe_allowed(tmp_path) is False and sota.describe_allowed() is False


def test_host_default_caps_filler():
    d = json.loads((ROOT / "config" / "host_defaults.json").read_text())["defaults"]
    assert d["ETHER_SOTA_FILLER_SHARE"] == "0.2"
