from core.kernel.read_gate import file_names


def test_file_names_observed_behaviour():
    assert file_names({'also': 'a', 'file': 'a'}) == ['a']
    assert file_names({'also': 0, 'file': 0}) == ['0']
