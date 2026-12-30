"""ElevenLabs text-to-speech.

An agent can choose an ElevenLabs voice in its own settings (custom_settings.tts): voice, model, voice settings and
ElevenLabs audio effects such as a background noise. Replies are spoken sentence by sentence as they arrive: each
sentence streams back while the next one is already being prepared. The agent's usual voice is kept as a backup and
only used when ElevenLabs cannot be reached, so a call never goes silent.
"""
import asyncio
import json
import time
from typing import AsyncIterator, Optional

import httpx

from app.audio.buffering import AudioChunker
from app.audio.frames import AudioFrame
from app.core.errors import TTSError
from app.core.logging import get_logger
from app.pipeline.cancellation import CancellationToken
from app.tts.base import TTSProvider, TTSAudioChunk
from app.tts.text_normalizer import SpeechTextNormalizer

logger = get_logger("tts.elevenlabs")

API_BASE = "https://api.elevenlabs.io/v1"
SAMPLE_RATE = 16000
# ElevenLabs audio effects an agent may set (catalog: GET /v1/audio-effects/catalog).
AUDIO_EFFECT_KEYS = ("background_noise_id", "filter_preset_id", "environment_id", "distance", "send_level", "pan")
VOICE_SETTING_KEYS = ("stability", "similarity_boost", "style", "speed", "use_speaker_boost")


def _language(code: Optional[str]) -> Optional[str]:
    """'te-IN' -> 'te'."""
    base = (code or "").split("-")[0].strip().lower()
    return base or None


class ElevenLabsTTSProvider(TTSProvider):
    """ElevenLabs streaming voice, chosen per agent."""

    def __init__(
        self,
        api_key: Optional[str] = None,
        voice_id: str = "21m00Tcm4TlvDq8ikWAM",
        model_id: str = "eleven_turbo_v2_5",
        voice_settings: Optional[dict] = None,
        audio_effects: Optional[dict] = None,
        min_chars: int = 35,
        max_chars: int = 250,
        fallback: Optional[TTSProvider] = None,
        transport: Optional[httpx.AsyncBaseTransport] = None,
        hedge_after_s: float = 1.2,
    ):
        self.hedge_after_s = hedge_after_s
        self.api_key = api_key
        self.voice_id = voice_id
        self.model_id = model_id
        self.voice_settings = {k: v for k, v in (voice_settings or {}).items() if k in VOICE_SETTING_KEYS and v is not None}
        self.audio_effects = {k: v for k, v in (audio_effects or {}).items() if k in AUDIO_EFFECT_KEYS and v is not None}
        self.min_chars = min_chars
        self.max_chars = max_chars
        self.fallback = fallback
        self.pronunciation_overrides: Optional[list] = None  # set per call from the agent's settings
        self._transport = transport
        self._client: Optional[httpx.AsyncClient] = None
        self._send_language = True
        self._leveler = None
        try:
            from app.tts.sarvam import SpeechLeveler
            self._leveler = SpeechLeveler()  # same steady loudness and phone clarity as the other voices
        except Exception:
            self._leveler = None

    @classmethod
    def from_agent_settings(cls, api_key: str, cfg: dict, fallback: Optional[TTSProvider] = None) -> "ElevenLabsTTSProvider":
        """Build from an agent's custom_settings.tts block."""
        return cls(
            api_key=api_key,
            voice_id=str(cfg["voice_id"]).strip(),
            model_id=str(cfg.get("model_id") or "eleven_v4_turbo").strip(),
            voice_settings=cfg.get("voice_settings") if isinstance(cfg.get("voice_settings"), dict) else None,
            audio_effects=cfg.get("audio_effects") if isinstance(cfg.get("audio_effects"), dict) else None,
            fallback=fallback,
        )

    # ── connection ──────────────────────────────────────────────────────────
    def _get_client(self) -> httpx.AsyncClient:
        if self._client is None or self._client.is_closed:
            self._client = httpx.AsyncClient(
                timeout=httpx.Timeout(connect=3.0, read=8.0, write=5.0, pool=3.0),
                limits=httpx.Limits(max_keepalive_connections=4, max_connections=8),
                transport=self._transport,
            )
        return self._client

    async def prewarm(self) -> bool:
        """Open the connection before the first reply so it starts without a handshake delay."""
        if not self.api_key:
            return False
        try:
            r = await self._get_client().get(f"{API_BASE}/voices/{self.voice_id}", headers={"xi-api-key": self.api_key})
            return r.status_code == 200
        except Exception as e:
            logger.warning(f"[ELEVENLABS] prewarm failed: {e}")
            return False

    async def close(self):
        if self._client is not None and not self._client.is_closed:
            await self._client.aclose()
        if self.fallback is not None and hasattr(self.fallback, "close"):
            try:
                await self.fallback.close()
            except Exception:
                pass

    # ── one request ─────────────────────────────────────────────────────────
    def _body(self, text: str, language_code: Optional[str]) -> dict:
        body = {"text": text, "model_id": self.model_id}
        lang = _language(language_code)
        if lang == "te" and self.model_id in ("eleven_flash_v2_5", "eleven_turbo_v2_5"):
            body["model_id"] = "eleven_v4_turbo"
        if lang and self._send_language:
            body["language_code"] = lang
        if self.voice_settings:
            body["voice_settings"] = dict(self.voice_settings)
        if self.audio_effects:
            body["audio_effects"] = dict(self.audio_effects)
        return body

    def _spoken(self, text: str, language_code: str) -> str:
        """Same text clean-up every voice gets: numbers, symbols and the agent's own pronunciations."""
        try:
            return SpeechTextNormalizer.normalize_for_speech(
                text, language_code=language_code, overrides=self.pronunciation_overrides).strip()
        except Exception:
            return (text or "").strip()

    async def _stream_pcm(self, text: str, language_code: str) -> AsyncIterator[bytes]:
        """Stream 16 kHz PCM16 for one sentence. Retries once if nothing has arrived yet."""
        if not self.api_key:
            raise TTSError("ElevenLabs API key missing", provider="elevenlabs")
        url = f"{API_BASE}/text-to-speech/{self.voice_id}/stream?output_format=pcm_{SAMPLE_RATE}"
        headers = {"xi-api-key": self.api_key, "Content-Type": "application/json"}
        last_err: Optional[Exception] = None
        for attempt in range(2):
            got_any = False
            carry = b""
            try:
                async with self._get_client().stream("POST", url, headers=headers, json=self._body(text, language_code)) as r:
                    if r.status_code != 200:
                        detail = (await r.aread())[:300].decode("utf-8", "replace")
                        if r.status_code == 400 and "language_code" in detail and self._send_language:
                            self._send_language = False  # model does not take this language code: let it detect
                            last_err = TTSError(f"ElevenLabs 400: {detail}", provider="elevenlabs")
                            continue
                        last_err = TTSError(f"ElevenLabs error {r.status_code}: {detail}", provider="elevenlabs")
                        if r.status_code in (429,) or r.status_code >= 500:
                            continue
                        raise last_err
                    async for piece in r.aiter_bytes():
                        if not piece:
                            continue
                        piece = carry + piece
                        cut = len(piece) - (len(piece) % 2)
                        carry = piece[cut:]
                        if cut:
                            got_any = True
                            yield piece[:cut]
                    return
            except TTSError:
                raise
            except (httpx.HTTPError, asyncio.TimeoutError) as e:
                last_err = TTSError(f"ElevenLabs network error: {e}", provider="elevenlabs")
                if got_any:
                    raise last_err
        raise last_err or TTSError("ElevenLabs failed", provider="elevenlabs")

    async def _stream_pcm_fast(self, text: str, language_code: str) -> AsyncIterator[bytes]:
        """Same as _stream_pcm, but if no audio has come back within hedge_after_s, ask a second time in parallel
        and play whichever answers first (the other is dropped). A slow moment at ElevenLabs then costs about
        hedge_after_s instead of several seconds of silence on the call."""
        loop = asyncio.get_running_loop()
        merged: asyncio.Queue = asyncio.Queue()
        tasks: dict[int, asyncio.Task] = {}

        def start(i: int):
            async def run():
                try:
                    async for pcm in self._stream_pcm(text, language_code):
                        await merged.put((i, "pcm", pcm))
                    await merged.put((i, "end", None))
                except asyncio.CancelledError:
                    raise
                except Exception as e:
                    await merged.put((i, "err", e))
            tasks[i] = asyncio.create_task(run())

        start(0)
        deadline = loop.time() + self.hedge_after_s
        winner: Optional[int] = None
        failed: set = set()
        try:
            while True:
                wait = None if (winner is not None or 1 in tasks) else max(0.0, deadline - loop.time())
                try:
                    i, kind, val = await asyncio.wait_for(merged.get(), wait)
                except asyncio.TimeoutError:
                    logger.info(f"[ELEVENLABS] no audio after {self.hedge_after_s:.1f}s, asking again in parallel")
                    start(1)
                    continue
                if winner is not None and i != winner:
                    continue
                if kind == "err":
                    failed.add(i)
                    if winner == i or failed >= set(tasks):
                        raise val
                    continue
                if winner is None:
                    winner = i
                    for j, t in tasks.items():
                        if j != i and not t.done():
                            t.cancel()
                    if i == 1:
                        logger.info("[ELEVENLABS] second request answered first")
                if kind == "end":
                    return
                yield val
        finally:
            for t in tasks.values():
                if not t.done():
                    t.cancel()

    def _level(self, pcm: bytes) -> bytes:
        if self._leveler is None or not pcm:
            return pcm
        try:
            return self._leveler.process(pcm)
        except Exception:
            return pcm

    # ── whole text (greeting, cached phrases) ───────────────────────────────
    _made: "dict[tuple, bytes]" = {}  # same voice + same words -> same audio; the greeting starts at once after the first call

    def _made_key(self, spoken: str, language_code: str) -> tuple:
        return (self.voice_id, self.model_id, json.dumps(self.voice_settings, sort_keys=True),
                json.dumps(self.audio_effects, sort_keys=True), _language(language_code), spoken)

    async def synthesize_text(self, text: str, language_code: str = "en-IN", speaker: Optional[str] = None, **_) -> bytes:
        spoken = self._spoken(text, language_code)
        if not spoken:
            return AudioFrame.silence(duration_ms=300, sample_rate=SAMPLE_RATE).data
        key = self._made_key(spoken, language_code)
        if key in self._made:
            return self._made[key]
        t0 = time.time()
        try:
            pcm = b"".join([p async for p in self._stream_pcm_fast(spoken, language_code)])
            logger.info(f"[ELEVENLABS] synth chars={len(spoken)} ms={(time.time() - t0) * 1000:.0f} audio_ms={len(pcm) / 32:.0f}")
            pcm = self._level(pcm)
            if pcm and len(spoken) <= 400:
                if len(self._made) >= 200:
                    self._made.pop(next(iter(self._made)))
                self._made[key] = pcm
            return pcm
        except Exception as e:
            if self.fallback is None:
                raise
            logger.error(f"[ELEVENLABS] failed, using backup voice: {e}")
            return await self.fallback.synthesize_text(text, language_code=language_code)

    # ── live reply ──────────────────────────────────────────────────────────
    async def stream_synthesize(
        self,
        text_stream: AsyncIterator[str],
        language_code: str = "en-IN",
        speaker: Optional[str] = None,
        cancellation_token: Optional[CancellationToken] = None,
    ) -> AsyncIterator[TTSAudioChunk]:
        def cancelled() -> bool:
            return bool(cancellation_token and cancellation_token.is_cancelled)

        sentences: asyncio.Queue = asyncio.Queue()
        audio_queues: asyncio.Queue = asyncio.Queue()  # one queue of PCM pieces per sentence, in order
        ahead = asyncio.Semaphore(2)  # the sentence playing + the next one being prepared
        workers: list[asyncio.Task] = []

        async def split():
            buf, first = "", True
            try:
                async for delta in text_stream:
                    if cancelled():
                        break
                    buf += delta
                    while True:
                        seg, buf = SpeechTextNormalizer.extract_safe_chunk(
                            buf, min_chars=self.min_chars, max_chars=self.max_chars, is_eof=False,
                            is_first_chunk=first, language_code=language_code, overrides=self.pronunciation_overrides)
                        if not seg:
                            break
                        first = False
                        await sentences.put(seg)
                if not cancelled():
                    seg, _ = SpeechTextNormalizer.extract_safe_chunk(
                        buf, min_chars=self.min_chars, max_chars=self.max_chars, is_eof=True,
                        is_first_chunk=first, language_code=language_code, overrides=self.pronunciation_overrides)
                    if seg:
                        await sentences.put(seg)
            finally:
                await sentences.put(None)

        async def speak_one(idx: int, seg: str, out: asyncio.Queue):
            t0, first_ms, n = time.time(), None, 0
            try:
                spoken = self._spoken(seg, language_code)
                if spoken:
                    async for pcm in self._stream_pcm_fast(spoken, language_code):
                        if cancelled():
                            break
                        if first_ms is None:
                            first_ms = (time.time() - t0) * 1000
                        n += len(pcm)
                        await out.put(pcm)
                logger.info(f"[ELEVENLABS] sentence={idx} chars={len(seg)} first_audio_ms={first_ms or 0:.0f} audio_ms={n / 32:.0f}")
            except Exception as e:
                if n == 0 and self.fallback is not None and not cancelled():
                    logger.error(f"[ELEVENLABS] sentence={idx} failed, using backup voice: {e}")
                    try:
                        await out.put(await self.fallback.synthesize_text(seg, language_code=language_code))
                    except Exception as e2:
                        logger.error(f"[ELEVENLABS] backup voice failed too: {e2}")
                else:
                    logger.error(f"[ELEVENLABS] sentence={idx} failed: {e}")
            finally:
                await out.put(None)
                ahead.release()

        async def dispatch():
            idx = 0
            try:
                while True:
                    seg = await sentences.get()
                    if seg is None or cancelled():
                        break
                    await ahead.acquire()
                    if cancelled():
                        ahead.release()
                        break
                    idx += 1
                    out: asyncio.Queue = asyncio.Queue()
                    await audio_queues.put(out)
                    workers.append(asyncio.create_task(speak_one(idx, seg, out)))
            finally:
                await audio_queues.put(None)

        split_task = asyncio.create_task(split())
        dispatch_task = asyncio.create_task(dispatch())
        chunker = AudioChunker(sample_rate=SAMPLE_RATE, frame_duration_ms=20)
        try:
            while not cancelled():
                out = await audio_queues.get()
                if out is None:
                    break
                while True:
                    pcm = await out.get()
                    if pcm is None or cancelled():
                        break
                    for frame in chunker.feed(self._level(pcm)):
                        yield TTSAudioChunk(frame=frame, is_final=False)
            if not cancelled():
                tail = chunker.flush_frames(smooth_tail=True) or [AudioFrame.silence(duration_ms=20, sample_rate=SAMPLE_RATE)]
                for i, frame in enumerate(tail):
                    yield TTSAudioChunk(frame=frame, is_final=(i == len(tail) - 1))
        finally:
            for t in [split_task, dispatch_task, *workers]:
                if not t.done():
                    t.cancel()
