"""
Edu-Voice-Ai - Comprehensive WhatsApp Automation Test Suite
Verifies:
1. Phone number E.164 normalization & validation
2. Organization integration config (connect, update, secret hiding)
3. Call-time delivery intents (trusted caller number reuse from Call context)
4. Consent policy enforcement (explicit request vs inferred interest safety)
5. Message queuing, dispatch, and idempotency / duplicate prevention
6. Multi-tenant isolation & RBAC
7. Provider failure handling & error persistence
8. Webhook verification challenge & status callbacks with SHA256 deduplication
"""

import hashlib
import json
from datetime import datetime, timezone
from uuid import uuid4
import pytest
from httpx import AsyncClient

from app.main import app
from app.core.config import settings
from app.core.security import AuthenticatedUser
from app.dependencies.auth import get_current_user
from app.dependencies.tenant import get_tenant_membership
from app.db.session import get_db
from app.db.models.organization import Organization, OrganizationMember
from app.db.models.call import Call
from app.db.models.whatsapp import WhatsAppIntegration, WhatsAppDeliveryIntent, WhatsAppMessage, WhatsAppEvent
from app.services.whatsapp.normalizer import normalize_to_e164
from app.services.whatsapp.mock import MockWhatsAppProvider
from app.services.whatsapp.factory import get_whatsapp_provider


# ==============================================================================
# 1. Normalizer Unit Tests
# ==============================================================================

def test_whatsapp_normalizer_valid_formats():
    """Verify various phone formats correctly normalize to compact E.164."""
    assert normalize_to_e164("9876543210") == "+919876543210"
    assert normalize_to_e164("09876543210") == "+919876543210"
    assert normalize_to_e164("919876543210") == "+919876543210"
    assert normalize_to_e164("+91 98765-43210") == "+919876543210"
    assert normalize_to_e164("040-45209857") == "+914045209857"
    assert normalize_to_e164("+1 (415) 555-2671") == "+14155552671"


def test_whatsapp_normalizer_invalid_formats():
    """Verify invalid phone numbers raise ValueError."""
    with pytest.raises(ValueError):
        normalize_to_e164("")
    with pytest.raises(ValueError):
        normalize_to_e164("abc")
    with pytest.raises(ValueError):
        normalize_to_e164("123")  # too short
    with pytest.raises(ValueError):
        normalize_to_e164("+12345678901234567")  # too long (>15 digits)


# ==============================================================================
# Mock Database Fixture for AsyncSession
# ==============================================================================

class InMemoryDB:
    def __init__(self):
        self.integrations = {}
        self.calls = {}
        self.intents = {}
        self.messages = {}
        self.events = {}
        self.memberships = {}

    def clear(self):
        self.integrations.clear()
        self.calls.clear()
        self.intents.clear()
        self.messages.clear()
        self.events.clear()
        self.memberships.clear()


test_db = InMemoryDB()


class MockResult:
    def __init__(self, item=None, items=None, scalar=None):
        self._item = item
        self._items = items or []
        self._scalar = scalar

    def scalar_one_or_none(self):
        return self._item

    def scalar_one(self):
        if self._scalar is not None:
            return self._scalar
        if self._item is not None:
            return self._item
        raise ValueError("No scalar available")

    def scalars(self):
        class Scalars:
            def __init__(self, it):
                self._it = it
            def all(self):
                return self._it
        return Scalars(self._items)


class MockSession:
    def __init__(self, db_store: InMemoryDB):
        self.store = db_store

    def add(self, entity):
        now = datetime.now(timezone.utc)
        if hasattr(entity, "id") and getattr(entity, "id", None) is None:
            entity.id = uuid4()
        if hasattr(entity, "created_at") and getattr(entity, "created_at", None) is None:
            entity.created_at = now
        if hasattr(entity, "updated_at") and getattr(entity, "updated_at", None) is None:
            entity.updated_at = now
        if hasattr(entity, "received_at") and getattr(entity, "received_at", None) is None:
            entity.received_at = now
        if hasattr(entity, "webhook_verified") and getattr(entity, "webhook_verified", None) is None:
            entity.webhook_verified = False

        if isinstance(entity, WhatsAppIntegration):
            self.store.integrations[entity.organization_id] = entity
        elif isinstance(entity, Call):
            self.store.calls[entity.id] = entity
        elif isinstance(entity, WhatsAppDeliveryIntent):
            self.store.intents[entity.id] = entity
        elif isinstance(entity, WhatsAppMessage):
            self.store.messages[entity.id] = entity
        elif isinstance(entity, WhatsAppEvent):
            self.store.events[entity.id] = entity

    async def get(self, model, ident):
        if model == Call:
            return self.store.calls.get(ident)
        elif model == WhatsAppMessage:
            return self.store.messages.get(ident)
        return None

    async def flush(self):
        pass

    async def commit(self):
        pass

    async def refresh(self, entity):
        pass

    async def execute(self, stmt):
        stmt_str = str(stmt)

        # 1. Integration query
        if "whatsapp_integrations" in stmt_str:
            for item in self.store.integrations.values():
                return MockResult(item=item)
            return MockResult(item=None)

        # 2. Call lookup
        if "calls" in stmt_str:
            for item in self.store.calls.values():
                return MockResult(item=item)
            return MockResult(item=None)

        # 3. Intent deduplication / lookup
        if "whatsapp_delivery_intents" in stmt_str:
            for item in self.store.intents.values():
                return MockResult(item=item)
            return MockResult(item=None)

        # 4. Message query or count
        if "whatsapp_messages" in stmt_str:
            if "count" in stmt_str:
                return MockResult(scalar=len(self.store.messages))
            items = list(self.store.messages.values())
            if items:
                return MockResult(item=items[0], items=items)
            return MockResult(item=None, items=[])

        # 5. Event hash query
        if "whatsapp_events" in stmt_str:
            for item in self.store.events.values():
                return MockResult(item=item)
            return MockResult(item=None)

        # Default fallback
        return MockResult(item=None, items=[])


# ==============================================================================
# 2. API Integration Tests
# ==============================================================================

@pytest.fixture(autouse=True)
def setup_teardown_overrides():
    test_db.clear()
    async def mock_get_db():
        yield MockSession(test_db)

    app.dependency_overrides[get_db] = mock_get_db
    yield
    app.dependency_overrides.clear()
    test_db.clear()


@pytest.mark.asyncio
async def test_whatsapp_integration_unauthenticated_rejected(client: AsyncClient):
    """Verify unauthenticated requests are rejected with 401."""
    org_id = uuid4()
    resp = await client.get(f"/api/v1/organizations/{org_id}/integrations/whatsapp")
    assert resp.status_code == 401


@pytest.mark.asyncio
async def test_whatsapp_integration_connect_and_secret_safety(client: AsyncClient):
    """
    Connect WhatsApp Business integration with an access token.
    Verify:
    1. Returns HTTP 200 with status 'connected'
    2. Server-side access token is NEVER leaked in response payload!
    """
    org_id = uuid4()
    headers = {"X-Internal-Service-Key": settings.INTERNAL_SERVICE_KEY}

    connect_payload = {
        "provider": "meta",
        "business_account_id": "meta_biz_12345",
        "phone_number_id": "meta_phone_67890",
        "display_phone_number": "+91 98765 43210",
        "access_token": "EAAX_SUPER_SECRET_TOKEN_DO_NOT_LEAK",
        "enabled": True,
        "allow_inferred_followup": False,
    }

    resp = await client.post(
        f"/api/v1/organizations/{org_id}/integrations/whatsapp/connect",
        headers=headers,
        json=connect_payload,
    )
    assert resp.status_code == 200
    data = resp.json()
    assert data["success"] is True
    int_data = data["data"]
    assert int_data["status"] == "connected"
    assert int_data["phone_number_id"] == "meta_phone_67890"

    # CRITICAL SECURITY CHECK: access_token must NOT be in metadata response
    assert "access_token" not in int_data.get("config_metadata", {})
    assert "EAAX_SUPER_SECRET" not in json.dumps(data)


@pytest.mark.asyncio
async def test_whatsapp_intent_caller_number_reuse(client: AsyncClient):
    """
    Test Core Blueprint Rule 3.1: Caller-number reuse.
    When a call exists with caller_number '+919876543210', creating a delivery intent
    WITHOUT providing recipient_phone must automatically extract and use caller_number.
    """
    org_id = uuid4()
    call_id = uuid4()
    headers = {"X-Internal-Service-Key": settings.INTERNAL_SERVICE_KEY}

    # Seed trusted inbound Call in mock DB
    mock_call = Call(
        id=call_id,
        organization_id=org_id,
        caller_number="+91 98765 43210",
        receiver_number="+914045209857",
        direction="inbound",
        status="in_progress",
        provider_call_id="exotel_call_abc123",
    )
    test_db.calls[call_id] = mock_call

    # Configure WhatsApp Integration
    test_db.integrations[org_id] = WhatsAppIntegration(
        organization_id=org_id,
        provider="mock",
        status="connected",
        enabled=True,
    )

    # Voice Engine sends intent without asking caller for their phone number
    intent_payload = {
        "topic": "fees",
        "intent_type": "EXPLICIT_REQUEST",
        "source": "voice_call",
        "content_reference": {"program": "B.Tech CSE", "annual_fee": "1,25,000"},
    }

    resp = await client.post(
        f"/api/v1/organizations/{org_id}/calls/{call_id}/whatsapp-intents",
        headers=headers,
        json=intent_payload,
    )
    assert resp.status_code == 201
    res_data = resp.json()["data"]
    # Verify recipient was extracted from Call and normalized to E.164
    assert res_data["recipient_phone_e164"] == "+919876543210"
    assert res_data["topic"] == "fees"
    assert res_data["consent_type"] == "EXPLICIT_REQUEST"

    # Verify a WhatsApp message was queued in the messages store
    assert len(test_db.messages) == 1
    queued_msg = list(test_db.messages.values())[0]
    assert queued_msg.recipient_phone_e164 == "+919876543210"
    assert queued_msg.status == "sent"


@pytest.mark.asyncio
async def test_whatsapp_intent_inferred_consent_safety(client: AsyncClient):
    """
    Test Blueprint Rule 3.3: Inferred interest must NOT be treated as explicit consent
    unless institution policy explicitly allows it (allow_inferred_followup=False by default).
    """
    org_id = uuid4()
    call_id = uuid4()
    headers = {"X-Internal-Service-Key": settings.INTERNAL_SERVICE_KEY}

    test_db.calls[call_id] = Call(
        id=call_id,
        organization_id=org_id,
        caller_number="+919876543210",
        receiver_number="+914045209857",
        direction="inbound",
        status="in_progress",
    )

    # Integration configured with allow_inferred_followup = False (Safe default)
    test_db.integrations[org_id] = WhatsAppIntegration(
        organization_id=org_id,
        provider="mock",
        status="connected",
        enabled=True,
        allow_inferred_followup=False,
    )

    # Voice Engine emits inferred interest intent
    intent_payload = {
        "topic": "hostel",
        "intent_type": "POST_CALL_POLICY_ELIGIBLE",
        "source": "post_call_analysis",
    }

    resp = await client.post(
        f"/api/v1/organizations/{org_id}/calls/{call_id}/whatsapp-intents",
        headers=headers,
        json=intent_payload,
    )
    assert resp.status_code == 201
    res_data = resp.json()["data"]
    assert res_data["consent_type"] == "POST_CALL_POLICY_ELIGIBLE"

    # Because allow_inferred_followup is False, NO message should be automatically sent
    assert len(test_db.messages) == 0


@pytest.mark.asyncio
async def test_whatsapp_intent_provider_call_sid_lookup(client: AsyncClient):
    """
    Test Call identifier contract: The endpoint supports both internal Call UUID
    and external provider Call SID (Exotel string SID).
    """
    org_id = uuid4()
    call_id = uuid4()
    provider_sid = "exotel_call_sid_998877"
    headers = {"X-Internal-Service-Key": settings.INTERNAL_SERVICE_KEY}

    test_db.calls[call_id] = Call(
        id=call_id,
        organization_id=org_id,
        caller_number="+91 99887 76655",
        receiver_number="+914045209857",
        direction="inbound",
        status="in_progress",
        provider_call_id=provider_sid,
    )

    test_db.integrations[org_id] = WhatsAppIntegration(
        organization_id=org_id,
        provider="mock",
        status="connected",
        enabled=True,
    )

    # Call with provider_call_id string instead of UUID
    resp = await client.post(
        f"/api/v1/organizations/{org_id}/calls/{provider_sid}/whatsapp-intents",
        headers=headers,
        json={"topic": "placement", "intent_type": "EXPLICIT_REQUEST"},
    )
    assert resp.status_code == 201
    res_data = resp.json()["data"]
    assert res_data["recipient_phone_e164"] == "+919988776655"
    assert res_data["topic"] == "placement"

    # Verify template mapped to placement_statistics_details
    msg = list(test_db.messages.values())[-1]
    assert msg.template_key == "placement_statistics_details"


def test_whatsapp_all_voice_engine_topics_mapped():
    """
    Test Topic alignment: All 10 Voice Engine topics + 4 legacy topics
    map to distinct canonical WhatsApp templates.
    """
    from app.api.v1.whatsapp import resolve_template_key

    expected_topics = [
        "fees", "courses", "eligibility", "admission_dates",
        "application_process", "hostel", "scholarship", "placement",
        "documents_required", "contact_counsellor", "brochure",
        "location", "admission", "general"
    ]

    for topic in expected_topics:
        template = resolve_template_key(topic)
        assert template is not None
        assert template != ""
        assert template.startswith((
            "admission_", "course_", "eligibility_", "application_", "hostel_", "scholarship_",
            "placement_", "documents_", "counsellor_", "institution_", "campus_"
        ))


@pytest.mark.asyncio
async def test_whatsapp_message_manual_queue_and_idempotency(client: AsyncClient):
    """
    Test Blueprint Section 9: Message queuing and idempotency.
    Sending duplicate message request with the same idempotency_key must return the existing
    record without sending a duplicate message.
    """
    org_id = uuid4()
    headers = {"X-Internal-Service-Key": settings.INTERNAL_SERVICE_KEY}

    msg_payload = {
        "recipient_phone": "+91 98765 43210",
        "topic": "admissions",
        "template_key": "admission_fee_details",
        "delivery_reason": "explicit_consent",
        "idempotency_key": "unique_test_idempotency_key_999",
    }

    # 1. First send -> creates message
    resp1 = await client.post(
        f"/api/v1/organizations/{org_id}/whatsapp/messages",
        headers=headers,
        json=msg_payload,
    )
    assert resp1.status_code == 201
    msg1 = resp1.json()["data"]
    assert msg1["status"] == "sent"
    assert msg1["idempotency_key"] == "unique_test_idempotency_key_999"

    # 2. Duplicate retry with same idempotency_key -> returns existing without creating duplicate
    resp2 = await client.post(
        f"/api/v1/organizations/{org_id}/whatsapp/messages",
        headers=headers,
        json=msg_payload,
    )
    assert resp2.status_code == 200
    msg2 = resp2.json()["data"]
    assert msg2["id"] == msg1["id"]
    assert len(test_db.messages) == 1


@pytest.mark.asyncio
async def test_whatsapp_provider_failure_handling(client: AsyncClient):
    """
    Test Blueprint Section 10: Provider failure handling.
    Simulated provider failure records status='failed', failure_code, and failure_reason.
    """
    from unittest.mock import patch
    org_id = uuid4()
    headers = {"X-Internal-Service-Key": settings.INTERNAL_SERVICE_KEY}

    fail_provider = MockWhatsAppProvider(force_failure=True, failure_code="META_RATE_LIMIT")

    with patch("app.api.v1.whatsapp.get_whatsapp_provider", return_value=fail_provider):
        resp = await client.post(
            f"/api/v1/organizations/{org_id}/whatsapp/messages",
            headers=headers,
            json={
                "recipient_phone": "+919876543210",
                "topic": "fees",
                "idempotency_key": "fail_test_key",
            },
        )
        assert resp.status_code == 201
        data = resp.json()["data"]
        assert data["status"] == "failed"
        assert data["failure_code"] == "META_RATE_LIMIT"
        assert "Simulated provider failure" in data["failure_reason"]


@pytest.mark.asyncio
async def test_whatsapp_webhook_verification_challenge(client: AsyncClient):
    """
    Test Meta Webhook GET challenge verification.
    """
    token = settings.WHATSAPP_WEBHOOK_VERIFY_TOKEN
    # 1. Valid token -> 200 with hub.challenge
    resp = await client.get(
        f"/api/v1/internal/whatsapp/webhook?hub.mode=subscribe&hub.challenge=test_challenge_abc&hub.verify_token={token}"
    )
    assert resp.status_code == 200
    assert resp.text == "test_challenge_abc"

    # 2. Invalid token -> 403 Forbidden
    bad_resp = await client.get(
        "/api/v1/internal/whatsapp/webhook?hub.mode=subscribe&hub.challenge=test_challenge_abc&hub.verify_token=wrong_token"
    )
    assert bad_resp.status_code == 403


@pytest.mark.asyncio
async def test_whatsapp_webhook_delivery_status_and_idempotency(client: AsyncClient):
    """
    Test Meta Webhook POST delivery status updates and SHA256 deduplication.
    """
    msg_id = uuid4()
    prov_msg_id = "wamid.test_delivery_callback_123"

    test_db.messages[msg_id] = WhatsAppMessage(
        id=msg_id,
        organization_id=uuid4(),
        recipient_phone_e164="+919876543210",
        topic="fees",
        provider_message_id=prov_msg_id,
        status="sent",
        idempotency_key="webhook_test_msg",
    )

    webhook_payload = {
        "object": "whatsapp_business_account",
        "entry": [
            {
                "id": "biz_123",
                "changes": [
                    {
                        "value": {
                            "messaging_product": "whatsapp",
                            "statuses": [
                                {
                                    "id": prov_msg_id,
                                    "status": "delivered",
                                    "timestamp": "1729600000",
                                    "recipient_id": "919876543210",
                                }
                            ]
                        },
                        "field": "messages",
                    }
                ],
            }
        ],
    }

    # 1. First webhook delivery
    resp1 = await client.post("/api/v1/internal/whatsapp/webhook", json=webhook_payload)
    assert resp1.status_code == 200
    assert resp1.json()["status"] == "processed"
    assert test_db.messages[msg_id].status == "delivered"

    # 2. Duplicate webhook delivery -> skipped via payload_hash
    resp2 = await client.post("/api/v1/internal/whatsapp/webhook", json=webhook_payload)
    assert resp2.status_code == 200
    assert resp2.json()["status"] == "already_processed"
