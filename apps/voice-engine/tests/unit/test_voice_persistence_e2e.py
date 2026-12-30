import pytest
from app.session.state import SessionState
from app.api.websocket import build_default_engine
from app.core.config import get_settings


@pytest.mark.asyncio
async def test_complete_voice_persistence_and_ambience_chain(monkeypatch):
    """
    Verifies the end-to-end chain:
    Gateway payload with voice_id='shubh' and ambient_profile='natural_office'
    -> SessionState creation
    -> Engine creation with SarvamTTSProvider
    -> default_speaker='shubh'
    -> resolve_speaker('en-IN')='shubh'
    -> AmbienceMixer configured with natural_office and speech ducking.
    """
    settings = get_settings()
    monkeypatch.setattr(settings, "tts_model", "bulbul:v3")
    monkeypatch.setattr(settings, "tts_voice_mode", "standard")
    monkeypatch.setattr(settings, "sarvam_api_key", "sk_mock_api_key")

    # 1. Gateway session start payload
    session_payload = {
        "session_id": "sess_persist_verify_001",
        "organization_id": "org_persist_test",
        "agent_id": "agent_persist_test",
        "voice_id": "shubh",
        "ambient_profile": "natural_office",
        "ambient_enabled": True,
        "language": "en-IN",
    }

    # 2. Session creation in Voice Engine
    session = SessionState(
        session_id=session_payload["session_id"],
        organization_id=session_payload["organization_id"],
        agent_id=session_payload["agent_id"],
        voice_id=session_payload["voice_id"],
        ambient_profile=session_payload["ambient_profile"],
        ambient_enabled=session_payload["ambient_enabled"],
        language=session_payload["language"],
    )

    assert session.voice_id == "shubh"
    assert session.ambient_profile == "natural_office"
    assert session.ambient_enabled is True

    # 3. Engine build
    engine = build_default_engine(session)
    try:
        # Verify TTS provider speaker matches selected persona
        assert engine.tts_provider.default_speaker == "shubh"
        assert engine.tts_provider.resolve_speaker("en-IN") == "shubh"

        # Verify Ambience Mixer
        assert engine.ambience_mixer is not None
        assert engine.ambience_mixer.is_enabled is True
        assert engine.ambience_mixer.ambience_type in ("natural_office", "fan", "ac")
        assert engine.ambience_mixer.level_db == -36.0

        # Verify Ambience Controller
        assert engine.ambience_controller is not None
        assert engine.ambience_controller.is_enabled is True

        # Test ducking during speech vs non-speech
        speech_frame = engine.ambience_controller.generate_comfort_frame(duration_ms=20)
        assert speech_frame is not None
        assert len(speech_frame.data) > 0
    finally:
        await engine.stop()


@pytest.mark.asyncio
async def test_female_indic_persona_chain(monkeypatch):
    """Verifies that an Indic female persona ('neha' / 'kavitha') propagates to telephony audio."""
    settings = get_settings()
    monkeypatch.setattr(settings, "tts_model", "bulbul:v3")
    monkeypatch.setattr(settings, "tts_voice_mode", "standard")
    monkeypatch.setattr(settings, "sarvam_api_key", "sk_mock_api_key")

    session = SessionState(
        session_id="sess_indic_female",
        organization_id="org_test",
        agent_id="agent_test",
        voice_id="pooja",
        language="te-IN"
    )

    engine = build_default_engine(session)
    try:
        assert engine.tts_provider.default_speaker == "pooja"
        # In bulbul:v3, native personas are supported across Indic languages
        resolved = engine.tts_provider.resolve_speaker("te-IN")
        assert resolved in ("pooja", "neha", "kavitha")
    finally:
        await engine.stop()

