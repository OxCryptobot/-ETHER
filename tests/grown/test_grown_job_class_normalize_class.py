import pytest
from core.job_class import normalize_class


def test_normalize_class_honest():
    assert normalize_class("honest") == "measure"


def test_normalize_class_playbook():
    assert normalize_class("playbook") == "recovery"


def test_normalize_class_none():
    assert normalize_class(None) == "any"


def test_normalize_class_snapshot():
    assert normalize_class("snapshot") == "measure"


def test_normalize_class_kpi():
    assert normalize_class("kpi") == "measure"


def test_normalize_class_fast():
    assert normalize_class("fast") == "fast"


def test_normalize_class_scripted():
    assert normalize_class("scripted") == "fast"


def test_normalize_class_gate():
    assert normalize_class("gate") == "fast"


def test_normalize_class_pytest():
    assert normalize_class("pytest") == "fast"


def test_normalize_class_live():
    assert normalize_class("live") == "live"


def test_normalize_class_pipeline_live():
    assert normalize_class("pipeline_live") == "live"


def test_normalize_class_llm():
    assert normalize_class("llm") == "live"


def test_normalize_class_any():
    assert normalize_class("any") == "any"
