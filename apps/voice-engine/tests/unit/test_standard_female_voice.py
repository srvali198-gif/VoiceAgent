"""
Unit tests validating standard female Sarvam Bulbul v3 voice configuration,
strict disabling of voice cloning in standard mode, placeholder key rejection,
and error handling.
"""
import pytest
import asyncio
from unittest.mock import AsyncMock, MagicMock, patch

from app.core.config import Settings
from app.core.errors import SarvamAuthError, TTSError
from app.tts.sarvam import SarvamTTSProvider
from app.session.state import SessionState, TurnStateEnum, GreetingStateEnum
from app.pipeline.engine import SpeechToSpeechEngine
from app.pipeline.cancellation import CancellationToken
from app.api.websocket import build_default_engine
from app.audio.frames import AudioFrame


def test_standard_female_voice_config_defaults():
    """Verify settings defaults specify standard voice mode and female speakers.

    Uses _env_file=None to bypass .env overrides and test pure code-level defaults.
    Production deployments may override TTS_SPEAKER via .env (e.g. to 'pooja'),
    which is expected. This test validates the Field(default=...) value in the class.
    """
    settings = Settings(_env_file=None)
    assert settings.tts_voice_mode == "standard"
    assert settings.is_standard_voice_mode is True
    assert settings.tts_speaker == "ishita"
    assert settings.tts_telugu_speaker == "neha"
    assert settings.tts_model == "bulbul:v3"
    assert settings.voice_id is None

    # Language resolution tests
    assert settings.get_speaker_for_language("en-IN") == "ishita"
    assert settings.get_speaker_for_language("en") == "ishita"
    assert settings.get_speaker_for_language("te-IN") == "neha"
    assert settings.get_speaker_for_language("telugu") == "neha"
    assert settings.get_speaker_for_language(None) == "ishita"

    # Explicit override test
    settings_custom = Settings(_env_file=None, TTS_TELUGU_SPEAKER="priya")
    assert settings_custom.get_speaker_for_language("te-IN") == "priya"


def test_placeholder_key_detection():
    """Verify known placeholder keys and invalid keys are detected by config."""
    settings_placeholder = Settings(SARVAM_API_KEY="your_sarvam_api_key_here")
    assert settings_placeholder.has_valid_sarvam_key is False

    settings_template = Settings(SARVAM_API_KEY="<YOUR_SARVAM_API_KEY>")
    assert settings_template.has_valid_sarvam_key is False

    settings_empty = Settings(SARVAM_API_KEY="")
    assert settings_empty.has_valid_sarvam_key is False

    settings_valid = Settings(SARVAM_API_KEY="valid_real_key_1234567890")
    assert settings_valid.has_valid_sarvam_key is True


def test_tts_provider_standard_mode_disables_cloned_voice():
    """Verify SarvamTTSProvider forces voice_id=None and resolves female speakers in standard mode."""
    tts = SarvamTTSProvider(
        api_key="valid_test_api_key_12345",
        model="bulbul:v3",
        default_speaker="ishita",
        telugu_speaker="priya",
        voice_id="expired_cloned_voice_id_xyz",
        voice_mode="standard"
    )
    # Even though a cloned voice_id was passed, standard mode strictly clears it
    assert tts.voice_id is None
    assert tts.voice_mode == "standard"
    assert tts.resolve_speaker("en-IN") == "ishita"
    assert tts.resolve_speaker("te-IN") == "priya"
    assert tts.resolve_speaker() == "ishita"


@pytest.mark.asyncio
async def test_placeholder_key_raises_sarvam_auth_error_on_synthesize():
    """Verify placeholder or absent key immediately raises SarvamAuthError without network call."""
    tts = SarvamTTSProvider(
        api_key="your_sarvam_api_key_here",
        voice_mode="standard"
    )
    with pytest.raises(SarvamAuthError) as exc_info:
        await tts.synthesize_text("Hello admissions", language_code="en-IN")
    assert "SARVAM_AUTH_FAILED" in str(exc_info.value)

    # Absent key
    tts_no_key = SarvamTTSProvider(api_key=None, voice_mode="standard", allow_simulation=False)
    with pytest.raises(SarvamAuthError) as exc_info:
        await tts_no_key.synthesize_text("Hello admissions", language_code="en-IN")
    assert "SARVAM_AUTH_FAILED" in str(exc_info.value)


@pytest.mark.asyncio
async def test_rest_synthesis_standard_payload_structure(monkeypatch):
    """Verify REST synthesis sends standard Bulbul payload with ishita/priya and NO voice_id."""
    tts = SarvamTTSProvider(
        api_key="valid_dummy_key_12345",
        model="bulbul:v3",
        default_speaker="ishita",
        telugu_speaker="priya",
        voice_mode="standard"
    )

    captured_requests = []

    class MockResponse:
        status_code = 200
        def json(self):
            # Return 0.1s dummy WAV (16000Hz PCM)
            import io, wave
            buf = io.BytesIO()
            with wave.open(buf, "wb") as wf:
                wf.setnchannels(1)
                wf.setsampwidth(2)
                wf.setframerate(16000)
                wf.writeframes(b"\x00\x00" * 1600)
            import base64
            return {"audios": [base64.b64encode(buf.getvalue()).decode("utf-8")]}

    class MockClient:
        async def post(self, endpoint, headers, json=None, data=None):
            captured_requests.append({
                "endpoint": endpoint,
                "headers": headers,
                "json": json,
                "data": data
            })
            return MockResponse()

    from app.tts.cache import TTSCacheManager
    monkeypatch.setattr(TTSCacheManager, "get", lambda *args, **kwargs: None)
    monkeypatch.setattr(tts, "_get_client", lambda: MockClient())

    # 1. English synthesis
    await tts.synthesize_text("Welcome to Apex University.", language_code="en-IN")
    assert len(captured_requests) == 1
    req_en = captured_requests[0]
    assert req_en["endpoint"].endswith("/text-to-speech")
    assert "/voices/clone" not in req_en["endpoint"]
    assert req_en["json"]["speaker"] == "ishita"
    assert req_en["json"]["target_language_code"] == "en-IN"
    assert req_en["json"]["model"] == "bulbul:v3"
    assert "voice_id" not in req_en["json"]
    assert req_en["data"] is None

    # 2. Telugu synthesis
    await tts.synthesize_text("Apex కాలేజీ ఫీజు ఎంత?", language_code="te-IN")
    assert len(captured_requests) == 2
    req_te = captured_requests[1]
    assert req_te["endpoint"].endswith("/text-to-speech")
    assert req_te["json"]["speaker"] == "priya"
    assert req_te["json"]["target_language_code"] == "te-IN"
    assert "voice_id" not in req_te["json"]


@pytest.mark.asyncio
async def test_websocket_streaming_standard_config(monkeypatch):
    """Verify WebSocket streaming sends speaker=ishita/priya and does NOT send voice_id."""
    tts = SarvamTTSProvider(
        api_key="valid_dummy_key_12345",
        model="bulbul:v3",
        default_speaker="ishita",
        telugu_speaker="priya",
        voice_mode="standard",
        transport="websocket"
    )

    sent_messages = []

    class MockWebSocket:
        closed = False
        async def send(self, data):
            import json
            sent_messages.append(json.loads(data))
        async def recv(self):
            import json
            # Yield final event to end loop cleanly
            return json.dumps({"type": "event", "data": {"event_type": "final"}})
        async def close(self):
            self.closed = True

    class MockConnectContext:
        async def __aenter__(self):
            return MockWebSocket()
        async def __aexit__(self, *args):
            pass

    import websockets
    monkeypatch.setattr(websockets, "connect", lambda *args, **kwargs: MockConnectContext())

    async def sample_text_stream():
        yield "Welcome to Apex University admissions."

    chunks = []
    async for chunk in tts._stream_synthesize_websocket(sample_text_stream(), language_code="en-IN"):
        chunks.append(chunk)

    assert len(sent_messages) >= 1
    cfg_msg = sent_messages[0]
    assert cfg_msg["type"] == "config"
    assert cfg_msg["data"]["speaker"] == "ishita"
    assert cfg_msg["data"]["language_code"] == "en-IN"
    assert "voice_id" not in cfg_msg["data"]


@pytest.mark.asyncio
async def test_build_default_engine_enforces_standard_mode():
    """Verify build_default_engine ignores payload/tenant voice_id in standard mode."""
    session = SessionState(session_id="test_sess_001", organization_id="org_test", agent_id="agent_test")
    session.voice_id = "cloned_tenant_voice_abc"
    session.speech_config = {"voice_id": "cloned_speech_cfg_voice"}

    with patch("app.api.websocket.get_settings") as mock_get_settings:
        mock_settings = Settings(
            TTS_PROVIDER="sarvam",
            TTS_VOICE_MODE="standard",
            TTS_SPEAKER="ishita",
            TTS_TELUGU_SPEAKER="priya",
            TTS_MODEL="bulbul:v3",
            SARVAM_API_KEY="valid_test_key_12345"
        )
        mock_get_settings.return_value = mock_settings

        engine = build_default_engine(session)
        assert isinstance(engine.tts_provider, SarvamTTSProvider)
        assert engine.tts_provider.voice_id is None
        assert engine.tts_provider.voice_mode == "standard"
        assert engine.tts_provider.default_speaker == "ishita"
        assert engine.tts_provider.telugu_speaker == "priya"


@pytest.mark.asyncio
async def test_greeting_and_follow_up_uses_standard_voice(monkeypatch, tmp_path):
    monkeypatch.setattr("app.pipeline.engine._GREETING_DISK_DIR", str(tmp_path))
    from app.pipeline.engine import _GREETING_AUDIO_CACHE
    _GREETING_AUDIO_CACHE.clear()
    session = SessionState(session_id="test_sess_flow_01", organization_id="org_test", agent_id="agent_test")
    tts_mock = MagicMock(spec=SarvamTTSProvider)
    tts_mock.voice_id = None
    tts_mock.voice_mode = "standard"
    tts_mock.default_speaker = "ishita"
    tts_mock.telugu_speaker = "priya"
    tts_mock.resolve_speaker = lambda lang=None, explicit=None: "priya" if lang and "te" in lang else "ishita"

    # Mock synthesize_text returning 2 seconds of audio (64000 bytes)
    dummy_audio = AudioFrame.silence(duration_ms=2000, sample_rate=16000).data
    tts_mock.synthesize_text = AsyncMock(return_value=dummy_audio)

    engine = SpeechToSpeechEngine(
        session=session,
        vad_provider=MagicMock(),
        stt_provider=MagicMock(),
        llm_provider=MagicMock(),
        tts_provider=tts_mock,
        conversation_manager=MagicMock()
    )

    # 1. Play greeting
    await engine._send_initial_language_prompt()
    assert session.greeting_state == GreetingStateEnum.COMPLETED
    assert session.conversation_state == "WAITING_FOR_LANGUAGE"
    assert session.user_has_floor is True

    # Check that greeting used ishita
    tts_mock.synthesize_text.assert_called()
    first_call_args = tts_mock.synthesize_text.call_args[1]
    assert first_call_args.get("language_code") == "en-IN"
    assert first_call_args.get("speaker") == "ishita"


@pytest.mark.asyncio
async def test_auth_error_recovers_to_listening_without_stuck_processing():
    """Verify an auth error during TTS turn does not leave session permanently stuck in PROCESSING."""
    session = SessionState(session_id="test_sess_auth_err", organization_id="org_test", agent_id="agent_test")
    tts_mock = MagicMock(spec=SarvamTTSProvider)
    tts_mock.voice_id = None
    tts_mock.voice_mode = "standard"
    tts_mock.default_speaker = "ishita"
    tts_mock.resolve_speaker = lambda lang=None, explicit=None: "ishita"

    # Mock stream_synthesize raising SarvamAuthError
    async def mock_stream_auth_fail(*args, **kwargs):
        raise SarvamAuthError("SARVAM_AUTH_FAILED: Invalid credentials")
        yield

    tts_mock.stream_synthesize = mock_stream_auth_fail

    engine = SpeechToSpeechEngine(
        session=session,
        vad_provider=MagicMock(),
        stt_provider=MagicMock(),
        llm_provider=MagicMock(),
        tts_provider=tts_mock,
        conversation_manager=MagicMock()
    )

    # Start turn and set state to PROCESSING
    turn = session.start_new_turn(reason="Caller speech turn")
    turn.state = TurnStateEnum.PROCESSING
    turn.raw_transcript = "What is the fee?"

    # Enqueue a TTS item
    token = CancellationToken()
    await engine.queues.tts_in_queue.put({
        "delta": "The fee is one lakh rupees.",
        "turn_id": turn.turn_id,
        "generation_id": turn.generation_id,
        "token": token
    })
    await engine.queues.tts_in_queue.put("__EOF__")

    # Start _tts_worker as a background task, wait briefly, then stop engine
    tts_task = asyncio.create_task(engine._tts_worker())
    await asyncio.sleep(0.15)
    await engine.stop()
    tts_task.cancel()
    try:
        await tts_task
    except asyncio.CancelledError:
        pass

    # The session must NOT be left stuck in bot speaking or synthesizing
    assert session.is_synthesizing is False
    assert session.is_bot_speaking is False
    assert session.user_has_floor is True
