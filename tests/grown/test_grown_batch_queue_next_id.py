from core.batch_queue import next_id


def test_next_id_pending_only():
    assert next_id({"pending": [{"id": 1}]}) == 2


def test_next_id_done_only():
    assert next_id({"done": [{"id": 3}]}) == 4


def test_next_id_mixed_pending_and_done():
    assert next_id({"pending": [{"id": 1}], "done": [{"id": 3}]}) == 4


def test_next_id_empty():
    assert next_id({}) == 1


def test_next_id_invalid_ids():
    assert next_id({"pending": [{"id": "a"}]}) == 1


def test_next_id_zero_id():
    assert next_id({"pending": [{"id": 0}]}) == 1
