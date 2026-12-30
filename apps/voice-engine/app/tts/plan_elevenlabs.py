"""ElevenLabs TTS (Premium plan voice).

Streams 16 kHz PCM from ElevenLabs sentence by sentence, so the first sentence starts
playing while the model is still writing the rest. Chosen per (plan, language) by
app.tts.routing.RoutedTTSProvider, which falls back to Sarvam if ElevenLabs fails.
"""
import logging
import re
import time
from typing import AsyncIterator, Dict, Optional

import httpx

from app.audio.buffering import AudioChunker
from app.audio.frames import AudioFrame
from app.core.errors import TTSError
from app.pipeline.cancellation import CancellationToken
from app.tts.base import TTSAudioChunk, TTSProvider
from app.tts.premium_pronunciation import premium_speech_text

logger = logging.getLogger(__name__)

ELEVENLABS_BASE_URL = "https://api.elevenlabs.io"
_SENTENCE_END = re.compile(r"(?<=[.?!।])\s+")
# Prefix that marks a speaker id as an ElevenLabs voice (keeps audio caches apart from Sarvam).
EL_SPEAKER_PREFIX = "el:"
VOICE_LIST_TTL_S = 3600.0
# Process-wide cache of the account's voice list: {api_key_fingerprint: (fetched_at, {voice_id: name})}
_VOICE_LIST_CACHE: Dict[str, tuple] = {}


class ElevenLabsTTSProvider(TTSProvider):
    """ElevenLabs streaming TTS with one voice/model per language."""

    def __init__(
        self,
        api_key: Optional[str] = None,
        voice_id: str = "21m00Tcm4TlvDq8ikWAM",
        model_id: str = "eleven_flash_v2_5",
        voices: Optional[Dict[str, str]] = None,
        models: Optional[Dict[str, str]] = None,
        base_url: str = ELEVENLABS_BASE_URL,
        timeout_s: float = 8.0,
    ):
        self.api_key = api_key
        self.voice_id = voice_id
        self.model_id = model_id
        self.voices = {k: v for k, v in (voices or {}).items() if v}
        self.models = {k: v for k, v in (models or {}).items() if v}
        self.base_url = base_url.rstrip("/")
        self.timeout_s = timeout_s
        self._client: Optional[httpx.AsyncClient] = None

    # ── configuration ──────────────────────────────────────────────────────
    def voice_for(self, language_code: Optional[str]) -> str:
        return self.voices.get(language_code or "", self.voice_id)

    def model_for(self, language_code: Optional[str]) -> str:
        return self.models.get(language_code or "", self.model_id)

    def resolve_speaker(self, language_code: Optional[str] = None, explicit_speaker: Optional[str] = None) -> str:
        return explicit_speaker or self.voice_for(language_code)

    def _get_client(self) -> httpx.AsyncClient:
        if self._client is None or self._client.is_closed:
            self._client = httpx.AsyncClient(timeout=self.timeout_s)
        return self._client

    async def close(self) -> None:
        if self._client is not None and not self._client.is_closed:
            await self._client.aclose()

    async def list_voices(self) -> Dict[str, str]:
        """The account's voices {voice_id: name}, cached for an hour per process."""
        key = (self.api_key or "")[-6:]
        hit = _VOICE_LIST_CACHE.get(key)
        if hit and time.monotonic() - hit[0] < VOICE_LIST_TTL_S:
            return hit[1]
        resp = await self._get_client().get(
            f"{self.base_url}/v1/voices", headers={"xi-api-key": self.api_key or ""}
        )
        if resp.status_code != 200:
            raise TTSError(f"ElevenLabs voices error {resp.status_code}", provider="elevenlabs")
        voices = {v.get("voice_id"): v.get("name", "") for v in resp.json().get("voices", []) if v.get("voice_id")}
        _VOICE_LIST_CACHE[key] = (time.monotonic(), voices)
        return voices

    async def prewarm(self) -> bool:
        """Open the TLS connection (reused by the first reply) and check the voice ids exist."""
        if not self.api_key:
            return False
        try:
            voices = await self.list_voices()
            missing = [v for v in set(self.voices.values()) | {self.voice_id} if voices and v not in voices]
            if missing:
                logger.warning(f"[ELEVENLABS] voice ids not in this account (premade voices may still work): {missing}")
            return True
        except (TTSError, httpx.HTTPError) as e:
            logger.warning(f"[ELEVENLABS] prewarm failed: {e}")
            return False

    # ── synthesis ──────────────────────────────────────────────────────────
    def _request(self, text: str, language_code: str, voice: Optional[str]):
        voice = voice or self.voice_for(language_code)
        if voice.startswith(EL_SPEAKER_PREFIX):
            voice = voice[len(EL_SPEAKER_PREFIX):]
        url = f"{self.base_url}/v1/text-to-speech/{voice}/stream?output_format=pcm_16000"
        body = {"text": premium_speech_text(text, language_code), "model_id": self.model_for(language_code)}
        lang = (language_code or "").split("-")[0]
        if lang and body["model_id"] in ("eleven_flash_v2_5", "eleven_turbo_v2_5", "eleven_v3"):
            body["language_code"] = lang
        headers = {"xi-api-key": self.api_key or "", "Content-Type": "application/json"}
        return url, body, headers

    async def stream_text(
        self, text: str, language_code: str = "en-IN", speaker: Optional[str] = None,
        cancellation_token: Optional[CancellationToken] = None,
    ) -> AsyncIterator[bytes]:
        """Yield raw PCM16 bytes for one piece of text as they arrive."""
        if not self.api_key:
            raise TTSError("ElevenLabs API key not configured", provider="elevenlabs")
        url, body, headers = self._request(text, language_code, speaker)
        try:
            async with self._get_client().stream("POST", url, headers=headers, json=body) as resp:
                if resp.status_code != 200:
                    detail = (await resp.aread())[:200]
                    raise TTSError(f"ElevenLabs error {resp.status_code}: {detail!r}", provider="elevenlabs")
                carry = b""
                async for chunk in resp.aiter_bytes():
                    if cancellation_token and cancellation_token.is_cancelled:
                        return
                    data = carry + chunk
                    cut = len(data) - (len(data) % 2)  # keep whole 16-bit samples
                    carry = data[cut:]
                    if cut:
                        yield data[:cut]
        except httpx.HTTPError as e:
            raise TTSError(f"ElevenLabs network error: {e}", provider="elevenlabs")

    async def synthesize_text(self, text: str, language_code: str = "en-IN", speaker: Optional[str] = None, **_) -> bytes:
        if not text or not text.strip():
            return b""
        out = bytearray()
        async for pcm in self.stream_text(text.strip(), language_code, speaker):
            out.extend(pcm)
        return bytes(out)

    async def stream_synthesize(
        self,
        text_stream: AsyncIterator[str],
        language_code: str = "en-IN",
        speaker: Optional[str] = None,
        cancellation_token: Optional[CancellationToken] = None,
    ) -> AsyncIterator[TTSAudioChunk]:
        chunker = AudioChunker(sample_rate=16000, frame_duration_ms=20)
        async for sentence in sentences_from(text_stream, cancellation_token):
            async for pcm in self.stream_text(sentence, language_code, speaker, cancellation_token):
                for f in chunker.feed(pcm):
                    yield TTSAudioChunk(frame=f, is_final=False)
        final = chunker.flush()
        if final:
            yield TTSAudioChunk(frame=final, is_final=True)


async def sentences_from(
    text_stream: AsyncIterator[str], cancellation_token: Optional[CancellationToken] = None
) -> AsyncIterator[str]:
    """Group streamed text into sentences (the last one may be unterminated)."""
    buf = ""
    async for piece in text_stream:
        if cancellation_token and cancellation_token.is_cancelled:
            return
        buf += piece
        parts = _SENTENCE_END.split(buf)
        for done in parts[:-1]:
            if done.strip():
                yield done.strip()
        buf = parts[-1]
    if buf.strip() and not (cancellation_token and cancellation_token.is_cancelled):
        yield buf.strip()
