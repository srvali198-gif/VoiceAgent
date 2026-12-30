"""Locks for the 4 loopholes found in the 1 Dec simulated calls (every customer)."""
import asyncio
import time
from types import SimpleNamespace

import numpy as np
import pytest

from app.conversation.router import FastQueryRouter as R
from app.pipeline.engine import ReplyMarkerFilter, SpeechToSpeechEngine, caller_asked_something, is_own_echo


# ---------------------------------------------------------------- 3. goodbye spellings
@pytest.mark.parametrize("text", [
    "సరే థ్యాంక్ యూ అండి", "థ్యాంక్ యూ అండి.", "థ్యాంక్యూ", "థాంక్యూ అండి", "సరే థాంక్స్", "ok thank u", "thanku", "బై అండి",
    "థాంక్ యు", "धन्यवाद", "ok bye",
])
def test_goodbye_spellings_end_the_call(text):
    assert R.is_explicit_goodbye(text), text


@pytest.mark.parametrize("text", ["థ్యాంక్ యూ, ఫీజు ఎంత?", "Thank you, what is the fee?", "థ్యాంక్స్, ఆన్లైన్ ఉందా ఎంత"])
def test_thanks_with_a_question_is_not_goodbye(text):
    assert not R.is_explicit_goodbye(text)


# ---------------------------------------------------------------- 3/4. reply markers
def test_markers_removed_even_when_split():
    f = ReplyMarkerFilter()
    out = f.feed("ధన్యవాదాలు అండి! [END") + f.feed("_CALL]") + f.flush()
    assert out == "ధన్యవాదాలు అండి! " and "[END_CALL]" in f.seen


def test_ignore_marker_detected():
    f = ReplyMarkerFilter()
    assert f.feed("[IGN") == "" and f.feed("ORE]") == "" and "[IGNORE]" in f.seen


def test_normal_brackets_are_spoken():
    f = ReplyMarkerFilter()
    assert f.feed("ఫీజు [రెండు లక్షలు]") + f.flush() == "ఫీజు [రెండు లక్షలు]"


@pytest.mark.parametrize("text,asked", [("సరే థాంక్యూ", False), ("థాంక్యూ, ఫీజు ఎంత?", True), ("ok bye", False),
                                        ("what about online?", True)])
def test_end_call_only_when_no_question(text, asked):
    assert caller_asked_something(text) is asked


# ---------------------------------------------------------------- 2. keep-and-compare
def test_own_words_are_echo_new_words_are_caller():
    maya = "SailPoint ISC కోర్సుకి ఫీజు రెండు లక్షల రూపాయలు అండి, ముందుగా యాభై వేలు అడ్వాన్స్ మాత్రమే కట్టాలి."
    assert is_own_echo("ఫీజు రెండు లక్షల రూపాయలు అండి", maya)
    assert not is_own_echo("ఆగండి, అది ఆన్లైన్ లో కూడా ఉంటుందా?", maya)
    assert not is_own_echo("anything", "")


def _fake_engine():
    eng = SpeechToSpeechEngine.__new__(SpeechToSpeechEngine)
    eng.session = SimpleNamespace(is_bot_speaking=True, active_playback_generation_id="g1", is_greeting_playing=False,
                                  active_playback_turn_id="t1", current_turn=SimpleNamespace(turn_id="t1"),
                                  last_response_text="మా దగ్గర ఐదు కోర్సులు ఉన్నాయి")
    eng._turn_answer_text = {"t1": "మా దగ్గర ఐదు కోర్సులు ఉన్నాయి"}
    eng.checked = []

    async def check(audio, maya_text):
        eng.checked.append((len(audio), maya_text))
    eng._check_overlap_speech = check
    return eng


@pytest.mark.asyncio
async def test_speech_over_maya_is_kept_and_checked(monkeypatch):
    monkeypatch.setenv("OVERLAP_SAFETY_NET", "true")
    eng = _fake_engine()
    for _ in range(40):                      # 0.8 s of caller speech while Maya talks, never confirmed as barge-in
        eng._track_overlap_speech(True, b"\x01\x00" * 320, None)
    for _ in range(25):                      # 0.5 s pause
        eng._track_overlap_speech(False, b"\x00\x00" * 320, None)
    await asyncio.sleep(0)
    assert len(eng.checked) == 1 and "మా దగ్గర ఐదు కోర్సులు ఉన్నాయి" in eng.checked[0][1]


@pytest.mark.asyncio
async def test_confirmed_barge_in_does_not_double_check(monkeypatch):
    monkeypatch.setenv("OVERLAP_SAFETY_NET", "true")
    eng = _fake_engine()
    for _ in range(20):
        eng._track_overlap_speech(True, b"\x01\x00" * 320, None)
    eng._track_overlap_speech(True, b"\x01\x00" * 320, "BARGE_IN")
    for _ in range(30):
        eng._track_overlap_speech(False, b"\x00\x00" * 320, None)
    await asyncio.sleep(0)
    assert eng.checked == []


# ---------------------------------------------------------------- 4. background level
def _tone(level, secs=1.0):
    t = np.arange(int(16000 * secs)) / 16000.0
    return (np.sin(2 * np.pi * 180 * t) * level * 32767).astype(np.int16).tobytes()


def test_quiet_background_voice_ignored_soft_caller_kept(monkeypatch):
    monkeypatch.setenv("BACKGROUND_LEVEL_DB", "12")
    eng = SpeechToSpeechEngine.__new__(SpeechToSpeechEngine)
    assert not eng._is_background_level(_tone(0.2))      # caller turn 1
    assert not eng._is_background_level(_tone(0.18))     # caller turn 2
    assert eng._is_background_level(_tone(0.035))        # 15 dB quieter: someone else near the phone
    assert not eng._is_background_level(_tone(0.1))      # 6 dB quieter: still the caller (soft)


def test_soft_spoken_caller_is_never_background(monkeypatch):
    monkeypatch.setenv("BACKGROUND_LEVEL_DB", "12")
    eng = SpeechToSpeechEngine.__new__(SpeechToSpeechEngine)
    for _ in range(4):
        assert not eng._is_background_level(_tone(0.02))  # quiet from the start = their normal level


# ---------------------------------------------------------------- 1. provider failure
def test_quota_error_marks_provider_down_and_recovers():
    from app.core import service_health as sh
    sh.STATE.update(down_since=None, consecutive_errors=0)
    sh.record_failure('Sarvam LLM stream returned 402: {"error":{"message":"No credits available."}}')
    assert sh.is_down()
    sh.record_ok()
    assert not sh.is_down()


def test_three_other_errors_in_a_row_mark_down():
    from app.core import service_health as sh
    sh.STATE.update(down_since=None, consecutive_errors=0)
    for _ in range(2):
        sh.record_failure("timeout")
    assert not sh.is_down()
    sh.record_failure("timeout")
    assert sh.is_down()
    sh.STATE.update(down_since=None, consecutive_errors=0)


def test_fallback_lines_exist_for_every_language():
    from app.core.service_health import FALLBACK_TEXT
    for kind in ("transfer", "call_later"):
        assert set(FALLBACK_TEXT[kind]) == {"te-IN", "en-IN", "hi-IN"}


def test_platform_prompt_has_ignore_and_end_call():
    from app.conversation.prompts import PLATFORM_VOICE_RULES
    assert "[IGNORE]" in PLATFORM_VOICE_RULES and "[END_CALL]" in PLATFORM_VOICE_RULES


# ---------------------------------------------------------------- tightening round (played part, resume, ducking, questions, outage)
from app.pipeline.engine import played_part, split_echo_prefix


@pytest.mark.parametrize("text", ["ఆన్లైన్ ఉందా", "ఫీజు తగ్గుతుందా", "జాబ్ వస్తుందా", "వివరాలు చెప్పండి", "is it online",
                                  "can I join next week", "మీ ఆఫీస్ ఎక్కడ", "ఎవరు మీరు"])
def test_questions_without_question_mark_are_recognised(text):
    assert caller_asked_something(text)


@pytest.mark.parametrize("text", ["అమ్మా టీ పెట్టు", "నేను బయటికి వెళ్తున్నా", "సరే"])
def test_plain_statements_are_not_questions(text):
    assert not caller_asked_something(text)


def test_only_the_played_part_counts():
    maya = "మా దగ్గర ఐదు కోర్సులు ఉన్నాయి అండి. వీటిలో దేని గురించి చెప్పమంటారు?"
    assert played_part(maya, 1150) == maya[:25]
    assert played_part(maya, 99999) == maya


def test_echo_prefix_is_stripped_and_caller_words_kept():
    maya_said = "పింగ్ ఫెడరేట్ కోర్సు ఫీజు రెండు లక్షలు PingFederate"
    all_echo, words = split_echo_prefix("పింగ్ ఫెడరేట్ ఆగండి ఆన్లైన్ ఉందా", maya_said)
    assert not all_echo and words == "ఆగండి ఆన్లైన్ ఉందా"
    assert split_echo_prefix("కోర్సు ఫీజు రెండు లక్షలు", maya_said) == (True, "")
    assert split_echo_prefix("ఆన్లైన్ ఉందా", maya_said) == (False, "ఆన్లైన్ ఉందా")


def test_one_bad_connection_does_not_trip_but_402_and_403_do():
    import time as _t
    from app.core import service_health as sh
    sh.STATE.update(down_since=None, consecutive_errors=0, recent_errors=[])
    sh.record_failure("ReadTimeout")
    sh.record_failure("429 Too Many Requests")
    assert not sh.is_down()
    sh.STATE["recent_errors"] = [_t.time() - 40, _t.time() - 35]       # old errors fall out of the 30 s window
    sh.record_failure("ReadTimeout")
    assert not sh.is_down()
    sh.record_failure("voice 403 invalid_api_key_error")
    assert sh.is_down()
    sh.STATE.update(down_since=None, consecutive_errors=0, recent_errors=[])
    sh.record_failure("{request_id: 20261201_ddfb2804-4021, code: 500}")
    assert not sh.is_down()
    sh.STATE.update(down_since=None, consecutive_errors=0, recent_errors=[])


def test_quiet_sound_ducks_instead_of_stopping(monkeypatch):
    monkeypatch.setenv("BACKGROUND_LEVEL_DB", "12")
    monkeypatch.setenv("GREETING_PROTECT_MS", "0")
    from app.pipeline.queues import PipelineQueueBundle
    from app.pipeline.turn_manager import TurnManager
    from app.session.state import SessionState
    s = SessionState(session_id="duck", organization_id="o", agent_id="a")
    s.is_bot_speaking = True
    s.active_playback_generation_id = "g1"
    s.caller_level_db = -16.0                      # caller usually speaks loud
    tm = TurnManager(session=s, queues=PipelineQueueBundle())
    t = np.arange(320) / 16000.0
    quiet = (np.sin(2 * np.pi * 200 * t) * 0.02 * 32767).astype(np.int16).tobytes()   # about -37 dB
    results = [tm.handle_speech_frame(is_speech=True, frame_data=quiet, vad_confidence=0.95) for _ in range(40)]
    assert "BARGE_IN" not in results
    assert getattr(s, "duck_until_ms", 0) > 0
