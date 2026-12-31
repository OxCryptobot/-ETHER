from core.batch_queue import sort_key


def test_sort_key_basic():
    assert sort_key({'priority': 1, 'id': 1}) == (1, 1)
    assert sort_key({'priority': 0, 'id': 0}) == (0, 0)


def test_sort_key_none():
    assert sort_key(None) == (100, 0)


def test_sort_key_string():
    assert sort_key('') == (100, 0)


def test_sort_key_malformed_priority():
    assert sort_key({'priority': 'high', 'id': 1}) == (100, 1)
    assert sort_key({'priority': None, 'id': 1}) == (100, 1)
    assert sort_key({'priority': 1.5, 'id': 1}) == (1, 1)


def test_sort_key_malformed_id():
    assert sort_key({'priority': 1, 'id': 'bad'}) == (1, 0)
    assert sort_key({'priority': 1, 'id': None}) == (1, 0)
