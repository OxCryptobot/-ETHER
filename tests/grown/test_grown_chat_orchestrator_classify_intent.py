from core.chat_orchestrator import classify_intent


def test_classify_intent_observed_behaviour():
    assert classify_intent('status') == 'status'
    assert classify_intent('rates') == 'status'
    assert classify_intent('doctor') == 'status'
    assert classify_intent('queue') == 'status'
    assert classify_intent('pending') == 'status'
    assert classify_intent('git ') == 'local_llm'
    assert classify_intent('git x') == 'git'
    assert classify_intent('') == 'empty'
