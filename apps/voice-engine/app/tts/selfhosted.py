"""Self-hosted TTS client (Indic Parler-TTS / Kokoro). Talks to model_server/server.py.

The server picks the model by language and streams 16 kHz mono PCM16. Voices are
server settings: Sarvam speaker names, cloned voices and ElevenLabs voice ids do
not exist in these models.
"""
import asyncio
import re
from typing import AsyncIterator, Optional

import httpx

from app.audio.buffering import AudioChunker
from app.core.errors import TTSError
from app.pipeline.cancellation import CancellationToken
from app.tts.base import TTSAudioChunk, TTSProvider
from app.tts.text_normalizer import SpeechTextNormalizer


# Punctuation followed by a space ends a phrase; "45,000" and "3.5" are not split.
_PHRASE_END = re.compile(r"[,;:.?!।](?=\s)")
_SENTENCE_END = re.compile(r"(?<=[.?!।])\s+")
_FIRST_PHRASE_MIN_CHARS = 12  # for commas: "Yes," on its own sounds clipped


async def phrases_from(text_stream: AsyncIterator[str],
                       token: Optional[CancellationToken] = None) -> AsyncIterator[str]:
    """The first clause as soon as it is complete, so speech starts early; then whole sentences."""
    buf, first = "", True
    async for piece in text_stream:
        if token and token.is_cancelled:
            return
        buf += piece
        if first:
            end = next((m.end() for m in _PHRASE_END.finditer(buf)
                        if m.group() in ".?!।" or m.end() >= _FIRST_PHRASE_MIN_CHARS), None)
            if end is None:
                continue
            yield buf[:end].strip()
            buf, first = buf[end:], False
        parts = _SENTENCE_END.split(buf.lstrip())
        for done in parts[:-1]:
            if done.strip():
                yield done.strip()
        buf = parts[-1]
    if buf.strip() and not (token and token.is_cancelled):
        yield buf.strip()


class SelfHostedTTSProvider(TTSProvider):
    default_speaker = "selfhosted"  # also keeps cached greetings separate from Sarvam audio

    def __init__(self, endpoint: str, sample_rate: int = 16000, timeout: float = 15.0, plan: str = "standard"):
        self.endpoint = endpoint.rstrip("/")
        self.plan = plan
        self.default_speaker = f"selfhosted-{plan}"
        self.sample_rate = sample_rate
        self.pronunciation_overrides: Optional[list] = None
        self._client = httpx.AsyncClient(timeout=timeout, trust_env=False)

    async def _pcm(self, text: str, language_code: str, token: Optional[CancellationToken] = None,
                   trim_start: bool = False):
        clean = SpeechTextNormalizer.normalize_for_speech(
            text, language_code=language_code, overrides=self.pronunciation_overrides).strip()
        if not clean:
            return
        try:
            async with self._client.stream("POST", f"{self.endpoint}/tts",
                                           json={"text": clean, "language": language_code, "plan": self.plan,
                                                 "trim_start": trim_start}) as resp:
                resp.raise_for_status()
                async for piece in resp.aiter_bytes():
                    if token and token.is_cancelled:
                        return  # closing the response tells the server to stop
                    yield piece
        except httpx.HTTPError as exc:
            raise TTSError(f"Self-hosted TTS failed: {exc}", provider="selfhosted") from exc

    async def synthesize_text(self, text: str, language_code: str = "en-IN", speaker: str = "") -> bytes:
        audio = bytearray()
        async for piece in self._pcm(text, language_code):
            audio.extend(piece)
        return bytes(audio)

    async def stream_synthesize(self, text_stream: AsyncIterator[str], language_code: str = "en-IN",
                                speaker: str = "",
                                cancellation_token: Optional[CancellationToken] = None
                                ) -> AsyncIterator[TTSAudioChunk]:
        chunker = AudioChunker(sample_rate=self.sample_rate, frame_duration_ms=20)
        # Synthesize ahead of playback: the caller pauses reading when about 1 s is queued, and
        # waiting until then to request the next sentence would leave an audible gap.
        ready: asyncio.Queue = asyncio.Queue()

        async def produce():
            try:
                first = True
                async for phrase in phrases_from(text_stream, cancellation_token):
                    async for piece in self._pcm(phrase, language_code, cancellation_token, trim_start=first):
                        ready.put_nowait(piece)
                    first = False
            except Exception as exc:  # re-raised by the consumer
                ready.put_nowait(exc)
            finally:
                ready.put_nowait(None)

        producer = asyncio.create_task(produce())
        try:
            while (piece := await ready.get()) is not None:
                if isinstance(piece, Exception):
                    raise piece
                for frame in chunker.feed(piece):
                    if cancellation_token and cancellation_token.is_cancelled:
                        return
                    yield TTSAudioChunk(frame=frame, is_final=False)
                    await asyncio.sleep(0)
            if cancellation_token and cancellation_token.is_cancelled:
                return
            last = chunker.flush()
            if last:
                yield TTSAudioChunk(frame=last, is_final=True)
        finally:
            producer.cancel()  # interruption: stop requesting audio nobody will hear

    async def prewarm(self) -> bool:
        try:
            return (await self._client.get(f"{self.endpoint}/health")).status_code == 200
        except httpx.HTTPError:
            return False

    async def close(self) -> None:
        await self._client.aclose()
