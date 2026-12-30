"""Step 1 (client call 1 Dec): greeting protection, recording notice, stale STT final, course names, phone EQ."""
import asyncio
import time

import numpy as np
import pytest

from app.pipeline.engine import is_filler_or_unprompted_backchannel
from app.pipeline.queues import PipelineQueueBundle
from app.pipeline.turn_manager import TurnManager
from app.session.state import SessionState
from app.tts.text_normalizer import SpeechTextNormalizer


def _loud_frame() -> bytes:
    t = np.arange(320) / 16000.0
    wave = 0.5 * np.sin(2 * np.pi * 220 * t) + 0.3 * np.sin(2 * np.pi * 660 * t)
    return (wave * 20000).astype(np.int16).tobytes()


def _greeting_manager(protect_ms: str, monkeypatch) -> tuple[TurnManager, SessionState]:
    monkeypatch.setenv("GREETING_PROTECT_MS", protect_ms)
    session = SessionState(session_id="step1_greeting", organization_id="org", agent_id="agent", language="te-IN")
    session.is_greeting_playing = True
    session.is_bot_speaking = True
    tm = TurnManager(session=session, queues=PipelineQueueBundle(), min_greeting_barge_in_frames=4)
    return tm, session


def _feed(tm: TurnManager, frames: int):
    results = []
    for _ in range(frames):
        results.append(tm.handle_speech_frame(is_speech=True, frame_data=_loud_frame(), vad_confidence=0.99))
    return results


def test_sound_at_greeting_start_does_not_cut_greeting(monkeypatch):
    tm, session = _greeting_manager("3000", monkeypatch)
    results = _feed(tm, 60)  # 1.2 s of loud sound, like "this call is now being recorded"
    assert "BARGE_IN" not in results
    assert session.is_greeting_playing is True


def test_caller_can_still_cut_in_after_protection(monkeypatch):
    tm, session = _greeting_manager("3000", monkeypatch)
    _feed(tm, 5)
    tm._greeting_seen_at_ms = time.time() * 1000 - 3500  # protection window has passed
    assert "BARGE_IN" in _feed(tm, 40)


def test_protection_off_with_zero(monkeypatch):
    tm, _ = _greeting_manager("0", monkeypatch)
    assert "BARGE_IN" in _feed(tm, 40)


@pytest.mark.parametrize("text", [
    "కాల్ ఇస్ నౌ బీయింగ్ రికార్డెడ్.",
    "This call is now being recorded.",
    "Your call may be recorded for quality purposes",
])
def test_recording_notice_is_ignored(text):
    ignore, reason = is_filler_or_unprompted_backchannel(text, SessionState(session_id="s", organization_id="org", agent_id="agent"))
    assert ignore and reason == "telephony_recording_notice"


@pytest.mark.parametrize("text", ["మీరేం కోర్సెస్ ఆఫర్ చేస్తారండి?", "record chesara meeru", "fee entha"])
def test_real_questions_are_not_ignored(text):
    ignore, _ = is_filler_or_unprompted_backchannel(text, SessionState(session_id="s", organization_id="org", agent_id="agent"))
    assert not ignore


def test_stale_final_from_previous_turn_is_not_reused():
    from app.stt.sarvam import SarvamSTTProvider

    async def run():
        provider = SarvamSTTProvider(api_key="test")
        stream = provider.create_streaming_session(language_code="te-IN")
        sent = []

        class FakeWS:
            async def send(self, msg):
                sent.append(msg)

        stream._ws = FakeWS()
        stream._is_connected = True
        # the previous turn's result arrives after the new turn started
        stream.reset_turn("turn_new")
        stream._final_transcript = "ఓకే మీ దగ్గర ఎక్కువ కొడుకు వస్తా."
        stream._final_seq_of_text = 3      # result #3 ...
        stream._consumed_final_seq = 3     # ... was already used by the previous turn
        stream._final_event.set()

        async def fresh_result():
            await asyncio.sleep(0.05)
            stream._final_transcript = "ఒక్క నిమిషం, మీ దగ్గర ఏ కోర్సులు ఉన్నాయి?"
            stream._final_event.set()

        asyncio.ensure_future(fresh_result())

        async def no_rest(*a, **k):
            raise AssertionError("REST fallback should not run")

        provider.transcribe_audio = no_rest
        res = await stream.finalize(language_code="te-IN", audio_bytes=b"\x00\x00" * 1600, turn_id="turn_new")
        for t in (stream._sender_task, stream._receiver_task):
            if t:
                t.cancel()
        return res

    res = asyncio.run(run())
    assert res.text == "ఒక్క నిమిషం, మీ దగ్గర ఏ కోర్సులు ఉన్నాయి?"


def test_course_names_are_spoken_clearly():
    import json, os
    prons = json.load(open(os.path.join(os.path.dirname(__file__), "..", "fixtures_oneid_custom_settings.json"),
                           encoding="utf-8"))["pronunciations"]
    out = SpeechTextNormalizer.normalize_for_speech(
        "మా దగ్గర PingFederate, SailPoint ISC, Okta, AD + Entra ID, Saviynt కోర్సులు ఉన్నాయి.", "te-IN", overrides=prons)
    assert "పింగ్ ఫెడరేట్" in out
    assert "ఏడీ ప్లస్ ఎంట్రా ఐడీ" in out
    assert "సేవియంట్" in out and "Saviynt" not in out
    for spelling in ("Savyint", "Savynit", "saviynt"):
        assert "సేవియంట్" in SpeechTextNormalizer.normalize_for_speech(f"{spelling} course", "te-IN", overrides=prons)


def test_phone_eq_cuts_boom_and_lifts_clarity():
    from scipy.signal import sosfreqz
    from app.tts.sarvam import _phone_eq_sos

    _, h = sosfreqz(_phone_eq_sos(16000), worN=[60, 1000, 3000], fs=16000)
    db = 20 * np.log10(np.abs(h))
    assert db[0] < -10        # low boom removed
    assert abs(db[1]) < 1.0   # voice body unchanged
    assert 2.0 < db[2] < 4.0  # consonants a little clearer


def test_phone_eq_can_be_switched_off(monkeypatch):
    from app.tts.sarvam import SpeechLeveler

    monkeypatch.setenv("VOICE_PHONE_EQ", "false")
    x = np.ones(640, dtype=np.float32)
    assert np.array_equal(SpeechLeveler()._equalize(x), x)


def test_no_comma_inside_names():
    """A comma inside a name makes the voice pause mid-name: 5 courses sounded like 8 broken words."""
    import re
    out = SpeechTextNormalizer.normalize_for_speech(
        "మా దగ్గర PingFederate, SailPoint ISC, Okta, AD + Entra ID, ఇంకా Saviynt కోర్సులు ఉన్నాయి.", "te-IN")
    parts = [p.strip() for p in re.split(r"[,،]", out)]
    assert len(parts) == 5, parts  # exactly the 4 list commas from the text, none added
