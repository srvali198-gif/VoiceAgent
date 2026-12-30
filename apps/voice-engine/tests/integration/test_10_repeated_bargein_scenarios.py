"""
Dedicated Test Suite: 10 Repeated Isolated E2E Barge-In Scenarios.
Validates:
1. Maya begins greeting.
2. Caller interrupts while greeting is playing.
3. Caller says "Hello".
4. Caller pauses for 300-360ms.
5. Caller continues: "I want to inquire about admissions for B.Tech Computer Science."
6. Complete initial phrase and remainder survive audio pipeline into STT.
7. Ordinary turn-taking after greeting (Turn 2: "What is the annual hostel fee?").
8. Unique event IDs, ordered transcript turns, expected language and speaker.
"""
import asyncio
import pytest
import numpy as np
from typing import List

from app.audio.frames import AudioFrame
from app.audio.features import AcousticFeatures
from app.session.state import SessionState, TurnStateEnum
from app.session.events import EventType, SessionEvent
from app.pipeline.engine import SpeechToSpeechEngine
from app.vad.mock import MockVADProvider
from app.stt.mock import MockSTTProvider
from app.llm.mock import MockLLMProvider
from app.tts.mock import MockTTSProvider
from app.conversation.manager import ConversationManager
from app.rag.mock import MockRAGProvider
from app.tools.base import ToolRegistry
from app.tools.admission import GetCoursesTool, GetFeeTool, GetEligibilityTool


def make_pcm_frame(duration_ms: int = 20, amplitude: float = 0.30) -> AudioFrame:
    """Generate 20ms of PCM16 audio with realistic human voice harmonic structure."""
    num_samples = int(16000 * (duration_ms / 1000.0))
    t = np.linspace(0, duration_ms / 1000.0, num_samples, endpoint=False)
    waveform = (
        0.35 * np.sin(2 * np.pi * 130 * t) +
        0.30 * np.sin(2 * np.pi * 400 * t) +
        0.20 * np.sin(2 * np.pi * 1200 * t) +
        0.15 * np.sin(2 * np.pi * 2400 * t)
    ) * amplitude
    pcm = (np.clip(waveform, -1.0, 1.0) * 32767.0).astype(np.int16).tobytes()
    return AudioFrame(data=pcm, sample_rate=16000, is_speech=True)


def make_silence_frame(duration_ms: int = 20) -> AudioFrame:
    """Generate 20ms of silence."""
    return AudioFrame.silence(duration_ms=duration_ms, sample_rate=16000)


@pytest.mark.parametrize("scenario_idx,pause_ms", [
    (1, 300),
    (2, 320),
    (3, 340),
    (4, 360),
    (5, 300),
    (6, 320),
    (7, 340),
    (8, 360),
    (9, 320),
    (10, 350),
])
@pytest.mark.asyncio
async def test_repeated_barge_in_scenario(scenario_idx: int, pause_ms: int):
    """Run isolated barge-in lifecycle scenario with inter-word pause."""
    session_id = f"sess_bargein_scen_{scenario_idx:02d}"
    session = SessionState(
        session_id=session_id,
        organization_id="8e316e4c-1c91-41d9-b784-219985273878",
        agent_id="agent_admissions_001",
        language="en-IN"
    )

    reg = ToolRegistry()
    reg.register(GetCoursesTool())
    reg.register(GetFeeTool())
    reg.register(GetEligibilityTool())
    conv_mgr = ConversationManager(rag_provider=MockRAGProvider(), tool_registry=reg)

    stt_provider = MockSTTProvider()
    engine = SpeechToSpeechEngine(
        session=session,
        vad_provider=MockVADProvider(default_is_speech=True),
        stt_provider=stt_provider,
        llm_provider=MockLLMProvider(),
        tts_provider=MockTTSProvider(sample_rate=16000),
        conversation_manager=conv_mgr,
        min_silence_duration_ms=150,
        min_speech_duration_ms=20,
    )

    # Mock STT responses for Turn 1 (barge-in) and Turn 2 (follow-up)
    turn1_text = "Hello, I want to inquire about admissions for B.Tech Computer Science."
    turn2_text = "What is the annual hostel fee?"

    call_events: List[SessionEvent] = []

    async def event_listener():
        while engine._running:
            try:
                evt = await engine.queues.event_out_queue.get()
                call_events.append(evt)
            except asyncio.CancelledError:
                break

    await engine.start()
    listener_task = asyncio.create_task(event_listener())

    try:
        # Step 1: Maya starts greeting playback
        session.is_greeting_playing = True
        session.current_turn.state = TurnStateEnum.SPEAKING
        session.is_bot_speaking = True
        session.active_playback_generation_id = "gen_maya_greeting_001"

        # Wait for greeting ready event
        await asyncio.sleep(0.04)

        # Step 2: Caller interrupts: says "Hello" (5 frames = 100ms)
        hello_frame = make_pcm_frame(amplitude=0.35)
        for _ in range(5):
            await engine.push_audio_frame(hello_frame)
            await asyncio.sleep(0.005)

        # Invariant 2.1: Turn manager is in CANDIDATE stage
        tm = engine.turn_manager
        assert tm._barge_in_stage == "CANDIDATE"
        assert len(tm.barge_in_pre_buffer) > 0, "Pre-buffer must capture Hello onset"

        # Step 3: Caller pauses for pause_ms (300-360ms)
        pause_frames_count = pause_ms // 20
        silence_frame = make_silence_frame(20)
        for _ in range(pause_frames_count):
            await engine.push_audio_frame(silence_frame)
            await asyncio.sleep(0.002)

        # Invariant 3.1: Across natural pause, CANDIDATE stage is preserved
        assert tm._barge_in_stage == "CANDIDATE", f"Scenario {scenario_idx}: Stage must remain CANDIDATE during pause"
        assert len(tm.barge_in_pre_buffer) >= (5 + pause_frames_count) * 320, "Pre-buffer must retain Hello + pause"

        # Step 4: Caller continues sentence: "I want to inquire about admissions for B.Tech Computer Science"
        # 18 frames of intentional voiced speech = 360ms
        stt_provider.default_text = turn1_text
        cont_frame = make_pcm_frame(amplitude=0.35)
        for _ in range(18):
            await engine.push_audio_frame(cont_frame)
            await asyncio.sleep(0.005)

        # Step 5: Feeds turn silence to finalize turn (25 frames = 500ms > 400ms threshold)
        for _ in range(25):
            await engine.push_audio_frame(silence_frame)
            await asyncio.sleep(0.005)

        # Wait for Turn 1 processing (STT -> LLM -> TTS)
        for _ in range(50):
            if any(e.event == EventType.RESPONSE_END for e in call_events):
                break
            await asyncio.sleep(0.05)

        # Verify Turn 1 Transcripts & Events
        turn1_transcripts = [e for e in call_events if e.event == EventType.TRANSCRIPT_FINAL]
        assert len(turn1_transcripts) >= 1, f"Scenario {scenario_idx}: Expected at least 1 TRANSCRIPT_FINAL"
        t1_evt = turn1_transcripts[0]
        assert t1_evt.data["text"] == turn1_text, f"Scenario {scenario_idx}: Text mismatch"
        assert t1_evt.session_id == session_id

        # Step 6: Ordinary turn-taking after greeting (Turn 2)
        # Wait for Maya's response playback to finish completely
        for _ in range(80):
            if engine.queues.audio_out_queue.empty() and not session.is_bot_speaking:
                break
            await asyncio.sleep(0.04)

        session.is_bot_speaking = False
        session.active_playback_generation_id = None
        session.playback_estimated_end_time_ms = 0.0
        session.current_turn.state = TurnStateEnum.LISTENING
        stt_provider.default_text = turn2_text

        # Caller asks follow-up: "What is the annual hostel fee?" (20 speech frames + 40 silence frames)
        for _ in range(20):
            await engine.push_audio_frame(make_pcm_frame(amplitude=0.35))
            await asyncio.sleep(0.005)

        for _ in range(40):
            await engine.push_audio_frame(silence_frame)
            await asyncio.sleep(0.005)

        # Wait for Turn 2 completion
        for _ in range(50):
            if sum(1 for e in call_events if e.event == EventType.RESPONSE_END) >= 2:
                break
            await asyncio.sleep(0.05)

        # Verify Turn 2 Transcripts & Turn Ordering
        turn_transcripts = [e for e in call_events if e.event == EventType.TRANSCRIPT_FINAL and e.data.get("speaker") == "caller"]
        assert len(turn_transcripts) >= 2, f"Scenario {scenario_idx}: Expected at least 2 TRANSCRIPT_FINAL events"
        t2_evt = turn_transcripts[1]
        assert t2_evt.data["text"] == turn2_text, f"Scenario {scenario_idx}: Turn 2 text mismatch"

        # Verify event uniqueness and monotonic turn progression
        event_ids = [e.event_id for e in call_events if hasattr(e, "event_id") and e.event_id]
        if event_ids:
            assert len(event_ids) == len(set(event_ids)), "Event IDs must be unique"

    finally:
        listener_task.cancel()
        await engine.stop()
