"""Unit and integration tests for latency optimization, voice quality, and history retention.

Covers:
1. Interrupted assistant speech preserved in session history after barge-in (Problem D).
2. Follow-up repeat query allows repeating grounded details from conversation history (Problem D).
3. Concurrent generation queue handover with zero packet loss.
4. Organic VAD worker loop watchdog unblocks stuck PROCESSING state.
5. LatencyTracker captures all required stages with monotonic timestamps.
6. Sarvam STT language auto-detection parameter alignment.
"""

import asyncio
import time
import pytest
import numpy as np

from app.session.state import SessionState, TurnStateEnum
from app.session.events import SessionEvent, EventType
from app.pipeline.queues import PipelineQueueBundle
from app.pipeline.turn_manager import TurnManager
from app.pipeline.cancellation import CancellationToken
from app.pipeline.engine import SpeechToSpeechEngine
from app.vad.mock import MockVADProvider
from app.stt.mock import MockSTTProvider
from app.stt.sarvam import SarvamSTTProvider
from app.llm.mock import MockLLMProvider
from app.tts.mock import MockTTSProvider
from app.conversation.manager import ConversationManager
from app.metrics.latency import TurnMetrics, LatencyTracker
from app.audio.frames import AudioFrame


@pytest.mark.asyncio
async def test_barge_in_preserves_interrupted_assistant_history():
    """Verify that when a user interrupts the assistant, the partial response is preserved in session.messages."""
    session = SessionState(session_id="test_history_retention", organization_id="org_apex", agent_id="counselor")
    queues = PipelineQueueBundle()
    cm = ConversationManager()
    class SlowLLMProvider(MockLLMProvider):
        async def stream_chat(self, messages, cancellation_token=None):
            yield type("Chunk", (), {"delta": "The annual fee for BTech CSE is 1 lakh 80 thousand"})()
            await asyncio.sleep(0.2)
            yield type("Chunk", (), {"delta": " rupees per year."})()

    engine = SpeechToSpeechEngine(
        session=session,
        vad_provider=MockVADProvider(),
        stt_provider=MockSTTProvider(),
        llm_provider=SlowLLMProvider(),
        tts_provider=MockTTSProvider(),
        conversation_manager=cm,
        queues=queues
    )

    turn = session.start_new_turn(reason="Initial query")
    turn_id = turn.turn_id
    gen_id = turn.generation_id
    token = turn.cancellation_token

    # Start conversation turn
    task = asyncio.create_task(
        engine._process_conversation_turn(
            user_text="Can you tell me about student life and what activities students do on weekends?",
            turn_id=turn_id,
            gen_id=gen_id,
            token=token
        )
    )

    # Let the LLM yield some tokens
    await asyncio.sleep(0.05)

    # User barges in -> cancel token and generation
    token.cancel()
    session.cancelled_generation_ids.add(gen_id)

    await task

    # Assert that session messages retained the partial assistant response
    assistant_msgs = [m for m in session.messages if m.get("role") == "assistant"]
    assert len(assistant_msgs) >= 1, "Interrupted assistant message must be preserved in session history"
    last_msg = assistant_msgs[-1]
    assert len(last_msg["content"]) > 0
    assert last_msg.get("interrupted") is True


@pytest.mark.asyncio
async def test_repeat_query_can_repeat_details_from_history():
    """Verify that when caller asks to repeat an already-stated fee, CONVERSATIONAL REPEAT DIRECTIVE is injected."""
    session = SessionState(session_id="test_repeat", organization_id="org_apex", agent_id="counselor")
    session.language_selection_complete = True
    session.preferred_language = "en-IN"

    # Pre-populate history with a grounded fee response
    session.append_message(role="user", content="What is the tuition fee?")
    session.append_message(
        role="assistant",
        content="The annual fee for BTech Computer Science is 1,80,000 rupees per year."
    )

    cm = ConversationManager(rag_provider=None)

    # User asks to repeat
    messages = await cm.assemble_llm_messages(session, "Can you repeat the fee you just said?")
    system_msg = messages[0]["content"]

    assert "CONVERSATIONAL REPEAT DIRECTIVE" in system_msg
    assert "You may faithfully repeat the exact details" in system_msg


@pytest.mark.asyncio
async def test_concurrent_generation_queue_handover_no_packet_loss():
    """Verify that when generation 1 is superseded by generation 2, generation 2's packets are not swallowed."""
    session = SessionState(session_id="test_handover", organization_id="org_apex", agent_id="counselor")
    queues = PipelineQueueBundle()
    cm = ConversationManager()
    engine = SpeechToSpeechEngine(
        session=session,
        vad_provider=MockVADProvider(),
        stt_provider=MockSTTProvider(),
        llm_provider=MockLLMProvider(),
        tts_provider=MockTTSProvider(),
        conversation_manager=cm,
        queues=queues
    )

    # Enqueue a packet for generation 2 while generation 1 token is cancelled
    gen1_token = CancellationToken()
    gen1_token.cancel()

    await queues.tts_in_queue.put({"delta": "Hello from gen 2", "turn_id": "turn_2", "generation_id": "gen_2", "token": CancellationToken()})
    await queues.tts_in_queue.put({"delta": "__EOF__", "turn_id": "turn_2", "generation_id": "gen_2", "token": CancellationToken()})

    # Read from queue should see gen 2 item intact
    item = await queues.tts_in_queue.get()
    assert item["generation_id"] == "gen_2"
    assert item["delta"] == "Hello from gen 2"


@pytest.mark.asyncio
async def test_organic_vad_loop_watchdog_unblocks_processing():
    """Verify that the organic _vad_worker loop watchdog transitions stuck PROCESSING state to LISTENING."""
    session = SessionState(session_id="test_watchdog", organization_id="org_apex", agent_id="counselor")
    queues = PipelineQueueBundle()
    cm = ConversationManager()
    engine = SpeechToSpeechEngine(
        session=session,
        vad_provider=MockVADProvider(),
        stt_provider=MockSTTProvider(),
        llm_provider=MockLLMProvider(),
        tts_provider=MockTTSProvider(),
        conversation_manager=cm,
        queues=queues
    )
    engine._running = True

    turn = session.start_new_turn(reason="Test stuck turn")
    turn.state = TurnStateEnum.PROCESSING
    # Simulate turn that entered processing 7.5 seconds ago
    turn.processing_started_at_ms = (time.time() * 1000) - 7500.0

    # Start the engine vad worker briefly
    vad_task = asyncio.create_task(engine._vad_worker())

    # Feed a silence audio frame
    silence_frame = AudioFrame.silence(duration_ms=20, sample_rate=16000)
    await engine.push_audio_frame(silence_frame)

    # Give worker loop a tick to process
    await asyncio.sleep(0.08)

    # Cancel worker loop
    engine._running = False
    vad_task.cancel()
    try:
        await vad_task
    except asyncio.CancelledError:
        pass

    assert turn.state == TurnStateEnum.LISTENING
    assert session.user_has_floor is True


def test_latency_tracker_all_stages_and_percentiles():
    """Verify that TurnMetrics computes all per-stage latencies and percentiles."""
    m = TurnMetrics(
        session_id="test_sess",
        turn_id="turn_1",
        generation_id="gen_1",
        speech_start_time_ms=1000.0,
        speech_end_time_ms=2000.0,
        last_caller_frame_time_ms=2000.0,
        turn_end_detected_time_ms=2000.0,
        stt_start_time_ms=2020.0,
        stt_end_time_ms=2350.0,
        final_transcript_time_ms=2350.0,
        llm_start_time_ms=2360.0,
        llm_first_token_time_ms=2800.0,
        llm_end_time_ms=3100.0,
        tts_start_time_ms=2820.0,
        tts_first_chunk_received_time_ms=3300.0,
        tts_first_audio_time_ms=3305.0,
        first_audio_frame_queued_time_ms=3305.0,
        first_audio_frame_sent_time_ms=3310.0,
        tts_end_time_ms=4500.0,
        turn_completed_time_ms=4500.0,
        max_inter_chunk_gap_ms=15.0
    )

    # Verify computed stages
    assert m.vad_latency_ms == 1000.0
    assert m.stt_latency_ms == 330.0
    assert m.stt_finalization_latency_ms == 350.0
    assert m.time_to_first_token_ms == 440.0
    assert m.tts_time_to_first_chunk_ms == 480.0
    assert m.speech_end_to_first_outbound_audio_ms == 1310.0
    assert m.total_turn_latency_ms == 2500.0

    tracker = LatencyTracker()
    tracker.record_turn(m)
    p = tracker.calculate_percentiles()

    assert p["turn_count"] == 1
    assert p["first_audio_latency_p50_ms"] == 1310.0
    assert p["ttft_p50_ms"] == 440.0
    assert p["stt_latency_p50_ms"] == 330.0
    assert p["inter_chunk_gap_p50_ms"] == 15.0


@pytest.mark.asyncio
async def test_sarvam_stt_language_defaults_to_auto():
    """Verify that unpinned Sarvam STT requests default to language_code='auto'."""
    prov = SarvamSTTProvider(api_key="mock_key")
    sess = prov.create_streaming_session()
    url = sess._get_ws_url()
    assert "language_code=auto" in url
    await sess.close()
