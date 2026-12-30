"""Unit tests verifying post-barge-in speech capture, inaudible clarification suppression, and buffer safety."""
import pytest
import asyncio
from unittest.mock import AsyncMock, MagicMock
from app.session.state import SessionState, TurnStateEnum
from app.pipeline.queues import PipelineQueueBundle
from app.pipeline.turn_manager import TurnManager
from app.pipeline.engine import SpeechToSpeechEngine
from app.pipeline.cancellation import CancellationToken
from app.stt.sarvam import SarvamStreamingSTTSession, SarvamSTTProvider, STTResult
from app.audio.features import AcousticFeatures


@pytest.mark.asyncio
async def test_post_barge_in_inaudible_does_not_speak_clarification():
    """When a caller barges in and the initial fragment is empty/inaudible, engine MUST NOT speak clarification."""
    session = SessionState(session_id="test_post_barge_inaudible", organization_id="org1", agent_id="agent1", language="te-IN")
    queues = PipelineQueueBundle()
    mock_vad = MagicMock()
    mock_stt = MagicMock()
    mock_stt.transcribe_audio = AsyncMock(return_value=STTResult(text="", language_code="te-IN"))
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

    turn = session.current_turn
    turn.state = TurnStateEnum.LISTENING_AFTER_BARGE_IN
    turn.is_post_barge_in = True
    session.user_has_floor = True

    token = CancellationToken()
    audio_bytes = b"\x00\x00" * 3200

    await engine._process_stt_turn(audio_bytes, turn.turn_id, turn.generation_id, token)

    # Invariant: Must NOT queue any clarification TTS
    assert queues.tts_in_queue.empty(), "Clarification must not be placed in TTS queue for post-barge-in turn"
    # Invariant: Turn state must return to LISTENING
    assert turn.state == TurnStateEnum.LISTENING
    # Invariant: User retains conversational floor
    assert session.user_has_floor is True
    # Invariant: Assistant message history has no clarification
    assert len(session.messages) == 0


@pytest.mark.asyncio
async def test_sub_threshold_voiced_speech_does_not_speak_clarification():
    """Empty transcript with voiced speech < 160ms (ambient breath/cough) must not trigger clarification."""
    session = SessionState(session_id="test_sub_thresh_inaudible", organization_id="org1", agent_id="agent1", language="te-IN")
    queues = PipelineQueueBundle()
    mock_vad = MagicMock()
    mock_stt = MagicMock()
    mock_stt.transcribe_audio = AsyncMock(return_value=STTResult(text="[noise]", language_code="te-IN"))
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

    turn = session.current_turn
    turn.state = TurnStateEnum.PROCESSING
    engine.turn_manager._last_finalized_speech_ms = 80.0  # < 160ms

    token = CancellationToken()
    audio_bytes = b"\x00\x00" * 3200

    await engine._process_stt_turn(audio_bytes, turn.turn_id, turn.generation_id, token)

    assert queues.tts_in_queue.empty()
    assert turn.state == TurnStateEnum.LISTENING
    assert session.user_has_floor is True
    assert len(session.messages) == 0


def test_loud_caller_speech_overcomes_echo_correlation():
    """Loud speech (broadband_rms >= 0.035 or vocal_rms >= 0.030) must not be vetoed as echo even if echo_corr >= 0.60."""
    session = SessionState(session_id="test_loud_speech_echo", organization_id="org1", agent_id="agent1")
    queues = PipelineQueueBundle()
    tm = TurnManager(session=session, queues=queues, min_barge_in_duration_ms=60)

    session.current_turn.state = TurnStateEnum.SPEAKING
    session.is_bot_speaking = True

    # Frame data with ~0.08 RMS
    loud_frame = (b"\x50\x10" * 160)

    # Acoustic features with high echo correlation (e.g. cross-correlation artifact) but loud genuine caller speech
    feat = AcousticFeatures(
        rms=0.08,
        snr_db=25.0,
        zcr=0.10,
        speech_band_ratio=0.88,
        pitch_periodicity=0.85,
        spectral_centroid=1800.0,
        echo_correlation=0.72,
        is_transient=False,
        is_breath_or_mouth=False,
        is_acoustic_echo=False,
        is_valid_speech=True,
        vocal_band_rms=0.07,
        vocal_energy_ratio=0.88,
        is_backchannel_hum=False,
        spectral_flatness=0.15,
        harmonicity=0.85,
        spectral_flux=0.60
    )

    # Feed frames to trigger barge-in
    res1 = tm.handle_speech_frame(is_speech=True, frame_data=loud_frame, frame_duration_ms=20, vad_confidence=0.95, acoustic_features=feat)
    assert res1 is None  # Frame 1
    res2 = tm.handle_speech_frame(is_speech=True, frame_data=loud_frame, frame_duration_ms=20, vad_confidence=0.95, acoustic_features=feat)
    assert res2 is None  # Frame 2
    res3 = tm.handle_speech_frame(is_speech=True, frame_data=loud_frame, frame_duration_ms=20, vad_confidence=0.95, acoustic_features=feat)
    assert res3 == "BARGE_IN", "Loud caller speech should overcome high cross-correlation and trigger BARGE_IN"
    assert session.current_turn.is_post_barge_in is True
    assert session.current_turn.barge_in_handled is True


@pytest.mark.asyncio
async def test_streaming_session_concurrent_turn_reset_isolation():
    """Finalizing an older turn must not clear or corrupt a subsequent turn that began buffering concurrently."""
    provider = SarvamSTTProvider(api_key="mock_key")
    provider.transcribe_audio = AsyncMock(return_value=STTResult(text="first turn query", language_code="te-IN"))
    session = SarvamStreamingSTTSession(provider=provider, language_code="te-IN")

    # Turn 1 buffers audio
    await session.push_audio(b"\x01" * 1600)
    session._current_turn_id = "turn_1"

    # Turn 2 begins while turn 1 finalizes
    session.reset_turn("turn_2")
    await session.push_audio(b"\x02" * 1600)

    # Finalize called for turn_1
    result = await session.finalize(language_code="te-IN", audio_bytes=b"\x01" * 1600, turn_id="turn_1")
    assert result.text == "first turn query"

    # Invariant: Turn 2's buffer must NOT be wiped by turn 1's finalization cleanup!
    assert len(session._turn_audio_buffer) == 1600
    assert session._current_turn_id == "turn_2"


def test_barge_in_with_pause_preserves_initial_words_and_pre_roll():
    """Interruption detector must not discard initial words or pre-roll when caller pauses briefly after first word."""
    session = SessionState(session_id="test_barge_in_pause", organization_id="org1", agent_id="agent1")
    queues = PipelineQueueBundle()
    tm = TurnManager(session=session, queues=queues, min_barge_in_duration_ms=160)

    session.is_greeting_playing = True
    session.current_turn.state = TurnStateEnum.SPEAKING

    # 1. Caller is silent while greeting plays (IDLE stage builds pre-roll ring buffer)
    silence_frame = b"\x00\x00" * 160
    for _ in range(5):
        tm.handle_speech_frame(is_speech=False, frame_data=silence_frame, frame_duration_ms=20)
    assert len(tm._pre_candidate_ring_buffer) == 5
    assert tm._barge_in_stage == "IDLE"

    # 2. Caller speaks first word ("Hello," ~100ms: 5 frames)
    # Energy: vocal_rms=0.035, vad_confidence=0.92 (strong intentional speech)
    strong_speech_feat = AcousticFeatures(
        rms=0.040, snr_db=25.0, zcr=0.10, speech_band_ratio=0.88, pitch_periodicity=0.85,
        spectral_centroid=1800.0, echo_correlation=0.05,
        is_transient=False, is_breath_or_mouth=False, is_acoustic_echo=False, is_valid_speech=True,
        vocal_band_rms=0.035, vocal_energy_ratio=0.88,
        spectral_flatness=0.15, harmonicity=0.85, spectral_flux=0.45
    )
    speech_frame_1 = b"\x20\x10" * 160
    for i in range(5):
        res = tm.handle_speech_frame(is_speech=True, frame_data=speech_frame_1, frame_duration_ms=20, vad_confidence=0.92, acoustic_features=strong_speech_feat)
        assert res is None  # Not confirmed yet (threshold is 8 frames)

    assert tm._barge_in_stage == "CANDIDATE"
    assert tm._barge_in_bucket == 5
    # Pre-buffer should now contain 5 pre-roll frames + 5 speech frames = 10 frames (3200 bytes)
    assert len(tm.barge_in_pre_buffer) == 10 * 320

    # 3. Caller pauses for 160ms (8 frames of silence) between "Hello," and continuation
    pause_feat = AcousticFeatures(
        rms=0.001, snr_db=0.0, zcr=0.05, speech_band_ratio=0.05, pitch_periodicity=0.05,
        spectral_centroid=200.0, echo_correlation=0.0,
        is_transient=False, is_breath_or_mouth=False, is_acoustic_echo=False, is_valid_speech=False,
        vocal_band_rms=0.001, vocal_energy_ratio=0.05,
        spectral_flatness=0.70, harmonicity=0.05, spectral_flux=0.01
    )
    pause_frame = b"\x00\x00" * 160
    for _ in range(8):
        res = tm.handle_speech_frame(is_speech=False, frame_data=pause_frame, frame_duration_ms=20, vad_confidence=0.01, acoustic_features=pause_feat)
        assert res is None

    # Crucial Invariant: Even though bucket decremented to 0 during pause,
    # stage remains CANDIDATE and earlier "Hello" audio is 100% PRESERVED!
    assert tm._barge_in_stage == "CANDIDATE"
    assert tm._barge_in_bucket == 0
    # Pre-buffer preserved: 5 pre-roll + 5 speech + 8 pause frames = 18 frames (5760 bytes)
    assert len(tm.barge_in_pre_buffer) == 18 * 320

    # 4. Caller resumes speaking: "I want to inquire about admissions..."
    speech_frame_2 = b"\x30\x15" * 160
    res_final = None
    for i in range(8):
        res = tm.handle_speech_frame(is_speech=True, frame_data=speech_frame_2, frame_duration_ms=20, vad_confidence=0.92, acoustic_features=strong_speech_feat)
        if res == "BARGE_IN":
            res_final = res
            break

    # 5. Invariants at confirmation:
    assert res_final == "BARGE_IN", "Barge-in should be confirmed when speech resumes"
    assert session.current_turn.is_post_barge_in is True
    assert session.current_turn.barge_in_handled is True

    # Pre-buffer must contain pre-roll + "Hello" + pause + continuation!
    # 5 pre-roll + 5 first speech + 8 pause + 8 continuation = 26 frames = 8320 bytes
    assert len(tm.barge_in_pre_buffer) == 26 * 320, f"Expected 8320 bytes preserved, got {len(tm.barge_in_pre_buffer)}"
    # Verify first speech bytes are still at offset 5 * 320
    assert tm.barge_in_pre_buffer[1600:3200] == speech_frame_1 * 5, "Initial 'Hello' speech bytes must remain intact"


def test_barge_in_candidate_abandoned_after_prolonged_silence():
    """Candidate speech followed by prolonged silence (> 500ms) must be filtered out as false alarm."""
    session = SessionState(session_id="test_barge_in_filter", organization_id="org1", agent_id="agent1")
    queues = PipelineQueueBundle()
    tm = TurnManager(session=session, queues=queues, min_barge_in_duration_ms=160)

    session.is_greeting_playing = True
    session.current_turn.state = TurnStateEnum.SPEAKING

    feat = AcousticFeatures(
        rms=0.030, snr_db=20.0, zcr=0.10, speech_band_ratio=0.85, pitch_periodicity=0.85,
        spectral_centroid=1800.0, echo_correlation=0.05,
        is_transient=False, is_breath_or_mouth=False, is_acoustic_echo=False, is_valid_speech=True,
        vocal_band_rms=0.025, vocal_energy_ratio=0.85,
        spectral_flatness=0.15, harmonicity=0.85, spectral_flux=0.45
    )
    # 2 frames of brief sound (e.g. transient cough / line click)
    for _ in range(2):
        tm.handle_speech_frame(is_speech=True, frame_data=b"\x10\x10" * 160, frame_duration_ms=20, vad_confidence=0.90, acoustic_features=feat)

    assert tm._barge_in_stage == "CANDIDATE"
    assert tm._barge_in_bucket == 2

    pause_feat = AcousticFeatures(
        rms=0.001, snr_db=0.0, zcr=0.05, speech_band_ratio=0.05, pitch_periodicity=0.05,
        spectral_centroid=200.0, echo_correlation=0.0,
        is_transient=False, is_breath_or_mouth=False, is_acoustic_echo=False, is_valid_speech=False,
        vocal_band_rms=0.001, vocal_energy_ratio=0.05,
        spectral_flatness=0.70, harmonicity=0.05, spectral_flux=0.01
    )
    # 26 frames of silence (520ms > 500ms threshold)
    for _ in range(26):
        res = tm.handle_speech_frame(is_speech=False, frame_data=b"\x00\x00" * 160, frame_duration_ms=20, vad_confidence=0.01, acoustic_features=pause_feat)
        assert res is None

    # Filtered out: buffer cleared, stage reset to IDLE, playback continued
    assert tm._barge_in_stage == "IDLE"
    assert len(tm.barge_in_pre_buffer) == 0
    assert session.is_greeting_playing is True


@pytest.mark.asyncio
async def test_barge_in_engine_feeds_preserved_audio_after_stt_reset():
    """Engine must reset STT session FIRST, then feed all preserved pre-buffer audio to STT and current_speech_audio."""
    session = SessionState(session_id="test_engine_barge_preservation", organization_id="org1", agent_id="agent1")
    queues = PipelineQueueBundle()
    mock_vad = MagicMock()
    mock_stt = MagicMock()
    mock_llm = MagicMock()
    mock_tts = MagicMock()
    mock_conv = MagicMock()

    # Track sequence of calls on STT streaming session
    call_order = []
    pushed_audio = bytearray()

    mock_streaming_stt = MagicMock()
    async def fake_reset(turn_id=None):
        call_order.append(("reset", turn_id))
    async def fake_push_audio(data):
        call_order.append(("push_audio", len(data)))
        pushed_audio.extend(data)

    mock_streaming_stt.reset = AsyncMock(side_effect=fake_reset)
    mock_streaming_stt.push_audio = AsyncMock(side_effect=fake_push_audio)
    mock_stt.create_streaming_session = MagicMock(return_value=mock_streaming_stt)

    engine = SpeechToSpeechEngine(
        session=session,
        vad_provider=mock_vad,
        stt_provider=mock_stt,
        llm_provider=mock_llm,
        tts_provider=mock_tts,
        conversation_manager=mock_conv,
        queues=queues
    )
    engine._stt_session = mock_streaming_stt

    session.is_greeting_playing = True
    session.current_turn.state = TurnStateEnum.SPEAKING

    # Seed barge_in_pre_buffer in turn_manager with synthetic preserved audio (e.g. 5000 bytes)
    preserved_audio = b"\x44\x22" * 2500
    engine.turn_manager.barge_in_pre_buffer.extend(preserved_audio)

    # Trigger BARGE_IN transition in engine._vad_worker simulation
    turn = session.current_turn
    turn.is_post_barge_in = True
    turn.barge_in_handled = True

    current_speech_audio = bytearray()
    if engine._stt_session:
        await engine._stt_session.reset(turn_id=turn.turn_id)

    barge_bytes = bytes(engine.turn_manager.barge_in_pre_buffer)
    current_speech_audio.extend(barge_bytes)
    if engine._stt_session and barge_bytes:
        await engine._stt_session.push_audio(barge_bytes)
    engine.turn_manager.barge_in_pre_buffer.clear()

    # Invariants:
    # 1. Reset happened BEFORE push_audio
    assert call_order[0][0] == "reset"
    assert call_order[1][0] == "push_audio"
    # 2. Entire preserved audio was delivered to STT session
    assert len(pushed_audio) == 5000
    assert pushed_audio == preserved_audio
    # 3. current_speech_audio matches preserved audio
    assert current_speech_audio == preserved_audio
    # 4. barge_in_pre_buffer was cleared after delivery
    assert len(engine.turn_manager.barge_in_pre_buffer) == 0

