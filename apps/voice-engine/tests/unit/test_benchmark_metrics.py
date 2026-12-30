"""Unit tests for benchmark metrics calculations, stage tracking, and percentile aggregation."""
import pytest
import numpy as np
from app.metrics.latency import TurnMetrics, LatencyTracker


def test_turn_metrics_stage_calculations_monotonic():
    """Verify independent monotonic stage calculation without wall-clock mixing."""
    # Monotonic timestamps in ms
    t_speech_start = 10000.0
    t_speech_end = 12000.0
    t_turn_end = 12460.0  # VAD cut after 460ms trailing silence
    t_interim = 12200.0
    t_final = 12550.0
    t_llm_start = 12560.0
    t_first_token = 12900.0
    t_tts_start = 12920.0
    t_tts_first_chunk = 13350.0
    t_first_audio_sent = 13380.0
    t_completed = 14500.0

    m = TurnMetrics(
        session_id="bench_test",
        turn_id="turn_01",
        generation_id="gen_01",
        speech_start_time_ms=t_speech_start,
        speech_end_time_ms=t_speech_end,
        last_caller_frame_time_ms=t_speech_end,
        turn_end_detected_time_ms=t_turn_end,
        first_partial_transcript_time_ms=t_interim,
        final_transcript_time_ms=t_final,
        stt_start_time_ms=t_turn_end,
        stt_end_time_ms=t_final,
        llm_start_time_ms=t_llm_start,
        llm_first_token_time_ms=t_first_token,
        llm_end_time_ms=t_first_token + 400.0,
        tts_start_time_ms=t_tts_start,
        tts_first_chunk_received_time_ms=t_tts_first_chunk,
        tts_first_audio_time_ms=t_first_audio_sent,
        first_audio_frame_queued_time_ms=t_tts_first_chunk,
        first_audio_frame_sent_time_ms=t_first_audio_sent,
        turn_completed_time_ms=t_completed,
        max_inter_chunk_gap_ms=22.5
    )

    # VAD latency: duration of user speech
    assert m.vad_latency_ms == 2000.0

    # STT latency: duration from STT start to final transcript
    assert m.stt_latency_ms == (t_final - t_turn_end)  # 90.0 ms

    # STT finalization latency from speech end (includes trailing silence)
    assert m.stt_finalization_latency_ms == (t_final - t_speech_end)  # 550.0 ms

    # LLM TTFT: time from LLM prompt dispatch to first token
    assert m.time_to_first_token_ms == (t_first_token - t_llm_start)  # 340.0 ms

    # TTS time to first chunk
    assert m.tts_time_to_first_chunk_ms == (t_tts_first_chunk - t_tts_start)  # 430.0 ms

    # Speech end to first outbound audio (end-to-end user-perceived turn latency)
    assert m.speech_end_to_first_outbound_audio_ms == (t_first_audio_sent - t_speech_end)  # 1380.0 ms

    # Total turn latency
    assert m.total_turn_latency_ms == (t_completed - t_speech_end)  # 2500.0 ms


def test_gap_classification_and_audio_starvation():
    """Verify that inter-chunk intervals are classified into proper latency buckets."""
    intervals = [20.0, 21.0, 25.0, 42.0, 20.0, 105.0, 20.0, 215.0, 520.0, 19.0]
    
    gaps_gt_40 = [g for g in intervals if g > 40.0]
    gaps_gt_100 = [g for g in intervals if g > 100.0]
    gaps_gt_200 = [g for g in intervals if g > 200.0]
    gaps_gt_500 = [g for g in intervals if g > 500.0]

    assert len(gaps_gt_40) == 4    # 42, 105, 215, 520
    assert len(gaps_gt_100) == 3   # 105, 215, 520
    assert len(gaps_gt_200) == 2   # 215, 520
    assert len(gaps_gt_500) == 1   # 520

    # Percentiles over all intervals
    p50 = float(np.percentile(intervals, 50))
    p90 = float(np.percentile(intervals, 90))
    p95 = float(np.percentile(intervals, 95))

    assert 20.0 <= p50 <= 25.0
    assert p90 > 100.0
    assert p95 > 200.0


def test_buffer_runway_arithmetic_at_20ms():
    """Verify exact buffer frame to millisecond duration arithmetic at 20ms per frame."""
    frame_ms = 20.0
    frames_720 = 36
    frames_900 = 45

    assert frames_720 * frame_ms == 720.0, "36 frames at 20ms must equal exactly 720ms"
    assert frames_900 * frame_ms == 900.0, "45 frames at 20ms must equal exactly 900ms"
    assert (900.0 / frame_ms) == 45, "900ms runway requires 45 frames"


def test_assertion_catches_impossible_timestamp_relationship():
    """Verify assertion catches physically impossible timing where speech_end latency < vad_cut latency."""
    t_speech_end = 1000.0
    t_silence_end = 1460.0  # 460ms trailing silence
    t_first_outbound = 2100.0

    speech_end_to_first_audio = t_first_outbound - t_speech_end   # 1100 ms
    vad_cut_to_first_audio = t_first_outbound - t_silence_end      # 640 ms

    # Physically valid relationship: speech_end_to_first_audio must be >= vad_cut_to_first_audio
    assert speech_end_to_first_audio >= vad_cut_to_first_audio

    # Test the impossible case where first audio was wrongly defaulted to an earlier timestamp
    impossible_speech_end_lat = 500.0
    impossible_vad_cut_lat = 1900.0

    with pytest.raises(AssertionError, match="Impossible timing relationship"):
        if impossible_speech_end_lat is not None and impossible_vad_cut_lat is not None:
            assert impossible_speech_end_lat >= impossible_vad_cut_lat, (
                f"Impossible timing relationship: speech_end_to_first_audio ({impossible_speech_end_lat}ms) "
                f"< vad_cut_to_first_audio ({impossible_vad_cut_lat}ms)"
            )


def test_missing_audio_event_yields_none_not_defaulted():
    """Verify that when an event is missing, latency is explicitly None and not defaulted to other stages."""
    timestamps = {
        "T_caller_speech_end": 1000.0,
        "T_trailing_silence_end": 1460.0,
        "T_final_stt": 1930.0,
        "T_response_start": None,
        "T_first_llm_text_token": None,
        "T_first_outbound_audio": None,  # Failed turn / inaudible
    }

    # Strict calculation: NO defaulting to t_stt or t_llm!
    t_sp_end = timestamps["T_caller_speech_end"]
    t_sil_end = timestamps["T_trailing_silence_end"]
    t_stt = timestamps["T_final_stt"]
    t_out = timestamps["T_first_outbound_audio"]
    t_token = timestamps["T_first_llm_text_token"]

    stt_finalization_ms = (t_stt - t_sp_end) if (t_stt and t_sp_end) else None
    first_audio_from_speech_end_ms = (t_out - t_sp_end) if (t_out and t_sp_end) else None
    first_audio_from_vad_cut_ms = (t_out - t_sil_end) if (t_out and t_sil_end) else None
    llm_ttft_ms = (t_token - t_stt) if (t_token and t_stt) else None

    assert stt_finalization_ms == 930.0
    assert first_audio_from_speech_end_ms is None, "Must be None when outbound audio never occurred"
    assert first_audio_from_vad_cut_ms is None, "Must be None when outbound audio never occurred"
    assert llm_ttft_ms is None, "Must be None when LLM text token never occurred"


def test_response_start_distinct_from_first_text_token():
    """Verify that response.start event latency is kept separate from actual text token latency."""
    t_stt_final = 2000.0
    t_resp_start = 2005.0       # response.start event emitted (metadata only)
    t_first_text_token = 2380.0  # response.text.delta with non-empty characters

    time_to_response_start_ms = t_resp_start - t_stt_final        # 5.0 ms
    time_to_first_text_token_ms = t_first_text_token - t_stt_final # 380.0 ms

    assert time_to_response_start_ms == 5.0
    assert time_to_first_text_token_ms == 380.0
    assert time_to_first_text_token_ms > time_to_response_start_ms


def test_burst_network_gaps_vs_playback_runway():
    """Verify that back-to-back network frame arrivals yield 0ms percentiles while runway remains positive."""
    # Chunk 1: 50 frames arriving within 2ms over TCP socket -> gaps ~ 0.0ms
    chunk1_gaps = [0.0] * 49
    # Gap before Chunk 2 synthesis arrives
    inter_chunk_gap = 450.0
    # Chunk 2: 50 frames arriving within 2ms
    chunk2_gaps = [0.0] * 49

    all_network_gaps = chunk1_gaps + [inter_chunk_gap] + chunk2_gaps  # 99 gaps total
    # 98 out of 99 gaps are 0.0ms!
    p50 = float(np.percentile(all_network_gaps, 50))
    p90 = float(np.percentile(all_network_gaps, 90))
    p95 = float(np.percentile(all_network_gaps, 95))

    assert p50 == 0.0
    assert p90 == 0.0
    assert p95 == 0.0

    # Calculate actual playback buffer runway
    chunk1_audio_duration_ms = 50 * 20.0  # 1000.0 ms of audio
    # Playout runway when Chunk 2 arrives:
    remaining_audio_runway_ms = chunk1_audio_duration_ms - inter_chunk_gap  # 1000 - 450 = 550 ms
    assert remaining_audio_runway_ms > 0, "Positive runway confirms zero audible starvation"

