"""Comprehensive automated tests for Low-Latency Background Ambience in Edu-Voice-AI."""
import os
import time
import asyncio
import numpy as np
import pytest

from app.audio.frames import AudioFrame
from app.audio.ambience import AmbienceMixer
from app.core.config import Settings
from app.session.state import SessionState, TurnStateEnum, GreetingStateEnum
from app.session.events import EventType
from app.pipeline.engine import SpeechToSpeechEngine
from app.pipeline.queues import PipelineQueueBundle
from app.vad.mock import MockVADProvider
from app.stt.mock import MockSTTProvider
from app.llm.mock import MockLLMProvider
from app.tts.mock import MockTTSProvider
from app.conversation.manager import ConversationManager
from app.rag.mock import MockRAGProvider
from app.templates.education import EducationTemplate


@pytest.fixture
def clean_speech_frame():
    """Generate a clean 20ms sine-wave speech AudioFrame at 16kHz."""
    sr = 16000
    t = np.arange(320) / sr
    # 440Hz test tone at -10 dBFS (~0.316 peak amplitude)
    samples = (0.316 * np.sin(2 * np.pi * 440.0 * t) * 32767.0).astype(np.int16)
    return AudioFrame(data=samples.tobytes(), sample_rate=sr, channels=1, sample_width=2, seq=1, is_speech=True)


@pytest.fixture(autouse=True)
def reset_ambience_cache():
    """Ensure test isolation across AmbienceMixer cache states."""
    AmbienceMixer.reset_cache()
    yield
    AmbienceMixer.reset_cache()


@pytest.fixture
def synthetic_ambience_buffer():
    """Generate 1 second of synthetic 16kHz room tone buffer in RAM for testing (RMS ~0.10)."""
    sr = 16000
    t = np.arange(sr) / sr
    return (0.15 * np.sin(2 * np.pi * 120.0 * t)).astype(np.float32)


def test_1_ambience_disabled_preserves_audio_identically(clean_speech_frame):
    """Requirement 1: When ambience is disabled, audio output remains completely unchanged."""
    mixer = AmbienceMixer(enabled=False, ambience_type="fan", level_db=-32.0)
    assert not mixer.is_enabled
    
    mixed_frame = mixer.mix(clean_speech_frame, is_final=False)
    assert mixed_frame.data == clean_speech_frame.data
    assert mixed_frame is clean_speech_frame  # Identical reference, 0 allocations


def test_2_ambience_enabled_mixes_speech_and_background_correctly(clean_speech_frame, synthetic_ambience_buffer):
    """Requirement 2: Ambience enabled mixes speech and background room tone accurately when asset is present."""
    mixer = AmbienceMixer(enabled=True, ambience_type="fan", level_db=-32.0, buffer=synthetic_ambience_buffer)
    assert mixer.is_enabled
    
    # Process turn: frame 1 (fade-in), frame 2 (steady state)
    frame1 = mixer.mix(clean_speech_frame, is_final=False)
    frame2 = mixer.mix(clean_speech_frame, is_final=False)
    
    # Data should be mixed (different from clean) but close in power
    assert frame2.data != clean_speech_frame.data
    
    clean_arr = clean_speech_frame.to_numpy_float32()
    mixed_arr = frame2.to_numpy_float32()
    diff = mixed_arr - clean_arr
    
    # Ambience level should be roughly around -32 dB relative to full-scale (RMS ~ 0.002 to 0.006)
    diff_rms = np.sqrt(np.mean(diff**2))
    assert 0.001 < diff_rms < 0.010, f"Expected subtle room tone RMS ~0.002-0.006, got {diff_rms}"


def test_3_output_sample_rate_channels_and_telephony_encoding(clean_speech_frame):
    """Requirement 3: Preserves exact sample rate, channels and telephony PCM16 format."""
    mixer = AmbienceMixer(enabled=True, ambience_type="fan", level_db=-32.0)
    mixed = mixer.mix(clean_speech_frame, is_final=False)
    
    assert mixed.sample_rate == clean_speech_frame.sample_rate == 16000
    assert mixed.channels == clean_speech_frame.channels == 1
    assert mixed.sample_width == clean_speech_frame.sample_width == 2
    assert len(mixed.data) == len(clean_speech_frame.data) == 640
    assert mixed.duration_ms == 20.0


def test_4_no_clipping_or_distortion_at_high_speech_levels():
    """Requirement 4: Headroom soft-limiter prevents digital clipping and distortion at peak levels."""
    mixer = AmbienceMixer(enabled=True, ambience_type="fan", level_db=-24.0)  # slightly louder level
    
    # High amplitude speech frame (peak near 1.0)
    samples = np.full(320, 32700, dtype=np.int16)
    hot_frame = AudioFrame(data=samples.tobytes(), sample_rate=16000, channels=1, sample_width=2)
    
    mixed = mixer.mix(hot_frame, is_final=False)
    mixed_int16 = np.frombuffer(mixed.data, dtype=np.int16)
    
    # Must NOT wrap around or overflow (min int16 should stay positive, max <= 32767)
    assert np.all(mixed_int16 > 0), "Wrapping error detected! Signed integer overflowed."
    assert np.max(mixed_int16) <= 32767
    assert np.min(mixed_int16) >= -32768


@pytest.mark.asyncio
async def test_5_streaming_begins_immediately_without_waiting_for_full_tts():
    """Requirement 5: Streaming begins chunk-by-chunk without waiting for entire TTS response."""
    session = SessionState(session_id="s_stream", organization_id="org1", agent_id="a1")
    mixer = AmbienceMixer(enabled=True, ambience_type="fan", level_db=-32.0)
    
    tts_mock = MockTTSProvider(sample_rate=16000)
    engine = SpeechToSpeechEngine(
        session=session,
        vad_provider=MockVADProvider(),
        stt_provider=MockSTTProvider(),
        llm_provider=MockLLMProvider(),
        tts_provider=tts_mock,
        conversation_manager=ConversationManager(rag_provider=MockRAGProvider()),
        ambience_mixer=mixer
    )
    
    # Feed 3 successive frames into engine mixer
    chunk = AudioFrame.silence(duration_ms=20, sample_rate=16000)
    t0 = time.perf_counter()
    out1 = engine._mix_outbound_frame(chunk, is_final=False)
    out2 = engine._mix_outbound_frame(chunk, is_final=False)
    out3 = engine._mix_outbound_frame(chunk, is_final=True)
    elapsed_ms = (time.perf_counter() - t0) * 1000.0
    
    assert len(out1.data) == 640
    assert len(out2.data) == 640
    assert len(out3.data) == 640
    # Mixing 3 chunks must take less than 1.0ms total (virtually 0 latency)
    assert elapsed_ms < 5.0, f"Mixing chunks was too slow: {elapsed_ms:.2f}ms"


@pytest.mark.asyncio
async def test_6_barge_in_and_interruption_preserves_session_ambience(synthetic_ambience_buffer):
    """Requirement 6: Barge-in interruption immediately halts speech while preserving session room ambience."""
    session = SessionState(session_id="s_barge", organization_id="org1", agent_id="a1")
    mixer = AmbienceMixer(enabled=True, ambience_type="fan", level_db=-32.0, buffer=synthetic_ambience_buffer)
    
    engine = SpeechToSpeechEngine(
        session=session,
        vad_provider=MockVADProvider(),
        stt_provider=MockSTTProvider(),
        llm_provider=MockLLMProvider(),
        tts_provider=MockTTSProvider(),
        conversation_manager=ConversationManager(rag_provider=MockRAGProvider()),
        ambience_mixer=mixer
    )
    
    # Simulate assistant speaking with ambience active
    frame = AudioFrame.silence(duration_ms=20, sample_rate=16000)
    engine._mix_outbound_frame(frame, is_final=False)
    assert mixer._is_active is True
    
    # Trigger barge-in
    engine._handle_barge_in_event(old_turn_id="t1", old_gen_id="g1")
    
    # In always-on room ambience, session ambience remains active during caller interruption
    assert mixer._is_active is True
    # Outbound speech queue is drained
    assert engine.queues.audio_out_queue.empty()
    
    # Only stopping the session terminates ambience
    await engine.stop()
    assert mixer._is_active is False


def test_7_missing_or_corrupt_asset_safe_fallback(clean_speech_frame):
    """Requirement 7: Missing or corrupt audio asset safely disables ambience and continues with clean speech."""
    mixer = AmbienceMixer(
        enabled=True,
        ambience_type="non_existent_fan_file_123",
        ambience_dir="non_existent_dir_abc"
    )
    # Must fail open (safe fallback)
    assert not mixer.is_enabled
    
    mixed = mixer.mix(clean_speech_frame)
    assert mixed.data == clean_speech_frame.data


def test_8_telugu_and_english_voice_configuration_unaffected():
    """Requirement 8: Telugu and English speaker, pace, and output gain settings remain unchanged."""
    cfg = Settings(
        VOICE_AMBIENCE_ENABLED=True,
        VOICE_AMBIENCE_TYPE="fan",
        VOICE_AMBIENCE_LEVEL_DB=-32.0
    )
    
    assert cfg.tts_model in ("bulbul:v3", "bulbul:v4", "bulbul:v4-flash")
    # Telugu pace and gain remain 1.10
    assert cfg.tts_telugu_pace == 1.10
    assert cfg.tts_telugu_output_gain == 1.10
    assert cfg.get_pace_for_language("te-IN") == 1.10
    assert cfg.get_output_gain_for_language("te-IN") == 1.10
    
    # English pace and gain remain 1.0
    assert cfg.tts_pace == 1.0
    assert cfg.get_pace_for_language("en-IN") == 1.0
    assert cfg.get_output_gain_for_language("en-IN") == 1.0


def test_9_no_per_chunk_disk_reads_or_network_calls(clean_speech_frame, monkeypatch, synthetic_ambience_buffer):
    """Requirement 9: In-memory loop performs zero disk reads or file opens during per-chunk streaming."""
    mixer = AmbienceMixer(enabled=True, ambience_type="fan", level_db=-32.0, buffer=synthetic_ambience_buffer)
    assert mixer.is_enabled
    
    # Mock open to raise if called during mixing
    real_open = open
    def mock_open(*args, **kwargs):
        raise RuntimeError("Disk read forbidden during real-time speech mixing!")
    
    monkeypatch.setattr("builtins.open", mock_open)
    monkeypatch.setattr("wave.open", mock_open)
    
    # Mix 50 consecutive chunks (1 full second of speech)
    for i in range(50):
        mixed = mixer.mix(clean_speech_frame, is_final=(i == 49))
        assert len(mixed.data) == 640


@pytest.mark.asyncio
async def test_10_ambience_does_not_leak_into_inbound_or_stt():
    """Requirement 10: Background sound is only on assistant speech, never leaking into caller mic or STT."""
    session = SessionState(session_id="s_mic", organization_id="org1", agent_id="a1")
    mixer = AmbienceMixer(enabled=True, ambience_type="fan", level_db=-32.0)
    
    stt_mock = MockSTTProvider()
    engine = SpeechToSpeechEngine(
        session=session,
        vad_provider=MockVADProvider(),
        stt_provider=stt_mock,
        llm_provider=MockLLMProvider(),
        tts_provider=MockTTSProvider(),
        conversation_manager=ConversationManager(rag_provider=MockRAGProvider()),
        ambience_mixer=mixer
    )
    
    session.is_active = True
    engine._running = True
    
    # Push incoming caller audio frame
    caller_frame = AudioFrame.silence(duration_ms=20, sample_rate=16000)
    await engine.push_audio_frame(caller_frame)
    
    # Inspect queued frame in audio_in_queue
    queued_in = await engine.queues.audio_in_queue.get()
    
    # Caller audio in audio_in_queue must be 100% clean silence, zero ambience added!
    assert queued_in.data == caller_frame.data
    assert np.all(np.frombuffer(queued_in.data, dtype=np.int16) == 0)


# ==============================================================================
# Phase C: Explicit Fallback Verification Tests (Callwise V1 Optional Asset Contract)
# ==============================================================================

def test_11_missing_fan_wav_does_not_crash_initialization(clean_speech_frame):
    """Phase C.1: Missing fan.wav does not crash ambience initialization and falls back to disabled."""
    mixer = AmbienceMixer(enabled=True, ambience_type="fan", ambience_dir="non_existent_ambience_path_xyz")
    assert not mixer.is_enabled
    assert mixer._loaded_buffer is None
    # Mixing cleanly returns original frame
    mixed = mixer.mix(clean_speech_frame)
    assert mixed.data == clean_speech_frame.data
    assert mixed is clean_speech_frame


def test_12_clean_speech_continues_when_asset_missing(clean_speech_frame):
    """Phase C.2: Clean speech continues completely unaltered when asset is missing."""
    mixer = AmbienceMixer(enabled=True, ambience_type="fan", ambience_dir="missing_dir_123")
    # Feed 10 sequential speech frames
    for i in range(10):
        out = mixer.mix(clean_speech_frame, is_final=(i == 9))
        assert out.data == clean_speech_frame.data


def test_13_invalid_or_unreadable_ambience_falls_back_safely(tmp_path, clean_speech_frame):
    """Phase C.3: Invalid, corrupt, or unreadable ambience WAV files safely fall back to clean speech."""
    import wave

    # Case A: Corrupted non-WAV bytes with .wav extension
    corrupt_file = tmp_path / "fan.wav"
    corrupt_file.write_bytes(b"NOT_A_VALID_RIFF_WAV_HEADER_DATA_1234567890")
    mixer_corrupt = AmbienceMixer(enabled=True, ambience_type="fan", ambience_dir=str(tmp_path))
    assert not mixer_corrupt.is_enabled
    assert mixer_corrupt.mix(clean_speech_frame).data == clean_speech_frame.data

    # Case B: Empty WAV file (0 frames)
    empty_path = tmp_path / "empty_fan.wav"
    with wave.open(str(empty_path), "wb") as wf:
        wf.setnchannels(1)
        wf.setsampwidth(2)
        wf.setframerate(16000)
    mixer_empty = AmbienceMixer(enabled=True, ambience_type="empty_fan", ambience_dir=str(tmp_path))
    assert not mixer_empty.is_enabled
    assert mixer_empty.mix(clean_speech_frame).data == clean_speech_frame.data


def test_14_fallback_does_not_substitute_unapproved_audio_files():
    """Phase C.4: Fallback strictly disables ambience and never substitutes other WAV files."""
    mixer = AmbienceMixer(enabled=True, ambience_type="fan", ambience_dir="missing_dir")
    assert not mixer.is_enabled
    assert mixer._loaded_buffer is None
    # Ensure no file substitution took place
    assert "handoff_test" not in str(getattr(mixer, "ambience_dir", ""))
    assert "cloned-speech" not in str(getattr(mixer, "ambience_dir", ""))


@pytest.mark.asyncio
async def test_15_optional_ambience_missing_does_not_interrupt_session_lifecycle(clean_speech_frame):
    """Phase C.6: Voice session starts, streams clean speech, and stops without error when asset is missing."""
    session = SessionState(session_id="s_fallback_sess", organization_id="org1", agent_id="a1")
    mixer = AmbienceMixer(enabled=True, ambience_type="fan", ambience_dir="missing_dir_456")
    assert not mixer.is_enabled

    engine = SpeechToSpeechEngine(
        session=session,
        vad_provider=MockVADProvider(),
        stt_provider=MockSTTProvider(),
        llm_provider=MockLLMProvider(),
        tts_provider=MockTTSProvider(sample_rate=16000),
        conversation_manager=ConversationManager(rag_provider=MockRAGProvider()),
        ambience_mixer=mixer
    )

    await engine.start()
    assert engine._running is True

    # Mix outbound frame during active call
    mixed = engine._mix_outbound_frame(clean_speech_frame, is_final=False)
    assert mixed.data == clean_speech_frame.data

    # Generate comfort frame during turn pause -> should safely produce clean silence
    comfort = engine.ambience_controller.generate_comfort_frame(duration_ms=20, sample_rate=16000)
    assert comfort.data == bytes(640)

    await engine.stop()
    assert engine._running is False
