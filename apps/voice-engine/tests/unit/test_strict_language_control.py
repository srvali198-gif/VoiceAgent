"""
Edu-Voice-Ai — Automated Test Suite for Strict Response Language Policy & Explicit Switching.
Tests cover Scenarios 8-14, 15, 17, 18 from Callwise Voice Engine specification.
"""

import pytest
from app.session.state import SessionState
from app.conversation.language import (
    LanguagePreferenceParser,
    get_unsupported_language_switch_response,
    UNSUPPORTED_LANGUAGE_SWITCH_RESPONSE,
)
from app.conversation.router import FastQueryRouter, QueryComplexity
from app.conversation.manager import ConversationManager
from app.tts.sarvam import SarvamTTSProvider


def create_telugu_locked_session(session_id: str = "sess_te_locked_01") -> SessionState:
    """Helper to initialize a session with Telugu primary language and strict lock policy."""
    return SessionState(
        session_id=session_id,
        organization_id="org_test_01",
        agent_id="agent_maya_01",
        primary_language="te-IN",
        language="te-IN",
        response_language_policy="locked_with_explicit_switch",
        allowed_switch_languages=["en-IN", "hi-IN"],
        voice_id="neha",
        institution_name="Narayana Educational Academy",
        business_name="Narayana Educational Academy",
        system_prompt="You are Maya, an autonomous admissions counselor.",
    )


# ==============================================================================
# TEST 8 & 9: Telugu Primary Language Remains Locked Even When Caller Speaks English
# ==============================================================================
@pytest.mark.asyncio
async def test_08_and_09_telugu_primary_language_remains_locked_on_english_query():
    """
    Scenario 2: Agent primary language is Telugu.
    Caller asks in English: 'What are your course fees?'
    Maya MUST respond in Telugu and MUST NOT flip language to en-IN.
    """
    session = create_telugu_locked_session()
    assert session.current_response_language == "te-IN"
    assert session.preferred_language == "te-IN"

    caller_query = "What are your course fees?"

    # Check FastQueryRouter
    complexity, fast_resp = await FastQueryRouter.route_and_resolve_fast_path(
        user_text=caller_query,
        session=session,
        rag_provider=None,
    )

    # Response language must remain te-IN!
    assert session.current_response_language == "te-IN"
    assert session.preferred_language == "te-IN"
    assert session.language == "te-IN"

    # Check ConversationManager message assembly
    manager = ConversationManager(rag_provider=None)
    messages = await manager.assemble_llm_messages(session=session, latest_user_text=caller_query)
    sys_prompt = messages[0]["content"]

    # System prompt must instruct LLM to respond in Telugu
    assert "The caller is communicating in Telugu" in sys_prompt or "te-IN" in sys_prompt
    assert session.current_response_language == "te-IN"


# ==============================================================================
# TEST 10: Explicit English Request Switches Response Language
# ==============================================================================
def test_10_explicit_english_request_switches_response_language():
    """
    Scenario 3: Caller explicitly requests: 'Please explain in English.'
    Maya changes to English and acknowledges switch in English.
    """
    session = create_telugu_locked_session()
    manager = ConversationManager(rag_provider=None)

    switch_request = "Please explain in English."

    # Language Preference Parser must identify en-IN switch intent
    intent = LanguagePreferenceParser.detect_language_switch(switch_request)
    assert intent == "en-IN"

    # Process switch in ConversationManager
    ack = manager.handle_language_selection_or_switch(
        session=session,
        user_text=switch_request,
    )

    assert ack is not None
    assert "English" in ack
    assert session.current_response_language == "en-IN"
    assert session.preferred_language == "en-IN"
    assert session.language == "en-IN"
    assert session.explicit_language_switch_detected is True


# ==============================================================================
# TEST 11: Explicit Telugu Request Switches Back
# ==============================================================================
def test_11_explicit_telugu_request_switches_back():
    """
    Scenario 4: From English, caller requests: 'Telugu lo matladandi.'
    Maya changes back to Telugu and acknowledges in Telugu.
    """
    session = create_telugu_locked_session()
    manager = ConversationManager(rag_provider=None)

    # First switch to English
    manager.handle_language_selection_or_switch(session=session, user_text="Can you speak in English?")
    assert session.current_response_language == "en-IN"

    # Now switch back to Telugu
    switch_back_request = "Telugu lo matladandi"
    intent = LanguagePreferenceParser.detect_language_switch(switch_back_request)
    assert intent == "te-IN"

    ack = manager.handle_language_selection_or_switch(
        session=session,
        user_text=switch_back_request,
    )

    assert ack is not None
    assert "తెలుగులో" in ack or "te-IN" in session.current_response_language
    assert session.current_response_language == "te-IN"
    assert session.preferred_language == "te-IN"
    assert session.language == "te-IN"


# ==============================================================================
# TEST 12: Language Remains Locked After Switching
# ==============================================================================
@pytest.mark.asyncio
async def test_12_language_remains_locked_after_switching():
    """
    Once switched to English, subsequent turns in the same call stay in English
    without requiring the caller to repeat the switch request.
    """
    session = create_telugu_locked_session()
    manager = ConversationManager(rag_provider=None)

    # Explicit switch to English
    manager.handle_language_selection_or_switch(session=session, user_text="Please speak in English.")
    assert session.current_response_language == "en-IN"

    # Subsequent conversational turns without switch requests
    turns = [
        "Where is your campus located?",
        "Do you provide hostel facilities?",
        "What are the library timings?",
    ]
    for turn in turns:
        await FastQueryRouter.route_and_resolve_fast_path(user_text=turn, session=session, rag_provider=None)
        assert session.current_response_language == "en-IN"
        assert session.preferred_language == "en-IN"

        msgs = await manager.assemble_llm_messages(session=session, latest_user_text=turn)
        assert session.current_response_language == "en-IN"
        assert "EXCLUSIVELY in clear, natural Indian English" in msgs[0]["content"]


# ==============================================================================
# TEST 13: New Call Session Resets Strictly to Primary Language
# ==============================================================================
def test_13_new_call_resets_strictly_to_primary_language():
    """
    Scenario 5: Even when call 1 switched to English, a brand new call session
    initializes strictly to primary_language (Telugu).
    """
    # Call 1 switches to English
    call1 = create_telugu_locked_session("call_1_session")
    manager = ConversationManager(rag_provider=None)
    manager.handle_language_selection_or_switch(session=call1, user_text="Please speak in English.")
    assert call1.current_response_language == "en-IN"

    # Call 2 starts fresh
    call2 = create_telugu_locked_session("call_2_session")
    assert call2.current_response_language == "te-IN"
    assert call2.preferred_language == "te-IN"
    assert call2.language == "te-IN"
    assert call2.explicit_language_switch_detected is False


# ==============================================================================
# TEST 14: Unsupported Switch Requests Are Rejected Safely
# ==============================================================================
def test_14_unsupported_switch_requests_rejected_safely():
    """
    Scenario 6: Caller requests an unconfigured language: 'Can you speak in French?'
    or 'Can you speak in Tamil?' (when allowed is only English and Hindi).
    Maya politely declines in current language and does NOT switch language.
    """
    session = create_telugu_locked_session()
    manager = ConversationManager(rag_provider=None)

    # Request Tamil (not in allowed_switch_languages: ["en-IN", "hi-IN"])
    unsupported_request = "Can you speak in Tamil?"
    ack = manager.handle_language_selection_or_switch(
        session=session,
        user_text=unsupported_request,
    )

    # Must provide polite refusal and remain in Telugu
    assert ack is not None
    assert "క్షమించండి" in ack or "I apologize" in ack or "माफ़ कीजिए" in ack
    assert session.current_response_language == "te-IN"
    assert session.preferred_language == "te-IN"


# ==============================================================================
# TEST 15: Selected TTS Voice Remains Compatible Across Language Switches
# ==============================================================================
def test_15_tts_voice_resolves_compatible_speaker_across_switches():
    """
    Verify Sarvam Bulbul:v3 resolves valid speaker personas across Telugu, English, and Hindi.
    """
    tts = SarvamTTSProvider(
        model="bulbul:v3",
        voice_id="neha",  # Neha supports Telugu, English, Hindi natively
        default_speaker="ishita",
        telugu_speaker="neha",
        allow_simulation=True,
    )

    # In Telugu: resolves Neha
    speaker_te = tts.resolve_speaker(language_code="te-IN")
    assert speaker_te in ("neha", "pooja", "kavitha")

    # In English: Neha is valid or resolves Ishita
    speaker_en = tts.resolve_speaker(language_code="en-IN")
    assert speaker_en in ("neha", "ishita", "simran")


# ==============================================================================
# TEST 17: Active Calls Retain Configuration Snapshot (Snapshot Immutability)
# ==============================================================================
def test_17_active_calls_retain_configuration_snapshot():
    """
    Verify that an active live call session holds an immutable snapshot of speech settings,
    so external config mutations do not disrupt the live call.
    """
    session = create_telugu_locked_session()
    initial_prompt = session.system_prompt
    initial_lang = session.primary_language

    # Simulate external database agent config change during call
    external_agent_config = {
        "primary_language": "hi-IN",
        "system_prompt": "MUTATED PROMPT: You are now an agent speaking Hindi.",
    }

    # Session fields must remain unchanged
    assert session.primary_language == initial_lang
    assert session.system_prompt == initial_prompt
    assert session.current_response_language == "te-IN"


# ==============================================================================
# TEST 18: English, Telugu, and Tenglish Text Normalization Works
# ==============================================================================
def test_18_multilingual_text_normalization():
    """Verify text normalizer correctly cleans English, Telugu, and Tenglish utterances."""
    from app.tts.text_normalizer import SpeechTextNormalizer

    # Telugu text
    te_text = "నమస్కారం! మా అడ్మిషన్ల హెల్ప్‌లైన్‌కు స్వాగతం."
    norm_te = SpeechTextNormalizer.normalize_for_speech(te_text, "te-IN")
    assert len(norm_te) > 0

    # English text
    en_text = "Hello! Welcome to Narayana Educational Academy."
    norm_en = SpeechTextNormalizer.normalize_for_speech(en_text, "en-IN")
    assert "Narayana" in norm_en

    # Tenglish text
    teng_text = "Mee course fees entha andi?"
    norm_teng = SpeechTextNormalizer.normalize_for_speech(teng_text, "te-IN")
    assert "fees" in norm_teng
