import pytest
from core.tool_reconcile import functional_name


def test_functional_name_basic_norm():
    assert functional_name({"norm": "a", "funcs": "a", "hash": "a"}) == "a"


def test_functional_name_numeric_zero():
    assert functional_name({"norm": 0, "funcs": 0, "hash": 0}) == "tool"


def test_functional_name_empty_dict():
    assert functional_name({}) == "tool"


def test_functional_name_numeric_one_raises():
    with pytest.raises(TypeError):
        functional_name({"norm": 1, "funcs": 1, "hash": 1})
