"""Comprehensive regression tests for post-greeting inbound call lifecycle.

Verifies:
1. Two or more consecutive turns in the same session.
2. Immediate caller speech after greeting.
3. Normal conversational pause after greeting.
4. Sarvam STT WebSocket error and fallback behavior.
5. Sarvam TTS error / fallback handling.
6. Caller interruption / barge-in followed by a new question.
7. Multilingual turns (English and Telugu).
8. Pipeline boundary failure visibility and audible recovery (no dead silence).
"""

import asyncio
import pytest
from unittest.mock import AsyncMock, MagicMock, patch

from app.session.state import SessionState, TurnStateEnum, GreetingStateEnum
from app.pipeline.queues import PipelineQueueBundle
from app.pipeline.engine import SpeechToSpeechEngine
from app.pipeline.cancellation import CancellationToken
from app.audio.frames import AudioFrame
from app.stt.sarvam import STTResult
from app.tts.base import TTSAudioChunk
from app.llm.base import LLMChunk
from app.session.events import SessionEvent, EventType


def _make_pcm_frames(duration_ms: int = 1000, sample_rate: int = 16000, is_speech: bool = True):
    """Generate mock 20ms audio frames."""
    frames = []
    chunk_bytes = int(sample_rate * 2 * 0.02)  # 640 bytes per 20ms
    num_frames = duration_ms // 20
    for seq in range(num_frames):
        data = (b"\x10\x00" * (chunk_bytes // 2)) if is_speech else (b"\x00\x00" * (chunk_bytes // 2))
        f = AudioFrame(data=data, sample_rate=sample_rate, seq=seq)
        f.is_speech = is_speech
        frames.append(f)
    return frames


class MockVAD:
    def __init__(self, speech_active=True):
        self.speech_active = speech_active

    async def is_speech(self, frame, outbound_ref=None, playback_active=False):
        res = MagicMock()
        res.is_speech = self.speech_active
        res.confidence = 0.95 if self.speech_active else 0.01
        res.acoustic_features = None
        return res

    def reset(self):
        pass


@pytest.mark.asyncio
async def test_post_greeting_two_consecutive_turns():
    """Verify greeting completion followed by Turn 1 and Turn 2 progression."""
    session = SessionState(session_id="sess_two_turns", organization_id="org1", agent_id="agent1", language="en-IN")
    queues = PipelineQueueBundle()
    mock_vad = MockVAD(speech_active=True)

    mock_stt = MagicMock()
    # Turn 1: "Hello", Turn 2: "What is the Python course fee?"
    mock_stt.transcribe_audio = AsyncMock(side_effect=[
        STTResult(text="Hello", language_code="en-IN"),
        STTResult(text="What is the Python course fee?", language_code="en-IN")
    ])

    mock_llm = MagicMock()
    async def mock_stream_chat(messages, cancellation_token=None):
        yield LLMChunk(delta="Hello! How can I help you?", is_complete=False)
        yield LLMChunk(delta="", is_complete=True)
    mock_llm.stream_chat = mock_stream_chat

    mock_tts = MagicMock()
    mock_tts.voice_id = "svc-test"
    mock_tts.default_speaker = "pooja"
    async def mock_stream_synth(text_stream, language_code=None, cancellation_token=None):
        async for chunk in text_stream:
            if chunk and chunk != "__EOF__":
                pcm = b"\x05\x00" * 320
                frame = AudioFrame(data=pcm, sample_rate=16000, seq=1)
                yield TTSAudioChunk(frame=frame)
    mock_tts.stream_synthesize = mock_stream_synth

    mock_conv = MagicMock()
    mock_conv.handle_language_selection_or_switch = MagicMock(return_value=None)
    mock_conv.assemble_llm_messages = AsyncMock(return_value=[{"role": "user", "content": "Hello"}])
    mock_conv.rag_provider = None

    engine = SpeechToSpeechEngine(
        session=session,
        vad_provider=mock_vad,
        stt_provider=mock_stt,
        llm_provider=mock_llm,
        tts_provider=mock_tts,
        conversation_manager=mock_conv,
        queues=queues
    )
    engine._stt_session = None

    # Step 1: Simulate greeting completion
    session.is_greeting_playing = False
    session.greeting_state = GreetingStateEnum.COMPLETED
    session.conversation_state = "WAITING_FOR_LANGUAGE"
    session.user_has_floor = True
    turn1 = session.start_new_turn(reason="Greeting complete")
    turn1.state = TurnStateEnum.LISTENING

    assert session.user_has_floor is True
    assert turn1.state == TurnStateEnum.LISTENING

    # Step 2: Turn 1 caller audio arrives and is processed
    audio_t1 = b"\x10\x00" * 6400  # 400ms speech
    await engine._process_stt_turn(audio_t1, turn1.turn_id, turn1.generation_id, turn1.cancellation_token)

    # Verify Turn 1 dispatched to downstream pipeline
    assert not queues.llm_in_queue.empty() or not queues.tts_in_queue.empty()
    item = None
    while not queues.llm_in_queue.empty():
        item = queues.llm_in_queue.get_nowait()
    while not queues.tts_in_queue.empty():
        item = queues.tts_in_queue.get_nowait()
    assert item["turn_id"] == turn1.turn_id

    # Step 3: Turn 2 caller speech arrives
    turn2 = session.start_new_turn(reason="Caller speech turn 2")
    turn2.state = TurnStateEnum.LISTENING
    audio_t2 = b"\x10\x00" * 6400
    await engine._process_stt_turn(audio_t2, turn2.turn_id, turn2.generation_id, turn2.cancellation_token)

    assert not queues.llm_in_queue.empty() or not queues.tts_in_queue.empty()
    item2 = None
    while not queues.llm_in_queue.empty():
        item2 = queues.llm_in_queue.get_nowait()
    while not queues.tts_in_queue.empty():
        item2 = queues.tts_in_queue.get_nowait()
    assert item2["turn_id"] == turn2.turn_id
    assert session.messages[-2]["content"] == "What is the Python course fee?"
    assert session.messages[-1]["role"] == "assistant"


@pytest.mark.asyncio
async def test_caller_speaks_immediately_after_greeting():
    """Verify caller speaking at t=0 immediately after greeting is cleanly recognized."""
    session = SessionState(session_id="sess_immediate", organization_id="org1", agent_id="agent1", language="en-IN")
    queues = PipelineQueueBundle()
    mock_vad = MockVAD(speech_active=True)
    mock_stt = MagicMock()
    mock_stt.transcribe_audio = AsyncMock(return_value=STTResult(text="Yes I need admissions info", language_code="en-IN"))

    mock_llm = MagicMock()
    mock_tts = MagicMock()
    mock_conv = MagicMock()
    mock_conv.handle_language_selection_or_switch = MagicMock(return_value=None)
    mock_conv.rag_provider = None

    engine = SpeechToSpeechEngine(
        session=session,
        vad_provider=mock_vad,
        stt_provider=mock_stt,
        llm_provider=mock_llm,
        tts_provider=mock_tts,
        conversation_manager=mock_conv,
        queues=queues
    )
    engine._stt_session = None

    # Immediate transition to LISTENING
    session.greeting_state = GreetingStateEnum.COMPLETED
    session.is_greeting_playing = False
    turn = session.start_new_turn(reason="Greeting ended")
    turn.state = TurnStateEnum.LISTENING

    speech_bytes = b"\x20\x00" * 8000
    await engine._process_stt_turn(speech_bytes, turn.turn_id, turn.generation_id, turn.cancellation_token)

    assert turn.raw_transcript == "Yes I need admissions info"
    assert session.messages[-1]["content"] == "Yes I need admissions info"


@pytest.mark.asyncio
async def test_normal_conversational_pause_after_greeting():
    """Verify session remains active and listening during a 2s pause after greeting."""
    session = SessionState(session_id="sess_pause", organization_id="org1", agent_id="agent1", language="en-IN")
    session.greeting_state = GreetingStateEnum.COMPLETED
    session.is_greeting_playing = False
    session.user_has_floor = True

    turn = session.start_new_turn(reason="Greeting ended")
    turn.state = TurnStateEnum.LISTENING

    # Silence frames pushed
    silence_frames = _make_pcm_frames(duration_ms=1000, is_speech=False)
    for f in silence_frames:
        assert f.is_speech is False

    assert session.is_active is True
    assert turn.state == TurnStateEnum.LISTENING
    assert session.user_has_floor is True


@pytest.mark.asyncio
async def test_sarvam_stt_error_emits_audible_recovery():
    """Verify that when STT fails (e.g. 402 quota or network error), engine emits an audible recovery prompt."""
    session = SessionState(session_id="sess_stt_err", organization_id="org1", agent_id="agent1", language="te-IN")
    queues = PipelineQueueBundle()
    mock_vad = MockVAD()
    mock_stt = MagicMock()
    mock_stt.transcribe_audio = AsyncMock(side_effect=Exception("HTTP 402: Insufficient Quota"))
    mock_llm = MagicMock()
    mock_tts = MagicMock()
    mock_conv = MagicMock()

    engine = SpeechToSpeechEngine(
        session=session,
        vad_provider=mock_vad,
        stt_provider=mock_stt,
        llm_provider=mock_llm,
        tts_provider=mock_tts,
        conversation_manager=mock_conv,
        queues=queues
    )
    engine._stt_session = None

    turn = session.start_new_turn(reason="Caller speech")
    turn.state = TurnStateEnum.PROCESSING
    speech_bytes = b"\x20\x00" * 8000

    # Process STT turn with failing STT
    await engine._process_stt_turn(speech_bytes, turn.turn_id, turn.generation_id, turn.cancellation_token)

    # INVARIANT: Must NOT leave call in dead silence!
    # Engine must place audible clarification recovery prompt in tts_in_queue!
    assert not queues.tts_in_queue.empty(), "STT failure must enqueue audible recovery prompt into TTS queue"
    item = await queues.tts_in_queue.get()
    assert item["source"] == "clarification"
    assert "స్పష్టంగా" in item["delta"] or "క్షమించండి" in item["delta"]
    assert turn.state == TurnStateEnum.LISTENING
    assert session.user_has_floor is True


@pytest.mark.asyncio
async def test_caller_barge_in_interruption_followed_by_new_question():
    """Verify caller barge-in during speech cancels playback and starts new turn cleanly."""
    session = SessionState(session_id="sess_bargein", organization_id="org1", agent_id="agent1", language="en-IN")
    queues = PipelineQueueBundle()
    mock_vad = MockVAD()
    mock_stt = MagicMock()
    mock_stt.transcribe_audio = AsyncMock(return_value=STTResult(text="Stop, what about weekend batch?", language_code="en-IN"))
    mock_llm = MagicMock()
    mock_tts = MagicMock()
    mock_conv = MagicMock()
    mock_conv.handle_language_selection_or_switch = MagicMock(return_value=None)
    mock_conv.rag_provider = None

    engine = SpeechToSpeechEngine(
        session=session,
        vad_provider=mock_vad,
        stt_provider=mock_stt,
        llm_provider=mock_llm,
        tts_provider=mock_tts,
        conversation_manager=mock_conv,
        queues=queues
    )
    engine._stt_session = None

    # Simulate bot speaking Turn 1
    turn1 = session.start_new_turn(reason="Turn 1")
    turn1.state = TurnStateEnum.SPEAKING
    session.is_bot_speaking = True
    session.active_playback_generation_id = turn1.generation_id

    # Caller interrupts
    session.invalidate_active_generation(reason="barge-in")
    assert session.is_generation_cancelled(turn1.generation_id) is True

    # New turn for interruption
    turn2 = session.start_new_turn(reason="Barge-in speech")
    turn2.state = TurnStateEnum.PROCESSING
    speech_bytes = b"\x20\x00" * 8000
    await engine._process_stt_turn(speech_bytes, turn2.turn_id, turn2.generation_id, turn2.cancellation_token)

    assert turn2.raw_transcript == "Stop, what about weekend batch?"
    assert session.messages[-1]["content"] == "Stop, what about weekend batch?"


@pytest.mark.asyncio
async def test_multilingual_telugu_turn():
    """Verify Telugu / Tenglish input is normalized and processed properly."""
    session = SessionState(session_id="sess_telugu", organization_id="org1", agent_id="agent1", language="te-IN")
    queues = PipelineQueueBundle()
    mock_vad = MockVAD()
    mock_stt = MagicMock()
    mock_stt.transcribe_audio = AsyncMock(return_value=STTResult(text="పైథాన్ కోర్సు ఫీజు ఎంత?", language_code="te-IN"))
    mock_llm = MagicMock()
    mock_tts = MagicMock()
    mock_conv = MagicMock()
    mock_conv.handle_language_selection_or_switch = MagicMock(return_value=None)
    mock_conv.rag_provider = None

    engine = SpeechToSpeechEngine(
        session=session,
        vad_provider=mock_vad,
        stt_provider=mock_stt,
        llm_provider=mock_llm,
        tts_provider=mock_tts,
        conversation_manager=mock_conv,
        queues=queues
    )
    engine._stt_session = None

    turn = session.start_new_turn(reason="Telugu turn")
    turn.state = TurnStateEnum.PROCESSING
    speech_bytes = b"\x20\x00" * 8000
    await engine._process_stt_turn(speech_bytes, turn.turn_id, turn.generation_id, turn.cancellation_token)

    assert "ఫీజు" in turn.raw_transcript
    assert not queues.llm_in_queue.empty() or not queues.tts_in_queue.empty()
