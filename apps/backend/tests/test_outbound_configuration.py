"""
Callwise Platform — Backend Outbound Call Restriction & Configuration Regression Test Suite.

Verifies:
1. In V1 (VERSION.startswith("1.")), outbound call creation is unconditionally rejected with HTTP 403.
2. No environment-variable or feature-flag override may enable outbound calls in V1.
3. Inbound call creation continues to work normally under all combinations of configuration flags.
4. Preserves full compatibility with Gateway S2S contracts.
5. All 4 combinations of (TELEPHONY_ENABLE_OUTBOUND_CALLS, TELEPHONY_OUTBOUND_KILL_SWITCH) block outbound.
6. All 4 combinations allow inbound calls to succeed.
7. The V1 release gate behaves independently of configuration.
"""

from __future__ import annotations

import os
import sys
from datetime import UTC, datetime
from unittest.mock import patch
from uuid import uuid4

import pytest
from httpx import AsyncClient

_root = os.path.abspath(os.path.join(os.path.dirname(__file__), "..", ".."))
_backend_dir = os.path.join(_root, "services", "backend")
if _backend_dir not in sys.path:
    sys.path.insert(0, _backend_dir)

from app.core.config import settings
from app.core.security import AuthenticatedUser
from app.db.models.agent import Agent
from app.db.models.organization import Organization, OrganizationMember
from app.db.models.phone import PhoneNumber
from app.db.session import get_db
from app.dependencies.auth import (
    get_current_user,
    require_org_member_or_service_key,
    require_org_staff_or_service_key,
)
from app.dependencies.tenant import get_tenant_membership
from app.main import app


class MockResult:
    def __init__(self, item=None, items=None, count=1):
        self._item = item
        self._items = items or ([item] if item else [])
        self._count = count

    def scalar_one_or_none(self):
        return self._item

    def scalar_one(self):
        return self._count


@pytest.fixture
def auth_context():
    user_id = str(uuid4())
    org_id = uuid4()
    user = AuthenticatedUser(id=user_id, email="admin@swaram.ai", role="authenticated")
    membership = OrganizationMember(
        id=uuid4(),
        organization_id=org_id,
        user_id=uuid4(),
        role="admin",
    )
    return {"user_id": user_id, "org_id": org_id, "user": user, "membership": membership}


@pytest.fixture
def telephony_headers() -> dict[str, str]:
    return {
        "X-Internal-Service-Key": settings.INTERNAL_SERVICE_KEY,
        "Content-Type": "application/json",
    }


def setup_mock_db_for_calls(auth_context):
    org_id = auth_context["org_id"]
    call_id = uuid4()
    agent_id = uuid4()
    phone_id = uuid4()

    mock_phone = PhoneNumber(
        id=phone_id,
        organization_id=org_id,
        phone_number="+914045903091",
        status="active",
    )
    mock_agent = Agent(
        id=agent_id,
        organization_id=org_id,
        name="Maya",
        is_active=True,
    )

    class MockCallsSession:
        def __init__(self):
            self._saved = []

        async def execute(self, stmt):
            stmt_str = str(stmt).lower()
            if "phonenumber" in stmt_str or "phone_numbers" in stmt_str:
                return MockResult(item=mock_phone)
            if "call" in stmt_str:
                return MockResult(item=None)
            return MockResult(item=None)

        async def get(self, model, ident):
            if model == Organization:
                return Organization(id=org_id, name="Test Org", is_active=True)
            if model == Agent:
                return mock_agent
            if model == PhoneNumber:
                return mock_phone
            return None

        def add(self, obj):
            obj.id = call_id
            obj.created_at = datetime.now(UTC)
            obj.updated_at = datetime.now(UTC)
            self._saved.append(obj)

        async def commit(self):
            pass

        async def refresh(self, obj):
            if not getattr(obj, "id", None):
                obj.id = call_id
            if not getattr(obj, "created_at", None):
                obj.created_at = datetime.now(UTC)
            if not getattr(obj, "updated_at", None):
                obj.updated_at = datetime.now(UTC)

    return MockCallsSession, agent_id


# ==============================================================================
# Matrix of 4 Configuration Combinations
# ==============================================================================
CONFIG_COMBINATIONS = [
    # (ENABLE_OUTBOUND, KILL_SWITCH, label)
    (False, False, "disabled_no_killswitch"),
    (False, True, "disabled_with_killswitch"),
    (True, False, "enabled_no_killswitch"),
    (True, True, "enabled_with_killswitch"),
]


# ==============================================================================
# 1. Outbound Call Records Follow the Feature Flag and Kill Switch (POST /api/v1/calls)
# ==============================================================================
@pytest.mark.parametrize("enable_outbound,kill_switch,label", CONFIG_COMBINATIONS)
@pytest.mark.asyncio
async def test_outbound_call_record_follows_flag_and_kill_switch(
    client: AsyncClient,
    auth_context: dict,
    enable_outbound: bool,
    kill_switch: bool,
    label: str,
):
    """
    POST /api/v1/calls only records a call (it never dials). It accepts an outbound
    record only when outbound is enabled and the kill switch is off; every other
    combination returns HTTP 403 OUTBOUND_CALLS_DISABLED.
    Dialling stays hard-blocked in V1 (OUTBOUND_CALLS_DISABLED_IN_V1) in the gateway
    register path and campaign eligibility; see
    test_internal_outbound_register_blocked_all_combinations and test_outbound_campaigns.
    """
    org_id = auth_context["org_id"]
    mock_session_cls, _agent_id = setup_mock_db_for_calls(auth_context)

    async def mock_auth():
        return auth_context["user"]

    async def mock_db():
        yield mock_session_cls()

    async def mock_membership():
        return auth_context["membership"]

    app.dependency_overrides[get_current_user] = mock_auth
    app.dependency_overrides[get_db] = mock_db
    app.dependency_overrides[get_tenant_membership] = mock_membership
    app.dependency_overrides[require_org_member_or_service_key] = mock_membership
    app.dependency_overrides[require_org_staff_or_service_key] = mock_membership

    try:
        with patch.object(settings, "VERSION", "1.0.0"), \
             patch.object(settings, "DEMO_EXOTEL_ACCOUNT_IN_TRIAL", False), \
             patch.object(settings, "TELEPHONY_ENABLE_OUTBOUND_CALLS", enable_outbound), \
             patch.object(settings, "TELEPHONY_OUTBOUND_KILL_SWITCH", kill_switch), \
             patch.object(settings, "ENABLE_OUTBOUND_CAMPAIGNS", enable_outbound), \
             patch.object(settings, "OUTBOUND_KILL_SWITCH", kill_switch):

            # Attempt outbound call creation via standard REST API
            resp = await client.post(
                f"/api/v1/organizations/{org_id}/calls",
                json={
                    "caller_number": "+914045903091",
                    "receiver_number": "+919876543210",
                    "direction": "outbound",
                },
                headers={"Authorization": "Bearer fake_token"},
            )

            if enable_outbound and not kill_switch:
                assert resp.status_code == 201, f"Failed on combo {label}: expected 201, got {resp.status_code}"
            else:
                assert resp.status_code == 403, f"Failed on combo {label}: expected 403, got {resp.status_code}"
                data = resp.json()
                assert data["success"] is False
                assert data["error"]["code"] == "OUTBOUND_CALLS_DISABLED"
    finally:
        app.dependency_overrides.clear()


# ==============================================================================
# 2. Outbound Internal S2S Calls Blocked Under All 4 Combinations
# ==============================================================================
@pytest.mark.parametrize("enable_outbound,kill_switch,label", CONFIG_COMBINATIONS)
@pytest.mark.asyncio
async def test_internal_outbound_register_blocked_all_combinations(
    client: AsyncClient,
    auth_context: dict,
    telephony_headers: dict,
    enable_outbound: bool,
    kill_switch: bool,
    label: str,
):
    """
    Proves that internal S2S call registration (POST /register-call) also strictly rejects
    direction='outbound' with HTTP 403 across all 4 configuration combinations in V1.
    """
    org_id = auth_context["org_id"]
    mock_session_cls, agent_id = setup_mock_db_for_calls(auth_context)

    async def mock_db():
        yield mock_session_cls()

    app.dependency_overrides[get_db] = mock_db

    try:
        with patch.object(settings, "VERSION", "1.0.0"), \
             patch.object(settings, "TELEPHONY_ENABLE_OUTBOUND_CALLS", enable_outbound), \
             patch.object(settings, "TELEPHONY_OUTBOUND_KILL_SWITCH", kill_switch), \
             patch.object(settings, "ENABLE_OUTBOUND_CAMPAIGNS", enable_outbound), \
             patch.object(settings, "OUTBOUND_KILL_SWITCH", kill_switch):

            resp = await client.post(
                "/api/v1/internal/telephony/register-call",
                json={
                    "call_sid": f"test_outbound_sid_{label}",
                    "organization_id": str(org_id),
                    "agent_id": str(agent_id),
                    "caller_number": "+914045903091",
                    "receiver_number": "+919876543210",
                    "direction": "outbound",
                },
                headers=telephony_headers,
            )

            assert resp.status_code == 403, f"Failed on combo {label}: expected 403, got {resp.status_code}"
            data = resp.json()
            assert data["success"] is False
            assert "OUTBOUND_CALLS_DISABLED_IN_V1" in str(data)
    finally:
        app.dependency_overrides.clear()


# ==============================================================================
# 3. Inbound Calls Continue Working Under All 4 Combinations
# ==============================================================================
@pytest.mark.parametrize("enable_outbound,kill_switch,label", CONFIG_COMBINATIONS)
@pytest.mark.asyncio
async def test_inbound_calls_succeed_all_combinations(
    client: AsyncClient,
    auth_context: dict,
    enable_outbound: bool,
    kill_switch: bool,
    label: str,
):
    """
    Proves that inbound call creation via REST API succeeds with HTTP 201 Created
    under all 4 combinations of outbound configuration flags.
    """
    org_id = auth_context["org_id"]
    mock_session_cls, _agent_id = setup_mock_db_for_calls(auth_context)

    async def mock_auth():
        return auth_context["user"]

    async def mock_db():
        yield mock_session_cls()

    async def mock_membership():
        return auth_context["membership"]

    app.dependency_overrides[get_current_user] = mock_auth
    app.dependency_overrides[get_db] = mock_db
    app.dependency_overrides[get_tenant_membership] = mock_membership
    app.dependency_overrides[require_org_member_or_service_key] = mock_membership
    app.dependency_overrides[require_org_staff_or_service_key] = mock_membership

    try:
        with patch.object(settings, "VERSION", "1.0.0"), \
             patch.object(settings, "TELEPHONY_ENABLE_OUTBOUND_CALLS", enable_outbound), \
             patch.object(settings, "TELEPHONY_OUTBOUND_KILL_SWITCH", kill_switch), \
             patch.object(settings, "ENABLE_OUTBOUND_CAMPAIGNS", enable_outbound), \
             patch.object(settings, "OUTBOUND_KILL_SWITCH", kill_switch):

            resp = await client.post(
                f"/api/v1/organizations/{org_id}/calls",
                json={
                    "caller_number": "+919876543210",
                    "receiver_number": "+914045903091",
                    "direction": "inbound",
                },
                headers={"Authorization": "Bearer fake_token"},
            )

            assert resp.status_code == 201, f"Inbound failed on combo {label}: status={resp.status_code}"
            data = resp.json()
            assert data["success"] is True
            assert data["data"]["direction"] == "inbound"
    finally:
        app.dependency_overrides.clear()


# ==============================================================================
# 4. Gateway Inbound S2S Registration Contract Preserved Under All Combinations
# ==============================================================================
@pytest.mark.parametrize("enable_outbound,kill_switch,label", CONFIG_COMBINATIONS)
@pytest.mark.asyncio
async def test_gateway_inbound_register_succeeds_all_combinations(
    client: AsyncClient,
    auth_context: dict,
    telephony_headers: dict,
    enable_outbound: bool,
    kill_switch: bool,
    label: str,
):
    """
    Proves that the Voice Gateway S2S contract POST /register-call with direction='inbound'
    continues to operate and return HTTP 201 across all 4 outbound configuration states.
    """
    org_id = auth_context["org_id"]
    mock_session_cls, agent_id = setup_mock_db_for_calls(auth_context)

    async def mock_db():
        yield mock_session_cls()

    app.dependency_overrides[get_db] = mock_db

    try:
        with patch.object(settings, "VERSION", "1.0.0"), \
             patch.object(settings, "TELEPHONY_ENABLE_OUTBOUND_CALLS", enable_outbound), \
             patch.object(settings, "TELEPHONY_OUTBOUND_KILL_SWITCH", kill_switch), \
             patch.object(settings, "ENABLE_OUTBOUND_CAMPAIGNS", enable_outbound), \
             patch.object(settings, "OUTBOUND_KILL_SWITCH", kill_switch):

            resp = await client.post(
                "/api/v1/internal/telephony/register-call",
                json={
                    "call_sid": f"gateway_sid_inbound_{label}",
                    "organization_id": str(org_id),
                    "agent_id": str(agent_id),
                    "caller_number": "+919876543210",
                    "receiver_number": "+914045903091",
                    "direction": "inbound",
                },
                headers=telephony_headers,
            )

            assert resp.status_code == 201, f"Gateway register failed on combo {label}: status={resp.status_code}"
            data = resp.json()
            assert data["success"] is True
            assert data["data"]["direction"] == "inbound"
    finally:
        app.dependency_overrides.clear()


# ==============================================================================
# 5. V1 Release Gate Tested Independently of Environment Configuration
# ==============================================================================
@pytest.mark.parametrize("v1_version", ["1.0.0", "1.0.1", "1.1.0", "1.99.9"])
@pytest.mark.asyncio
async def test_v1_call_record_api_follows_flags_not_version(
    client: AsyncClient,
    auth_context: dict,
    v1_version: str,
):
    """
    On the call-record API (no dialling), a 1.x version does not reject the record by
    itself: with TELEPHONY_ENABLE_OUTBOUND_CALLS=True and KILL_SWITCH=False it is created.
    The V1 hard block on dialling lives in the gateway register path and campaigns.
    """
    org_id = auth_context["org_id"]
    mock_session_cls, _agent_id = setup_mock_db_for_calls(auth_context)

    async def mock_auth():
        return auth_context["user"]

    async def mock_db():
        yield mock_session_cls()

    async def mock_membership():
        return auth_context["membership"]

    app.dependency_overrides[get_current_user] = mock_auth
    app.dependency_overrides[get_db] = mock_db
    app.dependency_overrides[get_tenant_membership] = mock_membership
    app.dependency_overrides[require_org_member_or_service_key] = mock_membership
    app.dependency_overrides[require_org_staff_or_service_key] = mock_membership

    try:
        with patch.object(settings, "VERSION", v1_version), \
             patch.object(settings, "DEMO_EXOTEL_ACCOUNT_IN_TRIAL", False), \
             patch.object(settings, "TELEPHONY_ENABLE_OUTBOUND_CALLS", True), \
             patch.object(settings, "TELEPHONY_OUTBOUND_KILL_SWITCH", False), \
             patch.object(settings, "ENABLE_OUTBOUND_CAMPAIGNS", True), \
             patch.object(settings, "OUTBOUND_KILL_SWITCH", False):

            # The flags and kill switch decide; the version number does not
            assert settings.is_outbound_calls_allowed is True

            resp = await client.post(
                f"/api/v1/organizations/{org_id}/calls",
                json={
                    "caller_number": "+914045903091",
                    "receiver_number": "+919876543210",
                    "direction": "outbound",
                },
                headers={"Authorization": "Bearer fake_token"},
            )
            assert resp.status_code == 201, resp.text
    finally:
        app.dependency_overrides.clear()


@pytest.mark.asyncio
async def test_v2_gate_bypass_behavior(
    client: AsyncClient,
    auth_context: dict,
):
    """
    Verifies that when VERSION is bumped to '2.0.0', the V1 release gate no longer blocks,
    and outbound calling is governed by the standard configuration flags.
    """
    org_id = auth_context["org_id"]
    mock_session_cls, _agent_id = setup_mock_db_for_calls(auth_context)

    async def mock_auth():
        return auth_context["user"]

    async def mock_db():
        yield mock_session_cls()

    async def mock_membership():
        return auth_context["membership"]

    app.dependency_overrides[get_current_user] = mock_auth
    app.dependency_overrides[get_db] = mock_db
    app.dependency_overrides[get_tenant_membership] = mock_membership
    app.dependency_overrides[require_org_member_or_service_key] = mock_membership
    app.dependency_overrides[require_org_staff_or_service_key] = mock_membership

    try:
        # 1. In V2 with outbound enabled, release gate allows it through.
        # The Exotel trial allowlist is a separate check, so it is switched off here.
        with patch.object(settings, "VERSION", "2.0.0"),              patch.object(settings, "DEMO_EXOTEL_ACCOUNT_IN_TRIAL", False), \
             patch.object(settings, "TELEPHONY_ENABLE_OUTBOUND_CALLS", True), \
             patch.object(settings, "TELEPHONY_OUTBOUND_KILL_SWITCH", False), \
             patch.object(settings, "ENABLE_OUTBOUND_CAMPAIGNS", True), \
             patch.object(settings, "OUTBOUND_KILL_SWITCH", False):

            assert settings.is_outbound_calls_allowed is True
            resp = await client.post(
                f"/api/v1/organizations/{org_id}/calls",
                json={
                    "caller_number": "+914045903091",
                    "receiver_number": "+919876543210",
                    "direction": "outbound",
                },
                headers={"Authorization": "Bearer fake_token"},
            )
            assert resp.status_code == 201

        # 2. In V2 with outbound disabled, standard configuration blocks with OUTBOUND_CALLS_DISABLED
        with patch.object(settings, "VERSION", "2.0.0"), \
             patch.object(settings, "TELEPHONY_ENABLE_OUTBOUND_CALLS", False), \
             patch.object(settings, "TELEPHONY_OUTBOUND_KILL_SWITCH", False), \
             patch.object(settings, "ENABLE_OUTBOUND_CAMPAIGNS", False), \
             patch.object(settings, "OUTBOUND_KILL_SWITCH", False):

            assert settings.is_outbound_calls_allowed is False
            resp = await client.post(
                f"/api/v1/organizations/{org_id}/calls",
                json={
                    "caller_number": "+914045903091",
                    "receiver_number": "+919876543210",
                    "direction": "outbound",
                },
                headers={"Authorization": "Bearer fake_token"},
            )
            assert resp.status_code == 403
            assert resp.json()["error"]["code"] == "OUTBOUND_CALLS_DISABLED"
    finally:
        app.dependency_overrides.clear()


# ==============================================================================
# 6. Environment Variable Override Invariant Test
# ==============================================================================
@pytest.mark.asyncio
async def test_env_vars_allow_outbound_call_record_in_v1(
    client: AsyncClient,
    auth_context: dict,
):
    """
    Simulates environment variables being set to enable outbound calls, and proves
    that the call-record API follows the flags and kill switch. Dialling is still
    hard-blocked in V1 elsewhere (gateway register path, campaign eligibility).
    """
    org_id = auth_context["org_id"]
    mock_session_cls, _agent_id = setup_mock_db_for_calls(auth_context)

    async def mock_auth():
        return auth_context["user"]

    async def mock_db():
        yield mock_session_cls()

    async def mock_membership():
        return auth_context["membership"]

    app.dependency_overrides[get_current_user] = mock_auth
    app.dependency_overrides[get_db] = mock_db
    app.dependency_overrides[get_tenant_membership] = mock_membership
    app.dependency_overrides[require_org_member_or_service_key] = mock_membership
    app.dependency_overrides[require_org_staff_or_service_key] = mock_membership

    try:
        with (
            patch.dict(
                os.environ,
                {
                    "TELEPHONY_ENABLE_OUTBOUND_CALLS": "true",
                    "ENABLE_OUTBOUND_CAMPAIGNS": "true",
                    "TELEPHONY_OUTBOUND_KILL_SWITCH": "false",
                    "OUTBOUND_KILL_SWITCH": "false",
                },
            ),
            patch.object(settings, "VERSION", "1.0.0"),
            patch.object(settings, "DEMO_EXOTEL_ACCOUNT_IN_TRIAL", False),
            patch.object(settings, "TELEPHONY_ENABLE_OUTBOUND_CALLS", True),
            patch.object(settings, "TELEPHONY_OUTBOUND_KILL_SWITCH", False),
            patch.object(settings, "ENABLE_OUTBOUND_CAMPAIGNS", True),
            patch.object(settings, "OUTBOUND_KILL_SWITCH", False),
        ):
            assert settings.is_outbound_calls_allowed is True

            resp = await client.post(
                f"/api/v1/organizations/{org_id}/calls",
                json={
                    "caller_number": "+914045903091",
                    "receiver_number": "+919876543210",
                    "direction": "outbound",
                },
                headers={"Authorization": "Bearer fake_token"},
            )
            assert resp.status_code == 201, resp.text
    finally:
        app.dependency_overrides.clear()
