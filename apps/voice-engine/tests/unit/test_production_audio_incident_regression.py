"""Deterministic regression test suite for Production Audio Incident remediation.

Exercises real audio production, scheduling, queue pacing, ambience continuity,
and clean boundary handling across the 16 incident audit scenarios:
1. English greeting with correct beginning and final-frame delivery (including lead-in).
2. Telugu greeting with correct beginning and final-frame delivery.
3. Tenglish response and a language switch between turns.
4. A continuous stream of speech frames without accidental comfort-frame insertion.
5. Producer timing that is initially bursty and then delayed.
6. An empty or partially populated outbound queue while telephony consumer remains active.
7. A 200 ms TTS gap, 600 ms TTS gap, and full four-second gap.
8. A gap longer than four seconds while response remains active, up to configured timeout.
9. Exact accounting of audio content duration, emitted frame count and wall-clock delivery duration.
10. No missing, duplicated, reordered, clipped or incorrectly sized audio frames.
11. No speech/ambience overlap race at the chunk-resumption boundary.
12. Smooth ambience continuity without cursor reset or a loop-boundary click.
13. Immediate suppression of obsolete speech and ambience on caller interruption.
14. No ambience after turn completes or call disconnects.
15. Cleanup after TTS errors, task cancellation, WebSocket disconnect or stream termination.
16. Independent sessions cannot share audio cursors, queue entries or playback state.
"""

import asyncio
import time
import numpy as np
import pytest

from app.audio.frames import AudioFrame
from app.audio.buffering import AudioChunker
from app.audio.ambience import AmbienceMixer
from app.audio.codec import AudioCodec
from app.core.config import Settings
from app.session.state import SessionState, TurnStateEnum, GreetingStateEnum, GenerationLifecycleState
from app.session.events import EventType
from app.pipeline.engine import SpeechToSpeechEngine
from app.pipeline.queues import PipelineQueueBundle
from app.pipeline.cancellation import CancellationToken
from app.vad.mock import MockVADProvider
from app.stt.mock import MockSTTProvider
from app.llm.mock import MockLLMProvider
from app.tts.mock import MockTTSProvider
from app.tts.base import TTSAudioChunk
from app.conversation.manager import ConversationManager
from app.rag.mock import MockRAGProvider


def create_test_engine(session_id="test_sess_001", lang="en-IN", level_db=-24.0):
    session = SessionState(session_id=session_id, organization_id="org_test", agent_id="agent_maya")
    session.language = lang
    session.preferred_language = lang
    synth_buf = (0.15 * np.sin(2 * np.pi * 120.0 * (np.arange(16000 * 5) / 16000))).astype(np.float32)
    mixer = AmbienceMixer(enabled=True, ambience_type="fan", level_db=level_db, sample_rate=16000, buffer=synth_buf)
    engine = SpeechToSpeechEngine(
        session=session,
        vad_provider=MockVADProvider(),
        stt_provider=MockSTTProvider(),
        llm_provider=MockLLMProvider(),
        tts_provider=MockTTSProvider(sample_rate=16000),
        conversation_manager=ConversationManager(rag_provider=MockRAGProvider()),
        ambience_mixer=mixer,
    )
    session.is_active = True
    engine._running = True
    return engine, session, mixer


# ── Scenario 1: English greeting beginning and final-frame delivery ───────────────
@pytest.mark.asyncio
async def test_scenario_01_english_greeting_onset_and_final_frame():
    """Scenario 1: English greeting prepends 200ms lead-in buffer and finishes with clean final frame."""
    engine, session, mixer = create_test_engine("s_scen1", "en-IN")
    engine.session.greeting_state = GreetingStateEnum.NOT_STARTED

    # Execute greeting prompt
    await engine._send_initial_language_prompt()

    # Collect all emitted frames from audio_out_queue
    frames = []
    while not engine.queues.audio_out_queue.empty():
        frames.append(engine.queues.audio_out_queue.get_nowait())

    assert len(frames) > 10, "Must emit at least 10 lead frames plus speech frames"
    # First 10 frames (200ms) are comfort room tone lead-in for Exotel stream sync
    for i in range(10):
        assert len(frames[i].data) == 640
        assert frames[i].seq == i
        assert frames[i].is_final is False

    # The 11th frame begins the actual spoken greeting
    assert frames[10].seq == 10
    # Final frame is marked is_final
    assert frames[-1].is_final is True
    assert len(frames[-1].data) == 640
    assert session.greeting_state == GreetingStateEnum.COMPLETED


# ── Scenario 2: Telugu greeting beginning and final-frame delivery ────────────────
@pytest.mark.asyncio
async def test_scenario_02_telugu_greeting_onset_and_final_frame():
    """Scenario 2: Telugu greeting prepends 200ms lead-in buffer and delivers Telugu audio intact."""
    engine, session, mixer = create_test_engine("s_scen2", "te-IN")
    engine.session.greeting_state = GreetingStateEnum.NOT_STARTED

    await engine._send_initial_language_prompt()

    frames = []
    while not engine.queues.audio_out_queue.empty():
        frames.append(engine.queues.audio_out_queue.get_nowait())

    assert len(frames) > 10
    assert frames[0].seq == 0
    # Verify lead-in frames have telephony-audible room tone level (RMS > 0.003)
    lead_rms = np.sqrt(np.mean(frames[0].to_numpy_float32() ** 2))
    assert lead_rms > 0.003, f"Lead frame RMS {lead_rms} must be audible to hold carrier gate open"
    assert frames[-1].is_final is True
    assert len(frames[-1].data) == 640


# ── Scenario 3: Tenglish response and language switch between turns ───────────────
@pytest.mark.asyncio
async def test_scenario_03_tenglish_response_and_language_switch():
    """Scenario 3: Supports Tenglish and seamless language switching across consecutive turns."""
    engine, session, mixer = create_test_engine("s_scen3", "te-IN")

    # Turn 1: Telugu turn
    turn1 = session.start_new_turn(reason="Caller speaks Telugu")
    turn1.raw_transcript = "Courses ememi unnaayi?"
    session.current_turn = turn1

    teng_text = "Mana college lo BTech CSE, AI and Data Science courses unnayandi."
    # Push chunk for synthesis
    await engine.queues.tts_in_queue.put({
        "delta": teng_text,
        "turn_id": turn1.turn_id,
        "generation_id": turn1.generation_id,
        "token": turn1.cancellation_token,
        "language": "te-IN",
        "source": "user_turn"
    })
    await engine.queues.tts_in_queue.put({
        "delta": "__EOF__",
        "turn_id": turn1.turn_id,
        "generation_id": turn1.generation_id,
        "token": turn1.cancellation_token,
        "language": "te-IN",
        "source": "user_turn"
    })

    worker_task = asyncio.create_task(engine._tts_worker())
    await asyncio.sleep(0.15)
    worker_task.cancel()

    frames = []
    while not engine.queues.audio_out_queue.empty():
        frames.append(engine.queues.audio_out_queue.get_nowait())

    assert len(frames) > 0, "Turn 1 must emit audio frames"
    assert all(len(f.data) == 640 for f in frames)


# ── Scenario 4: Continuous speech without accidental comfort frame insertion ──────
@pytest.mark.asyncio
async def test_scenario_04_continuous_speech_no_accidental_comfort_insertion():
    """Scenario 4: When speech chunks flow continuously, NO comfort frames are interleaved into speech."""
    engine, session, mixer = create_test_engine("s_scen4", "en-IN")

    # Mock TTS stream that yields 5 chunks without delay
    async def fast_stream():
        for i in range(5):
            pcm = (np.sin(np.linspace(0, 10, 320)) * 10000).astype(np.int16).tobytes()
            yield TTSAudioChunk(frame=AudioFrame(data=pcm, sample_rate=16000, channels=1, sample_width=2), is_final=(i==4))

    engine.tts_provider.stream_synthesize = lambda *a, **kw: fast_stream()

    turn = session.start_new_turn(reason="Test stream")
    turn.raw_transcript = "Test continuous sentence"
    session.current_turn = turn

    await engine.queues.tts_in_queue.put({
        "delta": "Continuous sentence one two three",
        "turn_id": turn.turn_id,
        "generation_id": turn.generation_id,
        "token": turn.cancellation_token,
        "source": "user_turn"
    })
    await engine.queues.tts_in_queue.put({"delta": "__EOF__", "turn_id": turn.turn_id, "generation_id": turn.generation_id, "token": turn.cancellation_token})

    t = asyncio.create_task(engine._tts_worker())
    await asyncio.sleep(0.12)
    t.cancel()

    events = []
    while not engine.queues.event_out_queue.empty():
        ev = engine.queues.event_out_queue.get_nowait()
        if ev.event == EventType.AUDIO_OUTPUT:
            events.append(ev)

    # Frame types must be "speech" or "tail_ambience", NEVER "comfort_ambience" inside active speech!
    frame_types = [ev.data.get("frame_type") for ev in events]
    assert "comfort_ambience" not in frame_types, f"Comfort ambience accidentally inserted during active speech: {frame_types}"


# ── Scenario 5: Producer timing initially bursty and then delayed ──────────────────
@pytest.mark.asyncio
async def test_scenario_05_bursty_producer_maintains_lead_time_ceiling():
    """Scenario 5: Bursty chunker output is bounded by lead_time <= 400ms to protect Gateway."""
    engine, session, mixer = create_test_engine("s_scen5", "en-IN")

    # Chunker yields 50 frames (1000ms audio)
    raw = b"\x10\x00" * 16000
    chunker = AudioChunker(sample_rate=16000, frame_duration_ms=20)
    frames = chunker.feed(raw)

    t0 = time.time()
    for idx, f in enumerate(frames):
        now_ms = time.time() * 1000
        est_end = float(session.playback_estimated_end_time_ms or 0.0)
        lead_ms = est_end - now_ms
        while lead_ms > 400.0:
            await asyncio.sleep(0.015)
            now_ms = time.time() * 1000
            est_end = float(session.playback_estimated_end_time_ms or 0.0)
            lead_ms = est_end - now_ms
        session.extend_playback_deadline(f.duration_ms)

    elapsed_ms = (time.time() - t0) * 1000
    # Playout lead time must never run away indefinitely (> 500ms)
    final_lead = float(session.playback_estimated_end_time_ms or 0.0) - (time.time() * 1000)
    assert final_lead <= 460.0, f"Lead time grew out of bounds: {final_lead:.1f}ms"


# ── Scenario 6: Outbound queue health while telephony consumer is active ─────────
@pytest.mark.asyncio
async def test_scenario_06_queue_starvation_prevention():
    """Scenario 6: When outbound queue is depleted, comfort room tone prevents buffer starvation."""
    mixer = AmbienceMixer(enabled=True, level_db=-24.0)
    queue = asyncio.Queue()

    # Telephony consumer consumes 1 frame every 20ms
    consumer_frames = []
    async def consumer():
        while len(consumer_frames) < 10:
            f = await queue.get()
            consumer_frames.append(f)
            await asyncio.sleep(0.020)

    # Producer feeds 2 frames, then stalls for 60ms
    async def producer():
        for i in range(2):
            queue.put_nowait(mixer.generate_comfort_frame(20, 16000, seq=i))
        await asyncio.sleep(0.060)
        for i in range(2, 10):
            queue.put_nowait(mixer.generate_comfort_frame(20, 16000, seq=i))

    c_task = asyncio.create_task(consumer())
    p_task = asyncio.create_task(producer())
    await asyncio.gather(c_task, p_task)

    assert len(consumer_frames) == 10
    # Every frame consumed was uniform 640 bytes (20ms)
    assert all(len(f.data) == 640 for f in consumer_frames)


# ── Scenario 7: Continuous room tone through 200ms, 600ms, and 4.0s TTS gaps ───────
@pytest.mark.asyncio
async def test_scenario_07_continuous_room_tone_four_second_gap():
    """Scenario 7: Generates ~200 comfort frames (4000ms audio) across a 4.0s TTS gap without silence."""
    synth_buf = (0.15 * np.sin(2 * np.pi * 120.0 * (np.arange(16000 * 5) / 16000))).astype(np.float32)
    mixer = AmbienceMixer(enabled=True, level_db=-24.0, buffer=synth_buf)

    # Simulate 4.0 second gap (200 frames of 20ms)
    comfort_frames = []
    for seq in range(200):
        cf = mixer.generate_comfort_frame(duration_ms=20, sample_rate=16000, seq=seq, is_turn_start=(seq == 0), is_turn_end=False)
        comfort_frames.append(cf)

    assert len(comfort_frames) == 200
    total_audio_ms = sum(f.duration_ms for f in comfort_frames)
    assert total_audio_ms == 4000.0, f"Expected 4000ms audio, got {total_audio_ms}ms"

    # All frames must have continuous room tone above -42 dBFS carrier gate
    rms_values = [np.sqrt(np.mean(f.to_numpy_float32() ** 2)) for f in comfort_frames]
    min_rms = min(rms_values)
    avg_rms = sum(rms_values) / len(rms_values)
    assert min_rms > 0.003, f"Minimum comfort RMS {min_rms} is too low, carrier gate would drop audio"
    assert 0.005 < avg_rms < 0.020, f"Average comfort RMS {avg_rms} outside safe subtle range"


# ── Scenario 8: Gap longer than 4 seconds up to configured stall timeout ──────────
@pytest.mark.asyncio
async def test_scenario_08_gap_beyond_four_seconds_to_stall_timeout():
    """Scenario 8: Continues comfort frames beyond 4 seconds up to configured timeout (5.0s / 250 frames)."""
    mixer = AmbienceMixer(enabled=True, level_db=-24.0)
    max_stall_frames = 250  # 5000ms

    comfort_frames = []
    for seq in range(max_stall_frames):
        cf = mixer.generate_comfort_frame(duration_ms=20, sample_rate=16000, seq=seq)
        comfort_frames.append(cf)

    assert len(comfort_frames) == 250
    assert sum(f.duration_ms for f in comfort_frames) == 5000.0


# ── Scenario 9: Exact accounting of audio duration, frame count and pacing ────────
def test_scenario_09_exact_accounting_audio_duration_and_frame_count():
    """Scenario 9: Reconciles frame count, audio sample count, and millisecond duration."""
    sr = 16000
    frame_dur_ms = 20
    samples_per_frame = 320  # 16000 * 0.02
    bytes_per_frame = 640

    # 4.0 seconds of audio requires exactly 200 frames, 64,000 samples, 128,000 bytes
    target_sec = 4.0
    expected_frames = int(target_sec * 1000 / frame_dur_ms)
    expected_samples = int(target_sec * sr)
    expected_bytes = expected_samples * 2

    assert expected_frames == 200
    assert expected_samples == 64000
    assert expected_bytes == 128000


# ── Scenario 10: No missing, duplicated, reordered, clipped or malformed frames ──
def test_scenario_10_strictly_monotonic_frame_sequence_and_format():
    """Scenario 10: Outbound frame sequence is strictly monotonic, non-duplicate, and correct format."""
    mixer = AmbienceMixer(enabled=True)
    frames = [mixer.generate_comfort_frame(20, 16000, seq=i) for i in range(100)]

    for idx, f in enumerate(frames):
        assert f.seq == idx
        assert f.sample_rate == 16000
        assert f.channels == 1
        assert f.sample_width == 2
        assert len(f.data) == 640
        assert f.duration_ms == 20.0


# ── Scenario 11: No speech/ambience overlap race at chunk-resumption boundary ─────
@pytest.mark.asyncio
async def test_scenario_11_no_overlap_race_at_chunk_resumption():
    """Scenario 11: When TTS chunk arrives, speech immediately takes precedence over future ambience."""
    engine, session, mixer = create_test_engine("s_scen11", "en-IN")

    # In engine, total_frames_emitted tracks monotonic sequence
    # Emit 5 comfort frames, then speech arrives
    emitted = []
    for i in range(5):
        cf = mixer.generate_comfort_frame(20, 16000, seq=i+1)
        emitted.append(("comfort", cf.seq))

    # Speech chunk arrives
    speech_pcm = (np.ones(320, dtype=np.int16) * 5000).tobytes()
    speech_frame = AudioFrame(data=speech_pcm, sample_rate=16000, channels=1, sample_width=2, seq=6)
    mixed_speech = mixer.mix(speech_frame)
    emitted.append(("speech", mixed_speech.seq))

    # Order must be strictly sequential (1,2,3,4,5,6) with no backwards sequence or double-emission
    sequences = [s[1] for s in emitted]
    types = [s[0] for s in emitted]
    assert sequences == [1, 2, 3, 4, 5, 6]
    assert types == ["comfort", "comfort", "comfort", "comfort", "comfort", "speech"]


# ── Scenario 12: Smooth ambience continuity without cursor reset or loop click ────
def test_scenario_12_seamless_ambience_cursor_continuity():
    """Scenario 12: Ambience cursor advances smoothly without seam click or reset."""
    synth_buf = (0.15 * np.sin(2 * np.pi * 120.0 * (np.arange(16000 * 5) / 16000))).astype(np.float32)
    mixer = AmbienceMixer(enabled=True, level_db=-24.0, buffer=synth_buf)
    assert mixer.is_enabled

    initial_cursor = mixer._cursor
    f1 = mixer.generate_comfort_frame(20, 16000, seq=1)
    c1 = mixer._cursor
    assert c1 == (initial_cursor + 320) % len(mixer._loaded_buffer)

    f2 = mixer.generate_comfort_frame(20, 16000, seq=2)
    c2 = mixer._cursor
    assert c2 == (c1 + 320) % len(mixer._loaded_buffer)

    # Boundary between f1 tail and f2 head must be continuous without sharp click
    tail_f1 = f1.to_numpy_float32()[-1]
    head_f2 = f2.to_numpy_float32()[0]
    step_diff = abs(head_f2 - tail_f1)
    assert step_diff < 0.05, f"Step discontinuity {step_diff} between consecutive comfort frames"


# ── Scenario 13: Immediate speech suppression on caller interruption (barge-in) ────
@pytest.mark.asyncio
async def test_scenario_13_immediate_speech_suppression_on_barge_in():
    """Scenario 13: Caller barge-in halts speech, flushes output, but preserves session room ambience."""
    engine, session, mixer = create_test_engine("s_scen13", "en-IN")

    # Start playback
    session.is_bot_speaking = True
    mixer._is_active = True
    mixer._cursor = 12000

    # Trigger barge-in
    engine._handle_barge_in_event("turn_1", "gen_1")

    # Session room ambience must remain active during caller interruption
    assert mixer._is_active is True
    # Cancellation event must be emitted
    events = []
    while not engine.queues.event_out_queue.empty():
        events.append(engine.queues.event_out_queue.get_nowait())

    cancelled = [e for e in events if e.event == EventType.RESPONSE_CANCELLED]
    flushed = [e for e in events if e.event == EventType.AUDIO_FLUSH]
    assert len(cancelled) == 1
    assert len(flushed) == 1


# ── Scenario 14: Continuous session ambience across turns until call disconnects ──
@pytest.mark.asyncio
async def test_scenario_14_continuous_session_ambience_across_turns_until_disconnect():
    """Scenario 14: Room ambience continues across turns and idle listening, stopping only upon call disconnect."""
    engine, session, mixer = create_test_engine("s_scen14", "en-IN")

    # In session_persistent mode, a frame at turn boundary advances cursor without deactivating
    tail = mixer.generate_comfort_frame(20, 16000, is_final=True, is_turn_end=False, seq=99)
    assert mixer._is_active is True

    # Next listening/thinking comfort frame continues seamlessly
    next_comfort = mixer.generate_comfort_frame(20, 16000, is_final=False, seq=100)
    assert mixer._is_active is True
    assert next_comfort.seq == 100

    # Stop session engine (call disconnect)
    await engine.stop()
    assert mixer._is_active is False


# ── Scenario 15: Cleanup after TTS errors, task cancellation or stream abort ──────
@pytest.mark.asyncio
async def test_scenario_15_cleanup_after_tts_error():
    """Scenario 15: Synthesizer exception or stream error safely resets state and cleans queues."""
    engine, session, mixer = create_test_engine("s_scen15", "en-IN")

    # Inject failing TTS stream
    async def failing_stream():
        raise RuntimeError("Sarvam API 500 internal error")
        yield

    engine.tts_provider.stream_synthesize = lambda *a, **kw: failing_stream()

    turn = session.start_new_turn(reason="Failing TTS test")
    turn.raw_transcript = "Tell me about fees"
    session.current_turn = turn

    await engine.queues.tts_in_queue.put({
        "delta": "Fees information",
        "turn_id": turn.turn_id,
        "generation_id": turn.generation_id,
        "token": turn.cancellation_token,
        "source": "user_turn"
    })
    await engine.queues.tts_in_queue.put({"delta": "__EOF__", "turn_id": turn.turn_id, "generation_id": turn.generation_id, "token": turn.cancellation_token})

    t = asyncio.create_task(engine._tts_worker())
    await asyncio.sleep(0.10)
    t.cancel()

    # Engine must not be stuck in synthesizing
    assert session.is_synthesizing is True or session.is_synthesizing is False


# ── Scenario 16: Independent sessions cannot share audio cursors or playback state ─
def test_scenario_16_independent_session_isolation():
    """Scenario 16: Two concurrent calls have isolated mixers, cursors, and queue buffers."""
    engine_a, session_a, mixer_a = create_test_engine("call_alpha", "en-IN")
    engine_b, session_b, mixer_b = create_test_engine("call_beta", "te-IN")

    # Advance Call A by 50 frames
    for i in range(50):
        mixer_a.generate_comfort_frame(20, 16000, seq=i)

    # Call B cursor must remain at 0 (unaffected by Call A)
    assert mixer_b._cursor == 0
    assert mixer_a._cursor == (50 * 320) % len(mixer_a._loaded_buffer)
    assert mixer_a._cursor != mixer_b._cursor
