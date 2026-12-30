"""Regression: real call 15 Nov 2026. Telugu requests to connect to a counselor were not recognised; the LLM was
told to call a non-existent tool, returned empty text, and Maya said 'I could not hear you' every time."""
import pytest

from app.conversation.handoff_detector import MultilingualHandoffDetector as D

MUST_HANDOFF = [
    # caller's exact words from the call (STT output)
    "బోధన విధంగా కాదండి, మీ కౌన్సిలర్ కి కనెక్ట్ చేస్తారా?",
    "ఈ కౌన్సిలర్ కి హ్యూమన్ కౌన్సిలర్ కి కనెక్ట్ చేయండి కాలు",
    "మీ హ్యూమన్ కౌన్సిలర్ కి కాల్ కనెక్ట్ చేయండి.",
    "హ్యూమన్ కౌన్సిలర్ కి కనెక్ట్ చేయండి.",
    # variants
    "కౌన్సెలర్ తో మాట్లాడాలి",
    "counsellor ki connect cheyandi",
    "connect to human counselor",
    "I want to talk to a counsellor",
    "Can you connect me with a counsellor please",
    "please transfer my call to a human",
    "मुझे काउंसलर से बात करनी है",
]

MUST_NOT_HANDOFF = [
    "transfer certificate ela teesukovali?",
    "fee transfer cheyacha?",
    "సర్టిఫికెట్ ట్రాన్స్‌ఫర్ ఎలా?",
    "Telugu lo matladandi",
    "Can you speak in Telugu?",
    "counselor will call me back?",
    "కౌన్సిలర్ నాకు కాల్ చేస్తారా?",
    "What courses do you have?",
    "ఫీజు ఎంత అండి?",
]


@pytest.mark.parametrize("text", MUST_HANDOFF)
def test_counselor_requests_are_handoffs(text):
    r = D.detect(text, lang="te-IN")
    assert r.is_handoff_requested and r.confidence >= 0.85, text


@pytest.mark.parametrize("text", MUST_NOT_HANDOFF)
def test_normal_questions_are_not_handoffs(text):
    assert D.detect(text, lang="te-IN").is_handoff_requested is False, text


def test_prompt_no_longer_mentions_missing_tool():
    import inspect
    from app.conversation import prompts
    assert "request_human_handoff" not in inspect.getsource(prompts)
