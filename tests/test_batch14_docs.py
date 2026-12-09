"""Batch 14 docs exist and name every batch 14 flag."""
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
FLAGS = ("ETHER_BANDIT_ROUTE_SUSPEND", "ETHER_BANDIT_ROUTE_MIN_N", "ETHER_BANDIT_ROUTE_REG_RATE",
         "ETHER_BANDIT_ROUTE_PROBE", "ETHER_ROUTE_COOL_N", "ETHER_SOTA_FILLER_SHARE")


def test_batch14_doc_and_flags():
    doc = (ROOT / "docs" / "BATCH14.md").read_text(encoding="utf-8")
    flags = (ROOT / "docs" / "FLAGS.md").read_text(encoding="utf-8")
    assert "119.8" in doc and "31.0" in doc and "0d08f1522e" in doc and "db94d13d9a" in doc
    for name in FLAGS:
        assert name in flags and name in doc
