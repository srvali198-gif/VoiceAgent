"""Regression tests for mid-call silent turns found in production logs (Nov 2026).

1. A valid answer must not be lost because a newer noise/filler sound opened a new turn.
2. An answer must be dropped when the caller asked a new question in the newer turn.
3. An empty LLM reply is retried once, and falls back to a short clarification if still empty.
"""
import asyncio

import pytest

from app.session.state import SessionState
from app.pipeline.queues import PipelineQueueBundle
from app.pipeline.engine import SpeechToSpeechEngine, empty_reply_fallback_text
from app.vad.mock import MockVADProvider
from app.stt.mock import MockSTTProvider
from app.llm.mock import MockLLMProvider
from app.llm.base import LLMChunk, LLMResponse
from app.tts.mock import MockTTSProvider
from app.conversation.manager import ConversationManager


def _engine(llm=None, session_id="midcall"):
    session = SessionState(session_id=session_id, organization_id="org_apex", agent_id="counselor")
    engine = SpeechToSpeechEngine(
        session=session,
        vad_provider=MockVADProvider(),
        stt_provider=MockSTTProvider(),
        llm_provider=llm or MockLLMProvider(),
        tts_provider=MockTTSProvider(),
        conversation_manager=ConversationManager(),
        queues=PipelineQueueBundle(),
    )
    return engine, session


@pytest.mark.asyncio
async def test_answer_plays_when_newer_turn_is_discarded_noise():
    engine, session = _engine(session_id="noise")
    t1 = session.start_new_turn(reason="caller question")
    engine._valid_user_turn_ids.add(t1.turn_id)
    t2 = session.start_new_turn(reason="breath / noise")

    async def discard_later():
        await asyncio.sleep(0.1)
        engine._discarded_turn_ids.add(t2.turn_id)

    asyncio.create_task(discard_later())
    assert await engine._resolve_superseding_turn(t1.turn_id, t1.generation_id, timeout_s=1.0) is True


@pytest.mark.asyncio
async def test_answer_dropped_when_newer_turn_is_real_question():
    engine, session = _engine(session_id="newq")
    t1 = session.start_new_turn(reason="caller question")
    engine._valid_user_turn_ids.add(t1.turn_id)
    t2 = session.start_new_turn(reason="caller asks something else")
    engine._valid_user_turn_ids.add(t2.turn_id)
    assert await engine._resolve_superseding_turn(t1.turn_id, t1.generation_id, timeout_s=1.0) is False


@pytest.mark.asyncio
async def test_gate_decision_is_cached_and_times_out_safely():
    engine, session = _engine(session_id="timeout")
    t1 = session.start_new_turn(reason="caller question")
    engine._valid_user_turn_ids.add(t1.turn_id)
    session.start_new_turn(reason="caller still speaking")
    assert await engine._resolve_superseding_turn(t1.turn_id, t1.generation_id, timeout_s=0.2) is False
    # Second call returns the cached decision immediately.
    assert engine._tts_gate_decisions[t1.generation_id] is False


class _EmptyStreamLLM(MockLLMProvider):
    def __init__(self, retry_text=""):
        super().__init__()
        self.retry_text = retry_text
        self.retries = 0

    async def stream_chat(self, messages, tools=None, cancellation_token=None, temperature=0.3, max_tokens=150):
        yield LLMChunk(delta="", is_complete=True, finish_reason="stop")

    async def generate_chat(self, messages, tools=None, temperature=0.3, max_tokens=256):
        self.retries += 1
        return LLMResponse(content=self.retry_text)


async def _drain(queue):
    items = []
    while not queue.empty():
        items.append(queue.get_nowait())
    return items


@pytest.mark.asyncio
@pytest.mark.parametrize("retry_text", ["We have clubs for music, dance and robotics.", ""])
async def test_empty_llm_reply_is_retried_then_falls_back(retry_text):
    llm = _EmptyStreamLLM(retry_text=retry_text)
    engine, session = _engine(llm=llm, session_id="empty")
    turn = session.start_new_turn(reason="caller question")
    turn.raw_transcript = "What clubs and cultural events happen on campus?"
    engine._valid_user_turn_ids.add(turn.turn_id)

    await engine._process_conversation_turn(turn.raw_transcript, turn.turn_id, turn.generation_id,
                                            turn.cancellation_token, "en-IN", router_checked=True)

    items = await _drain(engine.queues.tts_in_queue)
    spoken = "".join(i["delta"] for i in items if isinstance(i, dict) and i.get("delta") not in (None, "__EOF__"))
    expected = retry_text or empty_reply_fallback_text("en-IN")
    assert llm.retries == 1
    assert spoken.strip() == expected
    assert any(isinstance(i, dict) and i.get("delta") == "__EOF__" for i in items)


def test_fallback_text_per_language():
    assert "చెప్తారా" in empty_reply_fallback_text("te-IN")
    assert empty_reply_fallback_text("en-IN").startswith("Sorry")
    assert empty_reply_fallback_text(None).startswith("Sorry")


@pytest.mark.asyncio
async def test_answer_plays_when_session_rotated_to_fresh_turn_after_discard():
    """Production run: the 'Hmm' turn was discarded and the session already rotated to an empty idle turn."""
    engine, session = _engine(session_id="rotated")
    t1 = session.start_new_turn(reason="caller question")
    engine._valid_user_turn_ids.add(t1.turn_id)
    await asyncio.sleep(0.002)
    t2 = session.start_new_turn(reason="hmm")
    engine._discarded_turn_ids.add(t2.turn_id)
    await asyncio.sleep(0.002)
    session.start_new_turn(reason="fresh idle turn after discard")
    engine.turn_manager._total_turn_speech_ms = 0.0
    assert await engine._resolve_superseding_turn(t1.turn_id, t1.generation_id, timeout_s=1.0) is True


@pytest.mark.asyncio
async def test_false_barge_in_resumes_interrupted_answer():
    engine, session = _engine(session_id="resume")
    t1 = session.start_new_turn(reason="caller question")
    engine._turn_answer_text[t1.turn_id] = "Yes, separate hostels are available for boys and girls."
    now = __import__("time").time() * 1000
    engine._turn_first_audio_ms[t1.turn_id] = now - 300      # answer had played for 0.3 s
    engine._last_interrupt = {"turn": t1.turn_id, "at": now}
    t2 = session.start_new_turn(reason="barge-in that was only 'hmm'")
    t2.is_post_barge_in = True

    assert await engine._maybe_resume_interrupted_answer("filler") is True
    items = await _drain(engine.queues.tts_in_queue)
    assert items[0]["delta"].startswith("Yes, separate hostels")
    assert items[0]["source"] == "system_message" and items[0]["turn_id"] == t2.turn_id
    assert items[-1]["delta"] == "__EOF__"


@pytest.mark.asyncio
async def test_no_resume_when_answer_already_mostly_played():
    engine, session = _engine(session_id="noresume")
    t1 = session.start_new_turn(reason="caller question")
    engine._turn_answer_text[t1.turn_id] = "A long answer that already played for several seconds."
    now = __import__("time").time() * 1000
    engine._turn_first_audio_ms[t1.turn_id] = now - 6000
    engine._last_interrupt = {"turn": t1.turn_id, "at": now}
    t2 = session.start_new_turn(reason="barge-in")
    t2.is_post_barge_in = True
    assert await engine._maybe_resume_interrupted_answer("filler") is False
    assert engine.queues.tts_in_queue.empty()
