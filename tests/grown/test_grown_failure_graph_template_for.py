import pytest
from core.failure_graph import template_for


def test_template_for_syntax_error():
    assert template_for("SyntaxError") == "Fix SyntaxError/IndentationError. Output valid Python only, no markdown."


def test_template_for_name_error():
    assert template_for("NameError") == "NameError: define missing names or fix typos before use."


def test_template_for_import_error():
    assert template_for("ImportError") == "ImportError: remove third-party imports; stdlib only in sandbox."


def test_template_for_assertion_error():
    assert template_for("AssertionError") == "AssertionError: align logic with asserts or fix expected values."


def test_template_for_type_error():
    assert template_for("TypeError") == "TypeError: check None, argument counts, and operand types."


def test_template_for_value_error():
    assert template_for("ValueError") == "ValueError: handle edge cases (empty, zero, None) and bad literals."


def test_template_for_timeout():
    assert template_for("Timeout") == "Timeout: remove infinite loops; bound iterations."


def test_template_for_runtime():
    assert template_for("runtime") == "Runtime error: read stderr and make the smallest correct fix."


def test_template_for_alias_syntax():
    assert template_for("syntax") == "Fix SyntaxError/IndentationError. Output valid Python only, no markdown."


def test_template_for_alias_indentation():
    assert template_for("indentation") == "Fix SyntaxError/IndentationError. Output valid Python only, no markdown."


def test_template_for_alias_name():
    assert template_for("name") == "NameError: define missing names or fix typos before use."


def test_template_for_alias_import():
    assert template_for("import") == "ImportError: remove third-party imports; stdlib only in sandbox."


def test_template_for_alias_module():
    assert template_for("module") == "ImportError: remove third-party imports; stdlib only in sandbox."


def test_template_for_alias_assert():
    assert template_for("assert") == "AssertionError: align logic with asserts or fix expected values."


def test_template_for_alias_assertion():
    assert template_for("assertion") == "AssertionError: align logic with asserts or fix expected values."


def test_template_for_alias_type():
    assert template_for("type") == "TypeError: check None, argument counts, and operand types."


def test_template_for_alias_value():
    assert template_for("value") == "ValueError: handle edge cases (empty, zero, None) and bad literals."


def test_template_for_alias_timeout():
    assert template_for("timeout") == "Timeout: remove infinite loops; bound iterations."


def test_template_for_empty_string():
    assert template_for("") == "Runtime error: read stderr and make the smallest correct fix."
