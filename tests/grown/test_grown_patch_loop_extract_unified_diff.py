from core.patch_loop import extract_unified_diff


def test_extract_unified_diff_observed_behaviour():
    assert extract_unified_diff('diff --git\n```') == 'diff --git\n```'
    assert extract_unified_diff('diff --git') == 'diff --git'
    assert extract_unified_diff('```') == None
    assert extract_unified_diff('```x') == None
    assert extract_unified_diff('') == None
    assert extract_unified_diff('a') == None
