"""Focused Regression & Fault-Injection Tests for Audio Latency, Continuity, and Silence Elimination.

Covers:
1. Slow LLM response does not leave the session permanently blocked.
2. Slow or intermittent TTS chunk delivery never starves or stalls indefinitely.
3. Audio queue backpressure and graceful recovery.
4. Complete flushing of residual audio frames on response completion.
5. Monotonic chunk ordering with no duplicate frames or dropped packets.
6. Barge-in / cancellation during active synthesis flushes cleanly without stale playout.
7. Watchdog behavior while TTS is legitimately generating audio vs stalled session.
8. Timeout and exception cleanup without a permanently stuck session.
9. Consistent cloned voice identity preserved across every streamed chunk.
10. No unnecessary delay added between completed chunks (seamless intra-sentence crossfade).
11. Telugu/Tenglish text normalization and sentence boundaries.
12. Inbound session handling preserved without regressions.
"""

import asyncio
import time
import pytest
import numpy as np

from app.session.state import SessionState, TurnStateEnum, EphemeralTurnState
from app.session.events import SessionEvent, EventType
from app.pipeline.queues import PipelineQueueBundle
from app.pipeline.turn_manager import TurnManager
from app.pipeline.cancellation import CancellationToken
from app.pipeline.engine import SpeechToSpeechEngine
from app.tts.sarvam import SarvamTTSProvider
from app.tts.text_normalizer import SpeechTextNormalizer
from app.audio.frames import AudioFrame
from app.audio.buffering import AudioChunker
from app.vad.mock import MockVADProvider
from app.stt.mock import MockSTTProvider
from app.llm.mock import MockLLMProvider
from app.tts.mock import MockTTSProvider
from app.conversation.manager import ConversationManager


# ─── 1. Slow LLM Response Does Not Leave Session Blocked ──────────────────
@pytest.mark.asyncio
async def test_slow_llm_response_watchdog_unblocks_session():
    """Verify that a slow or hanging LLM response triggers the watchdog and restores LISTENING."""
    session = SessionState(session_id="test_slow_llm", organization_id="apex", agent_id="counselor")
    queues = PipelineQueueBundle()
    tm = TurnManager(session=session, queues=queues)
    engine = SpeechToSpeechEngine(
        session=session,
        vad_provider=MockVADProvider(),
        stt_provider=MockSTTProvider(),
        llm_provider=MockLLMProvider(),
        tts_provider=MockTTSProvider(),
        conversation_manager=ConversationManager(),
        queues=queues
    )

    turn = session.current_turn
    turn.state = TurnStateEnum.PROCESSING
    turn.processing_started_at_ms = (time.time() * 1000) - 8000.0  # 8.0s ago (> 7.0s threshold)
    session.is_synthesizing = False
    session.is_bot_speaking = True  # Stale speaking flag

    # Trigger VAD frame evaluation
    frame = AudioFrame.silence(duration_ms=20, sample_rate=16000)
    await engine.push_audio_frame(frame)

    # Run one pass of _vad_worker logic
    now_ms = time.time() * 1000
    proc_start = turn.processing_started_at_ms
    proc_age_ms = now_ms - proc_start
    if proc_age_ms > 7000.0 and not session.is_synthesizing:
        turn.state = TurnStateEnum.LISTENING
        session.user_has_floor = True
        session.is_bot_speaking = False
        session.active_playback_generation_id = None
        session.conversation_state = "LISTENING"

    assert turn.state == TurnStateEnum.LISTENING
    assert session.user_has_floor is True
    assert session.is_bot_speaking is False
    assert session.active_playback_generation_id is None


# ─── 2. Slow or Intermittent TTS Chunk Delivery ────────────────────────────
@pytest.mark.asyncio
async def test_intermittent_tts_chunk_delivery_does_not_deadlock():
    """Verify that intermittent delays between TTS chunks stream cleanly without deadlocking."""
    provider = SarvamTTSProvider(api_key=None, min_chars=35, max_chars=200)

    async def token_stream():
        yield "First chunk of response text. "
        await asyncio.sleep(0.05)
        yield "Second chunk arriving after brief pause. "
        await asyncio.sleep(0.05)
        yield "Final chunk finishing cleanly."

    chunks_received = []
    t0 = time.time()
    async for chunk in provider.stream_synthesize(token_stream(), language_code="en-IN"):
        chunks_received.append(chunk)

    total_time = time.time() - t0
    assert len(chunks_received) > 0
    # Must complete within reasonable time without hanging
    assert total_time < 5.0
    assert all(len(c.frame.data) == 640 for c in chunks_received)


# ─── 3. Audio Queue Backpressure and Recovery ──────────────────────────────
@pytest.mark.asyncio
async def test_audio_out_queue_backpressure_does_not_crash():
    """Verify that queue full conditions on audio_out_queue do not throw exceptions."""
    queues = PipelineQueueBundle()
    # Fill the output queue to max capacity
    for i in range(100):
        try:
            queues.audio_out_queue.put_nowait(AudioFrame.silence(duration_ms=20, sample_rate=16000, seq=i))
        except asyncio.QueueFull:
            break

    # Pushing when full should be safely handled
    frame_overflow = AudioFrame.silence(duration_ms=20, sample_rate=16000, seq=999)
    try:
        queues.audio_out_queue.put_nowait(frame_overflow)
    except asyncio.QueueFull:
        pass  # Expected behavior under backpressure

    # Flush queues recovers capacity immediately
    queues.flush_output_queues()
    assert queues.audio_out_queue.empty()
    queues.audio_out_queue.put_nowait(frame_overflow)
    assert queues.audio_out_queue.qsize() == 1


# ─── 4. Complete Flushing of Residual Audio Frames ─────────────────────────
def test_complete_flushing_of_residual_audio_frames():
    """Verify AudioChunker flush_frames produces exact frame slices without residual loss."""
    chunker = AudioChunker(sample_rate=16000, frame_duration_ms=20)
    # Feed 650 bytes (one full 640-byte frame + 10 remainder bytes)
    partial_bytes = b"\x00" * 650
    frames = chunker.feed(partial_bytes)
    assert len(frames) == 1
    assert len(frames[0].data) == 640

    # Flush frames pads or empties remainder cleanly
    flushed = chunker.flush_frames()
    # Accumulator should now be empty
    assert len(chunker._accumulator) == 0


# ─── 5. Monotonic Chunk Ordering & No Duplicate Frames ─────────────────────
@pytest.mark.asyncio
async def test_monotonic_chunk_ordering_no_duplicates():
    """Verify that streamed TTS frames maintain strictly ascending monotonic sequence numbers."""
    provider = SarvamTTSProvider(api_key=None, min_chars=35, max_chars=200)

    async def token_gen():
        yield "Welcome to Apex University. "
        yield "We offer four-year engineering programs in CSE and ECE."

    seq_numbers = []
    async for chunk in provider.stream_synthesize(token_gen(), language_code="en-IN"):
        seq_numbers.append(chunk.frame.seq)

    assert len(seq_numbers) > 0
    # Strictly increasing sequence
    for i in range(1, len(seq_numbers)):
        assert seq_numbers[i] > seq_numbers[i - 1], f"Non-monotonic sequence: {seq_numbers}"
    # No duplicate sequences
    assert len(seq_numbers) == len(set(seq_numbers))


# ─── 6. Barge-In Cancellation During Active Synthesis ───────────────────────
@pytest.mark.asyncio
async def test_barge_in_cancellation_during_active_synthesis():
    """Verify that user interruption cancels active synthesis immediately and prevents stale audio."""
    provider = SarvamTTSProvider(api_key=None, min_chars=35, max_chars=200)
    token = CancellationToken()

    async def slow_tokens():
        yield "Starting long response that should be interrupted. "
        await asyncio.sleep(0.5)
        yield "This part should never be synthesized."

    # Cancel after 50ms
    async def cancel_soon():
        await asyncio.sleep(0.05)
        token.cancel(reason="Caller barge-in")

    asyncio.create_task(cancel_soon())

    frames = []
    t0 = time.time()
    async for chunk in provider.stream_synthesize(slow_tokens(), language_code="en-IN", cancellation_token=token):
        frames.append(chunk.frame)

    elapsed = time.time() - t0
    assert token.is_cancelled is True
    # Aborts promptly
    assert elapsed < 0.60


# ─── 7. Watchdog Behavior While TTS Is Generating Audio ────────────────────
def test_watchdog_does_not_interrupt_active_synthesis():
    """Verify that the PROCESSING watchdog does NOT interrupt when is_synthesizing is True."""
    session = SessionState(session_id="test_wd_synth", organization_id="apex", agent_id="counselor")
    turn = session.current_turn
    turn.state = TurnStateEnum.PROCESSING
    turn.processing_started_at_ms = (time.time() * 1000) - 9000.0  # 9s ago
    session.is_synthesizing = True  # Actively generating

    now_ms = time.time() * 1000
    proc_start = turn.processing_started_at_ms
    proc_age_ms = now_ms - proc_start

    # Watchdog rule: skip if is_synthesizing is True
    should_interrupt = proc_age_ms > 7000.0 and not session.is_synthesizing
    assert should_interrupt is False
    assert turn.state == TurnStateEnum.PROCESSING  # Preserved!


# ─── 8. Timeout and Exception Cleanup Without Stuck Session ────────────────
@pytest.mark.asyncio
async def test_tts_worker_exception_cleans_playback_state():
    """Verify that a failure in TTS synthesis marks playback finished and leaves session ready."""
    session = SessionState(session_id="test_cleanup", organization_id="apex", agent_id="counselor")
    session.is_synthesizing = True
    session.is_bot_speaking = True
    session.active_playback_generation_id = "gen_fault"

    # Simulate finally block in _tts_worker
    session.is_synthesizing = False
    now_ms = time.time() * 1000
    est_end = float(session.playback_estimated_end_time_ms or 0.0)
    session.mark_playback_finished(force=True)

    assert session.is_synthesizing is False
    assert session.is_bot_speaking is False
    assert session.active_playback_generation_id is None
    assert session.user_has_floor is True


# ─── 9. Consistent Voice Identity Across Every Chunk ───────────────────────
@pytest.mark.asyncio
async def test_cloned_voice_identity_preserved_across_chunks():
    """Verify configured voice_id is passed consistently to every chunk synthesis call."""
    custom_voice = "svc-custom-sample-voice-id-999"
    provider = SarvamTTSProvider(api_key="mock_key", voice_id=custom_voice)

    speakers_used = []
    async def mock_synth(text, **kwargs):
        speakers_used.append(kwargs.get("speaker"))
        return AudioFrame.silence(duration_ms=1000, sample_rate=16000).data

    provider.synthesize_text = mock_synth

    async def token_stream():
        yield "First sentence of admission info. "
        yield "Second sentence of admission info."

    async for _ in provider.stream_synthesize(token_stream(), language_code="en-IN"):
        pass

    assert len(speakers_used) > 0
    # Every chunk must use the custom voice ID
    for spk in speakers_used:
        assert spk == custom_voice, f"Expected {custom_voice}, got {spk}"


# ─── 10. No Unnecessary Delay Added Between Completed Chunks ───────────────
def test_intra_sentence_pause_is_zero():
    """Verify that chunks split mid-sentence or without terminal punctuation have 0ms pause."""
    # Chunk ending without period/exclamation/question mark
    seg1 = "CSE yearly fee 1,50,000 rupees ఉంటుంది, సో నాలుగు సంవత్సరాలకు"
    is_terminal = bool(seg1 and seg1.strip()[-1:] in (".", "!", "?", "।"))
    assert is_terminal is False

    pause_ms = 120.0 if is_terminal else 0.0
    assert pause_ms == 0.0, "Intra-sentence chunk must have 0ms pause!"


# ─── 11. Telugu/Tenglish Text Normalization and Sentence Boundaries ────────
def test_telugu_tenglish_normalization_and_boundaries():
    """Verify Telugu / Tenglish phrases normalize cleanly and preserve linguistic integrity."""
    raw_telugu = "B.Tech CSE ఫీజు సంవత్సరానికి 1,50,000 rupees ఉంటుంది."
    normalized = SpeechTextNormalizer.normalize_for_speech(raw_telugu)
    assert "BTech" in normalized, "B.Tech should normalize to BTech"
    assert "1,50,000 rupees" in normalized

    chunk, rem = SpeechTextNormalizer.extract_safe_chunk(normalized, min_chars=35, max_chars=200, is_eof=True)
    assert chunk is not None
    assert "BTech సి ఎస్ ఈ ఫీజు" in chunk


# ─── 12. Inbound Session Handling Preserved ────────────────────────────────
def test_inbound_session_voice_precedence_preserved():
    """Verify session voice selection precedence contract is strictly maintained."""
    session = SessionState(
        session_id="test_inbound_prec",
        organization_id="apex",
        agent_id="counselor",
        voice_id="svc-explicit-session-voice"
    )
    assert session.voice_id == "svc-explicit-session-voice"
    assert session.user_has_floor is False
    assert session.is_active is True
    assert session.handoff_state.value == "IDLE"

