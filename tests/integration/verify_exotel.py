"""Offline Exotel provider and engine compatibility test. No provider requests."""
import json
from pathlib import Path
import subprocess
import sys

root = Path(__file__).resolve().parents[2] / "apps"
gateway = root / "telephony-gateway"
sys.path[:0] = [str(gateway), str(gateway / "backend")]
from backend.app.services.telephony.providers.exotel import ExotelTelephonyProvider
from backend.app.services.telephony.voice_engine_contract import build_session_start_payload
from backend.app.services.telephony.errors import GatewayError

def main():
    provider = ExotelTelephonyProvider()
    assert provider.provider_name == "exotel"
    call = {"CallSid": "offline-sample", "From": "+12025550100", "To": "+12025550101"}
    event = provider.normalize_inbound_call(call)
    assert event.call_id == call["CallSid"] and event.provider_name == "exotel"
    try:
        provider.normalize_inbound_call({})
    except GatewayError:
        pass
    else:
        raise AssertionError("Missing CallSid accepted")
    recording = "https://example.invalid/sample.wav"
    end = provider.normalize_call_event({**call, "Status":"completed", "RecordingUrl":recording})
    assert end.provider_metadata["recording_url"] == recording
    frame = build_session_start_payload("offline-session", call_id=event.call_id, agent_config={
        "custom_settings":{"agent_voice":{"provider":"sarvam","speaker":"kavitha","pace":1.0}}})
    data = frame.model_dump(mode="json", exclude_none=True)
    assert data["agent_voice"]["speaker"] == "kavitha"
    subprocess.run([sys.executable, "-B", "-c", """
import json,sys
from app.session.start_frame import validate_session_start
from app.tts.agent_voice import parse_agent_voice
payload=json.load(sys.stdin)
validate_session_start(payload)
assert parse_agent_voice(payload["agent_voice"]).speaker == "kavitha"
"""], input=json.dumps(data), text=True, cwd=root/"voice-engine", check=True)
    print("PASS Exotel inbound, missing ID rejection, recording metadata, Sarvam voice handoff")

if __name__ == "__main__":
    main()

