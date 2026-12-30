"""The number of another person, spoken in parts, through the real turn code of the engine."""
import pytest

from tests.unit.test_integration_contract import (ConversationManager, EventType, MockLLMProvider, MockSTTProvider, MockTTSProvider,
                                                  MockVADProvider, PipelineQueueBundle, SessionState, SpeechToSpeechEngine)


@pytest.fixture
def engine():
    s = SessionState(session_id="num", organization_id="o", agent_id="a", call_id="c")
    e = SpeechToSpeechEngine(session=s, vad_provider=MockVADProvider(), stt_provider=MockSTTProvider(), llm_provider=MockLLMProvider(),
                             tts_provider=MockTTSProvider(), conversation_manager=ConversationManager(), queues=PipelineQueueBundle())
    s.other_number_turns, s.structured_input_mode = 2, "PHONE_NUMBER"     # the agent has just asked for the number
    return e


async def hear(engine, text):
    """Returns what was saved as the caller's words, or None while still listening."""
    engine.stt_provider.default_text = text
    t = engine.session.start_new_turn(reason=text)
    await engine._process_stt_turn(audio_bytes=b"\x01\x00" * 24000, turn_id=t.turn_id, generation_id=t.generation_id, token=t.cancellation_token)
    out = None
    while not engine.queues.event_out_queue.empty():
        ev = engine.queues.event_out_queue.get_nowait()
        if ev.event == EventType.TRANSCRIPT_FINAL and ev.data.get("speaker") == "caller":
            out = ev.data["text"]
    return out


@pytest.mark.asyncio
async def test_parts_are_joined_and_not_saved_as_the_callers_number(engine):
    assert await hear(engine, "98765") is None                 # waits, says nothing
    assert await hear(engine, "43210") == "9876543210"
    s = engine.session
    assert s.structured_input_mode == "NORMAL" and s.other_number_turns == 0 and not s.numeric_segments
    assert "phone_number" not in s.extracted_lead


@pytest.mark.asyncio
async def test_ordinary_words_while_waiting(engine):
    assert await hear(engine, "one minute please wait") == "one minute please wait"
    assert engine.session.structured_input_mode == "PHONE_NUMBER"  # still waiting for the number
    assert await hear(engine, "please write it down") == "please write it down"
    assert engine.session.structured_input_mode == "PHONE_NUMBER"
    assert await hear(engine, "98765 43210") == "9876543210"


@pytest.mark.asyncio
async def test_own_different_number_still_saved(engine):
    engine.session.other_number_turns = 0
    assert await hear(engine, "9876543210") == "9876543210"
    assert engine.session.extracted_lead["phone_number"] == "9876543210"
