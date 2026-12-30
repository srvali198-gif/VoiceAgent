import re
"""Sarvam Bulbul TTS Adapter for natural Indian-language speech with overlapped synthesis."""
from typing import AsyncIterator, Optional, Any, Dict
import asyncio
import time
import httpx
import base64
import json
from app.audio.frames import AudioFrame
from app.audio.codec import AudioCodec
from app.audio.buffering import AudioChunker
from app.tts.text_normalizer import SpeechTextNormalizer
from app.tts.base import TTSProvider, TTSAudioChunk
from app.pipeline.cancellation import CancellationToken
from app.core.errors import TTSError, SarvamAuthError
from app.core.logging import get_logger

logger = get_logger("tts.sarvam")

# ── Natural Female Speaker Catalog (Bulbul:v3) ──────────────────────────────
# "ishita" is the standard natural female voice for English (en-IN).
# "neha" is the standard natural female voice for Telugu (te-IN).
LOCKED_SPEAKER: str = "ishita"
DEFAULT_TELUGU_SPEAKER: str = "neha"



def _phone_eq_sos(fs: int):
    """2nd-order high-pass at 150 Hz + peaking +3 dB at 3 kHz (Q 0.9), as second-order sections."""
    import numpy as np
    from scipy.signal import butter
    hp = butter(2, 150.0, btype="highpass", fs=fs, output="sos")
    f0, gain_db, q = 3000.0, 3.0, 0.9
    a_ = 10 ** (gain_db / 40.0)
    w0 = 2 * np.pi * f0 / fs
    alpha = np.sin(w0) / (2 * q)
    b = np.array([1 + alpha * a_, -2 * np.cos(w0), 1 - alpha * a_])
    a = np.array([1 + alpha / a_, -2 * np.cos(w0), 1 - alpha / a_])
    peak = np.concatenate([b / a[0], a / a[0]]).reshape(1, 6)
    return np.vstack([hp, peak])


class SpeechLeveler:
    """Keeps every reply at the same loudness so the call sounds steady.
    Measures the voiced part of each audio chunk, glides the gain toward a target level, and softly
    limits peaks so nothing crackles. Gain carries over between replies, so there are no jumps."""

    def __init__(self, target_dbfs: float = -16.0, min_gain: float = 0.35, max_gain: float = 2.5):
        self.target_rms = 32768.0 * (10.0 ** (target_dbfs / 20.0))
        self.min_gain = min_gain
        self.max_gain = max_gain
        self.gain: Optional[float] = None
        import os as _os
        self._eq_on = _os.getenv("VOICE_PHONE_EQ", "true").strip().lower() != "false"
        self._eq_sos = _phone_eq_sos(16000) if self._eq_on else None
        self._eq_zi = None

    def _equalize(self, x):
        """Low-cut + clarity boost, filter state carried between pieces so there are no clicks."""
        if self._eq_sos is None:
            return x
        try:
            from scipy.signal import sosfilt, sosfilt_zi
            import numpy as np
            if self._eq_zi is None:
                self._eq_zi = sosfilt_zi(self._eq_sos) * 0.0
            y, self._eq_zi = sosfilt(self._eq_sos, x, zi=self._eq_zi)
            return y.astype(np.float32)
        except Exception:
            self._eq_sos = None
            return x

    def process(self, pcm16: bytes) -> bytes:
        import numpy as np
        if not pcm16:
            return pcm16
        x = np.frombuffer(pcm16, dtype=np.int16).astype(np.float32)
        x = self._equalize(x)
        w = 320
        n = (len(x) // w) * w
        if n >= w:
            frames = x[:n].reshape(-1, w)
            rms = np.sqrt(np.mean(frames ** 2, axis=1))
            voiced = rms[rms > 32768.0 * 0.0056]  # louder than about -45 dBFS = speech, not pauses
        else:
            voiced = np.array([], dtype=np.float32)
        if len(voiced) >= 3:
            level = float(np.sqrt(np.mean(voiced ** 2)))
            want = min(self.max_gain, max(self.min_gain, self.target_rms / max(level, 1.0)))
            if self.gain is None:
                self.gain = want
            else:
                self.gain += (want - self.gain) * 0.6
        g = self.gain if self.gain is not None else 1.0
        prev = getattr(self, "_last_applied", None)
        if prev is None or abs(prev - g) < 1e-3:
            y = x * g
        else:
            # glide from the previous gain to the new one across this piece: no audible volume steps
            y = x * np.linspace(prev, g, num=len(x), dtype=np.float32)
        self._last_applied = g
        # soft limiter: gentle above 0.7 of full scale, never louder than 0.9 (safe on phone lines)
        t, c = 0.7 * 32767.0, 0.9 * 32767.0
        a = np.abs(y)
        over = a > t
        if np.any(over):
            y[over] = np.sign(y[over]) * (t + (c - t) * np.tanh((a[over] - t) / (c - t)))
        return np.clip(y, -32767.0, 32767.0).astype(np.int16).tobytes()

class SarvamTTSProvider(TTSProvider):
    """Sarvam Bulbul REST & Streaming Text-to-Speech Provider with Overlapped Pipeline Prefetch."""

    def __init__(
        self,
        api_key: Optional[str] = None,
        model: str = "bulbul:v3",
        default_speaker: str = "ishita",
        telugu_speaker: str = "neha",
        voice_id: Optional[str] = None,
        voice_mode: Optional[str] = None,
        base_url: str = "https://api.sarvam.ai",
        min_chars: int = 35,
        max_chars: int = 200,
        first_chunk_min_chars: Optional[int] = None,
        transport: Optional[str] = None,
        allow_simulation: bool = True,
        pace: Optional[float] = None,
        telugu_pace: Optional[float] = None,
        telugu_output_gain: Optional[float] = None,
        voice_params: Optional[dict] = None,
    ):
        self.api_key = api_key
        self.model = model
        self.telugu_speaker = telugu_speaker or "neha"
        self.allow_simulation = allow_simulation
        self.pace = pace
        self.telugu_pace = telugu_pace
        self.telugu_output_gain = telugu_output_gain
        self.voice_params = dict(voice_params or {})
        try:
            _hp = __import__("os").getenv("TTS_HINDI_PACE")
            self.hindi_pace = float(_hp) if _hp else None
        except ValueError:
            self.hindi_pace = None
        import os as _os
        self._leveler_on = _os.getenv("VOICE_LEVELER", "true").strip().lower() != "false"
        try:
            _target = float(_os.getenv("VOICE_TARGET_DBFS", "-16"))
        except ValueError:
            _target = -16.0
        self._leveler = SpeechLeveler(target_dbfs=_target)
        self.pronunciation_overrides: Optional[list] = None  # set per call from the agent's settings
        if voice_mode is not None:
            self.voice_mode = voice_mode.lower()
        else:
            self.voice_mode = "cloned" if (voice_id and "-" in str(voice_id)) else "standard"

        if self.voice_mode == "standard":
            # In standard mode, voice cloning is strictly disabled
            self.voice_id = None
            self.default_speaker = default_speaker or "ishita"
        else:
            self.voice_id = voice_id
            self.default_speaker = default_speaker or "ishita"
        self.base_url = base_url.rstrip("/")
        self.min_chars = min_chars
        self.max_chars = max_chars
        self.first_chunk_min_chars = first_chunk_min_chars
        if transport is None:
            try:
                from app.core.config import get_settings
                self.transport = get_settings().tts_transport
            except Exception:
                self.transport = "websocket"
        else:
            self.transport = transport
        self.ws_base_url = self.base_url.replace("https://", "wss://").replace("http://", "ws://")
        self._client: Optional[httpx.AsyncClient] = None
        self._ws_pool: Dict[tuple, tuple[Any, float]] = {}
        self._ws_pool_lock = asyncio.Lock()

    @staticmethod
    def _soft_leveler():
        leveler = SpeechLeveler(target_dbfs=-22, min_gain=0.1, max_gain=1.15)
        leveler._eq_sos = None
        return leveler

    def use_soft_delivery(self):
        self.soft_delivery = True
        self._leveler_on = True
        self._leveler = self._soft_leveler()
        self.voice_params.setdefault("pitch", -0.12)
        self.pace = self.telugu_pace = min(self.pace or 1.0, 0.95)
        self.cache_tag = f"{self.cache_tag}:soft2"

    def get_pace_for_language(self, language_code: Optional[str] = None) -> float:
        from app.conversation.turn_coaching import delivery
        base = self._base_pace(language_code)
        return base if delivery.get() == 1.0 else max(0.5, round(base * delivery.get(), 2))

    def _base_pace(self, language_code):
        """Resolve speaking pace for language. Telugu defaults to 1.10 for receptionist cadence; English stays 1.0."""
        is_telugu = bool(language_code and (language_code.startswith("te") or language_code in ("te-IN", "telugu")))
        if is_telugu:
            if self.telugu_pace is not None:
                return float(self.telugu_pace)
            try:
                from app.core.config import get_settings
                return float(get_settings().get_pace_for_language(language_code))
            except Exception:
                return 1.10
        if language_code and language_code.lower().startswith("hi") and getattr(self, "hindi_pace", None) is not None:
            return float(self.hindi_pace)
        if self.pace is not None:
            return float(self.pace)
        try:
            from app.core.config import get_settings
            return float(get_settings().get_pace_for_language(language_code))
        except Exception:
            return 1.0

    def get_output_gain_for_language(self, language_code: Optional[str] = None) -> float:
        """Resolve PCM output gain multiplier based on language. Telugu defaults to 1.10 for safe telephone headroom; English stays 1.0."""
        is_telugu = bool(language_code and (language_code.startswith("te") or language_code in ("te-IN", "telugu")))
        if is_telugu:
            if self.telugu_output_gain is not None:
                return float(self.telugu_output_gain)
            try:
                from app.core.config import get_settings
                return float(get_settings().get_output_gain_for_language(language_code))
            except Exception:
                return 1.10
        return 1.0

    def resolve_speaker(self, language_code: Optional[str] = None, explicit_speaker: Optional[str] = None) -> str:
        """Resolve speaker based on model family (v4-flash vs v3), language, and voice mode."""
        if self.voice_id and self.voice_mode != "standard" and "-" in str(self.voice_id):
            return self.voice_id

        is_telugu = bool(language_code and (language_code.startswith("te") or language_code in ("te-IN", "telugu")))
        is_v4 = bool(self.model and self.model.lower().startswith("bulbul:v4"))

        # The agent's own v4 voice (chosen in the dashboard) is its voice in every language.
        agent_speaker = getattr(self, "agent_speaker", None)
        if agent_speaker and is_v4:
            return agent_speaker

        # Same calm voice in every language: a configured English / Hindi voice always wins.
        if not is_telugu and is_v4:
            import os as _os
            lc = (language_code or "").lower()
            locked = _os.getenv("TTS_HINDI_SPEAKER") if lc.startswith("hi") else _os.getenv("TTS_ENGLISH_SPEAKER")
            if locked and locked.strip():
                return locked.strip().lower()

        if explicit_speaker:
            exp = explicit_speaker.lower().strip()
            if is_v4:
                if exp in ("ishita", "ishita_standard"):
                    return "simran_en_customer"
                if exp in ("neha", "neha_standard"):
                    return "kavitha_te_conversation"
            return exp

        chosen_speaker = self.voice_id or self.default_speaker
        if not is_telugu:
            if is_v4:
                if chosen_speaker and ("_en_" in chosen_speaker.lower() or "simran" in chosen_speaker.lower()):
                    return chosen_speaker.lower()
                return "simran_en_customer"
            if chosen_speaker and not ("_en_" in chosen_speaker.lower()):
                return chosen_speaker.lower()
            return "ishita"
        else:
            if is_v4:
                if self.telugu_speaker and ("_te_" in self.telugu_speaker.lower() or "pooja" in self.telugu_speaker.lower() or "kavitha" in self.telugu_speaker.lower()):
                    return self.telugu_speaker.lower()
                return "kavitha_te_conversation"
            # bulbul:v3 native personas support 11 Indian languages including Telugu
            if self.voice_id and not ("_te_" in self.voice_id.lower()):
                return self.voice_id.lower()
            if self.telugu_speaker and not ("_te_" in self.telugu_speaker.lower()):
                return self.telugu_speaker.lower()
            return "neha"

    def _get_client(self) -> httpx.AsyncClient:
        if self._client is None or getattr(self._client, "is_closed", False):
            try:
                import h2
                has_h2 = True
            except ImportError:
                has_h2 = False

            self._client = httpx.AsyncClient(
                timeout=25.0,
                http2=has_h2,
                limits=httpx.Limits(max_keepalive_connections=20, max_connections=40, keepalive_expiry=120.0)
            )
        return self._client

    async def prewarm(self) -> bool:
        """Establish the HTTP connection without generating unrelated audio."""
        if not self.api_key:
            return False
        try:
            client = self._get_client()
            # 1. Warm connection pool
            await client.request("HEAD", f"{self.base_url}/", timeout=3.0)
            # These sessions already have their own greeting. Shared cache IDs
            # can contain rate tags that are invalid as Sarvam speaker names.
            if getattr(self, "soft_delivery", False):
                return True
            # Startup owns phrase synthesis. Replaying the warm list on every inbound
            # call competed with its first utterance and could issue 20 extra requests.
            logger.debug("[TTS] HTTP connection ready")
            return True
        except Exception as e:
            logger.debug(f"[TTS] Prewarm notice: {e}")
            return False

    def _build_ws_params(self, language_code: str = "en-IN", speaker: Optional[str] = None) -> tuple[str, dict, dict, tuple]:
        import urllib.parse
        ws_url = f"{self.ws_base_url}/text-to-speech/ws"
        query_params = []
        if self.model:
            query_params.append(f"model={urllib.parse.quote(self.model, safe=':')}")
        query_params.append("send_completion_event=true")
        ws_url = f"{ws_url}?{'&'.join(query_params)}"
        headers = {"api-subscription-key": self.api_key}
        active_speaker = self.resolve_speaker(language_code, speaker)
        pace = self.get_pace_for_language(language_code)
        cfg_data = {
            "speaker": active_speaker,
            "language_code": language_code,
            "model": self.model,
            "pace": pace,
            **self.voice_params,
            # Sarvam voices each piece of this size separately (own speed and pitch); keep whole sentences together.
            "max_chunk_length": int(__import__("os").getenv("TTS_WS_MAX_CHUNK_LENGTH", "150")),
            "output_audio_codec": "linear16",
            "speech_sample_rate": 16000,
            "send_completion_event": True
        }
        if self.voice_id and self.voice_mode != "standard":
            cfg_data["voice_id"] = self.voice_id
        pool_key = (self.model, active_speaker, language_code, round(float(pace), 2), self.voice_id, tuple(sorted(self.voice_params.items())))
        return ws_url, headers, cfg_data, pool_key

    @staticmethod
    def _is_ws_open(ws: Any) -> bool:
        if ws is None:
            return False
        if getattr(ws, "closed", False):
            return False
        if getattr(ws, "close_code", None) is not None:
            return False
        return True

    async def _acquire_ws(self, ws_url: str, headers: dict, cfg_data: dict, pool_key: tuple) -> tuple[Any, bool]:
        import websockets
        pooled_ws = None
        async with self._ws_pool_lock:
            entry = self._ws_pool.pop(pool_key, None)
            if entry is not None:
                ws_cand, ts = entry
                if self._is_ws_open(ws_cand) and (time.monotonic() - ts) < 85.0:
                    pooled_ws = ws_cand
                else:
                    try:
                        asyncio.create_task(ws_cand.close())
                    except Exception:
                        pass
        if pooled_ws is not None:
            return pooled_ws, True

        conn = websockets.connect(ws_url, additional_headers=headers)
        if asyncio.iscoroutine(conn) or hasattr(conn, "__await__"):
            ws = await conn
        elif hasattr(conn, "__aenter__"):
            ws = await conn.__aenter__()
        else:
            ws = conn
        await ws.send(json.dumps({"type": "config", "data": cfg_data}))
        return ws, False

    async def _release_ws(self, pool_key: tuple, ws: Any) -> None:
        if not self._is_ws_open(ws):
            return
        async with self._ws_pool_lock:
            old = self._ws_pool.pop(pool_key, None)
            if old is not None:
                try:
                    asyncio.create_task(old[0].close())
                except Exception:
                    pass
            self._ws_pool[pool_key] = (ws, time.monotonic())

    async def prewarm_ws(self, language_code: str = "en-IN", speaker: Optional[str] = None) -> bool:
        """Pre-connect and configure a persistent TTS WebSocket so Turn 2+ pays 0ms handshake."""
        if not self.api_key or self.transport != "websocket":
            return False
        try:
            self._validate_api_key()
            ws_url, headers, cfg_data, pool_key = self._build_ws_params(language_code, speaker)
            async with self._ws_pool_lock:
                existing = self._ws_pool.get(pool_key)
                if existing and self._is_ws_open(existing[0]) and (time.monotonic() - existing[1]) < 85.0:
                    return True
            import websockets
            ws = await websockets.connect(ws_url, additional_headers=headers)
            await ws.send(json.dumps({"type": "config", "data": cfg_data}))
            await self._release_ws(pool_key, ws)
            logger.info(f"[TTS_WS_PREWARM] Pre-connected persistent TTS WS (lang={language_code}, speaker={cfg_data['speaker']})")
            return True
        except Exception as e:
            logger.debug(f"[TTS_WS_PREWARM] Prewarm notice: {e}")
            return False

    async def close(self):
        if self._client and not getattr(self._client, "is_closed", False):
            await self._client.aclose()
        async with self._ws_pool_lock:
            for ws, _ in list(self._ws_pool.values()):
                try:
                    await ws.close()
                except Exception:
                    pass
            self._ws_pool.clear()

    def _validate_api_key(self) -> None:
        """Validate Sarvam API key presence and detect placeholders."""
        if not self.api_key or not isinstance(self.api_key, str) or not self.api_key.strip():
            if self.allow_simulation:
                return
            raise SarvamAuthError("SARVAM_AUTH_FAILED: Missing Sarvam API key")
        clean_key = self.api_key.strip()
        from app.core.config import KNOWN_SARVAM_PLACEHOLDERS
        if clean_key in KNOWN_SARVAM_PLACEHOLDERS or clean_key.startswith("<"):
            raise SarvamAuthError("SARVAM_AUTH_FAILED: Placeholder Sarvam API key detected")

    async def synthesize_text(
        self,
        text: str,
        language_code: str = "en-IN",
        speaker: Optional[str] = None,
        pad_lead_ms: int = 25,
        pad_trail_ms: int = 35,
        use_cache: bool = True
    ) -> bytes:
        """Synthesize text using Sarvam Bulbul API and return PCM16 bytes."""
        normalized = SpeechTextNormalizer.normalize_for_speech(text, language_code=language_code,
                                                                overrides=getattr(self, "pronunciation_overrides", None))
        clean_text = normalized.strip()
        if use_cache and clean_text and not getattr(self, "soft_delivery", False):
            try:
                from app.tts.golden import GoldenPhrases
                _g = GoldenPhrases.get(clean_text, language_code, self.resolve_speaker(language_code, speaker))
                if _g:
                    logger.info(f"[GOLDEN_HIT] approved take for '{text[:40]}'")
                    return _g
            except Exception:
                pass
        if not clean_text or not any(c.isalnum() for c in clean_text):
            return b""

        if not self.api_key:
            if self.allow_simulation:
                logger.warning("SARVAM_API_KEY is not configured; returning fallback simulation")
                silence_frame = AudioFrame.silence(duration_ms=400, sample_rate=16000)
                return silence_frame.data
            raise SarvamAuthError("SARVAM_AUTH_FAILED: Missing Sarvam API key")

        self._validate_api_key()

        _speaker = self.resolve_speaker(language_code, speaker)

        if self.voice_id and self.voice_mode != "standard":
            endpoint = f"{self.base_url}/voices/clone"
            headers = {
                "api-subscription-key": self.api_key
            }
            form_data = {
                "voice_id": self.voice_id,
                "text": clean_text,
                "language_code": language_code,
                "enable_qc": "false"
            }
            payload = None
            cache_id = self.voice_id
            log_id = f"voice_id={self.voice_id}"
            is_clone = True
        else:
            endpoint = f"{self.base_url}/text-to-speech"
            headers = {
                "api-subscription-key": self.api_key,
                "Content-Type": "application/json"
            }
            payload = {
                "inputs": [clean_text],
                "target_language_code": language_code,
                "speaker": _speaker,
                "model": self.model,
                "pace": self.get_pace_for_language(language_code),
                **self.voice_params,
                "enable_preprocessing": True,
                "speech_sample_rate": 16000
            }
            form_data = None
            cache_id = _speaker
            log_id = f"speaker={_speaker}"
            is_clone = False

        # Deduplication cache lookup
        from app.tts.cache import TTSCacheManager
        if getattr(self, "cache_tag", None):
            cache_id = f"{cache_id}:{self.cache_tag}"
        from app.conversation.turn_coaching import delivery
        if delivery.get() != 1.0:
            cache_id = f"{cache_id}:gentle:{self.get_pace_for_language(language_code)}"
        cached_pcm = TTSCacheManager.get(clean_text, language_code, cache_id) if use_cache else None
        if cached_pcm is not None:
            logger.info(f"[TTS_CACHE] hit=True {log_id} language={language_code} chars={len(clean_text)}")
            return cached_pcm
        logger.info(f"[TTS_CACHE] hit=False {log_id} language={language_code} chars={len(clean_text)}")

        logger.info(
            f"[TTS_REQUEST] endpoint={'/voices/clone' if is_clone else '/text-to-speech'} "
            f"model={self.model} {log_id} language={language_code} "
            f"char_count={len(clean_text)}"
        )

        try:
            client = self._get_client()
            t0 = time.time()
            if is_clone:
                resp = await client.post(endpoint, headers=headers, data=form_data)
            else:
                resp = await client.post(endpoint, headers=headers, json=payload)
            ttfb_ms = (time.time() - t0) * 1000

            if resp.status_code in (401, 403):
                raise SarvamAuthError(f"SARVAM_AUTH_FAILED: Sarvam rejected credentials (HTTP {resp.status_code})")

            if resp.status_code != 200:
                logger.error(f"Sarvam TTS failed ({resp.status_code}) on {endpoint}: {resp.text}")
                try:
                    from app.core.service_health import record_failure
                    record_failure(f"{resp.status_code} {resp.text[:120]}")
                except Exception:
                    pass
                duration_ms = max(int(len(clean_text) * 65), 1200)
                silence_frame = AudioFrame.silence(duration_ms=duration_ms, sample_rate=16000)
                return silence_frame.data

            data = resp.json()
            if is_clone:
                wav_b64 = data.get("audio_b64")
            else:
                audios = data.get("audios", [])
                wav_b64 = audios[0] if audios else None

            if not wav_b64:
                return b""

            wav_bytes = base64.b64decode(wav_b64)
            pcm_data, sr, channels, sample_width = AudioCodec.wav_bytes_to_pcm(wav_bytes)
            if channels == 2 and sample_width == 2:
                import numpy as np
                stereo = np.frombuffer(pcm_data, dtype=np.int16)
                pcm_data = ((stereo[0::2].astype(np.int32) + stereo[1::2].astype(np.int32)) // 2).astype(np.int16).tobytes()
            resampled = AudioCodec.resample_linear(pcm_data, sr, 16000)
            clean_audio = self.trim_silence(resampled, pad_lead_ms=pad_lead_ms, pad_trail_ms=pad_trail_ms)
            effective_gain = self.get_output_gain_for_language(language_code)
            if getattr(self, "_leveler_on", False) and clean_audio:
                leveler = self._soft_leveler() if getattr(self, "soft_delivery", False) else SpeechLeveler(target_dbfs=20 * __import__("math").log10(self._leveler.target_rms / 32768.0))
                clean_audio = leveler.process(clean_audio)
            elif effective_gain != 1.0 and clean_audio:
                import numpy as np
                samples = np.frombuffer(clean_audio, dtype=np.int16).astype(np.float32)
                scaled = np.clip(samples * effective_gain, -32767.0, 32767.0).astype(np.int16)
                clean_audio = scaled.tobytes()
            logger.info(
                f"[TTS] Synthesized {len(clean_text)} chars in {ttfb_ms:.1f}ms (pcm: {len(clean_audio)} bytes, trimmed from {len(resampled)})",
                extra={"ttfb_ms": ttfb_ms, "chars": len(clean_text)}
            )
            # Store in deduplication cache
            if use_cache:
                TTSCacheManager.put(clean_text, language_code, clean_audio, cache_id)
            return clean_audio
        except httpx.RequestError as e:
            raise TTSError(f"Sarvam TTS network error: {e}", provider="sarvam")

    @staticmethod
    def trim_silence(pcm_bytes: bytes, pad_lead_ms: int = 25, pad_trail_ms: int = 35, thresh: int = 35) -> bytes:
        """
        Trims excessive synthetic silence padding from Sarvam Bulbul output.
        Leaves pad_lead_ms before first speech sample and pad_trail_ms after last speech sample.
        For intermediate chunks (pad_lead_ms=0, pad_trail_ms=0), snaps to zero-crossing to prevent pops.
        Ensures continuous, natural cadence without artificial silence between intermediate chunks.
        """
        if not pcm_bytes or len(pcm_bytes) < 320:
            return pcm_bytes
        import numpy as np
        samples = np.frombuffer(pcm_bytes, dtype=np.int16)
        nonzero = np.where(np.abs(samples) > thresh)[0]
        if len(nonzero) == 0:
            return pcm_bytes
        sr = 16000
        lead_samples = int(sr * (pad_lead_ms / 1000.0))
        trail_samples = int(sr * (pad_trail_ms / 1000.0))
        start_idx = max(0, nonzero[0] - lead_samples)
        end_idx = min(len(samples), nonzero[-1] + 1 + trail_samples)

        # Snap start to zero-crossing backwards if tight to speech
        if pad_lead_ms == 0 and start_idx > 0:
            for i in range(start_idx, max(0, start_idx - 80), -1):
                if (samples[i - 1] <= 0 and samples[i] >= 0) or (samples[i - 1] >= 0 and samples[i] <= 0):
                    start_idx = i
                    break

        # Snap end to zero-crossing forwards if tight to speech
        if pad_trail_ms == 0 and end_idx < len(samples):
            for i in range(end_idx, min(len(samples), end_idx + 80)):
                if (samples[i - 1] <= 0 and samples[i] >= 0) or (samples[i - 1] >= 0 and samples[i] <= 0):
                    end_idx = i
                    break

        if (end_idx - start_idx) % 2 != 0:
            if end_idx < len(samples):
                end_idx += 1
            elif start_idx > 0:
                start_idx -= 1
            else:
                end_idx -= 1
        return samples[start_idx:end_idx].tobytes()

    async def stream_synthesize(
        self,
        text_stream: AsyncIterator[str],
        language_code: str = "te-IN",
        speaker: Optional[str] = None,
        cancellation_token: Optional[CancellationToken] = None
    ) -> AsyncIterator[TTSAudioChunk]:
        """
        Synthesizes streaming text to continuous audio chunks.
        If self.transport == 'websocket', uses Sarvam Bulbul WebSocket streaming API (~468ms TTFA).
        If WebSocket transport fails or transport == 'rest', uses overlapped REST synthesis pipeline.
        """
        is_mocked_synth = getattr(self.synthesize_text, "__func__", self.synthesize_text) != SarvamTTSProvider.synthesize_text
        # Approved takes: if this reply starts with a sentence that has an approved recording, play approved
        # recordings sentence by sentence (smooth, same every time); otherwise speak live as usual.
        if not is_mocked_synth and not getattr(self, "soft_delivery", False):
            held: list = []
            it = text_stream.__aiter__()
            mode = "no"
            try:
                from app.tts.golden import GoldenPhrases
                spk = self.resolve_speaker(language_code, speaker)
                if GoldenPhrases.has_any(language_code, spk):
                    while True:
                        try:
                            d = await it.__anext__()
                        except StopAsyncIteration:
                            break
                        held.append(d)
                        mode = GoldenPhrases.match_state("".join(held), language_code, spk)
                        if mode != "prefix":
                            break
            except Exception as e:
                logger.warning(f"[GOLDEN] check failed, speaking live: {e}")
                mode = "no"

            async def _replay(first=held, rest=it):
                for x in list(first):
                    yield x
                async for x in rest:
                    yield x
            if mode == "full":
                tracker = {"spoken": "", "consumed": ""}
                yielded = 0
                try:
                    async for ch in self._speak_with_approved_takes(_replay(), language_code, spk, cancellation_token, tracker):
                        yielded += 1
                        yield ch
                    return
                except Exception as e:
                    logger.warning(f"[GOLDEN] approved playback failed after {yielded} frames, speaking the rest live: {e}")
                    rest_text = tracker["consumed"][len(tracker["spoken"]):]

                    async def _rest(first=rest_text, more=it):
                        if first:
                            yield first
                        async for x in more:
                            yield x
                    text_stream = _rest()
            else:
                text_stream = _replay()
        if self.transport == "websocket" and self.api_key and not is_mocked_synth:
            # Tee the reply text: a background pump records every delta, so the text survives even if the
            # WebSocket path fails and its reader is cancelled. Previously a provider error left REST with an
            # exhausted stream and the caller heard nothing.
            recorded: list = []
            live_q: asyncio.Queue = asyncio.Queue()
            pump_done = asyncio.Event()

            async def _pump():
                try:
                    async for d in text_stream:
                        recorded.append(d)
                        live_q.put_nowait(d)
                finally:
                    pump_done.set()
                    live_q.put_nowait(None)

            async def _live():
                while True:
                    d = await live_q.get()
                    if d is None:
                        return
                    yield d

            pump_task = asyncio.create_task(_pump())
            ws_chunks_yielded = 0
            try:
                try:
                    async for chunk in self._stream_synthesize_websocket(
                        text_stream=_live(),
                        language_code=language_code,
                        speaker=speaker,
                        cancellation_token=cancellation_token
                    ):
                        ws_chunks_yielded += 1
                        yield chunk
                except SarvamAuthError:
                    raise
                except Exception as e:
                    logger.warning(f"[TTS_WS_FALLBACK] WebSocket streaming failed ({e})")
                if ws_chunks_yielded > 0 or (cancellation_token and cancellation_token.is_cancelled):
                    return
                async for chunk in self._fallback_after_ws_failure(recorded, pump_done, language_code, speaker, cancellation_token):
                    yield chunk
                return
            finally:
                if not pump_task.done():
                    pump_task.cancel()

        async for chunk in self._stream_synthesize_rest(
            text_stream=text_stream,
            language_code=language_code,
            speaker=speaker,
            cancellation_token=cancellation_token
        ):
            yield chunk

    async def _speak_with_approved_takes(self, text_stream, language_code: str, speaker: str,
                                         cancellation_token: Optional[CancellationToken] = None,
                                         tracker: Optional[dict] = None) -> AsyncIterator[TTSAudioChunk]:
        """Speak sentence by sentence: approved take when there is one, otherwise a normal (cached) synthesis.
        `tracker` records what was read and what was spoken, so nothing is lost if this path fails."""
        from app.audio.buffering import AudioChunker
        from app.tts.golden import split_sentences
        tracker = tracker if tracker is not None else {"spoken": "", "consumed": ""}
        buf, done = "", False
        it = text_stream.__aiter__()
        while not done:
            try:
                piece = await it.__anext__()
                buf += piece
                tracker["consumed"] += piece
            except StopAsyncIteration:
                done = True
            # Keep the text exactly as written: only whole sentences leave the buffer, the rest stays untouched.
            if done:
                ready, buf = split_sentences(buf), ""
            else:
                ends = [m.end() for m in re.finditer(r"[.!?।](?=\s)", buf)]
                cut = ends[-1] if ends else 0
                ready, buf = split_sentences(buf[:cut]), buf[cut:]
            for i, sent in enumerate(ready):
                if cancellation_token and cancellation_token.is_cancelled:
                    return
                pcm = await self.synthesize_text(sent, language_code=language_code, speaker=speaker)
                if not pcm:
                    continue
                chunker = AudioChunker(sample_rate=16000, frame_duration_ms=20)
                frames = chunker.feed(pcm) + chunker.flush_frames()
                last_sentence = done and i == len(ready) - 1
                for k, fr in enumerate(frames):
                    yield TTSAudioChunk(frame=fr, is_final=last_sentence and k == len(frames) - 1)
                idx = tracker["consumed"].find(sent, len(tracker["spoken"]))
                tracker["spoken"] = tracker["consumed"][: idx + len(sent)] if idx >= 0 else tracker["spoken"] + sent

    async def _fallback_after_ws_failure(self, recorded: list, pump_done: asyncio.Event, language_code: str,
                                         speaker: Optional[str] = None,
                                         cancellation_token: Optional[CancellationToken] = None) -> AsyncIterator[TTSAudioChunk]:
        """WebSocket TTS produced no audio. Wait for the full reply text, then speak it over REST: first with the same
        model and voice (covers a dropped connection), then with the fallback model (covers a model outage)."""
        try:
            await asyncio.wait_for(pump_done.wait(), timeout=8.0)
        except asyncio.TimeoutError:
            logger.warning("[TTS_FALLBACK] Reply text still streaming after 8 s; speaking what has arrived")
        text = "".join(recorded).strip()
        if not text or (cancellation_token and cancellation_token.is_cancelled):
            return
        fallback_model = "bulbul:v3"
        try:
            from app.core.config import get_settings
            fallback_model = getattr(get_settings(), "tts_fallback_model", fallback_model) or fallback_model
        except Exception:
            pass
        import copy

        async def _replay():
            yield text

        # Step 1: same model and voice over REST.
        same_ok = 0
        try:
            async for chunk in self._stream_synthesize_rest(text_stream=_replay(), language_code=language_code,
                                                            speaker=speaker, cancellation_token=cancellation_token):
                same_ok += 1
                yield chunk
        except Exception as exc:
            logger.warning(f"[TTS_FALLBACK] REST with {self.model} failed: {exc}")
        if same_ok or (cancellation_token and cancellation_token.is_cancelled) or fallback_model == self.model:
            return
        # Step 2: fallback model. speaker=None so it picks its own compatible voice (v4 voice names are invalid on v3).
        fb = copy.copy(self)
        fb.model = fallback_model
        fb.transport = "rest"
        logger.warning(
            f"[TTS_FALLBACK] {self.model} produced no audio; speaking {len(text)} chars with {fallback_model} (lang={language_code})"
        )
        async for chunk in fb._stream_synthesize_rest(text_stream=_replay(), language_code=language_code,
                                                      speaker=None, cancellation_token=cancellation_token):
            yield chunk

    async def _stream_synthesize_websocket(
        self,
        text_stream: AsyncIterator[str],
        language_code: str = "en-IN",
        speaker: Optional[str] = None,
        cancellation_token: Optional[CancellationToken] = None
    ) -> AsyncIterator[TTSAudioChunk]:
        if not self.api_key:
            if self.allow_simulation:
                logger.warning("SARVAM_API_KEY is not configured; returning fallback simulation")
                silence_frame = AudioFrame.silence(duration_ms=400, sample_rate=16000)
                yield TTSAudioChunk(frame=silence_frame, is_final=True)
                return
            raise SarvamAuthError("SARVAM_AUTH_FAILED: Missing Sarvam API key")

        self._validate_api_key()

        import websockets
        ws_url, headers, cfg_data, pool_key = self._build_ws_params(language_code, speaker)
        active_speaker = cfg_data["speaker"]

        chunker = AudioChunker(sample_rate=16000, frame_duration_ms=20)
        t_start = time.time() * 1000
        first_audio_rx = True
        total_audio_played_bytes = 0

        # Language-specific output gain factor (e.g. 1.30 for clear Telugu telephony audibility)
        output_gain = self.get_output_gain_for_language(language_code)

        ws = None
        clean_completion = False
        try:
            ws, ws_reused = await self._acquire_ws(ws_url, headers, cfg_data, pool_key)
            if ws_reused:
                logger.debug(f"[TTS_WS_REUSED] Reused warm persistent TTS WS (lang={language_code}, speaker={active_speaker})")

            flushes_sent = 0
            finals_received = 0
            unflushed_text = False
            feeder_done = asyncio.Event()
            next_flush_event = asyncio.Event()

            async def feeder():
                nonlocal flushes_sent, unflushed_text
                buf = ""
                is_first_chunk = True
                fc_min = self.first_chunk_min_chars
                if fc_min is None:
                    try:
                        from app.core.config import get_settings
                        fc_min = get_settings().effective_first_chunk_min_chars
                    except Exception:
                        fc_min = 60

                try:
                    async for delta in text_stream:
                        if cancellation_token and cancellation_token.is_cancelled:
                            break
                        buf += delta

                        # Dispatch first chunk as soon as a complete sentence (>=20 chars) is ready or buffer reaches fc_min
                        has_early_sentence = len(buf.strip()) >= 20 and (
                            any(p in buf for p in (". ", "! ", "? ", "। ", ".\n", "!\n", "?\n"))
                            or buf.rstrip().endswith((".", "!", "?", "।"))
                        )
                        if is_first_chunk and len(buf) < fc_min and not has_early_sentence:
                            continue

                        while True:
                            eff_min = 20 if (is_first_chunk and has_early_sentence) else self.min_chars
                            seg, remaining = SpeechTextNormalizer.extract_safe_chunk(
                                buf,
                                min_chars=eff_min,
                                max_chars=self.max_chars,
                                is_eof=False,
                                is_first_chunk=is_first_chunk,
                                language_code=language_code, overrides=getattr(self, "pronunciation_overrides", None))
                            if seg:
                                was_first = is_first_chunk
                                is_first_chunk = False
                                buf = remaining
                                await ws.send(json.dumps({"type": "text", "data": {"text": seg + " "}}))
                                unflushed_text = True
                                if was_first:
                                    # Immediately flush first sentence so Bulbul starts synthesizing without waiting for LLM EOF
                                    await ws.send(json.dumps({"type": "flush", "data": {}}))
                                    flushes_sent += 1
                                    unflushed_text = False
                                    next_flush_event.set()
                            else:
                                break

                    if not (cancellation_token and cancellation_token.is_cancelled):
                        if buf.strip():
                            final_seg, _ = SpeechTextNormalizer.extract_safe_chunk(
                                buf,
                                min_chars=self.min_chars,
                                max_chars=self.max_chars,
                                is_eof=True,
                                is_first_chunk=is_first_chunk,
                                language_code=language_code, overrides=getattr(self, "pronunciation_overrides", None))
                            if final_seg and final_seg.strip():
                                await ws.send(json.dumps({"type": "text", "data": {"text": final_seg}}))
                                unflushed_text = True

                        if unflushed_text or flushes_sent == 0:
                            await ws.send(json.dumps({"type": "flush", "data": {}}))
                            flushes_sent += 1
                            unflushed_text = False
                            next_flush_event.set()
                except Exception as fe:
                    logger.debug(f"[TTS_WS_FEEDER] Feeder terminated: {fe}")
                finally:
                    feeder_done.set()
                    next_flush_event.set()

            feeder_task = asyncio.create_task(feeder())

            pending_frame = None
            try:
                while True:
                    if cancellation_token and cancellation_token.is_cancelled:
                        logger.info("[TTS_WS] Caller interruption detected, closing WebSocket stream immediately")
                        break

                    if finals_received >= flushes_sent:
                        if feeder_done.is_set():
                            clean_completion = True
                            break
                        next_flush_event.clear()
                        if finals_received >= flushes_sent and not feeder_done.is_set():
                            t_nf = asyncio.create_task(next_flush_event.wait())
                            t_fd = asyncio.create_task(feeder_done.wait())
                            finished, pending = await asyncio.wait(
                                {t_nf, t_fd},
                                timeout=5.0,
                                return_when=asyncio.FIRST_COMPLETED
                            )
                            for p in pending:
                                p.cancel()
                            if not finished:
                                logger.warning("[TTS_WS_TIMEOUT_FALLBACK] Timed out waiting for text flush")
                                break
                            continue

                    try:
                        raw = await asyncio.wait_for(ws.recv(), timeout=3.0)
                    except asyncio.TimeoutError:
                        logger.warning(
                            "[TTS_WS_TIMEOUT_FALLBACK] Provider final event not received within timeout; "
                            "flushing residual audio frames via timeout fallback"
                        )
                        break
                    except websockets.exceptions.ConnectionClosed:
                        break

                    if cancellation_token and cancellation_token.is_cancelled:
                        break

                    msg = json.loads(raw) if isinstance(raw, str) else {}
                    mtype = msg.get("type")

                    if mtype == "audio":
                        b64 = msg.get("data", {}).get("audio", "")
                        raw_pcm = base64.b64decode(b64)
                        if raw_pcm.startswith(b"RIFF") and len(raw_pcm) > 44:
                            pcm_extracted, rx_sr, channels, sample_width = AudioCodec.wav_bytes_to_pcm(raw_pcm)
                            raw_pcm = pcm_extracted
                        else:
                            rx_sr = int(msg.get("data", {}).get("speech_sample_rate") or msg.get("data", {}).get("sample_rate") or 16000)
                        pcm16 = AudioCodec.resample_linear(raw_pcm, rx_sr, 16000)

                        if getattr(self, "_leveler_on", False) and pcm16:
                            pcm16 = self._leveler.process(pcm16)
                        elif output_gain != 1.0 and pcm16:
                            import numpy as np
                            samples = np.frombuffer(pcm16, dtype=np.int16).astype(np.float32)
                            scaled = np.clip(samples * output_gain, -32767.0, 32767.0).astype(np.int16)
                            pcm16 = scaled.tobytes()

                        if first_audio_rx:
                            first_audio_rx = False
                            ttfa_ms = (time.time() * 1000) - t_start
                            logger.info(f"[TTS_FIRST_AUDIO_RECEIVED] ttfa_ms={ttfa_ms:.1f} pcm_bytes={len(pcm16)}")

                        for frame in chunker.feed(pcm16, smooth_onset=True):
                            if cancellation_token and cancellation_token.is_cancelled:
                                break
                            if pending_frame is not None:
                                total_audio_played_bytes += len(pending_frame.data)
                                yield TTSAudioChunk(frame=pending_frame, is_final=False)
                            pending_frame = frame

                    elif mtype == "event":
                        # Parse completion event separately and ensure it is not treated as audio
                        event_type = msg.get("data", {}).get("event_type")
                        if event_type == "final":
                            finals_received += 1
                            logger.info(f"[TTS_WS] Received final completion event ({finals_received}/{flushes_sent})")
                            if feeder_done.is_set() and finals_received >= flushes_sent:
                                clean_completion = True
                                break
                    elif mtype == "error":
                        logger.error(f"[TTS_WS] Provider error event: {msg.get('data')}")
                        try:
                            from app.core.service_health import record_failure
                            record_failure(str(msg.get("data")))
                        except Exception:
                            pass
                        break

                flush_list = chunker.flush_frames(smooth_tail=True)
                if pending_frame is not None:
                    flush_list.insert(0, pending_frame)
                    pending_frame = None

                for i, frame in enumerate(flush_list):
                    if cancellation_token and cancellation_token.is_cancelled:
                        break
                    is_last = (i == len(flush_list) - 1)
                    total_audio_played_bytes += len(frame.data)
                    yield TTSAudioChunk(frame=frame, is_final=is_last)

            finally:
                feeder_task.cancel()
                chunker.reset()
                is_cancelled = bool(cancellation_token and cancellation_token.is_cancelled)
                if clean_completion and not is_cancelled and self._is_ws_open(ws):
                    await self._release_ws(pool_key, ws)
                else:
                    try:
                        if ws is not None and self._is_ws_open(ws):
                            await ws.close()
                    except Exception:
                        pass
                    if is_cancelled:
                        try:
                            asyncio.create_task(self.prewarm_ws(language_code=language_code, speaker=active_speaker))
                        except Exception:
                            pass
        except websockets.exceptions.InvalidStatusCode as isc:
            if isc.status_code in (401, 403):
                raise SarvamAuthError(f"SARVAM_AUTH_FAILED: WebSocket handshake rejected (HTTP {isc.status_code})")
            raise

    async def _stream_synthesize_rest(
        self,
        text_stream: AsyncIterator[str],
        language_code: str = "en-IN",
        speaker: Optional[str] = None,
        cancellation_token: Optional[CancellationToken] = None
    ) -> AsyncIterator[TTSAudioChunk]:
        """
        Overlapped Producer/Consumer pipeline for continuous, starvation-free TTS playback.
        Synthesizes up to 4 chunks concurrently so multi-sentence responses never starve playout.
        Intermediate chunks join seamlessly with zero artificial silence and 5ms linear crossfade.
        """
        chunker = AudioChunker(sample_rate=16000, frame_duration_ms=20)
        # Enforce standard female speaker based on language
        active_speaker = self.resolve_speaker(language_code, speaker)

        from app.core.config import get_settings
        cfg = get_settings()
        first_chunk_min_chars = self.first_chunk_min_chars or cfg.effective_first_chunk_min_chars

        # Bounded async queue for pending text chunks to synthesize
        segment_queue: asyncio.Queue[Optional[str]] = asyncio.Queue(maxsize=10)
        # Bounded async queue for synthesized PCM byte buffers
        audio_buffer_queue: asyncio.Queue[Optional[bytes]] = asyncio.Queue(maxsize=10)

        # 1. Text segmenter task: extracts clean sentences from LLM token stream
        async def segmenter():
            buf = ""
            is_first_chunk = True
            try:
                async for delta in text_stream:
                    if cancellation_token and cancellation_token.is_cancelled:
                        break
                    buf += delta

                    # For short conversational responses (under first_chunk_min_chars like greetings/acknowledgments),
                    # allow the full utterance to accumulate so it synthesizes as ONE natural TTS request.
                    # Once text reaches a substantial sentence (>= first_chunk_min_chars), dispatch immediately to overlap
                    # TTS synthesis with subsequent LLM token generation.
                    if is_first_chunk and len(buf) < first_chunk_min_chars:
                        continue

                    while True:
                        seg, buf = SpeechTextNormalizer.extract_safe_chunk(
                            buf,
                            min_chars=self.min_chars,
                            max_chars=self.max_chars,
                            is_eof=False,
                            is_first_chunk=is_first_chunk,
                            language_code=language_code, overrides=getattr(self, "pronunciation_overrides", None))
                        if seg:
                            is_first_chunk = False
                            await segment_queue.put(seg)
                        else:
                            break

                if not (cancellation_token and cancellation_token.is_cancelled):
                    final_seg, _ = SpeechTextNormalizer.extract_safe_chunk(
                        buf,
                        min_chars=self.min_chars,
                        max_chars=self.max_chars,
                        is_eof=True,
                        is_first_chunk=is_first_chunk,
                        language_code=language_code, overrides=getattr(self, "pronunciation_overrides", None))
                    if final_seg:
                        await segment_queue.put(final_seg)
            finally:
                await segment_queue.put(None)  # Sentinel EOF

        # 2. Parallel Overlapped TTS Synthesizer tasks
        synth_idx = 0
        tasks: list[asyncio.Task] = []
        task_segments: dict[int, str] = {}
        task_synth_durs: dict[int, float] = {}
        sem = asyncio.Semaphore(4)  # Bounded concurrency: up to 4 concurrent Sarvam synthesis tasks

        async def synth_worker(idx: int, segment_text: str) -> Optional[bytes]:
            if cancellation_token and cancellation_token.is_cancelled:
                return None
            async with sem:
                if cancellation_token and cancellation_token.is_cancelled:
                    return None
                try:
                    logger.info(f"[TTS_DEBUG] TEXT_CHUNK_{idx}: \"{segment_text}\" (chars={len(segment_text)})")
                    t_start = time.time() * 1000
                    # Preserve initial and final consonants without clipping
                    pcm = await self.synthesize_text(
                        segment_text,
                        language_code=language_code,
                        speaker=active_speaker,
                        pad_lead_ms=10,
                        pad_trail_ms=15
                    )
                    t_elapsed = (time.time() * 1000) - t_start
                    task_synth_durs[idx] = t_elapsed
                    if cancellation_token and cancellation_token.is_cancelled:
                        return None
                    dur_ms = (len(pcm) / 32000.0) * 1000.0 if pcm else 0.0
                    logger.info(
                        f"[TTS] chunk_id={idx} chars={len(segment_text)} synth_ms={t_elapsed:.1f} audio_dur_ms={dur_ms:.1f} bytes={len(pcm) if pcm else 0}"
                    )
                    return pcm
                except SarvamAuthError:
                    raise
                except Exception as e:
                    logger.error(f"TTS synthesis error for segment '{segment_text[:30]}...': {e}")
                    return None

        async def feeder():
            nonlocal synth_idx
            while True:
                if cancellation_token and cancellation_token.is_cancelled:
                    break
                seg = await segment_queue.get()
                if seg is None:
                    break
                synth_idx += 1
                task_segments[synth_idx] = seg
                t = asyncio.create_task(synth_worker(synth_idx, seg))
                tasks.append(t)

        feeder_task = asyncio.create_task(feeder())

        # 3. Task drainer / pipeline queue feeder:
        # Does NOT block waiting for feeder_task to complete; streams chunks in order as they complete!
        async def synthesizer():
            try:
                task_idx = 0
                while True:
                    if cancellation_token and cancellation_token.is_cancelled:
                        break

                    # Wait until next task is submitted by feeder, or feeder finishes
                    while task_idx >= len(tasks):
                        if feeder_task.done():
                            break
                        if cancellation_token and cancellation_token.is_cancelled:
                            break
                        await asyncio.sleep(0.01)

                    if task_idx >= len(tasks) and feeder_task.done():
                        break

                    if cancellation_token and cancellation_token.is_cancelled:
                        break

                    cur_t = tasks[task_idx]
                    while not cur_t.done():
                        if cancellation_token and cancellation_token.is_cancelled:
                            cur_t.cancel()
                            break
                        try:
                            await asyncio.wait_for(asyncio.shield(cur_t), timeout=0.02)
                        except (asyncio.TimeoutError, asyncio.CancelledError):
                            pass

                    if cancellation_token and cancellation_token.is_cancelled:
                        break

                    try:
                        pcm_res = await cur_t
                    except SarvamAuthError:
                        raise
                    except (asyncio.CancelledError, Exception):
                        pcm_res = None

                    task_idx += 1
                    if pcm_res and not (cancellation_token and cancellation_token.is_cancelled):
                        await audio_buffer_queue.put(pcm_res)
            finally:
                for t in tasks:
                    if not t.done():
                        t.cancel()
                await audio_buffer_queue.put(None)  # Sentinel EOF

        segmenter_task = asyncio.create_task(segmenter())
        synthesizer_task = asyncio.create_task(synthesizer())

        last_chunk_end_time: Optional[float] = None
        chunk_index = 0
        total_audio_played_bytes = 0
        max_inter_chunk_gap = 0.0
        min_queue_depth = 999
        starvation_count = 0
        chunk_durs_ms: list[float] = []
        pending_frame: Optional[AudioFrame] = None

        try:
            while True:
                if cancellation_token and cancellation_token.is_cancelled:
                    break

                pcm_chunk = None
                while True:
                    if cancellation_token and cancellation_token.is_cancelled:
                        break
                    if synthesizer_task.done() and not synthesizer_task.cancelled():
                        synth_exc = synthesizer_task.exception()
                        if synth_exc:
                            raise synth_exc
                    try:
                        pcm_chunk = await asyncio.wait_for(audio_buffer_queue.get(), timeout=0.05)
                        break
                    except asyncio.TimeoutError:
                        if synthesizer_task.done() and not synthesizer_task.cancelled():
                            synth_exc = synthesizer_task.exception()
                            if synth_exc:
                                raise synth_exc
                        # If playback was waiting for next chunk and queue was empty, record starvation
                        if last_chunk_end_time is not None and not (feeder_task.done() and synthesizer_task.done()):
                            starvation_count += 1
                        continue

                if cancellation_token and cancellation_token.is_cancelled:
                    break
                if pcm_chunk is None:
                    break

                chunk_index += 1
                chunk_dur_ms = (len(pcm_chunk) / 32000.0) * 1000.0
                chunk_durs_ms.append(chunk_dur_ms)

                cur_depth = audio_buffer_queue.qsize()
                if cur_depth < min_queue_depth:
                    min_queue_depth = cur_depth

                # ── Playout Pre-Buffering Gate on Chunk 1 ──────────────────────────────
                # Ensures multi-chunk responses have sufficient runway before playout begins.
                # If Chunk 1 already provides substantial audio runway (>= 600ms), begin playout immediately.
                if chunk_index == 1:
                    is_single_chunk = feeder_task.done() and len(tasks) <= 1
                    t_prebuf_start = time.time()
                    prebuffer_wait_ms = 0.0

                    # If Chunk 1 already provides >= 220ms of audio runway, begin playout immediately without blocking TTFA.
                    if not is_single_chunk and chunk_dur_ms < 220.0 and len(tasks) > 1:
                        next_task = tasks[1]
                        if not next_task.done():
                            try:
                                # Wait briefly for Chunk 2 synthesis if Chunk 1 is tiny (safety timeout 100ms)
                                await asyncio.wait_for(asyncio.shield(next_task), timeout=0.10)
                            except (asyncio.TimeoutError, asyncio.CancelledError):
                                pass

                        prebuffer_wait_ms = (time.time() - t_prebuf_start) * 1000.0

                    logger.info(
                        f"[TTS_PREBUFFER] chunks={len(tasks)} chunk1_dur_ms={chunk_dur_ms:.1f} "
                        f"prebuffer_wait_ms={prebuffer_wait_ms:.1f} single_chunk={is_single_chunk} "
                        f"buffered_queue_depth={audio_buffer_queue.qsize()}"
                    )

                now = time.time() * 1000
                if last_chunk_end_time is not None:
                    inter_chunk_gap = max(0.0, now - last_chunk_end_time)
                    if inter_chunk_gap > max_inter_chunk_gap:
                        max_inter_chunk_gap = inter_chunk_gap
                    logger.info(
                        f"[TTS_CONTINUITY] Chunk {chunk_index} play: inter-chunk gap = {inter_chunk_gap:.1f}ms, queue_depth={audio_buffer_queue.qsize()}"
                    )
                else:
                    logger.info(
                        f"[TTS_CONTINUITY] Chunk 1 play: start playing (dur={chunk_dur_ms:.1f}ms), queue_depth={audio_buffer_queue.qsize()}"
                    )

                # Seamless continuous audio feeding with 5ms linear cross-fade.
                # Insert 120ms natural breathing pause only between distinct full sentences;
                # intra-sentence segments join seamlessly with 0ms pause.
                cur_seg_text = task_segments.get(chunk_index, "")
                is_terminal_sentence = bool(cur_seg_text and cur_seg_text.strip()[-1:] in (".", "!", "?", "।"))
                pause_ms = 120.0 if (chunk_index > 1 and is_terminal_sentence) else 0.0
                for frame in chunker.feed_continuous(pcm_chunk, crossfade_ms=5.0, pause_ms=pause_ms):
                    if cancellation_token and cancellation_token.is_cancelled:
                        break
                    if pending_frame is not None:
                        total_audio_played_bytes += len(pending_frame.data)
                        yield TTSAudioChunk(frame=pending_frame, is_final=False)
                    pending_frame = frame

                last_chunk_end_time = time.time() * 1000

            # Flush remaining frames continuously with 1-frame lookahead
            flush_list = chunker.flush_frames(smooth_tail=True)
            if pending_frame is not None:
                flush_list.insert(0, pending_frame)
                pending_frame = None

            for i, final_frame in enumerate(flush_list):
                if cancellation_token and cancellation_token.is_cancelled:
                    break
                is_last = (i == len(flush_list) - 1)
                total_audio_played_bytes += len(final_frame.data)
                yield TTSAudioChunk(frame=final_frame, is_final=is_last)

            total_audio_sec = total_audio_played_bytes / 32000.0
            full_resp_text = " ".join(task_segments.values())
            cancelled_count = sum(1 for t in tasks if t.cancelled())
            logger.info(
                f"[TTS_RESPONSE_SUMMARY] text=\"{full_resp_text}\" chunks={len(tasks)} "
                f"chunk_lens={[len(s) for s in task_segments.values()]} "
                f"synth_durs_ms={[round(d, 1) for d in task_synth_durs.values()]} "
                f"total_chars={len(full_resp_text)} total_audio_sec={total_audio_sec:.2f}s "
                f"min_queue_depth={min_queue_depth if min_queue_depth != 999 else 0} "
                f"starvation_count={starvation_count} "
                f"max_inter_chunk_gap_ms={max_inter_chunk_gap:.1f}ms "
                f"cancelled_tasks={cancelled_count}"
            )

        finally:
            # On cancellation or completion: stop tasks, flush queue, reset chunker
            segmenter_task.cancel()
            feeder_task.cancel()
            synthesizer_task.cancel()
            chunker.reset()
            while not audio_buffer_queue.empty():
                try:
                    audio_buffer_queue.get_nowait()
                except Exception:
                    break
            for t in tasks:
                if not t.done():
                    t.cancel()
            if tasks:
                await asyncio.gather(*tasks, return_exceptions=True)
