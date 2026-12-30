"""ElevenLabs voice chosen per agent: request shape, sentence streaming, backup voice, language fallback."""
import asyncio
import json

import httpx
import numpy as np
import pytest

from app.tts.elevenlabs import ElevenLabsTTSProvider


def _pcm(ms: int = 200) -> bytes:
    t = np.arange(int(16 * ms)) / 16000.0
    return (np.sin(2 * np.pi * 220 * t) * 8000).astype(np.int16).tobytes()


class Recorder:
    def __init__(self, status=200, fail_language=False):
        self.bodies, self.status, self.fail_language = [], status, fail_language

    def __call__(self, request: httpx.Request) -> httpx.Response:
        if request.method == "GET":
            return httpx.Response(200, json={"voice_id": "v"})
        body = json.loads(request.content)
        self.bodies.append(body)
        if self.fail_language and "language_code" in body:
            return httpx.Response(400, json={"detail": {"message": "Model does not support language_code"}})
        if self.status != 200:
            return httpx.Response(self.status, json={"detail": "nope"})
        return httpx.Response(200, content=_pcm())


class Backup:
    def __init__(self):
        self.texts = []

    async def synthesize_text(self, text, language_code="en-IN", **_):
        self.texts.append(text)
        return _pcm(100)


async def _words(*parts):
    for p in parts:
        await asyncio.sleep(0)
        yield p


def _provider(rec, **kw):
    cfg = {"voice_id": "voice123", "model_id": "eleven_v4_turbo",
           "voice_settings": {"stability": 0.27, "similarity_boost": 0.41, "bogus": 1},
           "audio_effects": {"background_noise_id": "cafe", "bogus": 2}}
    p = ElevenLabsTTSProvider.from_agent_settings("k", cfg, fallback=kw.get("fallback"))
    p._transport = httpx.MockTransport(rec)
    return p


def test_request_carries_agent_voice_settings_and_effects():
    rec = Recorder()
    p = _provider(rec)
    pcm = asyncio.run(p.synthesize_text("నమస్కారం అండి, మీకు ఏ సహాయం కావాలి?", language_code="te-IN"))
    assert len(pcm) > 0
    b = rec.bodies[0]
    assert b["model_id"] == "eleven_v4_turbo" and b["language_code"] == "te"
    assert b["voice_settings"] == {"stability": 0.27, "similarity_boost": 0.41}
    assert b["audio_effects"] == {"background_noise_id": "cafe"}


def test_reply_is_spoken_sentence_by_sentence_with_final_frame():
    rec = Recorder()
    p = _provider(rec)
    text = ["మా దగ్గర ఐదు కోర్సులు ఉన్నాయి అండి, అన్నీ ఆన్లైన్ లో ఉన్నాయి. ",
            "వీటిలో దేని గురించి చెప్పమంటారు అండి? ", "ఫీజు వివరాలు కూడా చెప్తాను అండి."]

    async def run():
        return [c async for c in p.stream_synthesize(_words(*text), language_code="te-IN")]

    chunks = asyncio.run(run())
    assert len(rec.bodies) >= 2  # more than one request: sentences go out as they are ready
    assert chunks and chunks[-1].is_final and not any(c.is_final for c in chunks[:-1])
    assert all(len(c.frame.data) == 640 for c in chunks)  # 20 ms frames at 16 kHz


def test_backup_voice_when_elevenlabs_is_down():
    rec, backup = Recorder(status=401), Backup()
    p = _provider(rec, fallback=backup)

    async def run():
        return [c async for c in p.stream_synthesize(_words("సరే అండి, ధన్యవాదాలు. మళ్ళీ కాల్ చేయండి."), language_code="te-IN")]

    chunks = asyncio.run(run())
    assert backup.texts and chunks and chunks[-1].is_final


def test_language_code_dropped_when_model_rejects_it():
    rec = Recorder(fail_language=True)
    p = _provider(rec)
    pcm = asyncio.run(p.synthesize_text("Hello, how can I help you today?", language_code="en-IN"))
    assert len(pcm) > 0
    assert "language_code" in rec.bodies[0] and "language_code" not in rec.bodies[-1]


def test_same_greeting_is_made_once():
    rec = Recorder()
    p = _provider(rec)
    ElevenLabsTTSProvider._made.clear()
    a = asyncio.run(p.synthesize_text("నమస్కారం అండి, స్వాగతం.", language_code="te-IN"))
    b = asyncio.run(p.synthesize_text("నమస్కారం అండి, స్వాగతం.", language_code="te-IN"))
    assert a == b and len(rec.bodies) == 1
    ElevenLabsTTSProvider._made.clear()


def test_slow_answer_is_asked_again_and_the_faster_one_plays():
    calls = []

    async def handler(request: httpx.Request) -> httpx.Response:
        if request.method == "GET":
            return httpx.Response(200, json={})
        calls.append(1)
        if len(calls) == 1:
            await asyncio.sleep(1.0)  # ElevenLabs having a slow moment
        return httpx.Response(200, content=_pcm())

    p = _provider(Recorder())
    p._transport = httpx.MockTransport(handler)
    p.hedge_after_s = 0.1
    ElevenLabsTTSProvider._made.clear()

    async def run():
        t0 = asyncio.get_running_loop().time()
        pcm = await p.synthesize_text("Okta కోర్సు ఫీజు రెండు లక్షలు అండి.", language_code="te-IN")
        return pcm, asyncio.get_running_loop().time() - t0

    pcm, took = asyncio.run(run())
    ElevenLabsTTSProvider._made.clear()
    assert len(pcm) > 0 and len(calls) == 2 and took < 0.6


def test_no_retry_storm_on_auth_error_without_backup():
    rec = Recorder(status=401)
    p = _provider(rec)
    with pytest.raises(Exception):
        asyncio.run(p.synthesize_text("Hello there, welcome.", language_code="en-IN"))
    assert len(rec.bodies) == 1
