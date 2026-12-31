from core.chat_bus import post_critique_request


def test_post_critique_request_basic():
    result = post_critique_request("job_123", "timeout", "The job timed out")
    assert result["id"].startswith("chat_")
    assert result["ts"] is not None
    assert result["from"] == "ether"
    assert result["type"] == "critique_request"
    assert result["payload"]["failure_type"] == "timeout"
    assert result["payload"]["note"] == "The job timed out"
    assert result["payload"]["evidence"] == {}
    assert result["job_id"] == "job_123"
    assert result["requires_reply"] is True
    assert result["parent_id"] is None
    assert result["schema"] == "ether_chat_v1"


def test_post_critique_request_with_evidence():
    evidence = {"logs": ["log1", "log2"], "metrics": {"cpu": 90}}
    result = post_critique_request("job_456", "memory_error", "Out of memory", evidence)
    assert result["payload"]["evidence"] == evidence


def test_post_critique_request_empty_evidence():
    result = post_critique_request("job_789", "network_fail", "Connection lost")
    assert result["payload"]["evidence"] == {}
