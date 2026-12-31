from core.agent_loop import build_initial_prompt


def test_build_initial_prompt_basic():
    objective = "Write a function that adds two numbers"
    result = build_initial_prompt(objective)
    assert "Write Python code for the following task.\n\nTask:\nWrite a function that adds two numbers" in result
    assert "- Define the function(s) the task asks for, at module level." in result
    assert "- Use only the Python standard library." in result
    assert "- Follow the task description exactly, including any error handling\n" in result
    assert "and edge-case behaviour it specifies." in result
    assert "Return ONLY the complete Python module. No markdown fences, no commentary," in result


def test_build_initial_prompt_with_extra_context():
    objective = "Write a function that adds two numbers"
    extra_context = "The function must handle negative inputs"
    result = build_initial_prompt(objective, extra_context)
    assert "Write Python code for the following task.\n\nTask:\nWrite a function that adds two numbers" in result
    assert "- Define the function(s) the task asks for, at module level." in result
    assert "- Use only the Python standard library." in result
    assert "- Follow the task description exactly, including any error handling\n" in result
    assert "and edge-case behaviour it specifies." in result
    assert "Return ONLY the complete Python module. No markdown fences, no commentary," in result
    assert "The function must handle negative inputs" in result


def test_build_initial_prompt_empty_extra_context():
    objective = "Write a function that adds two numbers"
    extra_context = ""
    result = build_initial_prompt(objective, extra_context)
    assert "Write Python code for the following task.\n\nTask:\nWrite a function that adds two numbers" in result
    assert "- Define the function(s) the task asks for, at module level." in result
    assert "- Use only the Python standard library." in result
    assert "- Follow the task description exactly, including any error handling\n" in result
    assert "and edge-case behaviour it specifies." in result
    assert "Return ONLY the complete Python module. No markdown fences, no commentary," in result


def test_build_initial_prompt_whitespace_handling():
    objective = "   Write a function that adds two numbers   "
    extra_context = "  Handle negative inputs  "
    result = build_initial_prompt(objective, extra_context)
    assert "Write Python code for the following task.\n\nTask:\nWrite a function that adds two numbers" in result
    assert "- Define the function(s) the task asks for, at module level." in result
    assert "- Use only the Python standard library." in result
    assert "- Follow the task description exactly, including any error handling\n" in result
    assert "and edge-case behaviour it specifies." in result
    assert "Return ONLY the complete Python module. No markdown fences, no commentary," in result
    assert "Handle negative inputs" in result
