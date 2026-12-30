"""
Edu-Voice-Ai — Outbound Campaign & Eligibility Unit Tests
"""

from uuid import uuid4

import pytest
from app.services.campaign_eligibility import normalize_indian_phone


def test_normalize_indian_phone():
    """Tests normalization of various Indian phone number inputs into standard E.164."""
    assert normalize_indian_phone("04045209857") == "+914045209857"
    assert normalize_indian_phone("+914045209857") == "+914045209857"
    assert normalize_indian_phone("914045209857") == "+914045209857"
    assert normalize_indian_phone("4045209857") == "+914045209857"
    assert normalize_indian_phone("invalid-number") == ""
    assert normalize_indian_phone("") == ""


@pytest.mark.asyncio
async def test_outbound_events_unauthorized(client):
    """Verifies that internal outbound events endpoint rejects missing/invalid service key with 401."""
    response = await client.post(
        "/api/v1/internal/telephony/outbound-events",
        json={
            "event_id": str(uuid4()),
            "event_type": "outbound.attempt.accepted",
            "call_id": str(uuid4()),
            "attempt_id": str(uuid4()),
            "organization_id": str(uuid4()),
            "status": "accepted",
            "timestamp": "2026-10-10T12:00:00Z",
        },
    )
    assert response.status_code == 401


# ==============================================================================
# Outbound Protection Configuration Tests (V1 Gate & Configuration Invariants)
# ==============================================================================

@pytest.mark.asyncio
async def test_v1_campaign_eligibility_unconditionally_ineligible():
    """V1 Gate Test: In V1, recipients are unconditionally marked ineligible regardless of flags."""
    from unittest.mock import AsyncMock, patch

    from app.core.config import settings
    from app.services.campaign_eligibility import check_recipient_eligibility

    session_mock = AsyncMock()
    with patch.object(settings, "VERSION", "1.0.0"), \
         patch.object(settings, "ENABLE_OUTBOUND_CAMPAIGNS", True), \
         patch.object(settings, "TELEPHONY_ENABLE_OUTBOUND_CALLS", True), \
         patch.object(settings, "OUTBOUND_KILL_SWITCH", False), \
         patch.object(settings, "TELEPHONY_OUTBOUND_KILL_SWITCH", False):

        eligible, reason = await check_recipient_eligibility(
            session=session_mock,
            organization_id=uuid4(),
            phone_number="+914045209857",
        )
        assert eligible is False
        assert reason == "OUTBOUND_CALLS_DISABLED_IN_V1"


@pytest.mark.asyncio
async def test_outbound_config_flag_disabled_blocks_outbound():
    """Config Test 1: In V2+, when ENABLE_OUTBOUND_CAMPAIGNS=False, outbound is blocked by feature flag."""
    from unittest.mock import AsyncMock, patch

    from app.core.config import settings
    from app.services.campaign_eligibility import check_recipient_eligibility

    session_mock = AsyncMock()
    with patch.object(settings, "VERSION", "2.0.0"), \
         patch.object(settings, "ENABLE_OUTBOUND_CAMPAIGNS", False), \
         patch.object(settings, "TELEPHONY_ENABLE_OUTBOUND_CALLS", False), \
         patch.object(settings, "OUTBOUND_KILL_SWITCH", False):
        eligible, reason = await check_recipient_eligibility(
            session=session_mock,
            organization_id=uuid4(),
            phone_number="+914045209857",
        )
        assert eligible is False
        assert reason == "OUTBOUND_DISABLED_BY_FEATURE_FLAG"


@pytest.mark.asyncio
async def test_outbound_config_flag_disabled_kill_switch_active_blocks_outbound():
    """Config Test 2: In V2+, when ENABLE_OUTBOUND_CAMPAIGNS=False and OUTBOUND_KILL_SWITCH=True, flag fails fast."""
    from unittest.mock import AsyncMock, patch

    from app.core.config import settings
    from app.services.campaign_eligibility import check_recipient_eligibility

    session_mock = AsyncMock()
    with patch.object(settings, "VERSION", "2.0.0"), \
         patch.object(settings, "ENABLE_OUTBOUND_CAMPAIGNS", False), \
         patch.object(settings, "TELEPHONY_ENABLE_OUTBOUND_CALLS", False), \
         patch.object(settings, "OUTBOUND_KILL_SWITCH", True):
        eligible, reason = await check_recipient_eligibility(
            session=session_mock,
            organization_id=uuid4(),
            phone_number="+914045209857",
        )
        assert eligible is False
        assert reason == "OUTBOUND_DISABLED_BY_FEATURE_FLAG"


@pytest.mark.asyncio
async def test_outbound_config_kill_switch_active_blocks_outbound():
    """Config Test 3: In V2+, when ENABLE_OUTBOUND_CAMPAIGNS=True and OUTBOUND_KILL_SWITCH=True, kill switch blocks."""
    from unittest.mock import AsyncMock, patch

    from app.core.config import settings
    from app.services.campaign_eligibility import check_recipient_eligibility

    session_mock = AsyncMock()
    with patch.object(settings, "VERSION", "2.0.0"), \
         patch.object(settings, "ENABLE_OUTBOUND_CAMPAIGNS", True), \
         patch.object(settings, "OUTBOUND_KILL_SWITCH", True):
        eligible, reason = await check_recipient_eligibility(
            session=session_mock,
            organization_id=uuid4(),
            phone_number="+914045209857",
        )
        assert eligible is False
        assert reason == "GLOBAL_KILL_SWITCH_ACTIVE"


@pytest.mark.asyncio
async def test_outbound_protection_inbound_isolation(client):
    """Config Test 4: Inbound telephony endpoints operate independently of outbound configuration flags."""
    from unittest.mock import patch

    from app.core.config import settings

    with patch.object(settings, "ENABLE_OUTBOUND_CAMPAIGNS", False), patch.object(settings, "OUTBOUND_KILL_SWITCH", True):
        resp = await client.post(
            "/api/v1/internal/telephony/resolve-did",
            json={"phone_number": "+914045903091"},
        )
        assert resp.status_code == 401
        assert "UNAUTHORIZED_INTERNAL_SERVICE" in resp.text


# ==============================================================================
# Phase 3 Outbound Lifecycle, Monotonic State, Retry & Usage Metering Tests
# ==============================================================================


def test_outbound_events_monotonic_guard_and_usage_metering():
    """Verifies /internal/telephony/outbound-events updates Call/Recipient, meters UsageRecord on completed,
    and ignores out-of-order regressions after completion."""
    from datetime import datetime, timezone
    from unittest.mock import AsyncMock, MagicMock
    from fastapi.testclient import TestClient
    from app.core.config import settings
    from app.db.models.call import Call
    from app.db.models.campaign import Campaign, CampaignRecipient, OutboundAttempt
    from app.db.models.usage import UsageRecord
    from app.db.session import get_db
    from app.main import app

    org_id = uuid4()
    camp_id = uuid4()
    rec_id = uuid4()
    call_id = uuid4()
    att_id = uuid4()

    attempt = OutboundAttempt(
        id=att_id,
        call_id=call_id,
        campaign_id=camp_id,
        recipient_id=rec_id,
        organization_id=org_id,
        attempt_number=1,
        idempotency_key=f"{camp_id}:{rec_id}:1",
        status="accepted",
    )
    call_rec = Call(
        id=call_id,
        organization_id=org_id,
        caller_number="+914041893634",
        receiver_number="+919876543210",
        direction="outbound",
        status="initiated",
    )
    recipient = CampaignRecipient(
        id=rec_id,
        campaign_id=camp_id,
        organization_id=org_id,
        phone_number="+919876543210",
        status="dispatched",
        retry_count=0,
        max_retries=2,
    )
    campaign = Campaign(
        id=camp_id,
        organization_id=org_id,
        agent_id=uuid4(),
        name="Admissions Fall Drive",
        caller_id="+914041893634",
        status="running",
        completed_recipients=0,
        failed_recipients=0,
    )

    added_objs = []
    mock_db = AsyncMock()

    async def _exec(stmt):
        s = str(stmt).lower()
        res = MagicMock()
        if "from outbound_attempts" in s:
            res.scalar_one_or_none.return_value = attempt
        elif "from calls" in s:
            res.scalar_one_or_none.return_value = call_rec
        elif "from campaign_recipients" in s:
            res.scalar_one_or_none.return_value = recipient
        elif "from campaigns" in s:
            res.scalar_one_or_none.return_value = campaign
        else:
            res.scalar_one_or_none.return_value = None
        return res

    mock_db.execute = AsyncMock(side_effect=_exec)
    mock_db.add = MagicMock(side_effect=lambda o: added_objs.append(o))

    app.dependency_overrides[get_db] = lambda: mock_db
    try:
        with TestClient(app) as client:
            # 1. Completed event with 120s duration -> meters 2.0 voice_minutes
            res1 = client.post(
                "/api/v1/internal/telephony/outbound-events",
                headers={"X-Internal-Service-Key": settings.INTERNAL_SERVICE_KEY},
                json={
                    "event_id": str(uuid4()),
                    "event_type": "outbound.call.completed",
                    "call_id": str(call_id),
                    "attempt_id": str(att_id),
                    "organization_id": str(org_id),
                    "provider_call_id": "exotel_out_sid_100",
                    "status": "completed",
                    "timestamp": datetime.now(timezone.utc).isoformat(),
                    "duration_ms": 120000,
                },
            )
            assert res1.status_code == 200
            assert attempt.status == "completed"
            assert call_rec.status == "completed"
            assert call_rec.duration_seconds == 120
            assert recipient.status == "completed"
            assert campaign.completed_recipients == 1
            assert any(isinstance(o, UsageRecord) and o.metric_type == "voice_minutes" for o in added_objs)

            # 2. Out-of-order ringing event arriving after completed -> ignored by monotonic guard
            res2 = client.post(
                "/api/v1/internal/telephony/outbound-events",
                headers={"X-Internal-Service-Key": settings.INTERNAL_SERVICE_KEY},
                json={
                    "event_id": str(uuid4()),
                    "event_type": "outbound.call.ringing",
                    "call_id": str(call_id),
                    "attempt_id": str(att_id),
                    "organization_id": str(org_id),
                    "status": "ringing",
                    "timestamp": datetime.now(timezone.utc).isoformat(),
                },
            )
            assert res2.status_code == 200
            assert res2.json()["data"]["processed"] is False
            assert attempt.status == "completed"
    finally:
        app.dependency_overrides.clear()
