from core.multifile import is_multifile_objective


def test_is_multifile_objective_observed_behaviour():
    assert is_multifile_objective('memory/scratch') == True
    assert is_multifile_objective('# file:') == True
    assert is_multifile_objective('') == False
    assert is_multifile_objective('a') == False
