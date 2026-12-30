from core.learning import phase_for


def test_phase_for_observed_behaviour():
    assert phase_for('IndentationError') == 'repair_syntax'
    assert phase_for('syntax') == 'repair_syntax'
    assert phase_for('ImportError') == 'repair_syntax'
    assert phase_for('SyntaxError') == 'repair_syntax'
    assert phase_for('ModuleNotFoundError') == 'repair_syntax'
    assert phase_for('NameError') == 'repair_syntax'
    assert phase_for('') == 'gen'
    assert phase_for('a') == 'repair_logic'
