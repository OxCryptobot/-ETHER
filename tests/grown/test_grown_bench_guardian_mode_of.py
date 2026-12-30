import pytest
from core.bench_guardian import mode_of


def test_mode_of_with_string_empty():
    assert mode_of({"mode": ""}) == "full"


def test_mode_of_with_integer_zero():
    assert mode_of({"mode": 0}) == "full"


def test_mode_of_with_integer_one():
    assert mode_of({"mode": 1}) == "1"


def test_mode_of_with_string_a():
    assert mode_of({"mode": "a"}) == "a"


def test_mode_of_with_empty_dict():
    assert mode_of({}) == "full"
