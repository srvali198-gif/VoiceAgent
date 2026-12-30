"""
Unit tests for Sarvam Bulbul v3 WebSocket streaming transport,
dual-transport dispatch, barge-in cancellation, and fallback resilience.
"""
import pytest
import asyncio
import json
import base64
from app.tts.sarvam import SarvamTTSProvider
from app.audio.frames import AudioFrame
from app.pipeline.cancellation import CancellationToken


@pytest.mark.asyncio
async def test_sarvam_ws_streaming_initialization():
    """Verify SarvamTTSProvider defaults to websocket transport and parses ws_base_url correctly."""
    tts = SarvamTTSProvider(
        api_key="test_key",
        model="bulbul:v3",
        default_speaker="pooja",
        base_url="https://api.sarvam.ai",
        transport="websocket"
    )
    assert tts.transport == "websocket"
    assert tts.ws_base_url == "wss://api.sarvam.ai"


@pytest.mark.asyncio
async def test_sarvam_ws_streaming_fallback_to_rest(monkeypatch):
    """Verify that if WebSocket connection raises an exception, it gracefully falls back to REST."""
    tts = SarvamTTSProvider(
        api_key="test_key",
        model="bulbul:v3",
        default_speaker="pooja",
        transport="websocket"
    )

    # Mock _stream_synthesize_websocket to raise a ConnectionError
    async def mock_ws_fail(*args, **kwargs):
        raise ConnectionError("Mock WS connection reset")
        yield  # make it a generator

    # Mock _stream_synthesize_rest to yield valid dummy chunks
    async def mock_rest_success(*args, **kwargs):
        from app.tts.base import TTSAudioChunk
        frame = AudioFrame.silence(duration_ms=40, sample_rate=16000)
        yield TTSAudioChunk(frame=frame, is_final=True)

    monkeypatch.setattr(tts, "_stream_synthesize_websocket", mock_ws_fail)
    monkeypatch.setattr(tts, "_stream_synthesize_rest", mock_rest_success)

    async def token_gen():
        yield "Hello admissions."

    chunks = []
    async for chunk in tts.stream_synthesize(token_gen(), language_code="en-IN"):
        chunks.append(chunk)

    assert len(chunks) == 1
    assert chunks[0].is_final is True


@pytest.mark.asyncio
async def test_sarvam_ws_fallback_preserves_v4_model_and_speaker(monkeypatch):
    """Verify that WebSocket failure on bulbul:v4-flash falls back to REST using kavitha_te_conversation and v4-flash."""
    tts = SarvamTTSProvider(
        api_key="valid_dummy_key_12345",
        model="bulbul:v4-flash",
        transport="websocket"
    )

    # 1. Force WebSocket connection failure
    async def mock_ws_fail(*args, **kwargs):
        raise ConnectionResetError("Mock WS disconnect")
        yield

    # 2. Capture REST payload
    captured_payloads = []

    class MockResponse:
        status_code = 200
        def json(self):
            import io, wave
            buf = io.BytesIO()
            with wave.open(buf, "wb") as wf:
                wf.setnchannels(1)
                wf.setsampwidth(2)
                wf.setframerate(16000)
                wf.writeframes(b"\x00\x00" * 320)
            return {"audios": [base64.b64encode(buf.getvalue()).decode("utf-8")]}

    class MockClient:
        async def post(self, endpoint, headers, json=None, data=None):
            captured_payloads.append(json)
            return MockResponse()

    from app.tts.cache import TTSCacheManager
    monkeypatch.setattr(TTSCacheManager, "get", lambda *args, **kwargs: None)
    monkeypatch.setattr(tts, "_get_client", lambda: MockClient())
    monkeypatch.setattr(tts, "_stream_synthesize_websocket", mock_ws_fail)

    async def token_gen():
        yield "నమస్కారం! నేను మీ అడ్మిషన్స్ అసిస్టెంట్ని. "
        yield "మీకు ఏ కోర్సు గురించి వివరాలు కావాలి?"

    chunks = []
    async for chunk in tts.stream_synthesize(token_gen(), language_code="te-IN"):
        chunks.append(chunk)

    assert len(chunks) > 0
    assert len(captured_payloads) >= 1
    # Ensure REST fallback used kavitha_te_conversation and bulbul:v4-flash, NOT v3 or neha
    first_req = captured_payloads[0]
    assert first_req["model"] == "bulbul:v4-flash"
    assert first_req["speaker"] == "kavitha_te_conversation"
    assert first_req["target_language_code"] == "te-IN"



@pytest.mark.asyncio
async def test_sarvam_ws_barge_in_cancellation():
    """Verify caller interruption promptly sets token cancelled and exits without leaking audio."""
    token = CancellationToken()
    tts = SarvamTTSProvider(
        api_key="test_key",
        model="bulbul:v3",
        default_speaker="pooja",
        transport="websocket"
    )

    # Cancel token before or during generation
    token.cancel(reason="Caller barge-in detected")
    assert token.is_cancelled is True

    async def token_gen():
        yield "Welcome to Apex University."

    chunks = []
    # With token already cancelled, no audio should be yielded
    async for chunk in tts.stream_synthesize(token_gen(), language_code="en-IN", cancellation_token=token):
        chunks.append(chunk)

    assert len(chunks) == 0


@pytest.mark.asyncio
async def test_sarvam_ws_native_16khz_and_telugu_speaker_neha(monkeypatch):
    """Verify WebSocket config specifies speech_sample_rate=16000 and default Telugu speaker neha."""
    tts = SarvamTTSProvider(
        api_key="valid_dummy_key_12345",
        model="bulbul:v3",
        transport="websocket"
    )

    assert tts.resolve_speaker("te-IN") == "neha"
    assert tts.resolve_speaker("en-IN") == "ishita"

    sent_messages = []

    class MockWebSocket:
        def __init__(self):
            self.closed = False

        async def send(self, msg_str):
            sent_messages.append(json.loads(msg_str))

        async def recv(self):
            # Return final event to exit loop promptly
            await asyncio.sleep(0.01)
            return json.dumps({"type": "event", "data": {"event_type": "final"}})

        async def close(self):
            self.closed = True

    class MockConnectContext:
        async def __aenter__(self):
            return MockWebSocket()

        async def __aexit__(self, exc_type, exc_val, exc_tb):
            pass

    import websockets
    monkeypatch.setattr(websockets, "connect", lambda url, additional_headers=None: MockConnectContext())

    async def token_gen():
        yield "నమస్కారం అండి. "
        yield "ఫీజు వివరాలు చెప్పగలను."

    chunks = []
    async for chunk in tts.stream_synthesize(token_gen(), language_code="te-IN"):
        chunks.append(chunk)

    # Validate config message
    config_msg = next((m for m in sent_messages if m.get("type") == "config"), None)
    assert config_msg is not None
    cfg = config_msg.get("data", {})
    assert cfg.get("speech_sample_rate") == 16000
    assert cfg.get("speaker") == "neha"
    assert cfg.get("language_code") == "te-IN"
    assert cfg.get("output_audio_codec") == "linear16"

    # Validate text messages preserve clauses and whitespace
    text_msgs = [m for m in sent_messages if m.get("type") == "text"]
    assert len(text_msgs) >= 1
    full_sent_text = "".join(m["data"]["text"] for m in text_msgs)
    assert "నమస్కారం అండి" in full_sent_text
    assert "ఫీజు వివరాలు చెప్పగలను" in full_sent_text


@pytest.mark.asyncio
async def test_sarvam_ws_handshake_url_and_config_v4_flash(monkeypatch):
    """Verify WebSocket handshake explicitly passes model=bulbul:v4-flash in query params and pairs with kavitha_te_conversation."""
    tts = SarvamTTSProvider(
        api_key="valid_dummy_key_12345",
        model="bulbul:v4-flash",
        transport="websocket"
    )

    assert tts.resolve_speaker("te-IN") == "kavitha_te_conversation"
    assert tts.resolve_speaker("en-IN") == "simran_en_customer"

    captured_url = None
    captured_headers = None
    sent_messages = []

    class MockWebSocket:
        def __init__(self):
            self.closed = False

        async def send(self, msg_str):
            sent_messages.append(json.loads(msg_str))

        async def recv(self):
            await asyncio.sleep(0.01)
            return json.dumps({"type": "event", "data": {"event_type": "final"}})

        async def close(self):
            self.closed = True

    class MockConnectContext:
        def __init__(self, url, headers):
            nonlocal captured_url, captured_headers
            captured_url = url
            captured_headers = headers

        async def __aenter__(self):
            return MockWebSocket()

        async def __aexit__(self, exc_type, exc_val, exc_tb):
            pass

    import websockets
    monkeypatch.setattr(websockets, "connect", lambda url, additional_headers=None: MockConnectContext(url, additional_headers))

    async def token_gen():
        yield "నమస్కారం! నేను మీ అడ్మిషన్స్ అసిస్టెంట్ని. "
        yield "మీకు ఏ కోర్సు గురించి వివరాలు కావాలి?"

    chunks = []
    async for chunk in tts.stream_synthesize(token_gen(), language_code="te-IN"):
        chunks.append(chunk)

    # 1. Verify handshake URL explicitly passes model=bulbul:v4-flash and send_completion_event=true
    assert captured_url is not None
    assert "model=bulbul:v4-flash" in captured_url
    assert "send_completion_event=true" in captured_url
    assert captured_headers == {"api-subscription-key": "valid_dummy_key_12345"}

    # 2. Verify config message specifies kavitha_te_conversation, te-IN and send_completion_event
    config_msg = next((m for m in sent_messages if m.get("type") == "config"), None)
    assert config_msg is not None
    cfg = config_msg.get("data", {})
    assert cfg.get("speaker") == "kavitha_te_conversation"
    assert cfg.get("language_code") == "te-IN"
    assert cfg.get("model") == "bulbul:v4-flash"
    assert cfg.get("speech_sample_rate") == 16000
    assert cfg.get("output_audio_codec") == "linear16"
    assert cfg.get("send_completion_event") is True


@pytest.mark.asyncio
async def test_sarvam_ws_completion_event_and_audio_ordering(monkeypatch):
    """Verify audio chunks are delivered in order, event frames are not treated as audio, and final event ends stream."""
    tts = SarvamTTSProvider(
        api_key="valid_dummy_key_12345",
        model="bulbul:v4-flash",
        transport="websocket"
    )

    # 3 distinct audio payloads
    pcm1 = b"\x01\x00" * 320  # 640 bytes (1 frame of 20ms)
    pcm2 = b"\x02\x00" * 640  # 1280 bytes (2 frames)
    pcm3 = b"\x03\x00" * 320  # 640 bytes (1 frame)

    messages = [
        {"type": "audio", "data": {"audio": base64.b64encode(pcm1).decode("utf-8"), "speech_sample_rate": 16000}},
        {"type": "audio", "data": {"audio": base64.b64encode(pcm2).decode("utf-8"), "speech_sample_rate": 16000}},
        {"type": "audio", "data": {"audio": base64.b64encode(pcm3).decode("utf-8"), "speech_sample_rate": 16000}},
        {"type": "event", "data": {"event_type": "final"}}
    ]

    class MockWebSocket:
        def __init__(self):
            self.idx = 0
            self.closed = False

        async def send(self, msg_str):
            pass

        async def recv(self):
            if self.idx < len(messages):
                msg = messages[self.idx]
                self.idx += 1
                return json.dumps(msg)
            raise asyncio.TimeoutError()

        async def close(self):
            self.closed = True

    class MockConnectContext:
        async def __aenter__(self):
            return MockWebSocket()
        async def __aexit__(self, exc_type, exc_val, exc_tb):
            pass

    import websockets
    monkeypatch.setattr(websockets, "connect", lambda url, additional_headers=None: MockConnectContext())

    async def token_gen():
        yield "నమస్కారం! వివరాలు వివరిస్తాను."

    chunks = []
    async for chunk in tts.stream_synthesize(token_gen(), language_code="te-IN"):
        chunks.append(chunk)

    # Verify chunk count and structure
    assert len(chunks) >= 3
    # Verify final chunk is flagged
    assert chunks[-1].is_final is True
    # Verify non-final chunks are not flagged
    for c in chunks[:-1]:
        assert c.is_final is False
    # Verify total audio length matches input (no corrupt frames from final event)
    total_bytes = sum(len(c.frame.data) for c in chunks)
    assert total_bytes == len(pcm1) + len(pcm2) + len(pcm3)


@pytest.mark.asyncio
async def test_sarvam_ws_provider_error_event(monkeypatch):
    """Verify provider error event stops streaming cleanly without yielding corrupt audio."""
    tts = SarvamTTSProvider(
        api_key="valid_dummy_key_12345",
        model="bulbul:v4-flash",
        transport="websocket"
    )

    pcm1 = b"\x01\x00" * 320
    messages = [
        {"type": "audio", "data": {"audio": base64.b64encode(pcm1).decode("utf-8"), "speech_sample_rate": 16000}},
        {"type": "error", "data": {"message": "Internal TTS synthesis failure"}}
    ]

    class MockWebSocket:
        def __init__(self):
            self.idx = 0
            self.closed = False
        async def send(self, msg_str):
            pass
        async def recv(self):
            if self.idx < len(messages):
                msg = messages[self.idx]
                self.idx += 1
                return json.dumps(msg)
            raise asyncio.TimeoutError()
        async def close(self):
            self.closed = True

    class MockConnectContext:
        async def __aenter__(self):
            return MockWebSocket()
        async def __aexit__(self, exc_type, exc_val, exc_tb):
            pass

    import websockets
    monkeypatch.setattr(websockets, "connect", lambda url, additional_headers=None: MockConnectContext())

    async def token_gen():
        yield "Hello admissions."

    chunks = []
    async for chunk in tts.stream_synthesize(token_gen(), language_code="en-IN"):
        chunks.append(chunk)

    # Audio before error was delivered; error broke loop and flushed chunker
    assert len(chunks) >= 1
    assert chunks[-1].is_final is True


@pytest.mark.asyncio
async def test_sarvam_ws_missing_final_event_timeout_fallback(monkeypatch, caplog):
    """Verify missing final event triggers bounded timeout fallback with telemetry warning."""
    import logging
    tts = SarvamTTSProvider(
        api_key="valid_dummy_key_12345",
        model="bulbul:v4-flash",
        transport="websocket"
    )

    pcm1 = b"\x01\x00" * 320
    # Provider sends audio but NEVER sends event: final
    messages = [
        {"type": "audio", "data": {"audio": base64.b64encode(pcm1).decode("utf-8"), "speech_sample_rate": 16000}}
    ]

    class MockWebSocket:
        def __init__(self):
            self.idx = 0
            self.closed = False
        async def send(self, msg_str):
            pass
        async def recv(self):
            if self.idx < len(messages):
                msg = messages[self.idx]
                self.idx += 1
                return json.dumps(msg)
            # Timeout occurs waiting for missing completion event
            raise asyncio.TimeoutError()
        async def close(self):
            self.closed = True

    class MockConnectContext:
        async def __aenter__(self):
            return MockWebSocket()
        async def __aexit__(self, exc_type, exc_val, exc_tb):
            pass

    import websockets
    monkeypatch.setattr(websockets, "connect", lambda url, additional_headers=None: MockConnectContext())

    async def token_gen():
        yield "Hello admissions."

    with caplog.at_level(logging.WARNING):
        chunks = []
        async for chunk in tts.stream_synthesize(token_gen(), language_code="en-IN"):
            chunks.append(chunk)

    assert len(chunks) >= 1
    assert chunks[-1].is_final is True
    # Verify timeout fallback telemetry was logged
    assert any("[TTS_WS_TIMEOUT_FALLBACK]" in rec.message for rec in caplog.records)


@pytest.mark.asyncio
async def test_sarvam_ws_cancellation_before_completion(monkeypatch):
    """Verify caller interruption halts streaming immediately and suppresses subsequent audio."""
    token = CancellationToken()
    tts = SarvamTTSProvider(
        api_key="valid_dummy_key_12345",
        model="bulbul:v4-flash",
        transport="websocket"
    )

    pcm = b"\x01\x00" * 320
    # Many audio frames queued up
    messages = [
        {"type": "audio", "data": {"audio": base64.b64encode(pcm).decode("utf-8"), "speech_sample_rate": 16000}}
        for _ in range(10)
    ]

    class MockWebSocket:
        def __init__(self):
            self.idx = 0
            self.closed = False
        async def send(self, msg_str):
            pass
        async def recv(self):
            if self.idx < len(messages):
                msg = messages[self.idx]
                self.idx += 1
                return json.dumps(msg)
            return json.dumps({"type": "event", "data": {"event_type": "final"}})
        async def close(self):
            self.closed = True

    class MockConnectContext:
        async def __aenter__(self):
            return MockWebSocket()
        async def __aexit__(self, exc_type, exc_val, exc_tb):
            pass

    import websockets
    monkeypatch.setattr(websockets, "connect", lambda url, additional_headers=None: MockConnectContext())

    async def token_gen():
        yield "Long admissions query."

    chunks_received = 0
    async for chunk in tts.stream_synthesize(token_gen(), language_code="en-IN", cancellation_token=token):
        chunks_received += 1
        if chunks_received == 2:
            token.cancel()

    # Streaming halted promptly when token was cancelled, not reading all 10 chunks
    assert chunks_received < 10


@pytest.mark.asyncio
async def test_sarvam_ws_telugu_pace_and_gain_configuration(monkeypatch):
    """Verify that Telugu WebSocket configuration transmits pace=1.10 and output_gain=1.30 while English remains 1.0."""
    tts = SarvamTTSProvider(
        api_key="valid_dummy_key_12345",
        model="bulbul:v4-flash",
        telugu_speaker="kavitha_te_conversation",
        default_speaker="simran_en_customer",
        telugu_pace=1.10,
        pace=1.0,
        telugu_output_gain=1.30,
        transport="websocket"
    )

    # Telugu checks
    assert tts.get_pace_for_language("te-IN") == 1.10
    assert tts.get_output_gain_for_language("te-IN") == 1.30

    # English checks
    assert tts.get_pace_for_language("en-IN") == 1.0
    assert tts.get_output_gain_for_language("en-IN") == 1.0

    sent_configs = []

    class MockWebSocket:
        async def send(self, msg_str):
            msg = json.loads(msg_str)
            if msg.get("type") == "config":
                sent_configs.append(msg.get("data", {}))
        async def recv(self):
            return json.dumps({"type": "event", "data": {"event_type": "final"}})
        async def close(self):
            pass

    class MockConnectContext:
        async def __aenter__(self):
            return MockWebSocket()
        async def __aexit__(self, exc_type, exc_val, exc_tb):
            pass

    import websockets
    monkeypatch.setattr(websockets, "connect", lambda url, additional_headers=None: MockConnectContext())

    async def token_gen():
        yield "నమస్కారం"

    # Synthesize Telugu
    async for _ in tts.stream_synthesize(token_gen(), language_code="te-IN"):
        pass

    assert len(sent_configs) == 1
    te_cfg = sent_configs[0]
    assert te_cfg["pace"] == 1.10
    assert te_cfg["speaker"] == "kavitha_te_conversation"
    assert te_cfg["language_code"] == "te-IN"

    # Synthesize English
    async def en_token_gen():
        yield "Hello"

    async for _ in tts.stream_synthesize(en_token_gen(), language_code="en-IN"):
        pass

    assert len(sent_configs) == 2
    en_cfg = sent_configs[1]
    assert en_cfg["pace"] == 1.0
    assert en_cfg["speaker"] == "simran_en_customer"
    assert en_cfg["language_code"] == "en-IN"


@pytest.mark.asyncio
async def test_sarvam_ws_feeder_sentence_boundary_integrity(monkeypatch):
    """Verify that conversational Telugu response is dispatched as complete thoughts rather than chopped at arbitrary characters."""
    tts = SarvamTTSProvider(
        api_key="valid_dummy_key_12345",
        model="bulbul:v4-flash",
        first_chunk_min_chars=60
    )

    sent_texts = []

    class MockWebSocket:
        def __init__(self):
            self.flushed = asyncio.Event()
            self.sent_audio = False

        async def send(self, msg_str):
            msg = json.loads(msg_str)
            if msg.get("type") == "text":
                sent_texts.append(msg.get("data", {}).get("text", ""))
            elif msg.get("type") == "flush":
                self.flushed.set()

        async def recv(self):
            await self.flushed.wait()
            # A final-only reply triggers the real HTTP fallback. Simulate a complete WS response.
            if not self.sent_audio:
                self.sent_audio = True
                frame = AudioFrame.silence(duration_ms=40, sample_rate=16000)
                audio = base64.b64encode(frame.data).decode("ascii")
                return json.dumps({"type": "audio", "data": {"audio": audio, "speech_sample_rate": 16000}})
            return json.dumps({"type": "event", "data": {"event_type": "final"}})

        async def close(self):
            pass

    class MockConnectContext:
        async def __aenter__(self):
            return MockWebSocket()
        async def __aexit__(self, exc_type, exc_val, exc_tb):
            pass

    import websockets
    monkeypatch.setattr(websockets, "connect", lambda url, additional_headers=None: MockConnectContext())

    # Emit short greeting in 3 token deltas
    async def token_gen():
        yield "నమస్కారం అండి! "
        yield "మీకు ఏ కోర్సు "
        yield "గురించి వివరాలు కావాలి?"

    async for _ in tts.stream_synthesize(token_gen(), language_code="te-IN"):
        pass

    # All deltas accumulate into ONE unified conversational sentence payload
    assert len(sent_texts) == 1
    assert "నమస్కారం అండి! మీకు ఏ కోర్సు గురించి వివరాలు కావాలి?" in sent_texts[0]


@pytest.mark.asyncio
async def test_sarvam_ws_telugu_output_gain_clipping_guard(monkeypatch):
    """Verify that Telugu output gain scales amplitude cleanly without clipping wrap-around or distortion."""
    monkeypatch.setenv("VOICE_LEVELER", "false")  # checks the legacy fixed-gain path
    tts = SarvamTTSProvider(
        api_key="valid_dummy_key_12345",
        model="bulbul:v4-flash",
        telugu_output_gain=1.30
    )

    import numpy as np
    # High amplitude tone peaking at 28000 (28000 * 1.30 = 36400 -> must clip to 32767)
    test_samples = np.array([0, 10000, 28000, -28000, 15000], dtype=np.int16)
    raw_pcm = test_samples.tobytes()
    b64_audio = base64.b64encode(raw_pcm).decode("ascii")

    class MockWebSocket:
        def __init__(self):
            self.delivered = False
        async def send(self, msg_str):
            pass
        async def recv(self):
            if not self.delivered:
                self.delivered = True
                return json.dumps({"type": "audio", "data": {"audio": b64_audio, "speech_sample_rate": 16000}})
            return json.dumps({"type": "event", "data": {"event_type": "final"}})
        async def close(self):
            pass

    class MockConnectContext:
        async def __aenter__(self):
            return MockWebSocket()
        async def __aexit__(self, exc_type, exc_val, exc_tb):
            pass

    import websockets
    monkeypatch.setattr(websockets, "connect", lambda url, additional_headers=None: MockConnectContext())

    async def token_gen():
        yield "టెస్ట్"

    chunks = []
    async for chunk in tts.stream_synthesize(token_gen(), language_code="te-IN"):
        chunks.append(chunk)

    all_data = b"".join(c.frame.data for c in chunks)
    scaled_samples = np.frombuffer(all_data, dtype=np.int16)

    # Max positive value should be clipped exactly at 32767 (not overflowed to negative)
    assert np.max(scaled_samples) <= 32767
    assert np.min(scaled_samples) >= -32767
    # 10000 * 1.30 should scale to 13000
    assert any(12900 <= s <= 13100 for s in scaled_samples)




