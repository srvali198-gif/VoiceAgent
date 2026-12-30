"""Regression test suite for persistent per-call language switching and human-like conversation."""
import pytest
from app.session.state import SessionState
from app.conversation.manager import ConversationManager
from app.conversation.language import LanguagePreferenceParser, SWITCH_ACKNOWLEDGMENT
from app.tts.sarvam import SarvamTTSProvider
from app.core.config import get_settings, Settings



def test_1_telugu_session_switches_to_english_immediately():
    """1. A Telugu session switches to English immediately after an explicit request."""
    mgr = ConversationManager()
    session = SessionState(session_id="sess_te_to_en", organization_id="org_test", agent_id="agent_test")
    session.language = "te-IN"
    session.preferred_language = "te-IN"
    session.language_selection_complete = True

    user_text = "Can you speak in English?"
    ack = mgr.handle_language_selection_or_switch(session, user_text)

    assert session.language == "en-IN"
    assert session.preferred_language == "en-IN"
    assert ack is not None
    assert "English" in ack


def test_2_switch_acknowledgment_spoken_in_english_using_ishita():
    """2. The language-switch acknowledgement itself is spoken in English using ishita."""
    mgr = ConversationManager()
    session = SessionState(session_id="sess_ack_speaker", organization_id="org_test", agent_id="agent_test")
    session.language = "te-IN"
    session.preferred_language = "te-IN"
    session.language_selection_complete = True

    ack = mgr.handle_language_selection_or_switch(session, "Please speak English.")
    assert ack is not None
    assert session.preferred_language == "en-IN"

    tts = SarvamTTSProvider()
    speaker = tts.resolve_speaker(session.preferred_language)
    assert speaker == "ishita"


def test_3_next_turn_remains_in_english_without_another_request():
    """3. The next turn remains in English without requiring another request."""
    mgr = ConversationManager()
    session = SessionState(session_id="sess_persistent_en", organization_id="org_test", agent_id="agent_test")
    session.language = "te-IN"
    session.preferred_language = "te-IN"
    session.language_selection_complete = True

    # Turn 1: Switch to English
    mgr.handle_language_selection_or_switch(session, "English please.")
    assert session.preferred_language == "en-IN"

    # Turn 2: Follow-up question with no language keywords
    next_turn_ack = mgr.handle_language_selection_or_switch(session, "What is the CSE fee structure?")
    # Domain question should not return a switch ack (it goes to LLM/Router), but session stays en-IN!
    assert next_turn_ack is None
    assert session.language == "en-IN"
    assert session.preferred_language == "en-IN"

    tts = SarvamTTSProvider()
    assert tts.resolve_speaker(session.preferred_language) == "ishita"


def test_4_explicit_request_switches_back_to_telugu_using_neha():
    """4. An explicit request switches the conversation back to Telugu using neha."""
    mgr = ConversationManager()
    session = SessionState(session_id="sess_cycle_back", organization_id="org_test", agent_id="agent_test")
    session.language = "en-IN"
    session.preferred_language = "en-IN"
    session.language_selection_complete = True

    # Switch to Telugu
    ack = mgr.handle_language_selection_or_switch(session, "తెలుగులో మాట్లాడండి")
    assert session.language == "te-IN"
    assert session.preferred_language == "te-IN"
    assert ack is not None
    assert "తెలుగులో" in ack

    tts = SarvamTTSProvider()
    speaker = tts.resolve_speaker(session.preferred_language)
    assert speaker == "neha"


def test_5_tenglish_language_switch_requests_handled():
    """5. Tenglish language-switch requests are handled cleanly."""
    mgr = ConversationManager()
    session = SessionState(session_id="sess_tenglish", organization_id="org_test", agent_id="agent_test")
    session.language = "te-IN"
    session.preferred_language = "te-IN"
    session.language_selection_complete = True

    # Tenglish English request
    ack1 = mgr.handle_language_selection_or_switch(session, "English lo matladandi")
    assert session.preferred_language == "en-IN"
    assert ack1 is not None

    # Tenglish Telugu request
    ack2 = mgr.handle_language_selection_or_switch(session, "Telugu lo matladandi")
    assert session.preferred_language == "te-IN"
    assert ack2 is not None

    # Mixed romanized phrase
    ack3 = mgr.handle_language_selection_or_switch(session, "Can we talk in English please?")
    assert session.preferred_language == "en-IN"
    assert ack3 is not None


def test_6_ordinary_english_words_in_telugu_do_not_switch():
    """6. Ordinary English words inside a Telugu sentence do not trigger unintended switching."""
    telugu_sentences_with_english = [
        "మీ దగ్గర CSE engineering course fee ఎంత?",
        "కాలేజ్ లో hostel facilities ఉన్నాయా?",
        "BTech admissions eligibility criteria చెప్పండి.",
        "campus placements ela untayi?",
        "CSE yearly fee 1,50,000 rupees ani vinnanu, correct aa?"
    ]

    for sentence in telugu_sentences_with_english:
        switch = LanguagePreferenceParser.detect_language_switch(sentence)
        assert switch is None, f"Sentence incorrectly triggered switch: {sentence}"


def test_7_two_simultaneous_sessions_retain_independent_languages():
    """7. Two simultaneous sessions retain independent language preferences."""
    mgr = ConversationManager()
    
    # Caller 1
    session_caller_1 = SessionState(session_id="caller_1", organization_id="org_test", agent_id="agent_test")
    session_caller_1.language = "te-IN"
    session_caller_1.preferred_language = "te-IN"
    session_caller_1.language_selection_complete = True

    # Caller 2
    session_caller_2 = SessionState(session_id="caller_2", organization_id="org_test", agent_id="agent_test")
    session_caller_2.language = "te-IN"
    session_caller_2.preferred_language = "te-IN"
    session_caller_2.language_selection_complete = True

    # Caller 1 switches to English
    mgr.handle_language_selection_or_switch(session_caller_1, "Can you speak in English?")

    # Caller 2 stays in Telugu or explicitly switches to Hindi
    mgr.handle_language_selection_or_switch(session_caller_2, "తెలుగులోనే మాట్లాడండి")

    assert session_caller_1.preferred_language == "en-IN"
    assert session_caller_1.language == "en-IN"

    assert session_caller_2.preferred_language == "te-IN"
    assert session_caller_2.language == "te-IN"

    tts = SarvamTTSProvider()
    assert tts.resolve_speaker(session_caller_1.preferred_language) == "ishita"
    assert tts.resolve_speaker(session_caller_2.preferred_language) == "neha"


@pytest.mark.asyncio
async def test_8_conversational_responses_avoid_repetition_preserve_facts():
    """8. Conversational responses avoid unnecessary repetition while preserving factual accuracy."""
    mgr = ConversationManager()
    session = SessionState(session_id="sess_prompt_check", organization_id="org_test", agent_id="agent_test")
    session.language = "en-IN"
    session.preferred_language = "en-IN"
    session.language_selection_complete = True

    # Add prior conversation context establishing interest in CSE
    session.append_message(role="user", content="Tell me about CSE.")
    session.append_message(role="assistant", content="We offer B.Tech in CSE with a four-year curriculum focusing on AI, algorithms, and software engineering.")

    messages = await mgr.assemble_llm_messages(session, "What is the fee?")
    system_prompt = messages[0]["content"]

    # Verify guidelines enforce human receptionist behavior and prohibit canned repetition
    assert "PLATFORM VOICE RULES" in system_prompt  # shared phone rules every agent now gets
    assert "NEVER repeat the same robotic template question" in system_prompt
    assert "CRITICAL LANGUAGE ENFORCEMENT DIRECTIVE" in system_prompt
    assert "CRITICAL FACTUAL GROUNDING & ANTI-HALLUCINATION RULES" in system_prompt


def test_9_existing_inbound_tts_streaming_config_intact():
    """9. Existing inbound, session-memory, TTS streaming configuration remains intact."""
    settings = Settings(_env_file=None)
    assert settings.tts_provider == "sarvam"
    assert settings.tts_model == "bulbul:v3"
    assert settings.tts_telugu_speaker == "neha"
    assert settings.tts_speaker == "ishita"
    assert settings.tts_voice_mode == "standard"

    tts = SarvamTTSProvider()
    assert tts.resolve_speaker("te-IN") == "neha"
    assert tts.resolve_speaker("en-IN") == "ishita"


def test_10_outbound_enabled_false_remains_enforced():
    """10. OUTBOUND_ENABLED=False remains strictly enforced."""
    settings = get_settings()
    # Outbound PSTN calling must be strictly False
    assert getattr(settings, "outbound_enabled", False) is False
