"""oneID 365 rollout: short forms spoken letter by letter, no canned fact answers in production,
language-switch replies without college wording."""
import json
import os

import pytest

from app.conversation import language as L
from app.conversation.router import FastQueryRouter, QueryComplexity
from app.tts.text_normalizer import SpeechTextNormalizer as N
from app.conversation.manager import ConversationManager
from app.rag.client import MockRAGProvider
from app.session.state import SessionState, GreetingStateEnum


@pytest.fixture
def mock_session():
    s = SessionState(session_id="s_oneid", organization_id="org_apex_univ", agent_id="agent_adm")
    s.conversation_state = "LISTENING"
    s.greeting_state = GreetingStateEnum.COMPLETED
    s.user_has_floor = True
    return s


@pytest.fixture
def conv_manager():
    return ConversationManager(rag_provider=MockRAGProvider())


ONEID = json.load(open(os.path.join(os.path.dirname(__file__), "..", "fixtures_oneid_custom_settings.json"), encoding="utf-8"))


def test_telugu_pronunciation():
    te = N.normalize_for_speech("మా IAM ప్రోగ్రామ్ లో SailPoint ISC, Okta, AD + Entra ID ఉన్నాయి.", "te-IN",
                                overrides=ONEID["pronunciations"])
    assert "ఐ ఏ ఎం" in te and "ఐ ఎస్ సి" in te and "ఏడీ ప్లస్ ఎంట్రా ఐడీ" in te and "ఆక్టా" in te
    assert "IAM" not in te


def test_english_pronunciation_and_normal_words_untouched():
    en = N.normalize_for_speech("Our IAM program at oneID 365 includes SC-300.", "en-IN", overrides=ONEID["pronunciations"])
    assert en == "Our IAM program at one I D three sixty five includes S C three hundred."
    assert N.normalize_for_speech("I am calling about it, Ad hoc.", "en-IN") == "I am calling about it, Ad hoc."


def test_switch_replies_have_no_admissions_wording():
    for table in (L.SWITCH_ACKNOWLEDGMENT, L.LANGUAGE_SELECTION_ACKNOWLEDGMENT):
        for text in table.values():
            assert "అడ్మిషన్" not in text and "admission" not in text.lower() and "एडमिशन" not in text


@pytest.mark.asyncio
async def test_production_default_sends_facts_to_ai(monkeypatch, mock_session, conv_manager):
    monkeypatch.delenv("FAST_FACT_ANSWERS", raising=False)
    comp, resp = await FastQueryRouter.route_and_resolve_fast_path(mock_session, "What is the BTech CSE fee?", conv_manager.rag_provider)
    assert resp is None or "1,50,000" not in resp


def test_short_english_greeting_does_not_switch_language():
    from app.conversation.language import LanguagePreferenceParser as P
    assert P.parse_language_preference("Hello Amit sir") is None
    assert P.parse_language_preference("Can you") is None
    assert P.parse_language_preference("English please") == "en-IN"
    assert P.parse_language_preference("I want to know about the Okta course fee") == "en-IN"


def test_mishearing_fixes():
    from app.stt.normalization import apply_stt_corrections

    def f(t):
        return apply_stt_corrections(t, ONEID["stt_corrections"])
    assert f("Is this 18365?") == "Is this oneID 365?"
    assert f("ping federal fee") == "PingFederate fee"
    assert f("octa fees") == "Okta fees"
    assert f("ఐడి ప్లస్ ఎంట్రా ఐడి కోర్సు") == "AD + Entra ID కోర్సు"
    assert f("I am an octagon near the sales point") == "I am an octagon near the sales point"


def test_silence_check_lines_are_short_and_kind():
    from app.pipeline.engine import SpeechToSpeechEngine as E
    for table in (E.SILENCE_CHECK_TEXT, E.SILENCE_GOODBYE_TEXT):
        assert set(table) == {"te-IN", "en-IN", "hi-IN"}
        assert all(len(t) < 120 for t in table.values())


def test_leveler_makes_quiet_and_loud_replies_equal():
    import numpy as np
    from app.tts.sarvam import SpeechLeveler
    def level(b):
        x = np.frombuffer(b, dtype=np.int16).astype(np.float64)
        return 20 * np.log10(np.sqrt(np.mean(x ** 2)) / 32768)
    t = np.arange(16000) / 16000.0
    tone = np.sin(2 * np.pi * 220 * t)
    quiet = (tone * 5000).astype(np.int16).tobytes()
    loud = (tone * 20000).astype(np.int16).tobytes()
    lv = SpeechLeveler(target_dbfs=-16)
    a = level(lv.process(quiet)); lv2 = SpeechLeveler(target_dbfs=-16); b = level(lv2.process(loud))
    assert abs(a - b) < 1.5
    out = np.frombuffer(SpeechLeveler(target_dbfs=-6).process(loud), dtype=np.int16)
    assert np.max(np.abs(out)) <= int(0.9 * 32767) + 1


def _locked_session():
    from app.session.state import SessionState
    s = SessionState(session_id="t_lock", organization_id="o", agent_id="a")
    s.primary_language = "te-IN"
    s.response_language_policy = "locked_with_explicit_switch"
    s.allowed_switch_languages = ["en-IN", "hi-IN"]
    s.language_selection_complete = False
    return s


@pytest.mark.parametrize("text,detected,expected", [
    ("So, what courses do you have?", "en-IN", "te-IN"),        # Telugu speech returned as English by auto STT
    ("What is the fee for Okta course?", "en-IN", "te-IN"),
    ("Hello Amit sir", "en-IN", "te-IN"),
    ("సో మీ దగ్గర ఏం కోర్సులు ఉన్నాయండి?", "te-IN", "te-IN"),
    ("English please", "en-IN", "en-IN"),                       # explicit request still switches
    ("ఇంగ్లీష్ లో మాట్లాడండి", "te-IN", "en-IN"),
    ("Can you speak in Hindi?", "en-IN", "hi-IN"),
])
def test_locked_call_keeps_language_unless_asked(text, detected, expected):
    from app.conversation.manager import ConversationManager
    s = _locked_session()
    ConversationManager(rag_provider=None).handle_language_selection_or_switch(s, text, detected_language=detected)
    assert (s.preferred_language or s.primary_language) == expected


@pytest.mark.asyncio
async def test_locked_call_opens_speech_to_text_in_call_language():
    from app.stt.sarvam import SarvamSTTProvider
    from app.pipeline.engine import SpeechToSpeechEngine
    from app.conversation.manager import ConversationManager
    from app.tts.mock import MockTTSProvider
    from app.vad.mock import MockVADProvider
    s = _locked_session()
    eng = SpeechToSpeechEngine(session=s, vad_provider=MockVADProvider(), stt_provider=SarvamSTTProvider(api_key="test-key"),
                               llm_provider=None, tts_provider=MockTTSProvider(), conversation_manager=ConversationManager(rag_provider=None))
    assert eng._stt_session.language_code == "te-IN"
    assert "language_code=te-IN" in eng._stt_session._get_ws_url()


def test_locked_telugu_call_still_follows_hindi_script_speaker():
    from app.conversation.manager import ConversationManager
    s = _locked_session()
    ConversationManager(rag_provider=None).handle_language_selection_or_switch(s, "आपके पास कौन-कौन से कोर्स हैं?", detected_language="hi-IN")
    assert s.preferred_language == "hi-IN"


def test_saved_voice_audio_changes_when_speed_changes(monkeypatch):
    from app.tts.cache import TTSCacheManager as C
    monkeypatch.setenv("TTS_TELUGU_PACE", "1.2")
    k1 = C.compute_cache_key("హలో అండి", "te-IN", "kavitha_te_conversation")
    monkeypatch.setenv("TTS_TELUGU_PACE", "1.35")
    k2 = C.compute_cache_key("హలో అండి", "te-IN", "kavitha_te_conversation")
    assert k1 != k2


def test_leveler_has_no_volume_steps_between_pieces():
    import numpy as np
    from app.tts.sarvam import SpeechLeveler
    lv = SpeechLeveler(target_dbfs=-16)
    t = np.arange(8000) / 16000.0
    ain = np.sin(2 * np.pi * 200 * t) * 4000
    bin_ = np.sin(2 * np.pi * 200 * t) * 16000
    oa = np.frombuffer(lv.process(ain.astype(np.int16).tobytes()), dtype=np.int16).astype(float)
    ob = np.frombuffer(lv.process(bin_.astype(np.int16).tobytes()), dtype=np.int16).astype(float)
    gain_end_a = np.max(np.abs(oa[-200:])) / np.max(np.abs(ain[-200:]))
    gain_start_b = np.max(np.abs(ob[:200])) / np.max(np.abs(bin_[:200]))
    assert abs(20 * np.log10(gain_start_b / gain_end_a)) < 1.5   # gain continues smoothly across the joint


def test_silence_line_never_asks_are_you_there():
    from app.pipeline.engine import SpeechToSpeechEngine as E
    for t in E.SILENCE_CHECK_TEXT.values():
        assert "hello" not in t.lower() and "హలో" not in t and "are you there" not in t.lower()
    assert "connected" in E.SILENCE_CHECK_TEXT["en-IN"].lower()


def test_outbound_call_screening_and_voicemail_get_honest_intro():
    from app.conversation.router import FastQueryRouter as R
    from app.session.state import SessionState
    s = SessionState(session_id="x", organization_id="o", agent_id="a")
    s.call_direction, s.agent_name, s.business_name = "outbound", "Maya", "oneID 365"
    r = R.screening_or_voicemail_reply(s, "If you record your name and reason for calling, I will see if this person is available")
    assert "Maya" in r and "oneID 365" in r and "AI" in r
    assert "try you again" in R.screening_or_voicemail_reply(s, "Please leave a message after the beep")
    assert R.screening_or_voicemail_reply(s, "What courses do you have?") is None
    s.call_direction = "inbound"
    assert R.screening_or_voicemail_reply(s, "record your name and reason for calling") is None


def test_same_voice_locked_for_english_and_hindi(monkeypatch):
    from app.tts.sarvam import SarvamTTSProvider
    monkeypatch.setenv("TTS_ENGLISH_SPEAKER", "kavitha_te_conversation")
    monkeypatch.setenv("TTS_HINDI_SPEAKER", "kavitha_te_conversation")
    t = SarvamTTSProvider(api_key="test", model="bulbul:v4-flash", telugu_speaker="kavitha_te_conversation")
    for lang in ("en-IN", "hi-IN", "te-IN"):
        assert t.resolve_speaker(lang) == "kavitha_te_conversation"
    for lang in ("en-IN", "hi-IN"):
        assert t.resolve_speaker(lang, "ishita") == "kavitha_te_conversation"


@pytest.mark.parametrize("text", ["నమః ఏ.", "హలో సార్", "Hello madam"])
def test_short_greeting_gets_no_language_switch_line(text):
    from app.conversation.manager import ConversationManager
    s = _locked_session()
    ack = ConversationManager(rag_provider=None).handle_language_selection_or_switch(s, text, detected_language="te-IN")
    assert ack is None or "ఇకపై తెలుగులో" not in ack


def test_naming_a_language_still_acknowledged():
    from app.conversation.manager import ConversationManager
    s = _locked_session()
    ack = ConversationManager(rag_provider=None).handle_language_selection_or_switch(s, "English please", detected_language="en-IN")
    assert ack


@pytest.mark.asyncio
async def test_goodbye_marks_call_to_end_and_new_question_cancels(mock_session, conv_manager):
    from app.conversation.router import FastQueryRouter as R, QueryComplexity
    comp, _ = await R.route_and_resolve_fast_path(mock_session, "ఓకే థాంక్యూ బాయ్", conv_manager.rag_provider)
    assert comp == QueryComplexity.GOODBYE and mock_session.end_call_after_reply is True
    await R.route_and_resolve_fast_path(mock_session, "Okta fee entha?", conv_manager.rag_provider)
    assert mock_session.end_call_after_reply is False


def test_end_event_type_exists():
    from app.session.events import EventType
    assert EventType.CALL_END_REQUESTED.value == "call.end_requested"


@pytest.mark.parametrize("text", ["Thank you", "థాంక్యూ అండి", "ధన్యవాదాలు", "धन्यवाद", "ok thanks"])
def test_bare_thank_you_closes_the_call(text):
    from app.conversation.router import FastQueryRouter as R
    assert R.is_explicit_goodbye(text)


def test_thank_you_with_question_is_not_goodbye():
    from app.conversation.router import FastQueryRouter as R
    assert not R.is_explicit_goodbye("Thank you, what is the fee?")


@pytest.mark.asyncio
async def test_slow_down_request_is_acknowledged_and_flagged(mock_session, conv_manager):
    from app.conversation.router import FastQueryRouter as R, QueryComplexity
    mock_session.preferred_language = mock_session.language = "te-IN"
    comp, reply = await R.route_and_resolve_fast_path(mock_session, "కొంచెం నిదానంగా మాట్లాడతారా?", conv_manager.rag_provider)
    assert comp == QueryComplexity.SIMPLE and "నెమ్మదిగా" in reply
    assert mock_session.speech_rate_change == -1


def test_engine_applies_speed_change_within_limits():
    from types import SimpleNamespace
    from app.pipeline.engine import SpeechToSpeechEngine as E
    fake = SimpleNamespace(session=SimpleNamespace(speech_rate_change=-1, session_id="x"),
                           tts_provider=SimpleNamespace(telugu_pace=1.35, pace=1.3))
    E._apply_speech_rate_change(fake)
    assert fake.tts_provider.telugu_pace == 1.15 and fake.tts_provider.pace == 1.15
    for _ in range(5):
        fake.session.speech_rate_change = -1
        E._apply_speech_rate_change(fake)
    assert fake.tts_provider.telugu_pace == 1.0 and fake.tts_provider.pace == 0.9


def test_each_language_has_its_own_speed(monkeypatch):
    from app.tts.sarvam import SarvamTTSProvider
    monkeypatch.setenv("TTS_HINDI_PACE", "1.25")
    t = SarvamTTSProvider(api_key="test", model="bulbul:v4-flash", pace=1.3, telugu_pace=1.35)
    assert t.get_pace_for_language("te-IN") == 1.35
    assert t.get_pace_for_language("en-IN") == 1.3
    assert t.get_pace_for_language("hi-IN") == 1.25


@pytest.mark.asyncio
async def test_every_reply_waits_the_same_minimum_gap(monkeypatch):
    import time
    from types import SimpleNamespace
    from app.pipeline.engine import SpeechToSpeechEngine as E
    monkeypatch.setenv("REPLY_MIN_DELAY_MS", "300")
    fake = SimpleNamespace(_current_metrics=SimpleNamespace(turn_id="t1", speech_end_time_ms=time.time() * 1000 - 50),
                           session=SimpleNamespace(session_id="x", language="en-IN"))
    t0 = time.time()
    await E._wait_for_reply_floor(fake, "t1")
    gap = (time.time() * 1000) - fake._current_metrics.speech_end_time_ms
    assert 280 <= gap <= 400
