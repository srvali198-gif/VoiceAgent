"""Regression: real call 15 Nov 2026. Caller asked for Telugu on the first turn, then asked an
English-worded question; the voice flipped to en-IN while the LLM kept answering in Telugu."""
from app.session.state import SessionState
from app.conversation.manager import ConversationManager


def _telugu_agent_session():
    s = SessionState(session_id="lang-switch", organization_id="org_apex", agent_id="counselor")
    s.primary_language = "te-IN"
    s.preferred_language = "te-IN"
    s.language = "te-IN"
    s.current_response_language = "te-IN"
    s.language_selection_complete = False
    return s


def test_explicit_telugu_request_persists_through_english_question():
    cm, s = ConversationManager(), _telugu_agent_session()

    ack = cm.handle_language_selection_or_switch(s, "Can you speak in Telugu?", detected_language="en-IN")
    assert ack  # acknowledged the switch
    assert s.language_selection_complete is True
    assert s.preferred_language == "te-IN"

    cm.handle_language_selection_or_switch(s, "What courses do you have?", detected_language="en-IN")
    assert s.preferred_language == "te-IN"
    assert s.language == "te-IN"


def test_caller_can_still_switch_to_english_explicitly_afterwards():
    cm, s = ConversationManager(), _telugu_agent_session()
    cm.handle_language_selection_or_switch(s, "Can you speak in Telugu?", detected_language="en-IN")
    cm.handle_language_selection_or_switch(s, "Please speak in English", detected_language="en-IN")
    assert s.preferred_language == "en-IN"
