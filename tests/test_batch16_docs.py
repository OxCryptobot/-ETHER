"""Batch 16 docs exist and name every batch 16 flag."""
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
FLAGS = ("ETHER_GATE_STAGED", "ETHER_BASELINE_CACHE", "ETHER_BASELINE_CACHE_TTL_S", "ETHER_REGRESSION_RETRY",
         "ETHER_FEEDBACK_CHARS", "ETHER_GATE_TIMEOUT_PER_FILE", "ETHER_PUBLISH_JOURNAL_ONLY")


def test_batch16_doc_and_flags():
    doc = (ROOT / "docs" / "BATCH16.md").read_text(encoding="utf-8")
    flags = (ROOT / "docs" / "FLAGS.md").read_text(encoding="utf-8")
    assert "d0ce13e38e" in doc and "ESTIMATE" in doc and "196 s" in doc
    for name in FLAGS:
        assert name in flags and name in doc
