from app.services.telephony.voice_engine_contract import build_session_start_payload

def test_scoped_pronunciation_config():
    custom={"pronunciations":[{"word":"24/7","en-IN":"twenty four seven","unknown":"ignore"}],"other":"ignore"}
    frame=build_session_start_payload("trial",agent_config={"custom_settings":custom})
    assert frame.speech_config=={"custom_settings":{"pronunciations":[{"word":"24/7","en-IN":"twenty four seven"}]}}
    assert "ignore" not in frame.model_dump_json()
