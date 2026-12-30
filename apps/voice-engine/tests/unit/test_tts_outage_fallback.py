"""Regression: real call 15 Nov 2026. Sarvam returned 'bulbul:v4-flash model is currently unavailable' (503)
on the TTS WebSocket; the reply text had already been consumed, REST got an empty stream, the caller heard silence."""
import pytest

from app.tts.sarvam import SarvamTTSProvider
from app.tts.base import TTSAudioChunk
from app.audio.frames import AudioFrame
from app.pipeline.cancellation import CancellationToken

REPLY = ["మా దగ్గర JEE ", "మరియు NEET ", "రిపీటర్ బ్యాచ్‌లు ఉన్నాయండి."]


async def _text():
    for d in REPLY:
        yield d


def _provider():
    return SarvamTTSProvider(api_key="sk_live_test_key_1234567890", model="bulbul:v4-flash",
                             default_speaker="ishita", telugu_speaker="kavitha_te_conversation", transport="websocket")


def _chunk():
    return TTSAudioChunk(frame=AudioFrame.silence(duration_ms=20, sample_rate=16000), is_final=True)


@pytest.mark.asyncio
async def test_ws_outage_speaks_full_reply_with_fallback_model(monkeypatch):
    seen = {}

    async def ws_fails_after_reading(self, text_stream, language_code, speaker=None, cancellation_token=None):
        async for _ in text_stream:   # consumes part of the reply, then the provider errors out
            break
        return
        yield  # pragma: no cover  (makes this an async generator)

    async def rest(self, text_stream, language_code, speaker=None, cancellation_token=None):
        text = "".join([t async for t in text_stream])
        seen.setdefault("attempts", []).append(self.model)
        if self.model == "bulbul:v4-flash":
            return  # primary model is down: REST also returns no audio (503)
        seen["model"], seen["speaker"] = self.model, speaker
        seen["text"] = text
        seen["voice"] = self.resolve_speaker(language_code, speaker)
        yield _chunk()

    monkeypatch.setattr(SarvamTTSProvider, "_stream_synthesize_websocket", ws_fails_after_reading)
    monkeypatch.setattr(SarvamTTSProvider, "_stream_synthesize_rest", rest)

    p = _provider()
    out = [c async for c in p.stream_synthesize(_text(), language_code="te-IN")]
    assert len(out) == 1
    assert seen["attempts"] == ["bulbul:v4-flash", "bulbul:v3"]   # same model first, then fallback
    assert seen["model"] == "bulbul:v3"
    assert seen["text"] == "".join(REPLY).strip()
    assert seen["voice"] == "neha"            # v3-compatible Telugu voice, not the v4-only name
    assert p.model == "bulbul:v4-flash"       # primary provider untouched


@pytest.mark.asyncio
async def test_no_fallback_when_ws_produces_audio(monkeypatch):
    calls = {"rest": 0}

    async def ws_ok(self, text_stream, language_code, speaker=None, cancellation_token=None):
        async for _ in text_stream:
            pass
        yield _chunk()

    async def rest(self, *a, **k):
        calls["rest"] += 1
        yield _chunk()

    monkeypatch.setattr(SarvamTTSProvider, "_stream_synthesize_websocket", ws_ok)
    monkeypatch.setattr(SarvamTTSProvider, "_stream_synthesize_rest", rest)
    out = [c async for c in _provider().stream_synthesize(_text(), language_code="en-IN")]
    assert len(out) == 1 and calls["rest"] == 0


@pytest.mark.asyncio
async def test_no_fallback_after_caller_interruption(monkeypatch):
    calls = {"rest": 0}
    token = CancellationToken()

    async def ws_cancelled(self, text_stream, language_code, speaker=None, cancellation_token=None):
        token.cancel("barge-in")
        return
        yield  # pragma: no cover

    async def rest(self, *a, **k):
        calls["rest"] += 1
        yield _chunk()

    monkeypatch.setattr(SarvamTTSProvider, "_stream_synthesize_websocket", ws_cancelled)
    monkeypatch.setattr(SarvamTTSProvider, "_stream_synthesize_rest", rest)
    out = [c async for c in _provider().stream_synthesize(_text(), language_code="te-IN", cancellation_token=token)]
    assert out == [] and calls["rest"] == 0
