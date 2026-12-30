"""Tests for Webhook DID Resolution and Tenant Identity Injection.

Verifies that:
1. Valid DID resolves to the authoritative organization and agent.
2. Unknown DID does not create a falsely resolved tenant session.
3. Unassigned DID is handled safely without unauthorized session creation.
4. Inactive organization or agent is rejected (fail-closed).
5. Resolver/backend failure does not create an authorized tenant session.
6. get_telephony_service() wires the injected PhoneAssignmentResolver.
7. Existing webhook signature verification and carrier 200 OK acknowledgement semantics are preserved.
"""

import hashlib
import hmac
import json
from unittest.mock import AsyncMock

import pytest
from fastapi.testclient import TestClient
from pydantic import SecretStr

from backend.app.api.v1.telephony import (
    get_call_session_lifecycle_manager,
    get_phone_assignment_resolver,
    get_telephony_service,
)
from backend.app.main import app
from backend.app.services.telephony.config import (
    TelephonySettings,
    get_telephony_settings,
)
from backend.app.services.telephony.errors import GatewayError, GatewayErrorCode
from backend.app.services.telephony.lifecycle.session import (
    CallSessionLifecycleManager,
)
from backend.app.services.telephony.routing.phone_assignment import (
    InMemoryPhoneAssignmentResolver,
    PhoneAssignmentResolver,
    PhoneAssignmentResult,
    ResolvedAgentConfig,
)
from backend.app.services.telephony.routing.resolver import (
    PhoneAssignmentTenantCallRouter,
)


TEST_WEBHOOK_SECRET = "test_webhook_did_router_secret_key_123"


def sign_body(body_bytes: bytes, secret: str = TEST_WEBHOOK_SECRET) -> str:
    """Generate valid HMAC-SHA256 signature for test webhook payload."""
    return hmac.new(
        secret.encode("utf-8"),
        body_bytes,
        hashlib.sha256,
    ).hexdigest()


@pytest.fixture
def telephony_test_settings() -> TelephonySettings:
    return TelephonySettings(
        webhook_secret=SecretStr(TEST_WEBHOOK_SECRET),
        signature_verification_enabled=True,
        webhook_tolerance_seconds=300,
        environment="test",
        voice_engine_enabled=False,
    )


@pytest.fixture
def isolated_lifecycle_manager() -> CallSessionLifecycleManager:
    """Provide an isolated lifecycle manager per test to prevent leakage."""
    return CallSessionLifecycleManager()


@pytest.fixture
def populated_resolver() -> InMemoryPhoneAssignmentResolver:
    resolver = InMemoryPhoneAssignmentResolver()
    # Register active test assignment
    resolver.register_assignment(
        PhoneAssignmentResult(
            phone_number="+914041893634",
            organization_id="org_authoritative_apex",
            agent_id="agent_authoritative_maya",
            agent_type="admission_counselor",
            is_active=True,
            agent_config=ResolvedAgentConfig(
                organization_id="org_authoritative_apex",
                agent_id="agent_authoritative_maya",
                agent_name="Maya Admissions",
                is_active=True,
            ),
        )
    )
    # Register inactive test assignment
    resolver.register_assignment(
        PhoneAssignmentResult(
            phone_number="+914041899999",
            organization_id="org_inactive_tenant",
            agent_id="agent_inactive",
            agent_type="admission_counselor",
            is_active=False,
            agent_config=ResolvedAgentConfig(
                organization_id="org_inactive_tenant",
                agent_id="agent_inactive",
                agent_name="Inactive Bot",
                is_active=False,
            ),
        )
    )
    return resolver


def test_get_telephony_service_wires_injected_resolver(telephony_test_settings) -> None:
    """Verify that get_telephony_service constructs PhoneAssignmentTenantCallRouter with the resolver."""
    mock_resolver = AsyncMock(spec=PhoneAssignmentResolver)
    service = get_telephony_service(settings=telephony_test_settings, resolver=mock_resolver)

    assert isinstance(service.router, PhoneAssignmentTenantCallRouter)
    assert service.router.resolver is mock_resolver


def test_webhook_valid_did_resolves_and_populates_session_tenant(
    telephony_test_settings,
    populated_resolver,
    isolated_lifecycle_manager,
) -> None:
    """Requirement 1: Valid DID resolves to correct org and agent in the call session."""
    app.dependency_overrides[get_telephony_settings] = lambda: telephony_test_settings
    app.dependency_overrides[get_phone_assignment_resolver] = lambda: populated_resolver
    app.dependency_overrides[get_call_session_lifecycle_manager] = lambda: isolated_lifecycle_manager

    try:
        with TestClient(app) as client:
            payload = {
                "call_sid": "CA_test_valid_did_001",
                "from_number": "+919876543210",
                "to_number": "+914041893634",
                "direction": "inbound",
                "call_status": "initiated",
            }
            body_bytes = json.dumps(payload).encode("utf-8")
            sig = sign_body(body_bytes)

            response = client.post(
                "/api/v1/telephony/webhook",
                content=body_bytes,
                headers={
                    "Content-Type": "application/json",
                    "X-Telephony-Signature": sig,
                },
            )

            assert response.status_code == 200
            data = response.json()
            assert data["status"] == "accepted"
            assert data["call_sid"] == "CA_test_valid_did_001"

            # Inspect the initialized service session in memory
            session = isolated_lifecycle_manager.get_session("CA_test_valid_did_001")
            assert session is not None
            assert session.organization_id == "org_authoritative_apex"
            assert session.agent_id == "agent_authoritative_maya"
    finally:
        app.dependency_overrides.clear()


def test_webhook_unknown_did_does_not_create_falsely_resolved_session(
    telephony_test_settings,
    populated_resolver,
    isolated_lifecycle_manager,
) -> None:
    """Requirement 2 & 3: Unknown or unassigned DID does not populate organization_id in session."""
    app.dependency_overrides[get_telephony_settings] = lambda: telephony_test_settings
    app.dependency_overrides[get_phone_assignment_resolver] = lambda: populated_resolver
    app.dependency_overrides[get_call_session_lifecycle_manager] = lambda: isolated_lifecycle_manager

    try:
        with TestClient(app) as client:
            payload = {
                "call_sid": "CA_test_unknown_did_002",
                "from_number": "+919876543210",
                "to_number": "+919999999999",  # Not in populated_resolver
                "direction": "inbound",
                "call_status": "initiated",
            }
            body_bytes = json.dumps(payload).encode("utf-8")
            sig = sign_body(body_bytes)

            response = client.post(
                "/api/v1/telephony/webhook",
                content=body_bytes,
                headers={
                    "Content-Type": "application/json",
                    "X-Telephony-Signature": sig,
                },
            )

            # Preserves carrier 200 OK acknowledgement
            assert response.status_code == 200
            data = response.json()
            assert data["status"] == "accepted"

            # Session must NOT have a falsely resolved tenant identity
            session = isolated_lifecycle_manager.get_session("CA_test_unknown_did_002")
            assert session is not None
            assert session.organization_id is None
            assert session.agent_id is None
    finally:
        app.dependency_overrides.clear()


def test_webhook_inactive_did_fails_closed(
    telephony_test_settings,
    populated_resolver,
    isolated_lifecycle_manager,
) -> None:
    """Requirement 4: Inactive organization or agent is rejected (fail-closed)."""
    app.dependency_overrides[get_telephony_settings] = lambda: telephony_test_settings
    app.dependency_overrides[get_phone_assignment_resolver] = lambda: populated_resolver
    app.dependency_overrides[get_call_session_lifecycle_manager] = lambda: isolated_lifecycle_manager

    try:
        with TestClient(app) as client:
            payload = {
                "call_sid": "CA_test_inactive_did_003",
                "from_number": "+919876543210",
                "to_number": "+914041899999",  # is_active=False
                "direction": "inbound",
                "call_status": "initiated",
            }
            body_bytes = json.dumps(payload).encode("utf-8")
            sig = sign_body(body_bytes)

            response = client.post(
                "/api/v1/telephony/webhook",
                content=body_bytes,
                headers={
                    "Content-Type": "application/json",
                    "X-Telephony-Signature": sig,
                },
            )

            assert response.status_code == 200

            # Session organization_id must remain None (rejected)
            session = isolated_lifecycle_manager.get_session("CA_test_inactive_did_003")
            assert session is not None
            assert session.organization_id is None
            assert session.agent_id is None
    finally:
        app.dependency_overrides.clear()


def test_webhook_backend_resolver_failure_fails_safe(
    telephony_test_settings,
    isolated_lifecycle_manager,
) -> None:
    """Requirement 5: Resolver or backend failure does not crash webhook and leaves org_id None."""
    exploding_resolver = AsyncMock(spec=PhoneAssignmentResolver)
    exploding_resolver.resolve_phone_assignment.side_effect = GatewayError(
        code=GatewayErrorCode.SERVICE_UNAVAILABLE,
        message="Backend database temporarily unreachable",
    )

    app.dependency_overrides[get_telephony_settings] = lambda: telephony_test_settings
    app.dependency_overrides[get_phone_assignment_resolver] = lambda: exploding_resolver
    app.dependency_overrides[get_call_session_lifecycle_manager] = lambda: isolated_lifecycle_manager

    try:
        with TestClient(app) as client:
            payload = {
                "call_sid": "CA_test_fail_backend_004",
                "from_number": "+919876543210",
                "to_number": "+914041893634",
                "direction": "inbound",
                "call_status": "initiated",
            }
            body_bytes = json.dumps(payload).encode("utf-8")
            sig = sign_body(body_bytes)

            response = client.post(
                "/api/v1/telephony/webhook",
                content=body_bytes,
                headers={
                    "Content-Type": "application/json",
                    "X-Telephony-Signature": sig,
                },
            )

            # Webhook acknowledges without 500 crash
            assert response.status_code == 200

            session = isolated_lifecycle_manager.get_session("CA_test_fail_backend_004")
            assert session is not None
            assert session.organization_id is None
            assert session.agent_id is None
    finally:
        app.dependency_overrides.clear()


def test_webhook_invalid_signature_rejected(
    telephony_test_settings,
    populated_resolver,
    isolated_lifecycle_manager,
) -> None:
    """Requirement 7: Webhook security authentication remains strictly enforced (401 Unauthorized)."""
    app.dependency_overrides[get_telephony_settings] = lambda: telephony_test_settings
    app.dependency_overrides[get_phone_assignment_resolver] = lambda: populated_resolver
    app.dependency_overrides[get_call_session_lifecycle_manager] = lambda: isolated_lifecycle_manager

    try:
        with TestClient(app) as client:
            payload = {
                "call_sid": "CA_test_bad_sig_005",
                "from_number": "+919876543210",
                "to_number": "+914041893634",
                "direction": "inbound",
                "call_status": "initiated",
            }
            body_bytes = json.dumps(payload).encode("utf-8")

            # Missing signature header -> 401
            resp_missing = client.post(
                "/api/v1/telephony/webhook",
                content=body_bytes,
                headers={"Content-Type": "application/json"},
            )
            assert resp_missing.status_code == 401

            # Invalid signature header -> 401
            resp_invalid = client.post(
                "/api/v1/telephony/webhook",
                content=body_bytes,
                headers={
                    "Content-Type": "application/json",
                    "X-Telephony-Signature": "bad_forged_signature_hex",
                },
            )
            assert resp_invalid.status_code == 401
    finally:
        app.dependency_overrides.clear()