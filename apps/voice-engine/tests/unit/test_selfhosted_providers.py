"""Self-hosted STT/TTS clients against an in-process fake model server."""
import json

import httpx
import pytest

from app.core.errors import STTError, TTSError
from app.pipeline.cancellation import CancellationToken
from app.stt.selfhosted import SelfHostedSTTProvider
from app.tts.selfhosted import SelfHostedTTSProvider

pytestmark = pytest.mark.asyncio


def _fake(provider, handler):
    provider._client = httpx.AsyncClient(transport=httpx.MockTransport(handler))
    return provider


async def _text(*parts):
    for part in parts:
        yield part


async def test_session_buffers_then_transcribes_in_the_locked_language():
    seen = {}

    def handler(request):
        seen.update(url=str(request.url), body=request.content)
        return httpx.Response(200, json={"text": " hello ", "language_code": "te-IN", "confidence": 0.9})

    stt = _fake(SelfHostedSTTProvider("http://m"), handler)
    session = stt.create_streaming_session(language_code="te-IN", keyterms=["Callwise"])
    await session.push_audio(b"\x01\x00" * 160)
    await session.push_audio(b"\x02\x00" * 160)
    result = await session.finalize(language_code="auto")
    assert result.text == "hello" and result.language_code == "te-IN"
    assert len(seen["body"]) == 640
    assert "hotwords=Callwise" in seen["url"]
    assert "language=" not in seen["url"]  # "auto" means detect


async def test_reset_drops_buffered_audio_and_server_errors_surface():
    stt = _fake(SelfHostedSTTProvider("http://m"), lambda r: httpx.Response(500))
    session = stt.create_streaming_session()
    await session.push_audio(b"\x01\x00" * 160)
    await session.reset()
    assert (await session.finalize()).text == ""
    with pytest.raises(STTError):
        await stt.transcribe_audio(b"\x01\x00" * 160)


async def test_tts_emits_20ms_frames_and_sends_plan_per_sentence():
    calls = []

    def handler(request):
        calls.append(json.loads(request.content))
        return httpx.Response(200, content=b"\x00\x01" * 500)

    tts = _fake(SelfHostedTTSProvider("http://m", plan="premium"), handler)
    chunks = [c async for c in tts.stream_synthesize(_text("One. ", "Two."), language_code="en-IN")]
    assert [c["plan"] for c in calls] == ["premium", "premium"]
    assert all(len(c.frame.data) == 640 for c in chunks[:-1])
    assert chunks[-1].is_final


async def test_barge_in_stops_synthesis():
    tts = _fake(SelfHostedTTSProvider("http://m"), lambda r: httpx.Response(200, content=b"\x00\x01" * 4000))
    token = CancellationToken()
    received = 0
    async for _ in tts.stream_synthesize(_text("One. Two."), cancellation_token=token):
        received += 1
        token.cancel()
    assert received == 1


async def test_first_clause_is_sent_before_the_sentence_ends():
    calls = []

    def handler(request):
        calls.append(json.loads(request.content))
        return httpx.Response(200, content=b"\x00\x01" * 500)

    tts = _fake(SelfHostedTTSProvider("http://m"), handler)
    text = _text("Yes, the total fee ", "is 45,000 rupees, ", "payable in two parts. ", "Anything else?")
    async for _ in tts.stream_synthesize(text):
        pass
    assert [c["text"] for c in calls][0].startswith("Yes, the total fee is")  # not "Yes,"
    assert len(calls) == 3  # first clause, rest of that sentence, next sentence
    assert [c["trim_start"] for c in calls] == [True, False, False]


async def test_tts_server_error_reaches_the_caller():
    tts = _fake(SelfHostedTTSProvider("http://m"), lambda r: httpx.Response(500))
    with pytest.raises(TTSError):
        async for _ in tts.stream_synthesize(_text("Hello there.")):
            pass
