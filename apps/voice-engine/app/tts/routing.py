"""Plan x language -> TTS provider routing (Standard / Premium voice).

Only the voice changes between plans: STT and LLM are Sarvam on both tiers.

The table lives in config (TTS_ROUTING_TABLE: inline JSON, or a path to a .json
file), so a cell can be changed on the server without a code edit:

    {
      "standard": {"en": {"provider": "sarvam", "model": "default"},
                   "hi": {"provider": "sarvam", "model": "default"},
                   "te": {"provider": "sarvam", "model": "default"}},
      "premium":  {"en": {"provider": "elevenlabs", "model": "eleven_flash_v2_5"},
                   "hi": {"provider": "elevenlabs", "model": "eleven_flash_v2_5"},
                   "te": {"provider": "sarvam", "model": "bulbul:v3", "speaker": "ishita"}}
    }

A cell may carry "voice" (ElevenLabs voice id; default ELEVENLABS_VOICE_<LANG>)
or "speaker" (Sarvam speaker). Sarvam "model": "default" means TTS_MODEL, the
model the server already runs. Language keys are "en"/"hi"/"te" (or "en-IN"...).
A missing or misconfigured cell speaks with the default Sarvam voice.

At runtime, if the chosen provider errors or gives no audio within
TTS_ROUTE_FIRST_AUDIO_TIMEOUT_MS, that sentence and the rest of the call are
spoken by the default Sarvam voice, and [TTS_ROUTE_FALLBACK] is logged.
"""
from __future__ import annotations

import asyncio
import json
import logging
import os
from dataclasses import dataclass
from typing import Any, AsyncIterator, Callable, Dict, Optional

from app.audio.buffering import AudioChunker
from app.core.errors import TTSError
from app.pipeline.cancellation import CancellationToken
from app.tts.base import TTSAudioChunk
from app.tts.plan_elevenlabs import EL_SPEAKER_PREFIX, ElevenLabsTTSProvider, sentences_from

logger = logging.getLogger(__name__)

PLANS = ("standard", "premium")
SARVAM = "sarvam"
ELEVENLABS = "elevenlabs"
DEFAULT_MODEL = "default"

DEFAULT_ROUTING_TABLE: Dict[str, Dict[str, Dict[str, Any]]] = {
    "standard": {
        "en": {"provider": SARVAM, "model": DEFAULT_MODEL},
        "hi": {"provider": SARVAM, "model": DEFAULT_MODEL},
        "te": {"provider": SARVAM, "model": DEFAULT_MODEL},
    },
    "premium": {
        "en": {"provider": ELEVENLABS, "model": "eleven_flash_v2_5"},
        "hi": {"provider": ELEVENLABS, "model": "eleven_flash_v2_5"},
        "te": {"provider": SARVAM, "model": "bulbul:v3", "speaker": "ishita"},
    },
}


@dataclass(frozen=True)
class TTSRoute:
    provider: str = SARVAM
    model: str = DEFAULT_MODEL
    voice: Optional[str] = None  # ElevenLabs voice id
    speaker: Optional[str] = None  # Sarvam speaker

    @property
    def is_default(self) -> bool:
        return self.provider == SARVAM and self.model == DEFAULT_MODEL and not self.speaker

    @property
    def key(self) -> str:
        return f"{self.provider}|{self.model}|{self.voice or ''}|{self.speaker or ''}"


DEFAULT_ROUTE = TTSRoute()


def lang_key(language_code: Optional[str]) -> str:
    return (language_code or "en").strip().lower().replace("_", "-").split("-")[0] or "en"


def normalize_plan(plan: Optional[str]) -> str:
    p = (plan or "").strip().lower()
    return p if p in PLANS else "standard"


def load_routing_table(raw: Optional[str]) -> Dict[str, Dict[str, Dict[str, Any]]]:
    """Parse TTS_ROUTING_TABLE (inline JSON or a .json path). Bad config -> built-in default."""
    if not raw or not raw.strip():
        return DEFAULT_ROUTING_TABLE
    text = raw.strip()
    try:
        if not text.startswith("{") and os.path.isfile(text):
            with open(text, encoding="utf-8") as fh:
                text = fh.read()
        data = json.loads(text)
        if not isinstance(data, dict):
            raise ValueError("routing table must be a JSON object")
        table: Dict[str, Dict[str, Dict[str, Any]]] = {}
        for plan, cells in data.items():
            if not isinstance(cells, dict):
                continue
            table[str(plan).strip().lower()] = {
                lang_key(lang): cell for lang, cell in cells.items() if isinstance(cell, dict)
            }
        return table
    except (OSError, ValueError) as e:
        logger.error(f"[TTS_ROUTING] TTS_ROUTING_TABLE is invalid ({e}); using the built-in table")
        return DEFAULT_ROUTING_TABLE


def resolve_route(table: Dict[str, Dict[str, Dict[str, Any]]], plan: Optional[str], language_code: Optional[str]) -> TTSRoute:
    """The (plan, language) cell; a missing or malformed cell is the default Sarvam voice."""
    cell = (table.get(normalize_plan(plan)) or {}).get(lang_key(language_code))
    if not isinstance(cell, dict):
        return DEFAULT_ROUTE
    provider = str(cell.get("provider") or "").strip().lower()
    if provider not in (SARVAM, ELEVENLABS):
        logger.warning(f"[TTS_ROUTING] unknown provider {provider!r} for {plan}/{language_code}; using default Sarvam")
        return DEFAULT_ROUTE
    model = str(cell.get("model") or "").strip() or (DEFAULT_MODEL if provider == SARVAM else "")
    return TTSRoute(
        provider=provider,
        model=model,
        voice=(str(cell["voice"]).strip() or None) if cell.get("voice") else None,
        speaker=(str(cell["speaker"]).strip().lower() or None) if cell.get("speaker") else None,
    )


def plan_has_routes(table: Dict[str, Dict[str, Dict[str, Any]]], plan: Optional[str]) -> bool:
    """True if any cell of this plan routes away from the default Sarvam voice."""
    return any(not resolve_route(table, plan, lang).is_default for lang in (table.get(normalize_plan(plan)) or {}))


ProviderFactory = Callable[[TTSRoute, str], Optional[Any]]


class RoutedTTSProvider:
    """TTSProvider that picks the voice per (plan, language) and falls back to Sarvam.

    `default` is the server's normal Sarvam provider (TTS_MODEL). `factory(route, lang)`
    builds the provider for any other cell, or returns None if the cell cannot work
    (e.g. no ElevenLabs key or voice id), in which case the default voice is used.
    """

    def __init__(
        self,
        plan: Optional[str],
        default: Any,
        factory: ProviderFactory,
        table: Optional[Dict[str, Dict[str, Dict[str, Any]]]] = None,
        first_audio_timeout_s: float = 2.5,
        session_id: Optional[str] = None,
    ):
        self.plan = normalize_plan(plan)
        self.default = default
        self.factory = factory
        self.table = table if table is not None else DEFAULT_ROUTING_TABLE
        self.first_audio_timeout_s = first_audio_timeout_s
        self.session_id = session_id
        self.fell_back = False  # once set, the rest of the call uses the default voice
        self._providers: Dict[str, Optional[Any]] = {}

    # Attributes the engine reads directly off the provider.
    @property
    def voice_id(self):
        return getattr(self.default, "voice_id", None)

    @property
    def default_speaker(self):
        return getattr(self.default, "default_speaker", "ishita")

    # ── routing ────────────────────────────────────────────────────────────
    def route_for(self, language_code: Optional[str]) -> TTSRoute:
        if self.fell_back:
            return DEFAULT_ROUTE
        return resolve_route(self.table, self.plan, language_code)

    def provider_for(self, language_code: Optional[str]):
        """(route, provider) actually used for this language."""
        route = self.route_for(language_code)
        if route.is_default:
            return DEFAULT_ROUTE, self.default
        cache_key = f"{route.key}|{lang_key(language_code)}"
        if cache_key not in self._providers:
            try:
                self._providers[cache_key] = self.factory(route, lang_key(language_code))
            except Exception as e:  # noqa: BLE001
                logger.error(f"[TTS_ROUTING] could not build {route} for {self.plan}/{language_code}: {e}")
                self._providers[cache_key] = None
            if self._providers[cache_key] is None:
                logger.warning(
                    f"[TTS_ROUTING] {self.plan}/{lang_key(language_code)} -> {route.provider} is not configured; "
                    f"using default Sarvam (session {self.session_id})"
                )
        provider = self._providers[cache_key]
        if provider is None:
            return DEFAULT_ROUTE, self.default
        return route, provider

    def provider_name(self, language_code: Optional[str]) -> str:
        route, _ = self.provider_for(language_code)
        return route.provider

    def _default_speaker(self, language_code: Optional[str]) -> str:
        return self.default.resolve_speaker(language_code)

    def resolve_speaker(self, language_code: Optional[str] = None, explicit_speaker: Optional[str] = None) -> str:
        route, provider = self.provider_for(language_code)
        if provider is self.default:
            return self.default.resolve_speaker(language_code, explicit_speaker)
        if isinstance(provider, ElevenLabsTTSProvider) or route.provider == ELEVENLABS:
            return EL_SPEAKER_PREFIX + provider.voice_for(language_code)
        return provider.resolve_speaker(language_code)

    def _mark_fell_back(self, route: TTSRoute, language_code: Optional[str], why: str) -> None:
        # A premium voice out of credits / with a bad key is an outage to alert on, even
        # though this call carries on in the default Sarvam voice.
        from app.core.provider_health import classify_provider_failure, report_provider_failure
        kind = classify_provider_failure(why)
        if kind and not self.fell_back:
            report_provider_failure(route.provider, "tts", kind, why, session_id=self.session_id)
        if not self.fell_back:
            logger.warning(
                f"[TTS_ROUTE_FALLBACK] session={self.session_id} plan={self.plan} lang={language_code} "
                f"route={route.provider}:{route.model} failed ({why}); default Sarvam voice for the rest of the call"
            )
        self.fell_back = True

    # ── lifecycle ──────────────────────────────────────────────────────────
    async def prewarm(self) -> bool:
        """Warm the default voice and every provider this call's plan can route to."""
        tasks = []
        warm = getattr(self.default, "prewarm", None)
        if warm:
            tasks.append(warm())
        seen = set()
        for lang in (self.table.get(self.plan) or {}):
            _, provider = self.provider_for(lang)
            if provider is self.default or id(provider) in seen:
                continue
            seen.add(id(provider))
            pw = getattr(provider, "prewarm", None)
            if pw:
                tasks.append(pw())
        if not tasks:
            return True
        results = await asyncio.gather(*tasks, return_exceptions=True)
        return all(r is True for r in results)

    async def close(self) -> None:
        closed = set()
        for provider in [self.default, *self._providers.values()]:
            if provider is None or id(provider) in closed:
                continue
            closed.add(id(provider))
            close = getattr(provider, "close", None)
            if close:
                try:
                    await close()
                except Exception:  # noqa: BLE001
                    pass

    # ── synthesis ──────────────────────────────────────────────────────────
    async def synthesize_text(self, text: str, language_code: str = "en-IN", speaker: Optional[str] = None, **kw) -> bytes:
        route, provider = self.provider_for(language_code)
        if provider is not self.default:
            try:
                pcm = await asyncio.wait_for(
                    provider.synthesize_text(text, language_code=language_code, speaker=self.resolve_speaker(language_code)),
                    timeout=max(self.first_audio_timeout_s * 4, 5.0),
                )
                if pcm:
                    return pcm
                self._mark_fell_back(route, language_code, "empty audio")
            except (TTSError, asyncio.TimeoutError, OSError) as e:
                self._mark_fell_back(route, language_code, f"{type(e).__name__}: {e}")
            speaker = None
        if speaker and speaker.startswith(EL_SPEAKER_PREFIX):
            speaker = None
        return await self.default.synthesize_text(
            text, language_code=language_code, speaker=speaker or self._default_speaker(language_code), **kw
        )

    async def stream_synthesize(
        self,
        text_stream: AsyncIterator[str],
        language_code: str = "en-IN",
        speaker: Optional[str] = None,
        cancellation_token: Optional[CancellationToken] = None,
    ) -> AsyncIterator[TTSAudioChunk]:
        route, provider = self.provider_for(language_code)
        if provider is self.default:
            if speaker and speaker.startswith(EL_SPEAKER_PREFIX):
                speaker = None
            async for c in self.default.stream_synthesize(
                text_stream, language_code=language_code,
                speaker=speaker or self._default_speaker(language_code), cancellation_token=cancellation_token,
            ):
                yield c
            return

        # Routed voice, sentence by sentence, so a failure only re-speaks one sentence.
        chunker = AudioChunker(sample_rate=16000, frame_duration_ms=20)
        route_speaker = self.resolve_speaker(language_code)
        async for sentence in sentences_from(text_stream, cancellation_token):
            if cancellation_token and cancellation_token.is_cancelled:
                return
            if not self.fell_back:
                spoken = False
                try:
                    async for pcm in self._route_pcm(provider, sentence, language_code, route_speaker, cancellation_token):
                        spoken = True
                        for f in chunker.feed(pcm):
                            yield TTSAudioChunk(frame=f, is_final=False)
                    if spoken:
                        continue
                    self._mark_fell_back(route, language_code, "no audio")
                except (TTSError, asyncio.TimeoutError, OSError) as e:
                    self._mark_fell_back(route, language_code, f"{type(e).__name__}: {e}")
                    if spoken:
                        continue  # cut mid-sentence; next sentences use Sarvam
            pcm = await self.default.synthesize_text(
                sentence, language_code=language_code, speaker=self._default_speaker(language_code)
            )
            for f in chunker.feed(pcm or b""):
                yield TTSAudioChunk(frame=f, is_final=False)
        final = chunker.flush()
        if final:
            yield TTSAudioChunk(frame=final, is_final=True)

    async def _route_pcm(self, provider, sentence, language_code, speaker, cancellation_token) -> AsyncIterator[bytes]:
        """PCM bytes for one sentence from the routed provider; first audio must arrive in time."""
        if isinstance(provider, ElevenLabsTTSProvider):
            source = provider.stream_text(sentence, language_code, speaker, cancellation_token)
        else:
            source = _frames_to_pcm(provider.stream_synthesize(
                _one(sentence), language_code=language_code, speaker=speaker, cancellation_token=cancellation_token,
            ))
        it = source.__aiter__()
        try:
            first = await asyncio.wait_for(it.__anext__(), timeout=self.first_audio_timeout_s)
        except StopAsyncIteration:
            return
        yield first
        async for pcm in it:
            yield pcm


async def _one(text: str) -> AsyncIterator[str]:
    yield text


async def _frames_to_pcm(chunks: AsyncIterator[TTSAudioChunk]) -> AsyncIterator[bytes]:
    async for c in chunks:
        if c is not None and c.frame is not None and c.frame.data:
            yield c.frame.data
