from core.batch_queue import coerce_int


def test_coerce_int_observed_behaviour():
    assert coerce_int(None, 0) == 0
    assert coerce_int('', 1) == 1
    assert coerce_int('a', -1) == -1
    assert coerce_int(0, 0) == 0
    assert coerce_int(1, 1) == 1
    assert coerce_int({}, -1) == -1
    assert coerce_int([], 0) == 0
    assert coerce_int('', 0) == 0
