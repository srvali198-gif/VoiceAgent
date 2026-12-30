"""STT_PROVIDER/TTS_PROVIDER/LLM_PROVIDER select the self-hosted models and nothing paid."""
import pytest

from app.api import websocket
from app.core import config
from app.llm.sarvam import SarvamLLMProvider
from app.session.state import SessionState
from app.stt.selfhosted import SelfHostedSTTProvider
from app.tts.selfhosted import SelfHostedTTSProvider


@pytest.fixture
def selfhosted_env(monkeypatch):
    for key, value in {"STT_PROVIDER": "faster_whisper", "TTS_PROVIDER": "selfhosted", "LLM_PROVIDER": "vllm",
                       "LLM_MODEL": "qwen", "LLM_BASE_URL": "http://gpu:8200/v1",
                       "SARVAM_API_KEY": "paid-key-present-1234", "ELEVENLABS_API_KEY": "paid-key-1234"}.items():
        monkeypatch.setenv(key, value)
    monkeypatch.setattr(config, "_settings_instance", None)


def test_selfhosted_providers_win_over_paid_keys_and_agent_voices(selfhosted_env):
    session = SessionState(session_id="s", call_id="c", organization_id="o", agent_id="a")
    session.agent_voice = {"provider": "sarvam", "speaker": "pooja"}
    engine = websocket.build_default_engine(session)
    assert isinstance(engine.stt_provider, SelfHostedSTTProvider)
    assert isinstance(engine.tts_provider, SelfHostedTTSProvider)
    assert isinstance(engine.llm_provider, SarvamLLMProvider)
    assert engine.llm_provider.base_url == "http://gpu:8200/v1"
    assert engine.llm_provider.api_key == "self-hosted"
