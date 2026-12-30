"""Permanent locks for the Callwise platform (every customer). If one of these fails, a past mistake has come back."""
import json
import os
import re
import time

import pytest

from app.pipeline.engine import is_implausible_speech_rate
from app.stt.normalization import apply_stt_corrections
from app.tts.text_normalizer import SpeechTextNormalizer as N

ROOT = os.path.abspath(os.path.join(os.path.dirname(__file__), "..", ".."))
ONEID = json.load(open(os.path.join(ROOT, "tests", "fixtures_oneid_custom_settings.json"), encoding="utf-8"))

NAME_SAMPLES = [
    ("te-IN", "మా దగ్గర PingFederate, SailPoint ISC, Okta, AD + Entra ID, ఇంకా Saviynt కోర్సులు ఉన్నాయి."),
    ("en-IN", "We have PingFederate, SailPoint ISC, Okta, AD + Entra ID and Saviynt."),
    ("en-IN", "Dr. Ravi Kumar in Dermatology and Dr. Anitha Reddy in Cardiology are available."),
    ("en-IN", "HDFC Bank, Bajaj Finserv and ICICI Prudential offer EMI plans."),
    ("hi-IN", "हमारे पास NEET, JEE और AIIMS की तैयारी है।"),
    ("te-IN", "మా దగ్గర MBA, BTech CSE, ఇంకా MCA కోర్సులు ఉన్నాయి."),
]


@pytest.mark.parametrize("lang,text", NAME_SAMPLES)
@pytest.mark.parametrize("overrides", [None, ONEID["pronunciations"]])
def test_never_adds_a_comma_inside_a_name(lang, text, overrides):
    """Lock 1: a comma inside a name makes the voice pause mid-name (5 courses sounded like 8 broken words)."""
    out = N.normalize_for_speech(text, lang, overrides=overrides)
    assert out.count(",") == text.count(","), out


@pytest.mark.parametrize("lang,text", NAME_SAMPLES)
def test_streaming_chunks_never_add_commas(lang, text):
    chunk, rest = N.extract_safe_chunk(text, is_eof=True, language_code=lang, overrides=ONEID["pronunciations"])
    assert chunk.count(",") == text.count(",")


CUSTOMER_WORDS = ["oneid", "pingfederate", "ping federate", "saviynt", "savyint", "savynit", "sailpoint",
                  "sail point", "okta", "entra", "8179645268"]


def test_no_customer_words_in_app_code():
    """Lock 2: customer names and spellings live in each agent's settings, never in the engine code."""
    hits = []
    for base, _, files in os.walk(os.path.join(ROOT, "app")):
        for f in files:
            if f.endswith(".py"):
                path = os.path.join(base, f)
                text = open(path, encoding="utf-8").read().lower()
                for w in CUSTOMER_WORDS:
                    if re.search(r"(?<![a-z])" + re.escape(w) + r"(?![a-z])", text):
                        hits.append(f"{os.path.relpath(path, ROOT)}: {w}")
    assert not hits, "customer-specific words found in app code:\n" + "\n".join(hits)


def test_quiet_caller_can_interrupt():
    """Lock 3: the quiet-caller barge-in test must keep passing (soft-spoken callers can cut in)."""
    from tests.realtime.test_problem_validation import test_p1_case7_quiet_sustained_sentence_confirms
    test_p1_case7_quiet_sustained_sentence_confirms()


@pytest.mark.parametrize("word,expected", [
    ("ISC", "ఐ ఎస్ సి"), ("HDFC", "హెచ్ డి ఎఫ్ సి"), ("CSE", "సి ఎస్ ఈ"), ("PG", "పి జి"),
    ("NEET", "NEET"), ("AIIMS", "AIIMS"), ("NASA", "NASA"), ("NOT", "NOT"),
])
def test_telugu_short_forms_spelled_only_when_said_as_letters(word, expected):
    # Measured 1 Dec: in Telugu, "CSE" written in English letters was heard as "KGNB"; letter names were right.
    assert N.normalize_for_speech(f"మా దగ్గర {word} ఉంది.", "te-IN") == f"మా దగ్గర {expected} ఉంది."


def test_english_short_forms_unchanged():
    assert N.normalize_for_speech("We offer BTech CSE and an MBA.", "en-IN") == "We offer BTech CSE and an MBA."


def test_joined_words_are_split_and_plus_is_spoken():
    assert N.normalize_for_speech("మా దగ్గర PingFederate, BajajFinserv ఉన్నాయి.", "te-IN") == \
        "మా దగ్గర Ping Federate, Bajaj Finserv ఉన్నాయి."
    assert N.normalize_for_speech("WhatsApp and PingFederate", "en-IN") == "WhatsApp and PingFederate"
    assert "ప్లస్" in N.normalize_for_speech("AD + Entra ID", "te-IN")


def test_agent_pronunciations_win_over_general_rules():
    out = N.normalize_for_speech("Saviynt, PingFederate and oneID 365.", "te-IN", overrides=ONEID["pronunciations"])
    assert "సేవియంట్" in out and "పింగ్ ఫెడరేట్" in out and "వన్ ఐ డి త్రీ సిక్స్టీ ఫైవ్" in out
    # another customer's list never leaks into this one
    assert "సేవియంట్" not in N.normalize_for_speech("Saviynt", "te-IN")


def test_agent_heard_word_fixes():
    fixed = apply_stt_corrections("నాకు సేల్ పాయింట్ ఇంకా పింగ్ ఫెడరేట్ గురించి, one id 365 lo octa fees",
                                  ONEID["stt_corrections"])
    assert fixed == "నాకు SailPoint ఇంకా PingFederate గురించి, oneID 365 lo Okta fees"
    assert apply_stt_corrections("sale point", None) == "sale point"


@pytest.mark.parametrize("text,ms,noise", [
    ("బ్రెడ్ బ్రెడ్ నేను తినను కదా నాకు ఇచ్చేయమ్మా బ్రెడ్ హలో", 620, True),   # background voices, 1 Dec call
    ("అవసరం లేదు, మీ దగ్గర ఏ ఏ కోర్సెస్ అవైలబుల్ ఉన్నాయో చెప్తారా?", 3560, False),
    ("ఓకే", 1160, False),
    ("what are the fees for the okta course please", 2400, False),
    ("one two three four five six", 0, False),  # unknown duration: never discard
])
def test_too_many_words_for_the_time_is_background(text, ms, noise, monkeypatch):
    monkeypatch.setenv("IMPLAUSIBLE_SPEECH_FILTER", "true")
    assert is_implausible_speech_rate(text, ms) is noise


def test_greeting_protection_is_short(monkeypatch):
    monkeypatch.delenv("GREETING_PROTECT_MS", raising=False)
    from app.pipeline.queues import PipelineQueueBundle
    from app.pipeline.turn_manager import TurnManager
    from app.session.state import SessionState
    tm = TurnManager(session=SessionState(session_id="g", organization_id="o", agent_id="a"), queues=PipelineQueueBundle())
    assert tm.greeting_protect_ms == 1200.0


def test_platform_rules_reach_every_agent():
    from app.conversation.prompts import PLATFORM_VOICE_RULES
    assert "Never put a comma or pause inside a name" in PLATFORM_VOICE_RULES
    assert "do not ask whether the line is connected" in PLATFORM_VOICE_RULES


def test_warm_list_keeps_recent_phrases(tmp_path):
    from app.tts.cache import TTSCacheManager
    TTSCacheManager.initialize(disk_cache_dir=str(tmp_path))
    TTSCacheManager._warm, TTSCacheManager._warm_loaded, TTSCacheManager._warm_saved_at = [], True, 0.0
    TTSCacheManager.put("నమస్కారం అండి!", "te-IN", b"\x01\x00" * 10, speaker="kavitha")
    time.sleep(0.01)
    TTSCacheManager.put("Hello!", "en-IN", b"\x01\x00" * 10, speaker="kavitha")
    first = TTSCacheManager.load_warm_list()[0]
    assert first["text"] == "Hello!" and len(TTSCacheManager.load_warm_list()) == 2
