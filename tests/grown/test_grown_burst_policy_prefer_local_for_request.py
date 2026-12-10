import pytest
from core.burst_policy import prefer_local_for_request


def test_prefer_local_for_request_force_burst_true():
    assert prefer_local_for_request(force_burst=True, prefer_local=False) is False


def test_prefer_local_for_request_force_burst_false_prefer_local_false():
    assert prefer_local_for_request(force_burst=False, prefer_local=False) is False


def test_prefer_local_for_request_force_burst_false_prefer_local_true():
    assert prefer_local_for_request(force_burst=False, prefer_local=True) is True
