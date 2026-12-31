from core.kernel.product_loop import parse_edit


def test_parse_edit_observed_behaviour():
    assert parse_edit('OLD:') is None
    assert parse_edit('OLD:x') is None
    assert parse_edit('NEW:') is None
    assert parse_edit('NEW:x') is None
    assert parse_edit('OLD:old\nNEW:new') == ('old', 'new')
    assert parse_edit('OLD:old\nNEW:old') is None
    assert parse_edit('OLD:\nNEW:') is None
    assert parse_edit('OLD: \nNEW: ') is None
    assert parse_edit(None) is None
    assert parse_edit('') is None
