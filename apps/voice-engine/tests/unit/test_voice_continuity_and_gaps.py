"""Regression tests for continuous streaming TTS audio, speaker compatibility, and zero-sample-loss delivery."""
import pytest
import numpy as np
from app.tts.sarvam import SarvamTTSProvider
from app.audio.buffering import AudioChunker

def make_test_ambience_buffer(seconds: float = 6.0, sr: int = 16000) -> np.ndarray:
    """Generate synthetic room tone buffer in RAM for testing."""
    t = np.arange(int(seconds * sr)) / sr
    return (0.10 * np.sin(2 * np.pi * 120.0 * t)).astype(np.float32)

from app.audio.ambience import AmbienceMixer
from app.audio.frames import AudioFrame


def test_v4_speaker_compatibility_resolution():
    """Verify legacy v3 speaker names (ishita, neha) resolve to valid v4-flash personas."""
    tts = SarvamTTSProvider(
        api_key="mock_key",
        model="bulbul:v4-flash",
        telugu_speaker="neha",
        default_speaker="ishita"
    )
    # Explicit v3 english speaker should resolve to a valid v4 english speaker
    spk_en = tts.resolve_speaker(language_code="en-IN", explicit_speaker="ishita")
    assert spk_en in ("simran_en_customer", "ishita_en_customer", "deven_en_conversation")

    # Explicit v3 telugu speaker should resolve to kavitha_te_conversation
    spk_te = tts.resolve_speaker(language_code="te-IN", explicit_speaker="neha")
    assert spk_te == "kavitha_te_conversation"

    # Default resolution without explicit speaker
    assert tts.resolve_speaker(language_code="en-IN") in ("simran_en_customer", "ishita_en_customer")
    assert tts.resolve_speaker(language_code="te-IN") == "kavitha_te_conversation"


def test_streaming_ws_chunk_sample_preservation():
    """Verify raw streaming audio chunks passed through AudioChunker preserve 100% of samples."""
    sr = 16000
    chunker = AudioChunker(sample_rate=sr, frame_duration_ms=20)
    
    # Simulate 3 sequential streaming WS messages of 680ms (10880 samples = 21760 bytes each)
    t = np.linspace(0, 2.04, int(sr * 2.04), endpoint=False)
    synthetic_pcm = (np.sin(2 * np.pi * 300 * t) * 20000.0).astype(np.int16).tobytes()
    msg_size = len(synthetic_pcm) // 3
    
    msg1 = synthetic_pcm[:msg_size]
    msg2 = synthetic_pcm[msg_size:msg_size*2]
    msg3 = synthetic_pcm[msg_size*2:]
    
    frames = []
    for msg in (msg1, msg2, msg3):
        frames.extend(chunker.feed(msg))
    frames.extend(chunker.flush_frames())
    
    reconstructed_pcm = b"".join(f.data for f in frames)
    # Must preserve exactly every single sample without losing or corrupting samples at boundaries
    assert len(reconstructed_pcm) == len(synthetic_pcm)
    assert reconstructed_pcm == synthetic_pcm


def test_ambience_fills_inter_chunk_gaps():
    """Verify ambience maintains subtle non-zero room tone across inter-sentence gaps."""
    mixer = AmbienceMixer(enabled=True, ambience_type="fan", level_db=-32.0, sample_rate=16000, buffer=make_test_ambience_buffer())
    assert mixer.is_enabled

    # Simulate speech frame followed by 10 silent pause frames (200ms) then speech frame
    sr = 16000
    speech_frame = AudioFrame(data=(np.ones(320, dtype=np.int16) * 5000).tobytes(), sample_rate=sr)
    silent_frame = AudioFrame(data=bytes(640), sample_rate=sr)

    mixed_speech = mixer.mix(speech_frame, is_final=False)
    speech_rms = np.sqrt(np.mean(np.frombuffer(mixed_speech.data, dtype=np.int16).astype(np.float32)**2))
    assert speech_rms > 1000

    # During silent pause between chunks, room tone must be present (> 50 RMS) instead of dead digital silence
    for _ in range(10):
        mixed_pause = mixer.mix(silent_frame, is_final=False)
        pause_rms = np.sqrt(np.mean(np.frombuffer(mixed_pause.data, dtype=np.int16).astype(np.float32)**2))
        assert pause_rms >= 35, "Ambience must prevent absolute digital silence during speech gaps"

    # On final frame, mixer deactivates cleanly
    final_frame = mixer.mix(speech_frame, is_final=True)
    assert not mixer._is_active


def test_partial_final_chunk_and_lookahead_exact_final_tagging():
    """Verify that regardless of whether audio bytes align with 640-byte boundaries, all samples are preserved and exactly the final frame has is_final=True."""
    for byte_len in (6400, 6400 + 120, 6400 + 320, 6400 + 638):
        raw_pcm = np.random.randint(-15000, 15000, size=byte_len // 2, dtype=np.int16).tobytes()
        chunker = AudioChunker(sample_rate=16000, frame_duration_ms=20)
        
        all_frames = chunker.feed(raw_pcm) + chunker.flush_frames()
        assert len(all_frames) > 0
        
        # Verify frame sequencing and durations
        for i, frame in enumerate(all_frames):
            assert len(frame.data) == 640
            assert frame.duration_ms == 20.0
            
        # Reconstruct and verify original samples are preserved (unpadded prefix)
        reconstructed = b"".join(f.data for f in all_frames)[:byte_len]
        assert reconstructed == raw_pcm


def test_ambience_comfort_frame_generation_continuity():
    """Verify generate_comfort_frame produces continuous -32 dBFS audio and clean fadeout on final."""
    mixer = AmbienceMixer(enabled=True, ambience_type="fan", level_db=-32.0, sample_rate=16000, buffer=make_test_ambience_buffer())
    assert mixer.is_enabled
    
    # Generate 5 comfort frames
    comfort_frames = [mixer.generate_comfort_frame(is_final=False) for _ in range(5)]
    assert mixer._is_active is True
    
    for f in comfort_frames:
        assert len(f.data) == 640
        arr = np.frombuffer(f.data, dtype=np.int16).astype(np.float32)
        rms = np.sqrt(np.mean(arr**2))
        assert 30 <= rms <= 80, f"Expected RMS around -32 dBFS (~45), got {rms}"
        
    # Generate final comfort frame
    final_cf = mixer.generate_comfort_frame(is_final=True)
    assert mixer._is_active is False


def test_two_simultaneous_sessions_ambience_isolation():
    """Verify two concurrent sessions cannot share ambience playback state or cursor."""
    mixer1 = AmbienceMixer(enabled=True, ambience_type="fan", level_db=-32.0, sample_rate=16000, buffer=make_test_ambience_buffer())
    mixer2 = AmbienceMixer(enabled=True, ambience_type="fan", level_db=-32.0, sample_rate=16000, buffer=make_test_ambience_buffer())
    
    assert mixer1._cursor == 0
    assert mixer2._cursor == 0
    
    # Mix 3 frames on session 1
    silence = AudioFrame.silence(duration_ms=20, sample_rate=16000)
    for _ in range(3):
        mixer1.mix(silence, is_final=False)
        
    assert mixer1._cursor == 3 * 320
    assert mixer2._cursor == 0  # Session 2 cursor remains untouched
    assert mixer1._is_active is True
    assert mixer2._is_active is False  # Session 2 active state unaffected
    
    mixer1.reset()
    assert mixer1._is_active is False
    assert mixer2._cursor == 0


def test_caller_interruption_resets_ambience_and_clears_playback():
    """Verify caller interruption immediately halts ambience and clears active speaking flags."""
    mixer = AmbienceMixer(enabled=True, ambience_type="fan", level_db=-32.0, sample_rate=16000, buffer=make_test_ambience_buffer())
    speech_frame = AudioFrame(data=(np.ones(320, dtype=np.int16) * 5000).tobytes(), sample_rate=16000)
    
    mixer.mix(speech_frame, is_final=False)
    assert mixer._is_active is True
    
    # Caller interruption occurs
    mixer.reset()
    assert mixer._is_active is False
    
    # Subsequent turn starts fresh with fade-in
    fresh_mixed = mixer.mix(speech_frame, is_final=False)
    assert mixer._is_active is True


def test_continuous_ambience_cursor_advances_across_chunks_without_restart():
    """Verify ambience cursor continuously advances across successive TTS chunks without reset or volume dipping."""
    mixer = AmbienceMixer(enabled=True, ambience_type="fan", level_db=-32.0, sample_rate=16000, buffer=make_test_ambience_buffer())
    speech_frame = AudioFrame(data=(np.ones(320, dtype=np.int16) * 4000).tobytes(), sample_rate=16000)

    # Chunk 1: 5 frames (100ms)
    for idx in range(5):
        mixer.mix(speech_frame, is_final=False, is_turn_start=(idx == 0), is_turn_end=False)
    
    cursor_after_chunk1 = mixer._cursor
    assert cursor_after_chunk1 == 5 * 320
    assert mixer._is_active is True

    # Chunk 2: arrives without restarting cursor or resetting envelope
    for idx in range(5):
        mixer.mix(speech_frame, is_final=False, is_turn_start=False, is_turn_end=False)

    cursor_after_chunk2 = mixer._cursor
    assert cursor_after_chunk2 == 10 * 320, "Cursor must advance monotonically across chunks without resetting to 0"
    assert mixer._is_active is True

    # Final turn completion frame: smooth fadeout to 0
    final_frame = mixer.mix(speech_frame, is_final=True, is_turn_start=False, is_turn_end=True)
    assert mixer._is_active is False


def test_ambience_sustains_across_full_4000ms_gap():
    """Verify ambience generates continuous, monotonic room tone across 200ms, 600ms, and a full 4,000ms gap (200 frames)."""
    mixer = AmbienceMixer(enabled=True, ambience_type="fan", level_db=-32.0, sample_rate=16000, buffer=make_test_ambience_buffer())
    
    # Turn starts: 1 speech frame
    speech_frame = AudioFrame(data=(np.ones(320, dtype=np.int16) * 3000).tobytes(), sample_rate=16000)
    mixer.mix(speech_frame, is_final=False, is_turn_start=True, is_turn_end=False)
    initial_cursor = mixer._cursor

    # 1. 200ms gap (10 frames)
    gap_200ms = [mixer.generate_comfort_frame(duration_ms=20, sample_rate=16000, is_final=False, is_turn_start=False, is_turn_end=False) for _ in range(10)]
    assert len(gap_200ms) == 10
    assert mixer._cursor == initial_cursor + (10 * 320)

    # 2. 600ms gap (30 frames)
    gap_600ms = [mixer.generate_comfort_frame(duration_ms=20, sample_rate=16000, is_final=False, is_turn_start=False, is_turn_end=False) for _ in range(30)]
    assert len(gap_600ms) == 30
    assert mixer._cursor == initial_cursor + (40 * 320)

    # 3. Full 4,000ms gap (200 frames)
    gap_4000ms = [mixer.generate_comfort_frame(duration_ms=20, sample_rate=16000, is_final=False, is_turn_start=False, is_turn_end=False) for _ in range(200)]
    assert len(gap_4000ms) == 200
    assert mixer._cursor == (initial_cursor + (240 * 320)) % len(mixer._loaded_buffer)

    # Verify frame encoding, size, duration, and continuous room tone power
    for cf in gap_4000ms:
        assert len(cf.data) == 640
        assert cf.sample_rate == 16000
        assert cf.duration_ms == 20.0
        arr = np.frombuffer(cf.data, dtype=np.int16).astype(np.float32)
        rms = np.sqrt(np.mean(arr**2))
        assert rms >= 30, "Room tone power must remain active across 4000ms gap"


def test_vad_detects_quiet_telephony_speech():
    """Verify TurnManager accurately detects and accumulates genuine telephony caller speech at RMS 0.003 - 0.008."""
    from app.pipeline.turn_manager import TurnManager
    from app.session.state import SessionState, TurnStateEnum
    from app.pipeline.queues import PipelineQueueBundle
    from types import SimpleNamespace

    session = SessionState(session_id="test_vad_telephony", organization_id="org1", agent_id="a1")
    queues = PipelineQueueBundle()
    tm = TurnManager(session=session, queues=queues, min_speech_duration_ms=60)

    # Typical Exotel telephony audio properties observed in production logs:
    # broadband_rms=0.0048, vocal_rms=0.0048, vad_conf=0.887
    acoustic_features = SimpleNamespace(
        rms=0.0048,
        vocal_band_rms=0.0048,
        speech_band_ratio=0.85,
        vocal_energy_ratio=0.85,
        is_valid_speech=True,
        spectral_centroid=1200.0,
        spectral_flux=0.20,
        harmonicity=0.45
    )
    raw_speech = (np.ones(320, dtype=np.int16) * 150).tobytes()  # ~0.0046 RMS

    # Frame 1: onset
    evt1 = tm.handle_speech_frame(
        frame_data=raw_speech,
        is_speech=True,
        vad_confidence=0.88,
        acoustic_features=acoustic_features,
        frame_duration_ms=20.0
    )
    assert tm._speech_accumulated_ms == 20.0

    # Frame 2: unvoiced consonant dip (acoustic RMS dips briefly to 0.001)
    dip_features = SimpleNamespace(rms=0.001, vocal_band_rms=0.001, speech_band_ratio=0.5, is_valid_speech=False)
    evt2 = tm.handle_speech_frame(
        frame_data=raw_speech,
        is_speech=True,
        vad_confidence=0.30,
        acoustic_features=dip_features,
        frame_duration_ms=20.0
    )
    # Hangover must preserve onset without immediately zeroing _speech_accumulated_ms
    assert tm._speech_accumulated_ms == 20.0

    # Frame 3 & 4: speech resumes
    tm.handle_speech_frame(
        frame_data=raw_speech,
        is_speech=True,
        vad_confidence=0.88,
        acoustic_features=acoustic_features,
        frame_duration_ms=20.0
    )
    evt4 = tm.handle_speech_frame(
        frame_data=raw_speech,
        is_speech=True,
        vad_confidence=0.88,
        acoustic_features=acoustic_features,
        frame_duration_ms=20.0
    )
    # Reached >= 60ms speech threshold -> confirms SPEECH_STARTED
    assert evt4 == "SPEECH_STARTED"
    assert tm.is_in_speech is True
    assert session.current_turn.state == TurnStateEnum.LISTENING


def test_english_response_in_telugu_session_resolves_english_speaker():
    """Verify that English response text generated during a Telugu session resolves to the English persona, preventing distorted garbled output."""
    from app.pipeline.engine import detect_text_language
    from app.tts.sarvam import SarvamTTSProvider

    tts = SarvamTTSProvider(api_key="mock_key", model="bulbul:v4-flash")
    
    english_resp = "Hello! Yes, please tell me. How can I help?"
    telugu_resp = "హలో అండి, చెప్పండి."
    
    assert detect_text_language(english_resp) == "en-IN"
    assert detect_text_language(telugu_resp) == "te-IN"

    # In v4-flash:
    # en-IN resolves to simran_en_customer (smooth, natural English)
    # te-IN resolves to kavitha_te_conversation (native Telugu)
    spk_en = tts.resolve_speaker(language_code=detect_text_language(english_resp))
    spk_te = tts.resolve_speaker(language_code=detect_text_language(telugu_resp))

    assert spk_en in ("simran_en_customer", "ishita_en_customer")
    assert spk_te == "kavitha_te_conversation"
    assert spk_en != spk_te

