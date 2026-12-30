"""Self-hosted STT (Faster-Whisper) client. Talks to model_server/server.py.

Whisper is not a streaming model: audio is buffered per turn and transcribed when
the turn ends, behind the same session contract the engine already uses.
"""
from typing import AsyncIterator, Optional

import httpx

from app.audio.frames import AudioFrame
from app.core.errors import STTError
from app.pipeline.cancellation import CancellationToken
from app.stt.base import STTChunk, STTProvider, STTResult


class SelfHostedSTTSession:
    def __init__(self, provider: "SelfHostedSTTProvider", language_code: Optional[str] = None, keyterms=None):
        self.provider = provider
        self.language_code = language_code
        self.keyterms = list(keyterms or [])
        self._audio = bytearray()

    async def push_audio(self, pcm_chunk: bytes) -> None:
        self._audio.extend(pcm_chunk)
        # Keep at most the last 30 s, Whisper's window (16 kHz PCM16).
        del self._audio[:-960000]

    async def finalize(self, language_code: Optional[str] = None, audio_bytes: Optional[bytes] = None,
                       turn_id: Optional[str] = None) -> STTResult:
        audio = audio_bytes or bytes(self._audio)
        self._audio.clear()
        return await self.provider.transcribe_audio(
            audio, language_code=language_code or self.language_code, keyterms=self.keyterms)

    async def set_language(self, language_code: str) -> None:
        self.language_code = language_code

    async def reset(self, turn_id: Optional[str] = None) -> None:
        self._audio.clear()

    async def prewarm(self) -> bool:
        return await self.provider.prewarm()

    async def close(self) -> None:
        self._audio.clear()


class SelfHostedSTTProvider(STTProvider):
    def __init__(self, endpoint: str, timeout: float = 5.0):
        self.endpoint = endpoint.rstrip("/")
        self._client = httpx.AsyncClient(timeout=timeout, trust_env=False)

    async def transcribe_audio(self, audio_bytes: bytes, sample_rate: int = 16000,
                               language_code: Optional[str] = None, keyterms=None) -> STTResult:
        requested = language_code if language_code not in (None, "auto", "unknown") else None
        if not audio_bytes:
            return STTResult(text="", language_code=requested or "en-IN", confidence=0.0)
        params = {"sample_rate": sample_rate}
        if requested:
            params["language"] = requested
        if keyterms:
            params["hotwords"] = ", ".join(map(str, keyterms))[:500]
        try:
            resp = await self._client.post(f"{self.endpoint}/stt", params=params, content=audio_bytes,
                                           headers={"Content-Type": "application/octet-stream"})
            resp.raise_for_status()
            data = resp.json()
        except (httpx.HTTPError, ValueError) as exc:
            raise STTError(f"Self-hosted STT failed: {exc}", provider="faster_whisper") from exc
        return STTResult(text=data.get("text", "").strip(),
                         language_code=data.get("language_code") or requested or "en-IN",
                         confidence=float(data.get("confidence", 1.0)))

    async def transcribe_stream(self, audio_stream: AsyncIterator[AudioFrame], language_code: Optional[str] = None,
                                cancellation_token: Optional[CancellationToken] = None) -> AsyncIterator[STTChunk]:
        audio = bytearray()
        rate = 16000
        async for frame in audio_stream:
            if cancellation_token and cancellation_token.is_cancelled:
                return
            audio.extend(frame.data)
            rate = frame.sample_rate
        result = await self.transcribe_audio(bytes(audio), sample_rate=rate, language_code=language_code)
        yield STTChunk(text=result.text, is_final=True, language_code=result.language_code,
                       confidence=result.confidence)

    def create_streaming_session(self, language_code: Optional[str] = None, keyterms=None):
        return SelfHostedSTTSession(self, language_code=language_code, keyterms=keyterms)

    async def prewarm(self) -> bool:
        try:
            return (await self._client.get(f"{self.endpoint}/health")).status_code == 200
        except httpx.HTTPError:
            return False

    async def close(self) -> None:
        await self._client.aclose()
