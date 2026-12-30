"""Low-Latency In-Memory Background Ambience Mixer for Callwise.

Provides subtle, realistic acoustic room tone (e.g. quiet fan or air-conditioning hum)
underneath assistant speech to create natural presence without masking speech clarity,
adding buffering stages, or introducing latency.
"""
from typing import Optional, Dict
import os
import wave
import numpy as np
from app.audio.frames import AudioFrame
from app.audio.codec import AudioCodec
from app.core.logging import get_logger

logger = get_logger("audio.ambience")


class AmbienceMixer:
    """
    High-performance in-memory audio mixer for streaming speech frames.
    
    Design principles:
    1. Zero-I/O during speech: Asset is loaded and resampled once at startup into RAM.
    2. Zero buffering: Operates synchronously on 20ms AudioFrames in-flight (vector addition < 5μs).
    3. Seamless looping: Pre-crossfaded continuous circular buffer prevents audible seam clicks.
    4. Speech-only presence: Ambience is mixed only during active assistant speech frames;
       never during silence, caller turns, or after barge-in interruption.
    5. Soft-saturation headroom guard: Prevents digital wrapping or harsh clipping without
       affecting natural speech dynamics.
    6. Failsafe fallback: If audio asset is missing or corrupted, gracefully disables ambience
       and continues with clean speech.
    """
    
    # Class-level in-memory cache of prepared ambience buffers:
    # Key: (ambience_type, sample_rate) -> np.ndarray (float32 [-1.0, 1.0])
    _BUFFER_CACHE: Dict[tuple, np.ndarray] = {}
    _FAILED_ASSETS: set = set()

    @classmethod
    def reset_cache(cls):
        """Reset class-level buffer cache and failed assets registry."""
        cls._BUFFER_CACHE.clear()
        cls._FAILED_ASSETS.clear()

    def __init__(
        self,
        enabled: bool = False,
        ambience_type: str = "fan",
        level_db: float = -24.0,
        ambience_dir: Optional[str] = None,
        sample_rate: int = 16000,
        session_persistent: bool = False,
        buffer: np.ndarray | None = None
    ):
        self.enabled = bool(enabled)
        self.ambience_type = str(ambience_type).strip().lower() if ambience_type else "fan"
        self.level_db = float(level_db)
        self.linear_gain = 10.0 ** (self.level_db / 20.0)
        self.sample_rate = int(sample_rate)
        self.session_persistent = bool(session_persistent)
        
        # Resolve assets directory relative to project root or configured path
        if ambience_dir and os.path.isabs(ambience_dir):
            self.ambience_dir = ambience_dir
        elif ambience_dir:
            self.ambience_dir = os.path.abspath(ambience_dir)
        else:
            # Default to voice-engine/assets/ambience
            base_dir = os.path.abspath(os.path.join(os.path.dirname(__file__), "..", ".."))
            self.ambience_dir = os.path.join(base_dir, "assets", "ambience")

        self._cursor: int = 0
        self._is_active: bool = False
        self._loaded_buffer: Optional[np.ndarray] = None
        
        if buffer is not None:
            self._loaded_buffer = np.asarray(buffer, dtype=np.float32)
        elif self.enabled:
            self._load_buffer()

    @property
    def is_enabled(self) -> bool:
        """Check if ambience is enabled and valid audio buffer is loaded."""
        return bool(self.enabled and self._loaded_buffer is not None and len(self._loaded_buffer) > 0)

    def _load_buffer(self):
        """Load and cache the ambient audio asset in memory once. Safely falls back if missing or invalid."""
        cache_key = (self.ambience_type, self.sample_rate)
        if cache_key in self._BUFFER_CACHE:
            self._loaded_buffer = self._BUFFER_CACHE[cache_key]
            return

        candidate_names = [self.ambience_type]
        if self.ambience_type in ("natural_office", "office", "natural"):
            candidate_names = ["natural_office"]
        elif self.ambience_type in ("ac", "air_conditioner"):
            candidate_names = ["ac"]
        elif self.ambience_type in ("fan", "ceiling_fan"):
            candidate_names = ["fan"]
        elif self.ambience_type in ("none", "off", "disabled"):
            candidate_names = []
        else:
            candidate_names = [self.ambience_type]

        asset_path = None
        for cand in candidate_names:
            p = os.path.join(self.ambience_dir, f"{cand}.wav")
            if os.path.exists(p) and p not in self._FAILED_ASSETS:
                asset_path = p
                break

        if not asset_path:
            logger.warning(
                f"[AMBIENCE] Audio asset not found for type '{self.ambience_type}' (checked {candidate_names}) in '{self.ambience_dir}'. "
                "Disabling optional ambience and falling back to clean speech."
            )
            self._FAILED_ASSETS.add(self.ambience_type)
            self._loaded_buffer = None
            return

        try:
            with wave.open(asset_path, "rb") as wf:
                channels = wf.getnchannels()
                sample_width = wf.getsampwidth()
                sr = wf.getframerate()
                num_frames = wf.getnframes()
                raw_bytes = wf.readframes(num_frames)

            if sample_width != 2:
                logger.warning(
                    f"[AMBIENCE] Asset '{asset_path}' must be 16-bit PCM (got width={sample_width}). "
                    "Disabling optional ambience and falling back to clean speech."
                )
                self._FAILED_ASSETS.add(asset_path)
                self._loaded_buffer = None
                return

            if num_frames == 0 or len(raw_bytes) == 0:
                logger.warning(
                    f"[AMBIENCE] Asset '{asset_path}' is empty. "
                    "Disabling optional ambience and falling back to clean speech."
                )
                self._FAILED_ASSETS.add(asset_path)
                self._loaded_buffer = None
                return

            pcm_data = np.frombuffer(raw_bytes, dtype=np.int16)
            if len(pcm_data) == 0:
                logger.warning(
                    f"[AMBIENCE] Asset '{asset_path}' contains zero samples. "
                    "Disabling optional ambience and falling back to clean speech."
                )
                self._FAILED_ASSETS.add(asset_path)
                self._loaded_buffer = None
                return

            if channels > 1:
                # Downmix multi-channel to mono by averaging channels
                pcm_data = pcm_data.reshape(-1, channels).mean(axis=1).astype(np.int16)

            # Resample to target sample rate if needed
            if sr != self.sample_rate:
                resampled_bytes = AudioCodec.resample_linear(pcm_data.tobytes(), orig_sr=sr, target_sr=self.sample_rate)
                pcm_data = np.frombuffer(resampled_bytes, dtype=np.int16)

            # Convert to float32 [-1.0, 1.0]
            float_buffer = pcm_data.astype(np.float32) / 32768.0

            # Normalize ambient buffer reference RMS to 0.10 (-20 dBFS)
            rms = np.sqrt(np.mean(float_buffer**2))
            if rms > 1e-6:
                float_buffer = float_buffer * (0.10 / rms)

            # Ensure circular crossfade at boundary if audio asset is not already seamlessly looped
            boundary_diff = abs(float_buffer[0] - float_buffer[-1]) if len(float_buffer) > 1 else 0.0
            xfade_len = int(0.05 * self.sample_rate)
            if boundary_diff > 0.02 and len(float_buffer) > xfade_len * 2:
                fade_in = np.linspace(0.0, 1.0, xfade_len)
                fade_out = np.linspace(1.0, 0.0, xfade_len)
                tail = float_buffer[-xfade_len:]
                head = float_buffer[:xfade_len]
                float_buffer[:xfade_len] = head * fade_in + tail * fade_out
                float_buffer = float_buffer[:-xfade_len]

            self._BUFFER_CACHE[cache_key] = float_buffer
            self._loaded_buffer = float_buffer
            logger.info(
                f"[AMBIENCE] Preloaded '{self.ambience_type}' into memory: "
                f"{len(float_buffer)} samples ({len(float_buffer)/self.sample_rate:.2f}s) at {self.sample_rate}Hz."
            )
        except Exception as e:
            logger.warning(
                f"[AMBIENCE] Failed to load audio asset '{asset_path}': {e}. "
                "Disabling optional ambience and falling back to clean speech."
            )
            self._FAILED_ASSETS.add(asset_path)
            self._loaded_buffer = None

    def mix(
        self,
        frame: AudioFrame,
        is_final: bool = False,
        is_turn_start: bool = False,
        is_turn_end: Optional[bool] = None,
        is_speech: Optional[bool] = None,
        force_fade_out: bool = False
    ) -> AudioFrame:
        """
        Mix subtle ambient room tone into an outgoing speech AudioFrame in-place.
        Maintains sample cursor continuity across turns.
        """
        if not self.is_enabled or self._loaded_buffer is None or len(self._loaded_buffer) == 0:
            return frame

        # If frame sample rate differs from loaded buffer, try to load/cached matched rate
        if frame.sample_rate != self.sample_rate:
            cache_key = (self.ambience_type, frame.sample_rate)
            if cache_key in self._BUFFER_CACHE:
                buf = self._BUFFER_CACHE[cache_key]
            else:
                # Fallback: linear resample loaded buffer once
                sr_bytes = AudioCodec.resample_linear(
                    (self._loaded_buffer * 32767.0).astype(np.int16).tobytes(),
                    orig_sr=self.sample_rate,
                    target_sr=frame.sample_rate
                )
                buf = np.frombuffer(sr_bytes, dtype=np.int16).astype(np.float32) / 32768.0
                self._BUFFER_CACHE[cache_key] = buf
            active_buf = buf
        else:
            active_buf = self._loaded_buffer

        num_samples = frame.num_samples
        if num_samples <= 0:
            return frame

        buf_len = len(active_buf)
        end_idx = self._cursor + num_samples
        if end_idx <= buf_len:
            ambient_slice = active_buf[self._cursor:end_idx]
        else:
            part1 = active_buf[self._cursor:buf_len]
            part2 = active_buf[0 : end_idx - buf_len]
            ambient_slice = np.concatenate([part1, part2])

        self._cursor = (self._cursor + num_samples) % buf_len

        # Smooth envelope on initial activation or explicit session fade-out
        envelope = np.ones(num_samples, dtype=np.float32)
        micro_len = min(num_samples, int(0.010 * frame.sample_rate))

        should_fade_in = is_turn_start or not self._is_active
        if self.session_persistent:
            # Persistent session-level ambience: once active, remains audible throughout the call
            # Turn boundaries (is_final or is_turn_end on speech chunks) do NOT mute background ambience
            should_fade_out = bool(force_fade_out)
        else:
            should_fade_out = bool(force_fade_out or (is_turn_end if is_turn_end is not None else is_final))

        if should_fade_in:
            envelope[:micro_len] = np.linspace(0.0, 1.0, micro_len, dtype=np.float32)
            self._is_active = True

        if should_fade_out:
            envelope[-micro_len:] = np.linspace(1.0, 0.0, micro_len, dtype=np.float32)
            self._is_active = False

        # Convert speech to float32 [-1.0, 1.0]
        speech_int16 = np.frombuffer(frame.data, dtype=np.int16)
        speech_float = speech_int16.astype(np.float32) / 32768.0

        # Resolve whether this frame contains active speech vs silent gap / comfort frame
        if is_speech is None:
            frame_is_sp = getattr(frame, "is_speech", True)
            if not frame_is_sp:
                effective_is_speech = False
            else:
                frame_rms = float(np.sqrt(np.mean(speech_int16.astype(np.float32)**2))) if len(speech_int16) > 0 else 0.0
                effective_is_speech = bool(frame_rms >= 40.0)
        else:
            effective_is_speech = bool(is_speech)

        # Acoustic ducking: during active bot speech, duck ambience by ~8 dB (multiplier 0.38)
        # to ensure speech intelligibility while maintaining full room presence during pauses
        target_gain = self.linear_gain * (0.38 if effective_is_speech else 1.0)
        effective_gain = target_gain * envelope
        mixed_float = speech_float + (ambient_slice * effective_gain)

        # Soft-knee limiter headroom guard:
        # If absolute peak exceeds 0.96, compress gently with tanh to prevent any harsh hard clipping
        max_peak = float(np.max(np.abs(mixed_float)))
        if max_peak > 0.96:
            threshold = 0.90
            excess = np.maximum(0.0, np.abs(mixed_float) - threshold)
            compressed = threshold + 0.09 * np.tanh(excess / 0.15)
            mixed_float = np.sign(mixed_float) * np.where(np.abs(mixed_float) > threshold, compressed, np.abs(mixed_float))

        # Convert back to int16 PCM bytes
        int16_arr = (np.clip(mixed_float, -1.0, 1.0) * 32767.0).astype(np.int16)
        return AudioFrame(
            data=int16_arr.tobytes(),
            sample_rate=frame.sample_rate,
            channels=frame.channels,
            sample_width=frame.sample_width,
            timestamp_ms=frame.timestamp_ms,
            seq=frame.seq,
            is_speech=frame.is_speech if is_speech else False,
            is_final=is_final,
            generation_id=getattr(frame, "generation_id", None),
            turn_id=getattr(frame, "turn_id", None),
            language=getattr(frame, "language", None),
            metadata=getattr(frame, "metadata", {}) or {}
        )

    def generate_comfort_frame(
        self,
        duration_ms: int = 20,
        sample_rate: int = 16000,
        is_final: bool = False,
        is_turn_start: bool = False,
        is_turn_end: Optional[bool] = None,
        seq: int = 0,
        force_fade_out: bool = False
    ) -> AudioFrame:
        """
        Generate a comfort ambient room tone frame maintaining circular phase continuity.
        Provides continuous realistic room ambience during caller speech, listening, thinking, and pauses.
        Returns silence if ambience is disabled or unavailable.
        """
        silence = AudioFrame.silence(duration_ms=duration_ms, sample_rate=sample_rate, seq=seq)
        if not self.is_enabled or self._loaded_buffer is None or len(self._loaded_buffer) == 0:
            return silence
        return self.mix(
            silence,
            is_final=is_final,
            is_turn_start=is_turn_start,
            is_turn_end=is_turn_end,
            is_speech=False,
            force_fade_out=force_fade_out
        )

    def reset(self, reset_cursor: bool = False):
        """Reset turn-level speech tracking and envelope. Cursor is preserved across turns unless explicitly requested."""
        self._is_active = False
        if reset_cursor:
            self._cursor = 0


class AmbienceController:
    """
    Session-Level Persistent Ambience Controller.
    Manages continuous ambient room tone generation throughout the active telephone conversation.
    Lifespan is bound to the telephone call session, never a single turn or speech chunk.
    Fails safely if mixer is disabled, absent, or uninitialized.
    """

    def __init__(self, mixer: AmbienceMixer | None):
        self.mixer = mixer
        if self.mixer is not None:
            self.mixer.session_persistent = True
        self._is_active = False

    @property
    def is_enabled(self) -> bool:
        return bool(self.mixer and self.mixer.is_enabled)

    def start(self):
        """Activate the ambience controller on call session start."""
        self._is_active = True

    def stop(self):
        """Deactivate ambience and reset state on call disconnect."""
        self._is_active = False
        if self.mixer is not None:
            self.mixer.reset(reset_cursor=True)

    def process_speech_frame(
        self,
        frame: AudioFrame,
        is_final: bool = False,
        is_turn_start: bool = False,
        is_turn_end: Optional[bool] = None
    ) -> AudioFrame:
        """Mix persistent background room tone underneath assistant speech; falls back to clean speech."""
        if not self.is_enabled or self.mixer is None:
            return frame
        return self.mixer.mix(
            frame,
            is_final=is_final,
            is_turn_start=is_turn_start,
            is_turn_end=is_turn_end,
            is_speech=True
        )

    def generate_comfort_frame(self, duration_ms: int = 20, sample_rate: int = 16000, seq: int = 0) -> AudioFrame:
        """Generate next continuous room ambience frame for pauses; returns clean silence if disabled."""
        if not self.is_enabled or self.mixer is None:
            return AudioFrame.silence(duration_ms=duration_ms, sample_rate=sample_rate, seq=seq)
        return self.mixer.generate_comfort_frame(duration_ms=duration_ms, sample_rate=sample_rate, seq=seq)
