import pytest
from core.job_class import pick_next


def test_pick_next_empty():
    assert pick_next({}) is None


def test_pick_next_single_live():
    result = pick_next([{"id": "p1_243_live", "class": "live"}])
    assert result == {"id": "p1_243_live", "class": "live"}


def test_pick_next_single_fast():
    result = pick_next([{"id": "p1_243_fast", "class": "fast"}])
    assert result == {"id": "p1_243_fast", "class": "fast"}


def test_pick_next_skip_live():
    jobs = [
        {"id": "p1_243_live", "class": "live"},
        {"id": "p1_243_fast", "class": "fast"},
    ]
    result = pick_next(jobs, skip_live=True)
    assert result == {"id": "p1_243_fast", "class": "fast"}


def test_pick_next_prefer_fast():
    jobs = [
        {"id": "p1_243_live", "class": "live"},
        {"id": "p1_243_fast", "class": "fast"},
    ]
    result = pick_next(jobs, prefer_fast=True)
    assert result == {"id": "p1_243_fast", "class": "fast"}


def test_pick_next_prefer_fast_skip_live():
    jobs = [
        {"id": "p1_243_live", "class": "live"},
        {"id": "p1_243_fast", "class": "fast"},
    ]
    result = pick_next(jobs, prefer_fast=True, skip_live=True)
    assert result == {"id": "p1_243_fast", "class": "fast"}


def test_pick_next_prefer_fast_only_live():
    jobs = [
        {"id": "p1_243_live", "class": "live"},
    ]
    result = pick_next(jobs, prefer_fast=True)
    assert result == {"id": "p1_243_live", "class": "live"}


def test_pick_next_prefer_fast_only_live_skip():
    jobs = [
        {"id": "p1_243_live", "class": "live"},
    ]
    result = pick_next(jobs, prefer_fast=True, skip_live=True)
    assert result is None
