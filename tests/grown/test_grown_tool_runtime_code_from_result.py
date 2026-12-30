import pytest
from core.tool_runtime import code_from_result


def test_code_from_result_with_files(tmp_path):
    result = type('Result', (), {'final_code': {}})()
    assert code_from_result(result) == ""

    files = {
        "file1.py": "print(1)",
        "file2.py": "x=1",
    }
    result.final_code = files
    expected = "# file: file1.py\nprint(1)\n\n# file: file2.py\nx=1"
    assert code_from_result(result) == expected


def test_code_from_result_none():
    with pytest.raises(AttributeError):
        code_from_result(None)
