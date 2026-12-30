"""Unit tests for P0 middle-of-call latency optimizations."""
import asyncio
import json
from unittest.mock import AsyncMock, MagicMock, patch
import pytest

from app.pipeline.cancellation import CancellationToken
from app.pipeline.queues import PipelineQueueBundle
from app.pipeline.turn_manager import TurnManager
from app.session.state import SessionState
from app.stt.sarvam import SarvamSTTProvider
from app.tts.sarvam import SarvamTTSProvider


class FakeWS:
    def __init__(self, responses):
        self.sent = []
        self._responses = list(responses)
        self.closed = False
        self.close_code = None

    async def send(self, msg):
        self.sent.append(json.loads(msg))

    async def recv(self):
        if self._responses:
            return json.dumps(self._responses.pop(0))
        await asyncio.sleep(0.05)
        return json.dumps({"type": "event", "data": {"event_type": "final"}})

    async def close(self):
        self.closed = True
        self.close_code = 1000


@pytest.mark.asyncio
async def test_tts_ws_pool_reuses_warm_connection():
    import base64
    pcm_chunk = base64.b64encode(b"\x01\x00" * 160).decode("ascii")
    ws_mock = FakeWS([
        {"type": "audio", "data": {"audio": pcm_chunk, "sample_rate": 16000}},
        {"type": "event", "data": {"event_type": "final"}},
        {"type": "audio", "data": {"audio": pcm_chunk, "sample_rate": 16000}},
        {"type": "event", "data": {"event_type": "final"}},
    ])

    provider = SarvamTTSProvider(api_key="test-key-valid-1234", model="bulbul:v4-flash", transport="websocket")

    async def fake_connect(*args, **kwargs):
        return ws_mock

    with patch("websockets.connect", side_effect=fake_connect) as mock_conn:
        async def gen1():
            yield "Hello, this is the first turn response."

        chunks1 = [c async for c in provider.stream_synthesize(gen1(), language_code="en-IN")]
        assert len(chunks1) > 0
        assert mock_conn.call_count == 1
        assert len(provider._ws_pool) == 1

        async def gen2():
            yield "Second turn reuses the open socket."

        chunks2 = [c async for c in provider.stream_synthesize(gen2(), language_code="en-IN")]
        assert len(chunks2) > 0
        # Still 1 connect call -> zero handshake latency on Turn 2
        assert mock_conn.call_count == 1

        config_msgs = [m for m in ws_mock.sent if m.get("type") == "config"]
        assert len(config_msgs) == 1


@pytest.mark.asyncio
async def test_tts_ws_early_first_sentence_flush():
    import base64
    pcm_chunk = base64.b64encode(b"\x01\x00" * 160).decode("ascii")
    ws_mock = FakeWS([
        {"type": "audio", "data": {"audio": pcm_chunk, "sample_rate": 16000}},
        {"type": "event", "data": {"event_type": "final"}},
        {"type": "audio", "data": {"audio": pcm_chunk, "sample_rate": 16000}},
        {"type": "event", "data": {"event_type": "final"}},
    ])

    provider = SarvamTTSProvider(api_key="test-key-valid-1234", model="bulbul:v4-flash", transport="websocket")

    async def fake_connect(*args, **kwargs):
        return ws_mock

    with patch("websockets.connect", side_effect=fake_connect):
        async def slow_llm_gen():
            yield "We offer BTech Computer Science. "
            await asyncio.sleep(0.05)
            yield "The annual fee is one lakh fifty thousand."

        chunks = [c async for c in provider.stream_synthesize(slow_llm_gen(), language_code="en-IN")]
        assert len(chunks) > 0

    flush_indices = [i for i, m in enumerate(ws_mock.sent) if m.get("type") == "flush"]
    text_indices = [i for i, m in enumerate(ws_mock.sent) if m.get("type") == "text"]
    assert len(text_indices) >= 2
    assert len(flush_indices) >= 2
    # First flush occurred immediately after first sentence, before second sentence
    assert text_indices[0] < flush_indices[0] < text_indices[1] < flush_indices[1]


@pytest.mark.asyncio
async def test_stt_session_set_language_pins_ws_url():
    provider = SarvamSTTProvider(api_key="test-key-valid-1234", model="saaras:v3")
    sess = provider.create_streaming_session(language_code="auto")
    assert "language_code=auto" in sess._get_ws_url()

    sess._is_connected = True
    old_ws = MagicMock()
    old_ws.close = AsyncMock()
    sess._ws = old_ws
    with patch.object(sess, "_ensure_connected", new=AsyncMock(return_value=True)):
        await sess.set_language("te-IN")
        assert sess.language_code == "te-IN"
        assert "language_code=te-IN" in sess._get_ws_url()
        old_ws.close.assert_awaited_once()
    await sess.close()


def test_turn_manager_280ms_adaptive_and_structured_1200ms():
    session = SessionState(session_id="s1", organization_id="org1", agent_id="ag1")
    session.language_selection_complete = True
    queues = PipelineQueueBundle()
    tm = TurnManager(
        session=session,
        queues=queues,
        min_silence_duration_ms=280,
        normal_silence_ms=280,
        short_utterance_silence_ms=320,
        structured_input_silence_ms=1200,
    )
    tm._total_turn_speech_ms = 900.0
    assert tm.effective_silence_duration_ms == 280.0

    tm._total_turn_speech_ms = 350.0
    assert tm.effective_silence_duration_ms == 320.0

    session.structured_input_mode = "PHONE_NUMBER"
    assert tm.effective_silence_duration_ms == 1200.0


@pytest.mark.asyncio
async def test_concurrent_tts_ws_pool_isolation():
    """Verify two concurrent streams on the same provider never share an in-flight WebSocket."""
    import base64
    pcm_a = base64.b64encode(b"\x11\x00" * 160).decode("ascii")
    pcm_b = base64.b64encode(b"\x22\x00" * 160).decode("ascii")

    ws_a = FakeWS([
        {"type": "audio", "data": {"audio": pcm_a, "sample_rate": 16000}},
        {"type": "event", "data": {"event_type": "final"}},
    ])
    ws_b = FakeWS([
        {"type": "audio", "data": {"audio": pcm_b, "sample_rate": 16000}},
        {"type": "event", "data": {"event_type": "final"}},
    ])
    created_ws = [ws_a, ws_b]

    provider = SarvamTTSProvider(api_key="test-key-valid-1234", model="bulbul:v4-flash", transport="websocket")

    async def fake_connect(*args, **kwargs):
        return created_ws.pop(0)

    with patch("websockets.connect", side_effect=fake_connect) as mock_conn:
        async def gen_a():
            yield "Agent A response for caller one."
            await asyncio.sleep(0.05)

        async def gen_b():
            yield "Agent B response for caller two."
            await asyncio.sleep(0.05)

        res_a, res_b = await asyncio.gather(
            _collect_chunks(provider.stream_synthesize(gen_a(), language_code="en-IN")),
            _collect_chunks(provider.stream_synthesize(gen_b(), language_code="en-IN")),
        )

        # Two separate WebSockets were opened for concurrent streams (zero shared in-flight socket)
        assert mock_conn.call_count == 2
        assert any("Agent A" in m["data"]["text"] for m in ws_a.sent if m.get("type") == "text")
        assert not any("Agent B" in m["data"]["text"] for m in ws_a.sent if m.get("type") == "text")
        assert any("Agent B" in m["data"]["text"] for m in ws_b.sent if m.get("type") == "text")
        assert not any("Agent A" in m["data"]["text"] for m in ws_b.sent if m.get("type") == "text")
        assert len(res_a) > 0 and len(res_b) > 0
    await provider.close()


async def _collect_chunks(ait):
    return [c async for c in ait]


@pytest.mark.asyncio
async def test_concurrent_agent_sessions_isolated_speakers_and_pools():
    """Verify two concurrent agent sessions with different languages/voices have isolated pools and speakers."""
    import base64
    pcm_en = base64.b64encode(b"\x01\x00" * 160).decode("ascii")
    pcm_te = base64.b64encode(b"\x02\x00" * 160).decode("ascii")

    ws_en = FakeWS([
        {"type": "audio", "data": {"audio": pcm_en, "sample_rate": 16000}},
        {"type": "event", "data": {"event_type": "final"}},
    ])
    ws_te = FakeWS([
        {"type": "audio", "data": {"audio": pcm_te, "sample_rate": 16000}},
        {"type": "event", "data": {"event_type": "final"}},
    ])

    prov_a = SarvamTTSProvider(api_key="test-key-valid-1234", model="bulbul:v4-flash", default_speaker="ishita", transport="websocket")
    prov_b = SarvamTTSProvider(api_key="test-key-valid-1234", model="bulbul:v4-flash", telugu_speaker="kavitha_te_conversation", transport="websocket")

    async def fake_connect(url, **kwargs):
        return ws_en if len(ws_en.sent) == 0 else ws_te

    with patch("websockets.connect", side_effect=fake_connect):
        async def gen_en():
            yield "English agent response."

        async def gen_te():
            yield "తెలుగు ఏజెంట్ సమాధానం."

        await asyncio.gather(
            _collect_chunks(prov_a.stream_synthesize(gen_en(), language_code="en-IN")),
            _collect_chunks(prov_b.stream_synthesize(gen_te(), language_code="te-IN")),
        )

    cfg_a = [m["data"] for m in ws_en.sent if m.get("type") == "config"][0]
    cfg_b = [m["data"] for m in ws_te.sent if m.get("type") == "config"][0]
    assert cfg_a["speaker"] == "simran_en_customer"
    assert cfg_b["speaker"] == "kavitha_te_conversation"
    assert prov_a._ws_pool is not prov_b._ws_pool
    await prov_a.close()
    await prov_b.close()
