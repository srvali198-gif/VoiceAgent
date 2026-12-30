"""Local isolated staging smoke test for Voice Engine package.
Validates:
1. Application initialization with APP_ENV=staging
2. Safe GET /health without creating sessions
3. Registration of dual WebSocket routes (/ws/voice and /ws/audio)
4. WhatsApp client endpoint formatting and staging auth headers
5. Contract event serializers (transcript.final, call.summary, lead.extracted)
"""
import asyncio
import os
import sys

# Ensure current working directory is on sys.path
sys.path.insert(0, os.path.abspath("."))

# Set staging environment flags before module loading
os.environ["APP_ENV"] = "staging"
os.environ["ENVIRONMENT"] = "staging"
os.environ["DEBUG"] = "false"
os.environ["INTERNAL_SERVICE_KEY"] = "staging_mock_key_test_12345"
os.environ["WHATSAPP_INTENT_ENDPOINT"] = "http://edu-voice-backend-staging:8000/api/v1/organizations/{organization_id}/calls/{call_id}/whatsapp-intents"

from fastapi.testclient import TestClient
from app.main import app
from app.core.config import get_settings
from app.whatsapp.client import BackendWhatsAppClient
from app.session.contract import (
    format_transcript_final_payload,
    format_call_summary_payload,
    format_lead_extracted_payload,
)


def run_staging_smoke_test():
    print("=== 1. Checking Staging Settings ===")
    settings = get_settings()
    assert settings.app_env == "staging", f"Expected app_env=staging, got {settings.app_env}"
    assert settings.effective_internal_service_key == "staging_mock_key_test_12345"
    assert "edu-voice-backend-staging" in settings.whatsapp_endpoint_template
    print("[PASS] Staging settings verified.")

    print("\n=== 2. Checking Application Health Endpoint ===")
    client = TestClient(app)
    response = client.get("/health")
    assert response.status_code == 200, f"Expected 200, got {response.status_code}"
    data = response.json()
    assert data["status"] == "healthy"
    assert data["active_sessions"] == 0
    print(f"[PASS] Healthcheck passed: {data}")

    print("\n=== 3. Checking Dual WebSocket Route Registration ===")
    routes = []
    for r in app.routes:
        if hasattr(r, "path") and r.path:
            routes.append(r.path)
        if hasattr(r, "original_router"):
            for sub_r in r.original_router.routes:
                if hasattr(sub_r, "path") and sub_r.path:
                    routes.append(sub_r.path)
    assert "/ws/voice" in routes, "Route /ws/voice missing!"
    assert "/ws/audio" in routes, "Route /ws/audio missing!"
    print("[PASS] Both /ws/voice and /ws/audio routes registered.")

    print("\n=== 4. Checking WhatsApp Client Staging Configuration ===")
    wa_client = BackendWhatsAppClient(
        endpoint_template=settings.whatsapp_endpoint_template,
        service_key=settings.effective_internal_service_key,
    )
    url = wa_client.build_url("00000000-0000-0000-0000-000000000001", "stg_call_test_123")
    assert url == "http://edu-voice-backend-staging:8000/api/v1/organizations/00000000-0000-0000-0000-000000000001/calls/stg_call_test_123/whatsapp-intents"
    assert wa_client.service_key == "staging_mock_key_test_12345"
    print(f"[PASS] WhatsApp URL: {url}")
    print(f"[PASS] WhatsApp Auth Header: X-Internal-Service-Key configured.")

    print("\n=== 5. Checking Contract Event Serializers ===")
    # Transcript event
    tf = format_transcript_final_payload(
        session_id="exotel_stg_sess_001",
        call_id="stg_call_test_123",
        turn_id="turn_001",
        turn_index=1,
        generation_id=None,
        text="Hello I am calling for admissions",
        speaker="caller",
    )
    assert tf["event"] == "transcript.final"
    assert tf["turn_index"] == 1
    assert tf["text"] == "Hello I am calling for admissions"
    assert tf["data"]["transcript"] == "Hello I am calling for admissions"
    assert tf["data"]["text"] == "Hello I am calling for admissions"
    assert tf["speaker"] == "caller"

    # Call summary event
    cs = format_call_summary_payload(
        session_id="exotel_stg_sess_001",
        call_id="stg_call_test_123",
        organization_id="00000000-0000-0000-0000-000000000001",
        agent_id="00000000-0000-0000-0000-000000000002",
        summary={
            "summary": "Caller enquired about BTech admissions.",
            "sentiment": "positive",
            "intent": "admissions",
            "resolution_status": "resolved",
            "key_topics": ["admissions", "btech"],
            "action_items": ["send_brochure"],
        },
    )
    assert cs["event"] == "call.summary"
    assert isinstance(cs["summary"], dict)
    assert cs["summary_text"] == "Caller enquired about BTech admissions."

    # Lead extracted event
    ld = format_lead_extracted_payload(
        session_id="exotel_stg_sess_001",
        call_id="stg_call_test_123",
        organization_id="00000000-0000-0000-0000-000000000001",
        agent_id="00000000-0000-0000-0000-000000000002",
        lead={
            "full_name": "Staging Tester",
            "phone_number": "+919876543210",
            "interested_course": "BTech Computer Science",
            "qualification": "Intermediate",
            "preferred_batch": "Morning",
        },
    )
    assert ld["event"] == "lead.extracted"
    assert ld["lead"]["full_name"] == "Staging Tester"
    assert ld["lead"]["phone_number"] == "+919876543210"

    print("[PASS] Contract event formatting verified.")
    print("\n>>> ALL STAGING SMOKE TESTS PASSED SUCCESSFULLY! <<<")


if __name__ == "__main__":
    run_staging_smoke_test()
