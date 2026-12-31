from core.chat_bridge import post_grok_reply


def test_post_grok_reply_basic():
    result = post_grok_reply("Hello")
    assert result["ok"] is True
    assert "envelope_id" in result
    assert "path" in result
    assert "updated" in result


def test_post_grok_reply_empty_text():
    result = post_grok_reply("")
    assert result["ok"] is True
    assert result["envelope_id"] is not None
    assert result["path"] is not None
    assert result["updated"] is not None


def test_post_grok_reply_with_parent_id():
    result = post_grok_reply("Test", parent_id="abc123")
    assert result["ok"] is True
    assert "envelope_id" in result
    assert "path" in result
    assert "updated" in result


def test_post_grok_reply_with_turn_id():
    result = post_grok_reply("Test", turn_id="xyz789")
    assert result["ok"] is True
    assert "envelope_id" in result
    assert "path" in result
    assert "updated" in result


def test_post_grok_reply_long_text():
    long_text = "A" * 8001
    result = post_grok_reply(long_text)
    assert result["ok"] is True
    assert "envelope_id" in result
    assert "path" in result
    assert "updated" in result


def test_post_grok_reply_none_text():
    result = post_grok_reply(None)
    assert result["ok"] is True
    assert "envelope_id" in result
    assert "path" in result
    assert "updated" in result
