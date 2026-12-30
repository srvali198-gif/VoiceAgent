"""
Unit & Integration Tests for Callwise Public Investor Outbound AI Demo API
Strictly offline / mocked — never places real phone calls.
"""

import pytest
from fastapi.testclient import TestClient

from app.main import app
from app.core.config import settings
from app.api.v1.public_demo import (
    reset_demo_state_for_tests,
    generate_demo_challenge_token,
)

client = TestClient(app)


@pytest.fixture(autouse=True)
def _clean_demo_state():
    reset_demo_state_for_tests()
    yield
    reset_demo_state_for_tests()


def test_public_demo_config_defaults_to_disabled():
    resp = client.get("/api/v1/public/demo/config")
    assert resp.status_code == 200
    body = resp.json()
    assert body["success"] is True
    data = body["data"]
    assert data["enabled"] is False
    assert data["exotel_in_trial_mode"] is True
    assert "+91" in data["allowed_country_codes"]
    assert data["challenge_token"]


def test_public_demo_requires_explicit_consent_and_blocks_self_dialing():
    token = generate_demo_challenge_token()

    # 1. Missing consent -> 400
    r_no_consent = client.post(
        "/api/v1/public/demo/outbound-call",
        json={
            "phone_number": "9876543210",
            "country_code": "+91",
            "preferred_language": "en-IN",
            "consent_granted": False,
            "challenge_token": token,
        },
    )
    assert r_no_consent.status_code == 400
    assert "consent" in str(r_no_consent.json()).lower()

    # 2. Self-dialing Callwise's own Exophone DID -> 400
    r_self = client.post(
        "/api/v1/public/demo/outbound-call",
        json={
            "phone_number": "04041893649",
            "country_code": "+91",
            "preferred_language": "en-IN",
            "consent_granted": True,
            "challenge_token": token,
        },
    )
    assert r_self.status_code == 400

    # 3. Invalid phone number -> 400
    r_invalid = client.post(
        "/api/v1/public/demo/outbound-call",
        json={
            "phone_number": "1234567890",
            "country_code": "+91",
            "preferred_language": "en-IN",
            "consent_granted": True,
            "challenge_token": token,
        },
    )
    assert r_invalid.status_code == 400


def test_public_demo_returns_honest_demo_unavailable_when_disabled_by_default():
    token = generate_demo_challenge_token()
    resp = client.post(
        "/api/v1/public/demo/outbound-call",
        json={
            "phone_number": "9876543210",
            "country_code": "+91",
            "visitor_name": "Investor Test",
            "preferred_language": "te-IN",
            "consent_granted": True,
            "challenge_token": token,
            "idempotency_key": "idem_test_1",
        },
    )
    assert resp.status_code == 200
    data = resp.json()["data"]
    assert data["ui_state"] == "demo_unavailable"
    assert data["status"] == "disabled_by_policy"
    assert data["trial_restricted"] is True
    assert "9876543210" not in data["masked_phone"]
    assert "3210" in data["masked_phone"]


@pytest.mark.skip(reason=(
    "V1: public outbound demo is off (PUBLIC_DEMO_OUTBOUND_ENABLED=false) and the database CHECK on "
    "callbacks.callback_reason deliberately rejects 'investor_demo' as an extra outbound block. "
    "Re-enable this test when outbound goes live: add 'investor_demo' (and 'lead_followup') to "
    "callbacks_callback_reason_check in a migration, then remove this skip."
))
def test_public_demo_trial_allowlist_and_rate_limiting():
    token = generate_demo_challenge_token()
    admin_headers = {"X-Internal-Service-Key": settings.INTERNAL_SERVICE_KEY}

    # Enable demo in trial mode with one allowed test number (+919876501234)
    cfg_resp = client.patch(
        "/api/v1/public/demo/admin-config",
        headers=admin_headers,
        json={
            "public_demo_outbound_enabled": True,
            "demo_exotel_account_in_trial": True,
            "demo_trial_allowed_numbers": ["+919876501234"],
            "demo_per_ip_max_requests_per_hour": 4,
        },
    )
    assert cfg_resp.status_code == 200

    # 1. Unverified number in trial mode -> honest demo_unavailable (trial_allowlist_restricted)
    r_unverified = client.post(
        "/api/v1/public/demo/outbound-call",
        json={
            "phone_number": "9876599999",
            "country_code": "+91",
            "preferred_language": "en-IN",
            "consent_granted": True,
            "challenge_token": token,
        },
    )
    assert r_unverified.status_code == 200
    d_unv = r_unverified.json()["data"]
    assert d_unv["ui_state"] == "demo_unavailable"
    assert d_unv["status"] == "trial_allowlist_restricted"
    assert d_unv["trial_restricted"] is True

    # 2. Verified trial number -> initiates call and deduplicates via idempotency_key
    r_verified = client.post(
        "/api/v1/public/demo/outbound-call",
        json={
            "phone_number": "9876501234",
            "country_code": "+91",
            "visitor_name": "Aarav",
            "preferred_language": "tenglish",
            "consent_granted": True,
            "challenge_token": token,
            "idempotency_key": "double_click_guard_1",
        },
    )
    assert r_verified.status_code == 200
    d_ver = r_verified.json()["data"]
    req_id = d_ver["demo_request_id"]
    assert d_ver["masked_phone"].endswith("1234")

    # Duplicate click with same idempotency_key returns exact same demo_request_id
    r_dup = client.post(
        "/api/v1/public/demo/outbound-call",
        json={
            "phone_number": "9876501234",
            "country_code": "+91",
            "visitor_name": "Aarav",
            "preferred_language": "tenglish",
            "consent_granted": True,
            "challenge_token": token,
            "idempotency_key": "double_click_guard_1",
        },
    )
    assert r_dup.status_code == 200
    assert r_dup.json()["data"]["demo_request_id"] == req_id

    # New request to same number within cooldown window -> 429 Too Many Requests
    r_cooldown = client.post(
        "/api/v1/public/demo/outbound-call",
        json={
            "phone_number": "9876501234",
            "country_code": "+91",
            "preferred_language": "en-IN",
            "consent_granted": True,
            "challenge_token": token,
            "idempotency_key": "new_click_2",
        },
    )
    assert r_cooldown.status_code == 429

    # Poll status endpoint
    st_resp = client.get(f"/api/v1/public/demo/outbound-call/{req_id}/status")
    assert st_resp.status_code == 200
    assert st_resp.json()["data"]["demo_request_id"] == req_id

    # Check privacy-safe analytics
    an_resp = client.get("/api/v1/public/demo/analytics", headers=admin_headers)
    assert an_resp.status_code == 200
    an_data = an_resp.json()["data"]
    assert an_data["total_demo_requests"] >= 3
    assert an_data["trial_blocked_requests"] >= 1
    assert an_data["rate_limited_requests"] >= 1
    for item in an_data["recent_requests"]:
        assert "9876501234" not in item["masked_phone"]
        assert "9876599999" not in item["masked_phone"]
