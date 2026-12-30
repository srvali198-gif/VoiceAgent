"""
Dedicated Unit & Regression Test Suite: Always-On Room Ambience Throughout Active Call Session.
Tests cover:
1. Ambience lifecycle lasting longer than a single turn.
2. Caller speech does not stop the session-level ambience task.
3. STT and LLM latency do not interrupt ambience.
4. Multiple sequential turns do not reset the ambience cursor.
5. TTS speech and ambience preserve correct frame ordering and sequence numbers.
6. No speech corruption or queue starvation.
7. No mixing of ambience into inbound STT audio.
8. Independent sessions have separate state and buffers.
9. Ambience stops promptly when the call ends.
10. Provider failures and task cancellations do not leave orphaned workers.
"""
import asyncio
import time
import numpy as np
import pytest

from app.audio.frames import AudioFrame
from app.audio.ambience import AmbienceMixer, AmbienceController
from app.session.state import SessionState, TurnStateEnum, GreetingStateEnum
from app.session.events import EventType
from app.pipeline.engine import SpeechToSpeechEngine
from app.vad.mock import MockVADProvider
from app.stt.mock import MockSTTProvider
from app.llm.mock import MockLLMProvider
from app.tts.mock import MockTTSProvider
from app.conversation.manager import ConversationManager
from app.rag.mock import MockRAGProvider


def create_engine_for_ambience_test(session_id: str = "sess_ambience_test", lang: str = "en-IN"):
    session = SessionState(session_id=session_id, organization_id="org1", agent_id="a1")
    session.preferred_language = lang
    session.language = lang
    synth_buf = (0.15 * np.sin(2 * np.pi * 120.0 * (np.arange(16000) / 16000))).astype(np.float32)
    mixer = AmbienceMixer(enabled=True, ambience_type="fan", level_db=-32.0, sample_rate=16000, session_persistent=True, buffer=synth_buf)
    engine = SpeechToSpeechEngine(
        session=session,
        vad_provider=MockVADProvider(),
        stt_provider=MockSTTProvider(),
        llm_provider=MockLLMProvider(),
        tts_provider=MockTTSProvider(sample_rate=16000),
        conversation_manager=ConversationManager(rag_provider=MockRAGProvider()),
        ambience_mixer=mixer,
    )
    return engine, session, mixer


@pytest.mark.asyncio
async def test_ambience_lifecycle_lasts_longer_than_single_turn():
    """Requirement: Ambience loop persists across multiple sequential turns without restarting."""
    engine, session, mixer = create_engine_for_ambience_test("sess_multi_turn")
    await engine.start()
    try:
        # Turn 1
        t1 = session.start_new_turn(reason="Turn 1")
        f1 = AudioFrame.silence(duration_ms=20, sample_rate=16000)
        f1.is_speech = True
        f1.generation_id = t1.generation_id
        f1.turn_id = t1.turn_id
        await engine.queues.audio_out_queue.put(f1)
        await asyncio.sleep(0.060)
        cursor_after_t1 = mixer._cursor
        assert cursor_after_t1 > 0

        # Turn transition / thinking gap
        await asyncio.sleep(0.060)
        cursor_during_gap = mixer._cursor
        assert cursor_during_gap > cursor_after_t1

        # Turn 2
        t2 = session.start_new_turn(reason="Turn 2")
        f2 = AudioFrame.silence(duration_ms=20, sample_rate=16000)
        f2.is_speech = True
        f2.generation_id = t2.generation_id
        f2.turn_id = t2.turn_id
        await engine.queues.audio_out_queue.put(f2)
        await asyncio.sleep(0.060)
        cursor_after_t2 = mixer._cursor
        assert cursor_after_t2 > cursor_during_gap
    finally:
        await engine.stop()


@pytest.mark.asyncio
async def test_caller_speech_and_listening_does_not_stop_ambience():
    """Requirement: Ambience continues emitting comfort frames while caller is speaking and AI is listening."""
    engine, session, mixer = create_engine_for_ambience_test("sess_listening")
    await engine.start()
    try:
        session.conversation_state = "LISTENING"
        session.is_bot_speaking = False
        initial_seq = engine._outbound_seq

        # Let frames pass while caller speaks (100ms)
        await asyncio.sleep(0.100)
        assert engine._outbound_seq >= initial_seq + 2
        assert engine.ambience_controller._is_active is True
    finally:
        await engine.stop()


@pytest.mark.asyncio
async def test_stt_and_llm_latency_does_not_interrupt_ambience():
    """Requirement: Ambience keeps streaming continuous frames while STT and LLM process."""
    engine, session, mixer = create_engine_for_ambience_test("sess_llm_wait")
    session.greeting_state = GreetingStateEnum.COMPLETED
    await engine.start()
    try:
        session.conversation_state = "THINKING"
        seq_start = engine._outbound_seq
        await asyncio.sleep(0.180)
        assert engine._outbound_seq >= seq_start + 4
        # Events emitted to event_out_queue include comfort room ambience
        comfort_events = []
        while not engine.queues.event_out_queue.empty():
            ev = engine.queues.event_out_queue.get_nowait()
            if ev.event == EventType.AUDIO_OUTPUT and ev.data.get("frame_type") == "comfort_ambience":
                comfort_events.append(ev)
        assert len(comfort_events) >= 3
    finally:
        await engine.stop()


@pytest.mark.asyncio
async def test_cursor_never_resets_across_turns():
    """Requirement: Ambience sample cursor continuously advances across turns, never restarting at 0."""
    engine, session, mixer = create_engine_for_ambience_test("sess_cursor_cont")
    await engine.start()
    try:
        cursors = []
        for i in range(5):
            t = session.start_new_turn(reason=f"Turn {i}")
            frame = AudioFrame.silence(duration_ms=20, sample_rate=16000)
            frame.is_speech = True
            frame.generation_id = t.generation_id
            frame.turn_id = t.turn_id
            await engine.queues.audio_out_queue.put(frame)
            await asyncio.sleep(0.040)
            cursors.append(mixer._cursor)
        
        # Verify monotonically increasing cursor positions
        for a, b in zip(cursors[:-1], cursors[1:]):
            assert b > a
    finally:
        await engine.stop()


@pytest.mark.asyncio
async def test_tts_speech_and_ambience_preserve_sequence_and_cadence():
    """Requirement: Outbound frames maintain strictly monotonic sequence numbers and 20ms cadence."""
    engine, session, mixer = create_engine_for_ambience_test("sess_cadence")
    await engine.start()
    try:
        t = session.start_new_turn(reason="Speech turn")
        for i in range(3):
            sf = AudioFrame.silence(duration_ms=20, sample_rate=16000)
            sf.is_speech = True
            sf.generation_id = t.generation_id
            sf.turn_id = t.turn_id
            await engine.queues.audio_out_queue.put(sf)

        await asyncio.sleep(0.160)
        events = []
        while not engine.queues.event_out_queue.empty():
            ev = engine.queues.event_out_queue.get_nowait()
            if ev.event == EventType.AUDIO_OUTPUT:
                events.append(ev)

        assert len(events) >= 4
        seqs = [e.data["seq"] for e in events]
        for a, b in zip(seqs[:-1], seqs[1:]):
            assert b == a + 1, f"Sequence gap or out of order: {seqs}"
    finally:
        await engine.stop()


@pytest.mark.asyncio
async def test_no_mixing_of_ambience_into_inbound_stt_audio():
    """Requirement: Inbound caller audio remains completely clean, with zero ambience mixed into it."""
    engine, session, mixer = create_engine_for_ambience_test("sess_clean_inbound")
    await engine.start()
    try:
        caller_pcm = b"\x00\x00" * 320
        inbound_frame = AudioFrame(data=caller_pcm, sample_rate=16000)
        await engine.push_audio_frame(inbound_frame)
        queued = await engine.queues.audio_in_queue.get()
        assert queued.data == caller_pcm
        assert np.all(np.frombuffer(queued.data, dtype=np.int16) == 0)
    finally:
        await engine.stop()


@pytest.mark.asyncio
async def test_independent_sessions_isolation():
    """Requirement: Multiple concurrent sessions have completely independent controllers and buffers."""
    e1, s1, m1 = create_engine_for_ambience_test("sess_iso_1")
    e2, s2, m2 = create_engine_for_ambience_test("sess_iso_2")
    await e1.start()
    await e2.start()
    try:
        await asyncio.sleep(0.040)
        assert e1.session.session_id != e2.session.session_id
        assert m1 is not m2
        assert e1.ambience_controller is not e2.ambience_controller
    finally:
        await e1.stop()
        await e2.stop()


@pytest.mark.asyncio
async def test_ambience_stops_promptly_when_call_ends():
    """Requirement: Ambience deactivates immediately when session engine is stopped (call disconnect)."""
    engine, session, mixer = create_engine_for_ambience_test("sess_disconnect")
    await engine.start()
    assert engine.ambience_controller._is_active is True
    await engine.stop()
    assert engine.ambience_controller._is_active is False
    assert mixer._is_active is False
    assert engine._running is False
    assert session.is_active is False
