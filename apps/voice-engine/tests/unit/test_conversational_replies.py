"""Regression: real calls 15 Nov 2026. Half of Maya's replies were 150-233 chars with 3-4 sentences/questions;
callers want short, counselor-like turns."""
import pytest

from app.pipeline.engine import apply_reply_length_guard, SpeechToSpeechEngine
from app.conversation.manager import ConversationManager, CONVERSATION_STYLE_DIRECTIVE
from app.session.state import SessionState
from app.pipeline.queues import PipelineQueueBundle
from app.vad.mock import MockVADProvider
from app.stt.mock import MockSTTProvider
from app.llm.mock import MockLLMProvider
from app.llm.base import LLMChunk
from app.tts.mock import MockTTSProvider

LONG_TE = ("మేము JEE మరియు NEET కోసం ప్రత్యేక కోచింగ్ అందిస్తున్నాము. "
           "స్కోర్ మెరుగుపరచుకోవాలనుకునే వారి కోసం repeater batches కూడా ఉన్నాయి. "
           "మీరు ఏ exam కి ప్రిపేర్ అవుతున్నారో చెప్తారా? అలాగే మీ పేరు కూడా చెప్తారా?")


def _stream(text, step=7):
    so_far, out = "", ""
    for i in range(0, len(text), step):
        d, stop = apply_reply_length_guard(so_far, text[i:i + step])
        so_far += d
        out += d
        if stop:
            break
    return out


def test_long_telugu_reply_stops_after_two_sentences():
    out = _stream(LONG_TE)
    assert out.count(".") + out.count("?") == 2
    assert "పేరు" not in out          # third/fourth asks dropped
    assert out.rstrip().endswith(".")


def test_short_filler_sentence_does_not_count():
    out = _stream("సరే అండి. We have JEE and NEET coaching with repeater batches. Which exam are you preparing for? Also tell me your name.")
    assert out.startswith("సరే అండి.")
    assert out.rstrip().endswith("for?")


def test_abbreviations_and_decimals_are_not_sentence_ends():
    out = _stream("We offer B.Tech and 1.5 year programs at Rs.50,000 per year. Would you like details?")
    assert out.endswith("details?")


def test_hard_char_cap_without_punctuation():
    out = _stream("word " * 80)
    assert len(out) <= 220


def test_short_reply_untouched():
    assert _stream("Hello sir, how can I help you?") == "Hello sir, how can I help you?"


@pytest.mark.asyncio
async def test_style_directive_in_prompt():
    s = SessionState(session_id="style", organization_id="org_apex", agent_id="counselor")
    s.language_selection_complete = True
    msgs = await ConversationManager().assemble_llm_messages(s, "Hello sir")
    assert CONVERSATION_STYLE_DIRECTIVE.strip() in msgs[0]["content"]


class _LongLLM(MockLLMProvider):
    async def stream_chat(self, messages, tools=None, cancellation_token=None, temperature=0.3, max_tokens=150):
        for i in range(0, len(LONG_TE), 9):
            yield LLMChunk(delta=LONG_TE[i:i + 9])
        yield LLMChunk(delta="", is_complete=True, finish_reason="stop")


@pytest.mark.asyncio
async def test_engine_speaks_and_stores_only_the_short_reply():
    session = SessionState(session_id="short", organization_id="org_apex", agent_id="counselor")
    engine = SpeechToSpeechEngine(session=session, vad_provider=MockVADProvider(), stt_provider=MockSTTProvider(),
                                  llm_provider=_LongLLM(), tts_provider=MockTTSProvider(),
                                  conversation_manager=ConversationManager(), queues=PipelineQueueBundle())
    turn = session.start_new_turn(reason="q")
    turn.raw_transcript = "What courses do you have?"
    await engine._process_conversation_turn(turn.raw_transcript, turn.turn_id, turn.generation_id,
                                            turn.cancellation_token, "te-IN", router_checked=True)
    spoken = ""
    while not engine.queues.tts_in_queue.empty():
        item = engine.queues.tts_in_queue.get_nowait()
        if isinstance(item, dict) and item.get("delta") not in (None, "__EOF__"):
            spoken += item["delta"]
    assert "పేరు" not in spoken
    assert session.messages[-1]["content"] == spoken      # history matches what was spoken
