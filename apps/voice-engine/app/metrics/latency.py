"""LatencyTracker measuring VAD, STT, TTFT, TTFB, and Barge-In latencies."""
import time
from typing import Optional, Dict, Any, List
from dataclasses import dataclass, field
import numpy as np


@dataclass
class TurnMetrics:
    """Detailed timing telemetry for a single conversation turn."""
    session_id: str
    turn_id: str
    generation_id: str
    speech_start_time_ms: float = 0.0
    speech_end_time_ms: float = 0.0
    last_caller_frame_time_ms: float = 0.0
    turn_end_detected_time_ms: float = 0.0
    first_partial_transcript_time_ms: float = 0.0
    final_transcript_time_ms: float = 0.0
    stt_start_time_ms: float = 0.0
    stt_end_time_ms: float = 0.0
    llm_start_time_ms: float = 0.0
    llm_first_token_time_ms: float = 0.0
    llm_end_time_ms: float = 0.0
    tts_start_time_ms: float = 0.0
    tts_first_chunk_received_time_ms: float = 0.0
    tts_first_audio_time_ms: float = 0.0
    first_audio_frame_queued_time_ms: float = 0.0
    first_audio_frame_sent_time_ms: float = 0.0
    tts_end_time_ms: float = 0.0
    turn_completed_time_ms: float = 0.0
    barge_in_trigger_time_ms: Optional[float] = None
    barge_in_flushed_time_ms: Optional[float] = None
    response_chars: int = 0
    tts_chunks_count: int = 0
    fast_router_hit: bool = False
    fast_router_latency_ms: float = 0.0
    llm_queue_wait_ms: float = 0.0
    max_inter_chunk_gap_ms: float = 0.0
    watchdog_activations: int = 0
    dropped_cancelled_frames: int = 0
    queue_depth_at_first_audio: int = 0
    stt_errors_count: int = 0
    tts_errors_count: int = 0
    reconnect_count: int = 0

    @property
    def vad_latency_ms(self) -> float:
        return max(0.0, self.speech_end_time_ms - self.speech_start_time_ms)

    @property
    def stt_latency_ms(self) -> float:
        if self.stt_end_time_ms and self.stt_start_time_ms:
            return max(0.0, self.stt_end_time_ms - self.stt_start_time_ms)
        return 0.0

    @property
    def stt_finalization_latency_ms(self) -> float:
        if self.final_transcript_time_ms and self.speech_end_time_ms:
            return max(0.0, self.final_transcript_time_ms - self.speech_end_time_ms)
        return self.stt_latency_ms

    @property
    def time_to_first_token_ms(self) -> float:
        """LLM Time to First Token (TTFT)."""
        if self.llm_first_token_time_ms and self.llm_start_time_ms:
            return max(0.0, self.llm_first_token_time_ms - self.llm_start_time_ms)
        return 0.0

    @property
    def tts_time_to_first_chunk_ms(self) -> float:
        if self.tts_first_chunk_received_time_ms and self.tts_start_time_ms:
            return max(0.0, self.tts_first_chunk_received_time_ms - self.tts_start_time_ms)
        return 0.0

    @property
    def first_chunk_to_outbound_send_delay_ms(self) -> float:
        if self.first_audio_frame_sent_time_ms and self.tts_first_chunk_received_time_ms:
            return max(0.0, self.first_audio_frame_sent_time_ms - self.tts_first_chunk_received_time_ms)
        return 0.0

    @property
    def time_to_first_audio_ms(self) -> float:
        """TTS Time to First Audio (TTFB from speech end to first speaker audio frame)."""
        ref_sent = self.first_audio_frame_sent_time_ms or self.tts_first_audio_time_ms
        if ref_sent and self.speech_end_time_ms:
            return max(0.0, ref_sent - self.speech_end_time_ms)
        elif ref_sent and self.tts_start_time_ms:
            return max(0.0, ref_sent - self.tts_start_time_ms)
        return 0.0

    @property
    def speech_end_to_first_outbound_audio_ms(self) -> float:
        return self.time_to_first_audio_ms

    @property
    def total_turn_latency_ms(self) -> float:
        end_time = self.turn_completed_time_ms or self.tts_end_time_ms
        if end_time and self.speech_end_time_ms:
            return max(0.0, end_time - self.speech_end_time_ms)
        return 0.0

    @property
    def barge_in_latency_ms(self) -> Optional[float]:
        if self.barge_in_flushed_time_ms and self.barge_in_trigger_time_ms:
            return max(0.0, self.barge_in_flushed_time_ms - self.barge_in_trigger_time_ms)
        return None

    def to_dict(self) -> Dict[str, Any]:
        return {
            "session_id": self.session_id,
            "turn_id": self.turn_id,
            "generation_id": self.generation_id,
            "vad_latency_ms": round(self.vad_latency_ms, 2),
            "stt_latency_ms": round(self.stt_latency_ms, 2),
            "stt_finalization_latency_ms": round(self.stt_finalization_latency_ms, 2),
            "ttft_ms": round(self.time_to_first_token_ms, 2),
            "tts_first_chunk_ms": round(self.tts_time_to_first_chunk_ms, 2),
            "first_chunk_to_outbound_delay_ms": round(self.first_chunk_to_outbound_send_delay_ms, 2),
            "first_audio_latency_ms": round(self.time_to_first_audio_ms, 2),
            "speech_end_to_first_outbound_ms": round(self.speech_end_to_first_outbound_audio_ms, 2),
            "total_turn_latency_ms": round(self.total_turn_latency_ms, 2),
            "response_chars": self.response_chars,
            "tts_chunks_count": self.tts_chunks_count,
            "fast_router_hit": self.fast_router_hit,
            "fast_router_latency_ms": round(self.fast_router_latency_ms, 2),
            "llm_queue_wait_ms": round(self.llm_queue_wait_ms, 2),
            "max_inter_chunk_gap_ms": round(self.max_inter_chunk_gap_ms, 2),
            "barge_in_latency_ms": round(self.barge_in_latency_ms, 2) if self.barge_in_latency_ms is not None else None,
            "watchdog_activations": self.watchdog_activations,
            "dropped_cancelled_frames": self.dropped_cancelled_frames,
            "queue_depth_at_first_audio": self.queue_depth_at_first_audio,
        }


class LatencyTracker:
    """Collects and aggregates timing telemetry across turns and sessions."""

    def __init__(self):
        self._history: List[TurnMetrics] = []

    def record_turn(self, metrics: TurnMetrics):
        self._history.append(metrics)

    def calculate_percentiles(self) -> Dict[str, Any]:
        if not self._history:
            return {}

        first_audios = [m.time_to_first_audio_ms for m in self._history if m.time_to_first_audio_ms > 0]
        ttfts = [m.time_to_first_token_ms for m in self._history if m.time_to_first_token_ms > 0]
        stt_lats = [m.stt_latency_ms for m in self._history if m.stt_latency_ms > 0]
        inter_gaps = [m.max_inter_chunk_gap_ms for m in self._history if m.max_inter_chunk_gap_ms >= 0]
        barge_ins = [m.barge_in_latency_ms for m in self._history if m.barge_in_latency_ms is not None]

        return {
            "turn_count": len(self._history),
            "first_audio_latency_p50_ms": float(np.percentile(first_audios, 50)) if first_audios else 0.0,
            "first_audio_latency_p90_ms": float(np.percentile(first_audios, 90)) if first_audios else 0.0,
            "first_audio_latency_p95_ms": float(np.percentile(first_audios, 95)) if first_audios else 0.0,
            "ttft_p50_ms": float(np.percentile(ttfts, 50)) if ttfts else 0.0,
            "ttft_p90_ms": float(np.percentile(ttfts, 90)) if ttfts else 0.0,
            "ttft_p95_ms": float(np.percentile(ttfts, 95)) if ttfts else 0.0,
            "stt_latency_p50_ms": float(np.percentile(stt_lats, 50)) if stt_lats else 0.0,
            "stt_latency_p90_ms": float(np.percentile(stt_lats, 90)) if stt_lats else 0.0,
            "stt_latency_p95_ms": float(np.percentile(stt_lats, 95)) if stt_lats else 0.0,
            "inter_chunk_gap_p50_ms": float(np.percentile(inter_gaps, 50)) if inter_gaps else 0.0,
            "inter_chunk_gap_p95_ms": float(np.percentile(inter_gaps, 95)) if inter_gaps else 0.0,
            "barge_in_latency_p50_ms": float(np.percentile(barge_ins, 50)) if barge_ins else 0.0,
            "barge_in_latency_p95_ms": float(np.percentile(barge_ins, 95)) if barge_ins else 0.0,
        }
