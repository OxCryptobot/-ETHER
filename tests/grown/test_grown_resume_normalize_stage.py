import pytest
from core.loop.resume import normalize_stage


def test_normalize_stage_basic():
    assert normalize_stage('a') == 'a'


def test_normalize_stage_pipeline_with_value():
    assert normalize_stage('pipeline:x') == 'x'


def test_normalize_stage_pipeline_double_colon():
    assert normalize_stage('pipeline::pipeline:x') == ''


def test_normalize_stage_pipeline_trailing_colon():
    assert normalize_stage('pipeline:') == ''


def test_normalize_stage_empty_string():
    assert normalize_stage('') == ''


def test_normalize_stage_whitespace_only():
    assert normalize_stage('   ') == ''


def test_normalize_stage_with_leading_whitespace():
    assert normalize_stage('  a') == 'a'


def test_normalize_stage_with_trailing_whitespace():
    assert normalize_stage('a  ') == 'a'
