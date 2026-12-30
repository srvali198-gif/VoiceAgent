"""Regression: real call 15 Nov 2026. Maya asked for the phone number in most answers although the
caller's number is known from caller ID, and each ask switched on the 1.2 s number-entry endpoint."""
import pytest

from app.session.state import SessionState
from app.conversation.manager import ConversationManager, CALLER_ID_DIRECTIVE
from app.pipeline.structured_input import StructuredInputDetector, StructuredInputMode

TELUGU_ASK = ("దయచేసి మీ పేరు, ఫోన్ నంబర్ మరియు మీకు ఏ టైమింగ్స్ కావాలో చెప్తే నేను నమోదు చేసుకుంటాను. సరేనా?")


def _session(call_id=None):
    s = SessionState(session_id="callerid", organization_id="org_apex", agent_id="counselor")
    s.call_id = call_id
    s.language_selection_complete = True
    return s


@pytest.mark.asyncio
async def test_phone_call_prompt_forbids_asking_for_number():
    msgs = await ConversationManager().assemble_llm_messages(_session(call_id="cf02fe046f03"), "What courses do you have?")
    system = msgs[0]["content"]
    assert CALLER_ID_DIRECTIVE.strip() in system
    assert system.rstrip().endswith(CALLER_ID_DIRECTIVE.strip())  # appended last, overrides earlier rules


@pytest.mark.asyncio
async def test_non_phone_session_unchanged():
    msgs = await ConversationManager().assemble_llm_messages(_session(call_id=None), "What courses do you have?")
    assert "CALLER ID DIRECTIVE" not in msgs[0]["content"]


def test_detector_still_sees_phone_ask_but_alternate_number_is_distinguished():
    assert StructuredInputDetector.detect_mode_from_assistant_message(TELUGU_ASK) == StructuredInputMode.PHONE_NUMBER
    assert StructuredInputDetector.asks_for_alternate_number(TELUGU_ASK) is False
    assert StructuredInputDetector.asks_for_alternate_number("Sure, please tell me the different number.") is True
    assert StructuredInputDetector.asks_for_alternate_number("సరే, వేరే నంబర్ చెప్పండి.") is True
