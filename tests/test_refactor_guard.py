import pytest

from core import verifier
from core.agent import goal_quality, keep_guard


def check(before, after, rule="SIM102", rel="core/sample.py"):
    return keep_guard.structural(
        before, after, {"id": "lint_" + rule + "_sample", "rule": rule, "desc": "simplify this code"}, rel=rel
    )


@pytest.mark.parametrize(
    "before,after,rule",
    [
        (
            "def f(a, b, out):\n    if a:\n        if b:\n            out.append(1)\n",
            "def f(a, b, out):\n    if a and b:\n        out.append(1)\n",
            "SIM102",
        ),
        (
            "def f(a):\n    if a:\n        return False\n    else:\n        return True\n",
            "def f(a):\n    return not a\n",
            "SIM103",
        ),
        (
            'def f(n):\n    return "last %d" % n\n',
            'def f(n):\n    return f"last {n}"\n',
            "UP031",
        ),
        (
            "def f(xs):\n    return {x: 1 for x in xs}\n",
            "def f(xs):\n    return dict.fromkeys(xs, 1)\n",
            "C420",
        ),
    ],
)
def test_preserves_valid_cleanup(before, after, rule):
    result = check(before, after, rule)
    assert result["ok"], result


@pytest.mark.parametrize(
    "before,after,rule",
    [
        (
            "def f(a, b, c, out):\n    if a or b:\n        if c:\n            out.append(1)\n",
            "def f(a, b, c, out):\n    if (a and c) or b:\n        out.append(1)\n",
            "SIM102",
        ),
        ("def f(a):\n    return not a\n", "def f(a):\n    return a\n", "SIM103"),
        ('def f(n):\n    return "last %d" % n\n', 'def f(n):\n    return "last {n}"\n', "UP031"),
        ('def f(n):\n    return "last %d" % n\n', 'def f(n):\n    return "last %d"\n', "UP031"),
        ("def f(a):\n    return a\n", "def f(b):\n    return b\n", "mypy:arg-type"),
        (
            "from dataclasses import asdict\ndef f(report):\n    d = asdict(report)\n    return d\n",
            "from dataclasses import asdict\ndef f(report):\n    d = dict(report.items())\n    return d\n",
            "RET504",
        ),
        (
            "def f(xs):\n    total = sum(xs)\n    count = len(xs)\n    average = total / count\n    return average\n",
            "def f(xs):\n    values = list(xs)\n    values.sort()\n    values.pop()\n    return values\n",
            "PIE810",
        ),
    ],
)
def test_rejects_behavior_changing_cleanup(before, after, rule):
    result = check(before, after, rule)
    assert not result["ok"], result


def test_verifier_is_protected_and_rejects_bad_code():
    assert goal_quality.protected("core/verifier.py")
    result = check("def f():\n    return 1\n", "def f():\n    return 1\n\n", "SIM102", "core/verifier.py")
    assert not result["ok"]
    out = verifier.score("def first(items):\n    return items[0]\n", "first(items) returns the first element")
    assert any("empty_input" in d and "FAILED" in d for d in out["diagnostics"])
