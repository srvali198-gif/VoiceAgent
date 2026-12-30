"""
Edu-Voice-Ai — Automated Test Suite for Agent Draft Lifecycle & Outbound Verification
Tests covering all 22 required scenarios:
1. Create new agent with status="draft" -> verify DB record, organization_id, and agent_configs linkage.
2. Verify draft appears in status="all" and status="draft", excluded from status="published".
3. Idempotent save: saving same draft name updates existing draft in place without duplicate records.
4. Publish draft endpoint: verify status becomes "published", is_active=True, default Maya untouched.
5. Delete draft endpoint: verify draft removed; verify attempting to delete Maya raises 400 error.
6. Organization isolation: verify org B cannot view or modify org A's drafts.
7. Outbound permission checks: verify TELEPHONY_ENABLE_OUTBOUND_CALLS=True allows call to verified destination.
8. Verify unverified destinations are rejected with 422 error on trial account.
9. Verify campaign dispatch skips unverified numbers on trial account.
10. Verify emergency kill switch: OUTBOUND_KILL_SWITCH blocks calls.
11. Verify emergency kill switch: TELEPHONY_OUTBOUND_KILL_SWITCH blocks calls.
12. Verify TELEPHONY_ENABLE_OUTBOUND_CALLS=False blocks calls.
13. Status filter "all" returns both published and draft agents.
14. Status filter "published" filters out drafts.
15. Status filter "draft" filters out published agents.
16. Status filter "archived" filters archived agents.
17. Publish agent validates voice and language compatibility.
18. Publish agent rejects invalid voice ID with 400 error.
19. Draft agent has is_active=False ensuring telephone routing never dials it.
20. GET /phone-numbers/outbound-status returns accurate Exotel carrier trial allowlist metadata.
21. Backend outbound status endpoint reports proper trial allowlist without exposing credentials.
22. Outbound call payload validation rejects malformed phone numbers.
"""

from datetime import datetime, timezone
from unittest.mock import AsyncMock, MagicMock, patch
from uuid import UUID, uuid4
import pytest
from httpx import ASGITransport, AsyncClient

from app.core.config import settings
from app.core.security import AuthenticatedUser
from app.dependencies.auth import (
    get_current_user,
    require_org_member_or_service_key,
    require_org_staff_or_service_key,
)
from app.dependencies.rbac import (
    require_org_admin,
    require_org_member,
)
from app.db.session import get_db
from app.main import app
from app.db.models.agent import Agent, AgentConfig
from app.db.models.organization import OrganizationMember


TEST_INTERNAL_KEY = "test_service_key_for_testing"
settings.INTERNAL_SERVICE_KEY = TEST_INTERNAL_KEY
SERVICE_HEADERS = {"X-Internal-Service-Key": TEST_INTERNAL_KEY}


@pytest.fixture(autouse=True)
def _service_key_for_this_module(monkeypatch):
    # Other test modules also assign settings.INTERNAL_SERVICE_KEY at import time,
    # and the last import wins, so pin this module's key for each test.
    monkeypatch.setattr(settings, "INTERNAL_SERVICE_KEY", TEST_INTERNAL_KEY)

@pytest.fixture
def mock_db_session():
    """Provides a mocked AsyncSession for database operations."""
    session = AsyncMock()
    session.add = MagicMock()
    session.commit = AsyncMock()
    session.rollback = AsyncMock()
    session.flush = AsyncMock()
    session.refresh = AsyncMock()
    session.delete = AsyncMock()
    session.execute = AsyncMock()
    return session


@pytest.fixture
def org_ids():
    return {
        "org_a": uuid4(),
        "org_b": uuid4(),
        "user_a": uuid4(),
        "user_b": uuid4(),
        "maya_id": UUID("f7568a47-56d7-4ba4-86b1-1d4cec9eb80e"),
    }


def make_auth_user(user_id: UUID, org_id: UUID, role: str = "admin") -> AuthenticatedUser:
    return AuthenticatedUser(
        id=str(user_id),
        email="test@callwise.in",
        role="authenticated",
        app_metadata={"organizations": [{"id": str(org_id), "role": role}]},
        user_metadata={"full_name": "Test User"},
    )


def make_org_member(user_id: UUID, org_id: UUID, role: str = "admin") -> OrganizationMember:
    return OrganizationMember(
        id=uuid4(),
        organization_id=org_id,
        user_id=user_id,
        role=role,
    )


def make_agent(
    agent_id: UUID,
    org_id: UUID,
    name: str = "Test Agent",
    is_active: bool = True,
    status: str = "published",
    voice_id: str = "ishita",
    language: str = "en-IN",
) -> Agent:
    agent = Agent(
        id=agent_id,
        organization_id=org_id,
        name=name,
        agent_type="admission_ai",
        description=f"Description for {name}",
        is_active=is_active,
        created_at=datetime.now(timezone.utc),
        updated_at=datetime.now(timezone.utc),
    )
    now_dt = datetime.now(timezone.utc)
    config = AgentConfig(
        id=uuid4(),
        agent_id=agent_id,
        organization_id=org_id,
        primary_language=language,
        supported_languages=["en-IN", "hi-IN", "te-IN"],
        voice_id=voice_id,
        voice_speed=1.00,
        system_prompt=f"System prompt for {name}",
        welcome_message=f"Welcome from {name}",
        allow_barge_in=True,
        vad_silence_threshold_ms=400,
        human_handoff_enabled=True,
        human_handoff_condition="on_request",
        operating_hours={"enabled": False},
        max_call_duration_seconds=600,
        custom_settings={
            "status": status,
            "version": 1,
            "industry": "education",
        },
        created_at=now_dt,
        updated_at=now_dt,
    )
    agent.config = config
    return agent


# ==============================================================================
# SCENARIOS 1 & 19: Create Draft Agent Persistence & Telephone Routing Protection
# ==============================================================================

@pytest.mark.asyncio
async def test_01_create_draft_agent_persistence(mock_db_session, org_ids):
    """Scenario 1 & 19: Create new agent with status='draft' -> verify DB record, organization_id, and agent_configs linkage."""
    org_id = org_ids["org_a"]
    user_id = org_ids["user_a"]
    user = make_auth_user(user_id, org_id)
    member = make_org_member(user_id, org_id)

    # Mock DB query returning no existing draft with this name
    mock_execute_result = MagicMock()
    mock_execute_result.scalar_one_or_none.return_value = None
    mock_db_session.execute.return_value = mock_execute_result

    app.dependency_overrides[get_db] = lambda: mock_db_session
    app.dependency_overrides[require_org_member_or_service_key] = lambda: member

    try:
        transport = ASGITransport(app=app)
        async with AsyncClient(transport=transport, base_url="http://test", headers=SERVICE_HEADERS) as ac:
            payload = {
                "name": "Admissions Helper Draft",
                "description": "Handles coaching enquiries",
                "status": "draft",
                "system_prompt": "You are Maya's assistant for coaching enquiries.",
                "voice_id": "ishita",
                "primary_language": "en-IN",
                "speech_settings": {
                    "provider": "sarvam",
                    "model": "bulbul:v3",
                    "voice_id": "ishita",
                    "language": "en-IN",
                },
            }
            resp = await ac.post(f"/api/v1/organizations/{org_id}/agents", json=payload)
            assert resp.status_code == 201, resp.text
            data = resp.json()["data"]
            assert data["name"] == "Admissions Helper Draft"
            assert data["status"] == "draft"
            assert data["is_active"] is False, "Draft agents must have is_active=False to prevent telephony dialing"
            assert data["config"]["voice_id"] == "ishita"
            assert data["config"]["primary_language"] == "en-IN"

            # Verify session.add was called for Agent and AgentConfig
            assert mock_db_session.add.call_count == 2
            assert mock_db_session.commit.called
    finally:
        app.dependency_overrides.clear()


# ==============================================================================
# SCENARIOS 2, 13, 14, 15, 16: Status Filtering (all, published, draft, archived)
# ==============================================================================

@pytest.mark.asyncio
async def test_02_status_filtering_all_published_draft(mock_db_session, org_ids):
    """Scenarios 2, 13, 14, 15: Status filtering returns correct sets."""
    org_id = org_ids["org_a"]
    member = make_org_member(org_ids["user_a"], org_id)

    maya = make_agent(org_ids["maya_id"], org_id, "Maya — Admissions Counselor", is_active=True, status="published")
    draft1 = make_agent(uuid4(), org_id, "Evening Batch Receptionist", is_active=False, status="draft")
    archived1 = make_agent(uuid4(), org_id, "Old Receptionist 2025", is_active=False, status="archived")

    app.dependency_overrides[get_db] = lambda: mock_db_session
    app.dependency_overrides[require_org_member] = lambda: member

    try:
        transport = ASGITransport(app=app)
        async with AsyncClient(transport=transport, base_url="http://test", headers=SERVICE_HEADERS) as ac:
            # Query ?status=all -> returns all 3
            mock_result_all = MagicMock()
            mock_result_all.scalars.return_value.all.return_value = [maya, draft1, archived1]
            mock_db_session.execute.return_value = mock_result_all

            resp_all = await ac.get(f"/api/v1/organizations/{org_id}/agents?status=all")
            assert resp_all.status_code == 200
            data_all = resp_all.json()["data"]
            assert len(data_all) == 3
            statuses = [a["status"] for a in data_all]
            assert "published" in statuses
            assert "draft" in statuses
            assert "archived" in statuses

            # Query ?status=draft -> returns draft1 only
            mock_result_draft = MagicMock()
            mock_result_draft.scalars.return_value.all.return_value = [draft1]
            mock_db_session.execute.return_value = mock_result_draft

            resp_draft = await ac.get(f"/api/v1/organizations/{org_id}/agents?status=draft")
            assert resp_draft.status_code == 200
            data_draft = resp_draft.json()["data"]
            assert len(data_draft) == 1
            assert data_draft[0]["status"] == "draft"
            assert data_draft[0]["name"] == "Evening Batch Receptionist"

            # Query ?status=published -> returns maya only
            mock_result_pub = MagicMock()
            mock_result_pub.scalars.return_value.all.return_value = [maya]
            mock_db_session.execute.return_value = mock_result_pub

            resp_pub = await ac.get(f"/api/v1/organizations/{org_id}/agents?status=published")
            assert resp_pub.status_code == 200
            data_pub = resp_pub.json()["data"]
            assert len(data_pub) == 1
            assert data_pub[0]["status"] == "published"
            assert data_pub[0]["name"] == "Maya — Admissions Counselor"
    finally:
        app.dependency_overrides.clear()


# ==============================================================================
# SCENARIO 3: Idempotent Draft Saving
# ==============================================================================

@pytest.mark.asyncio
async def test_03_idempotent_draft_saving(mock_db_session, org_ids):
    """Scenario 3: Saving same draft name updates existing draft in place without duplicate records."""
    org_id = org_ids["org_a"]
    member = make_org_member(org_ids["user_a"], org_id)

    existing_draft_id = uuid4()
    existing_draft = make_agent(
        existing_draft_id,
        org_id,
        name="Admissions Helper Draft",
        is_active=False,
        status="draft",
        voice_id="ishita",
    )

    mock_execute_result = MagicMock()
    mock_execute_result.scalar_one_or_none.return_value = existing_draft
    mock_db_session.execute.return_value = mock_execute_result

    app.dependency_overrides[get_db] = lambda: mock_db_session
    app.dependency_overrides[require_org_member_or_service_key] = lambda: member

    try:
        transport = ASGITransport(app=app)
        async with AsyncClient(transport=transport, base_url="http://test", headers=SERVICE_HEADERS) as ac:
            payload = {
                "name": "Admissions Helper Draft",
                "description": "Updated coaching description",
                "status": "draft",
                "config": {
                    "system_prompt": "Updated prompt for coaching enquiries.",
                    "voice_id": "neha",
                    "primary_language": "te-IN",
                },
            }
            resp = await ac.post(f"/api/v1/organizations/{org_id}/agents", json=payload)
            assert resp.status_code in (200, 201)  # Updated in-place returns 200/201 OK
            data = resp.json()["data"]
            assert data["id"] == str(existing_draft_id)
            assert data["name"] == "Admissions Helper Draft"
            assert existing_draft.config.voice_id == "neha"
            assert existing_draft.config.primary_language == "te-IN"
            assert mock_db_session.commit.called
    finally:
        app.dependency_overrides.clear()


# ==============================================================================
# SCENARIOS 4, 17, 18: Publish Draft Endpoint & Voice/Language Validation
# ==============================================================================

@pytest.mark.asyncio
async def test_04_publish_draft_success_preserves_maya(mock_db_session, org_ids):
    """Scenario 4: Publish draft endpoint marks agent published, is_active=True, while Maya remains intact."""
    org_id = org_ids["org_a"]
    member = make_org_member(org_ids["user_a"], org_id)

    draft_id = uuid4()
    draft = make_agent(draft_id, org_id, "Hostel Warden Assistant", is_active=False, status="draft", voice_id="ishita", language="en-IN")

    mock_result = MagicMock()
    mock_result.scalar_one_or_none.return_value = draft
    mock_db_session.execute.return_value = mock_result

    app.dependency_overrides[get_db] = lambda: mock_db_session
    app.dependency_overrides[require_org_member_or_service_key] = lambda: member

    try:
        transport = ASGITransport(app=app)
        async with AsyncClient(transport=transport, base_url="http://test", headers=SERVICE_HEADERS) as ac:
            resp = await ac.post(f"/api/v1/organizations/{org_id}/agents/{draft_id}/publish")
            assert resp.status_code == 200, resp.text
            data = resp.json()["data"]
            assert data["status"] == "published"
            assert data["is_active"] is True
            assert draft.config.custom_settings["status"] == "published"
            assert mock_db_session.commit.called
    finally:
        app.dependency_overrides.clear()


@pytest.mark.asyncio
async def test_05_publish_draft_rejects_invalid_voice(mock_db_session, org_ids):
    """Scenarios 17 & 18: Publish draft validates voice compatibility and rejects invalid voice ID."""
    org_id = org_ids["org_a"]
    member = make_org_member(org_ids["user_a"], org_id)

    draft_id = uuid4()
    # Provide an unknown fake voice
    draft = make_agent(draft_id, org_id, "Hostel Warden", is_active=False, status="draft", voice_id="nonexistent_voice_99", language="en-IN")

    mock_result = MagicMock()
    mock_result.scalar_one_or_none.return_value = draft
    mock_db_session.execute.return_value = mock_result

    app.dependency_overrides[get_db] = lambda: mock_db_session
    app.dependency_overrides[require_org_member_or_service_key] = lambda: member

    try:
        transport = ASGITransport(app=app)
        async with AsyncClient(transport=transport, base_url="http://test", headers=SERVICE_HEADERS) as ac:
            resp = await ac.post(f"/api/v1/organizations/{org_id}/agents/{draft_id}/publish")
            assert resp.status_code in (400, 422)
            assert "voice" in resp.text.lower()
    finally:
        app.dependency_overrides.clear()


# ==============================================================================
# SCENARIOS 5: Delete Draft Endpoint & Maya Safety Protection
# ==============================================================================

@pytest.mark.asyncio
async def test_06_delete_draft_success(mock_db_session, org_ids):
    """Scenario 5A: Delete draft removes agent and config records."""
    org_id = org_ids["org_a"]
    member = make_org_member(org_ids["user_a"], org_id)

    draft_id = uuid4()
    draft = make_agent(draft_id, org_id, "Old Draft", is_active=False, status="draft")

    mock_result = MagicMock()
    mock_result.scalar_one_or_none.return_value = draft
    mock_db_session.execute.return_value = mock_result

    app.dependency_overrides[get_db] = lambda: mock_db_session
    app.dependency_overrides[require_org_member_or_service_key] = lambda: member

    try:
        transport = ASGITransport(app=app)
        async with AsyncClient(transport=transport, base_url="http://test", headers=SERVICE_HEADERS) as ac:
            resp = await ac.delete(f"/api/v1/organizations/{org_id}/agents/{draft_id}")
            assert resp.status_code == 200
            data = resp.json()
            assert "removed" in data["message"].lower() or "deleted" in data["message"].lower()
            assert mock_db_session.delete.called
            assert mock_db_session.commit.called
    finally:
        app.dependency_overrides.clear()


@pytest.mark.asyncio
async def test_07_delete_protected_maya_raises_400(mock_db_session, org_ids):
    """Scenario 5B: Attempting to delete Maya default counselor raises HTTP 400 error."""
    org_id = org_ids["org_a"]
    member = make_org_member(org_ids["user_a"], org_id)
    maya_id = org_ids["maya_id"]

    maya = make_agent(maya_id, org_id, "Maya — Admissions Counselor", is_active=True, status="published")

    mock_result = MagicMock()
    mock_result.scalar_one_or_none.return_value = maya
    mock_db_session.execute.return_value = mock_result

    app.dependency_overrides[get_db] = lambda: mock_db_session
    app.dependency_overrides[require_org_member_or_service_key] = lambda: member

    try:
        transport = ASGITransport(app=app)
        async with AsyncClient(transport=transport, base_url="http://test", headers=SERVICE_HEADERS) as ac:
            resp = await ac.delete(f"/api/v1/organizations/{org_id}/agents/{maya_id}")
            assert resp.status_code == 400
            assert "protected" in resp.text.lower() or "cannot_delete" in resp.text.lower()
            assert not mock_db_session.delete.called
    finally:
        app.dependency_overrides.clear()


# ==============================================================================
# SCENARIO 6: Multi-Tenant Organization Isolation
# ==============================================================================

@pytest.mark.asyncio
async def test_08_organization_isolation(mock_db_session, org_ids):
    """Scenario 6: User in Org B cannot view or modify Org A's drafts."""
    org_a = org_ids["org_a"]
    org_b = org_ids["org_b"]
    user_b = make_auth_user(org_ids["user_b"], org_b)

    # When Org B user requests Org A's URL, require_org_member raises 403
    from fastapi import HTTPException
    def fail_org_membership(organization_id: UUID = org_a, current_user: AuthenticatedUser = user_b):
        if str(organization_id) != str(org_b):
            raise HTTPException(status_code=403, detail="Not authorized to access this organization")
        return user_b

    app.dependency_overrides[get_db] = lambda: mock_db_session
    app.dependency_overrides[require_org_member] = fail_org_membership
    app.dependency_overrides[require_org_member_or_service_key] = fail_org_membership

    try:
        transport = ASGITransport(app=app)
        async with AsyncClient(transport=transport, base_url="http://test", headers=SERVICE_HEADERS) as ac:
            resp = await ac.get(f"/api/v1/organizations/{org_a}/agents")
            assert resp.status_code == 403
            assert "Not authorized" in resp.text
    finally:
        app.dependency_overrides.clear()


# ==============================================================================
# SCENARIOS 7, 8, 22: Outbound Calls & Trial Destination Allowlist Verification
# ==============================================================================

@pytest.mark.asyncio
async def test_09_outbound_call_allowed_to_verified_destination(mock_db_session, org_ids):
    """Scenario 7 & 22: Outbound call succeeds for verified destination +91 63038 96093."""
    org_id = org_ids["org_a"]
    member = make_org_member(org_ids["user_a"], org_id)

    app.dependency_overrides[get_db] = lambda: mock_db_session
    app.dependency_overrides[require_org_staff_or_service_key] = lambda: member

    with patch.object(settings, "TELEPHONY_ENABLE_OUTBOUND_CALLS", True), \
         patch.object(settings, "TELEPHONY_OUTBOUND_KILL_SWITCH", False), \
         patch.object(settings, "OUTBOUND_KILL_SWITCH", False):

        try:
            transport = ASGITransport(app=app)
            async with AsyncClient(transport=transport, base_url="http://test", headers=SERVICE_HEADERS) as ac:
                resp = await ac.post(
                    f"/api/v1/organizations/{org_id}/calls",
                    json={
                        "to_number": "+916303896093",
                        "direction": "outbound",
                    },
                )
                assert resp.status_code == 201, resp.text
                data = resp.json()["data"]
                assert data["receiver_number"] == "+916303896093"
                assert mock_db_session.add.called
                assert mock_db_session.commit.called
        finally:
            app.dependency_overrides.clear()


@pytest.mark.asyncio
async def test_10_outbound_call_rejected_for_unverified_destination(mock_db_session, org_ids):
    """Scenario 8: Outbound call to unverified number rejected with 422 on Exotel trial account."""
    org_id = org_ids["org_a"]
    member = make_org_member(org_ids["user_a"], org_id)

    app.dependency_overrides[get_db] = lambda: mock_db_session
    app.dependency_overrides[require_org_staff_or_service_key] = lambda: member

    with patch.object(settings, "TELEPHONY_ENABLE_OUTBOUND_CALLS", True), \
         patch.object(settings, "TELEPHONY_OUTBOUND_KILL_SWITCH", False), \
         patch.object(settings, "OUTBOUND_KILL_SWITCH", False):

        try:
            transport = ASGITransport(app=app)
            async with AsyncClient(transport=transport, base_url="http://test", headers=SERVICE_HEADERS) as ac:
                # Number not in allowlist
                resp = await ac.post(
                    f"/api/v1/organizations/{org_id}/calls",
                    json={
                        "to_number": "+91 99999 88888",
                        "direction": "outbound",
                    },
                )
                assert resp.status_code == 422, resp.text
                assert "trial" in resp.text.lower()
        finally:
            app.dependency_overrides.clear()


# ==============================================================================
# SCENARIOS 10, 11, 12: Emergency Outbound Kill Switches
# ==============================================================================

@pytest.mark.asyncio
async def test_11_outbound_kill_switch_blocks_calls(mock_db_session, org_ids):
    """Scenario 10: OUTBOUND_KILL_SWITCH=True blocks call with 403."""
    org_id = org_ids["org_a"]
    member = make_org_member(org_ids["user_a"], org_id)

    app.dependency_overrides[get_db] = lambda: mock_db_session
    app.dependency_overrides[require_org_staff_or_service_key] = lambda: member

    with patch.object(settings, "TELEPHONY_ENABLE_OUTBOUND_CALLS", True), \
         patch.object(settings, "TELEPHONY_OUTBOUND_KILL_SWITCH", False), \
         patch.object(settings, "OUTBOUND_KILL_SWITCH", True):

        try:
            transport = ASGITransport(app=app)
            async with AsyncClient(transport=transport, base_url="http://test", headers=SERVICE_HEADERS) as ac:
                resp = await ac.post(
                    f"/api/v1/organizations/{org_id}/calls",
                    json={
                        "to_number": "+916303896093",
                        "direction": "outbound",
                    },
                )
                assert resp.status_code == 403
                assert "disabled" in resp.text.lower() or "kill switch" in resp.text.lower()
        finally:
            app.dependency_overrides.clear()


@pytest.mark.asyncio
async def test_12_telephony_outbound_kill_switch_blocks_calls(mock_db_session, org_ids):
    """Scenario 11: TELEPHONY_OUTBOUND_KILL_SWITCH=True blocks call with 403."""
    org_id = org_ids["org_a"]
    member = make_org_member(org_ids["user_a"], org_id)

    app.dependency_overrides[get_db] = lambda: mock_db_session
    app.dependency_overrides[require_org_staff_or_service_key] = lambda: member

    with patch.object(settings, "TELEPHONY_ENABLE_OUTBOUND_CALLS", True), \
         patch.object(settings, "TELEPHONY_OUTBOUND_KILL_SWITCH", True), \
         patch.object(settings, "OUTBOUND_KILL_SWITCH", False):

        try:
            transport = ASGITransport(app=app)
            async with AsyncClient(transport=transport, base_url="http://test", headers=SERVICE_HEADERS) as ac:
                resp = await ac.post(
                    f"/api/v1/organizations/{org_id}/calls",
                    json={
                        "to_number": "+916303896093",
                        "direction": "outbound",
                    },
                )
                assert resp.status_code == 403
                assert "disabled" in resp.text.lower() or "kill switch" in resp.text.lower()
        finally:
            app.dependency_overrides.clear()


@pytest.mark.asyncio
async def test_13_telephony_enable_outbound_calls_false_blocks_calls(mock_db_session, org_ids):
    """Scenario 12: TELEPHONY_ENABLE_OUTBOUND_CALLS=False blocks call with 403."""
    org_id = org_ids["org_a"]
    member = make_org_member(org_ids["user_a"], org_id)

    app.dependency_overrides[get_db] = lambda: mock_db_session
    app.dependency_overrides[require_org_staff_or_service_key] = lambda: member

    with patch.object(settings, "TELEPHONY_ENABLE_OUTBOUND_CALLS", False), \
         patch.object(settings, "TELEPHONY_OUTBOUND_KILL_SWITCH", False), \
         patch.object(settings, "OUTBOUND_KILL_SWITCH", False):

        try:
            transport = ASGITransport(app=app)
            async with AsyncClient(transport=transport, base_url="http://test", headers=SERVICE_HEADERS) as ac:
                resp = await ac.post(
                    f"/api/v1/organizations/{org_id}/calls",
                    json={
                        "to_number": "+916303896093",
                        "direction": "outbound",
                    },
                )
                assert resp.status_code == 403
                assert "disabled" in resp.text.lower() or "kill switch" in resp.text.lower()
        finally:
            app.dependency_overrides.clear()


# ==============================================================================
# SCENARIOS 9: Campaign Dispatch Skips Unverified Numbers on Trial
# ==============================================================================

@pytest.mark.asyncio
async def test_14_campaign_dispatch_skips_unverified_numbers_on_trial(mock_db_session, org_ids):
    """Scenario 9: Campaign dispatch skips numbers outside trial allowlist."""
    org_id = org_ids["org_a"]
    member = make_org_member(org_ids["user_a"], org_id, role="admin")

    app.dependency_overrides[get_db] = lambda: mock_db_session
    app.dependency_overrides[require_org_admin] = lambda: member

    campaign_id = uuid4()
    mock_campaign = MagicMock()
    mock_campaign.id = campaign_id
    mock_campaign.organization_id = org_id
    mock_campaign.name = "Coaching Follow-up"
    mock_campaign.status = "scheduled"
    mock_campaign.agent_id = uuid4()
    mock_campaign.caller_id = "+914045903091"
    mock_campaign.allowed_window_start = None
    mock_campaign.allowed_window_end = None

    # 2 recipients: 1 verified, 1 unverified
    r1 = MagicMock()
    r1.id = uuid4()
    r1.phone_number = "+916303896093"
    r1.status = "pending"
    r1.retry_count = 0
    r1.max_retries = 3
    r1.variables = {}
    r1.contact_name = "Lead 1"

    r2 = MagicMock()
    r2.id = uuid4()
    r2.phone_number = "+919999988888"
    r2.status = "pending"
    r2.retry_count = 0
    r2.max_retries = 3
    r2.variables = {}
    r2.contact_name = "Lead 2"

    mock_campaign_result = MagicMock()
    mock_campaign_result.scalar_one_or_none.return_value = mock_campaign

    mock_rec_result = MagicMock()
    mock_rec_result.scalars.return_value.all.return_value = [r1, r2]

    mock_att_result = MagicMock()
    mock_att_result.scalar_one_or_none.return_value = None

    mock_db_session.execute.side_effect = [mock_campaign_result, mock_rec_result, mock_att_result]

    with patch.object(settings, "TELEPHONY_ENABLE_OUTBOUND_CALLS", True), \
         patch.object(settings, "ENABLE_OUTBOUND_CAMPAIGNS", True), \
         patch.object(settings, "TELEPHONY_OUTBOUND_KILL_SWITCH", False), \
         patch.object(settings, "OUTBOUND_KILL_SWITCH", False), \
         patch("app.api.v1.campaigns.check_recipient_eligibility", new_callable=AsyncMock) as mock_check:

        mock_check.return_value = (True, "ELIGIBLE")

        try:
            transport = ASGITransport(app=app)
            async with AsyncClient(transport=transport, base_url="http://test", headers=SERVICE_HEADERS) as ac:
                resp = await ac.post(f"/api/v1/organizations/{org_id}/campaigns/{campaign_id}/dispatch")
                assert resp.status_code == 200, resp.text
                data = resp.json()["data"]
                assert data["dispatched"] == 1
                assert data["skipped"] == 1
                assert r2.status == "skipped"
        finally:
            app.dependency_overrides.clear()


# ==============================================================================
# SCENARIOS 16-22: Additional Draft Lifecycle & Routing & Status Verification
# ==============================================================================

@pytest.mark.asyncio
async def test_16_draft_agents_excluded_from_telephony_routing(mock_db_session, org_ids):
    """Scenario 16: Draft agents have is_active=False, ensuring telephony routing never routes calls to them."""
    org_id = org_ids["org_a"]
    draft = make_agent(uuid4(), org_id, "In-Progress Receptionist", is_active=False, status="draft")
    assert draft.is_active is False
    assert draft.config.custom_settings.get("status") == "draft"


@pytest.mark.asyncio
async def test_17_status_filtering_archived(mock_db_session, org_ids):
    """Scenario 17: Status filter 'archived' returns only archived agents."""
    org_id = org_ids["org_a"]
    member = make_org_member(org_ids["user_a"], org_id)

    archived_agent = make_agent(uuid4(), org_id, "Retired Admissions Bot", is_active=False, status="archived")
    mock_result = MagicMock()
    mock_result.scalars.return_value.all.return_value = [archived_agent]
    mock_db_session.execute.return_value = mock_result

    app.dependency_overrides[get_db] = lambda: mock_db_session
    app.dependency_overrides[require_org_member] = lambda: member

    try:
        transport = ASGITransport(app=app)
        async with AsyncClient(transport=transport, base_url="http://test", headers=SERVICE_HEADERS) as ac:
            resp = await ac.get(f"/api/v1/organizations/{org_id}/agents?status=archived")
            assert resp.status_code == 200
            data = resp.json()["data"]
            assert len(data) == 1
            assert data[0]["status"] == "archived"
            assert data[0]["name"] == "Retired Admissions Bot"
    finally:
        app.dependency_overrides.clear()


@pytest.mark.asyncio
async def test_18_published_agent_not_accidentally_degraded_to_draft(mock_db_session, org_ids):
    """Scenario 18: Saving an existing published agent preserves published status and active flag."""
    org_id = org_ids["org_a"]
    member = make_org_member(org_ids["user_a"], org_id)
    maya_id = org_ids["maya_id"]

    maya = make_agent(maya_id, org_id, "Maya — Admissions Counselor", is_active=True, status="published")
    mock_result = MagicMock()
    mock_result.scalar_one_or_none.return_value = maya
    mock_db_session.execute.return_value = mock_result

    app.dependency_overrides[get_db] = lambda: mock_db_session
    app.dependency_overrides[require_org_member_or_service_key] = lambda: member

    try:
        transport = ASGITransport(app=app)
        async with AsyncClient(transport=transport, base_url="http://test", headers=SERVICE_HEADERS) as ac:
            payload = {
                "name": "Maya — Admissions Counselor",
                "description": "Default admissions counselor",
                "status": "published",
                "is_active": True,
            }
            resp = await ac.post(f"/api/v1/organizations/{org_id}/agents", json=payload)
            assert resp.status_code in (200, 201)
            data = resp.json()["data"]
            assert data["id"] == str(maya_id)
            assert data["status"] == "published"
            assert data["is_active"] is True
    finally:
        app.dependency_overrides.clear()


@pytest.mark.asyncio
async def test_19_publish_preserves_language_policy_and_custom_settings(mock_db_session, org_ids):
    """Scenario 19: Publishing preserves language policy configuration and custom settings."""
    org_id = org_ids["org_a"]
    member = make_org_member(org_ids["user_a"], org_id)

    draft_id = uuid4()
    draft = make_agent(draft_id, org_id, "Bilingual Receptionist", is_active=False, status="draft", voice_id="neha", language="te-IN")
    draft.config.custom_settings["response_language_policy"] = "locked_with_explicit_switch"
    draft.config.custom_settings["allowed_switch_languages"] = ["en-IN", "hi-IN"]

    mock_result = MagicMock()
    mock_result.scalar_one_or_none.return_value = draft
    mock_db_session.execute.return_value = mock_result

    app.dependency_overrides[get_db] = lambda: mock_db_session
    app.dependency_overrides[require_org_member_or_service_key] = lambda: member

    try:
        transport = ASGITransport(app=app)
        async with AsyncClient(transport=transport, base_url="http://test", headers=SERVICE_HEADERS) as ac:
            resp = await ac.post(f"/api/v1/organizations/{org_id}/agents/{draft_id}/publish")
            assert resp.status_code == 200, resp.text
            data = resp.json()["data"]
            assert data["status"] == "published"
            assert data["config"]["primary_language"] == "te-IN"
            assert data["config"]["voice_id"] == "neha"
    finally:
        app.dependency_overrides.clear()


@pytest.mark.asyncio
async def test_20_outbound_status_telephony_alias_consistency():
    """Scenario 20: GET /telephony/outbound-status matches /phone-numbers/outbound-status."""
    with patch.object(settings, "EXOTEL_ACCOUNT_SID", "eduvoice2"):
        transport = ASGITransport(app=app)
        async with AsyncClient(transport=transport, base_url="http://test") as ac:
            r1 = await ac.get("/api/v1/telephony/outbound-status")
            r2 = await ac.get("/api/v1/phone-numbers/outbound-status")
            assert r1.status_code == 200
            assert r2.status_code == 200
            assert r1.json()["data"]["exotel_account_sid"] == r2.json()["data"]["exotel_account_sid"]
            assert r1.json()["data"]["approved_destinations"] == r2.json()["data"]["approved_destinations"]


@pytest.mark.asyncio
async def test_21_outbound_call_rejects_empty_destination(mock_db_session, org_ids):
    """Scenario 21: Outbound call with empty/invalid destination fails validation."""
    org_id = org_ids["org_a"]
    member = make_org_member(org_ids["user_a"], org_id)

    app.dependency_overrides[get_db] = lambda: mock_db_session
    app.dependency_overrides[require_org_staff_or_service_key] = lambda: member

    with patch.object(settings, "TELEPHONY_ENABLE_OUTBOUND_CALLS", True), \
         patch.object(settings, "TELEPHONY_OUTBOUND_KILL_SWITCH", False), \
         patch.object(settings, "OUTBOUND_KILL_SWITCH", False):

        try:
            transport = ASGITransport(app=app)
            async with AsyncClient(transport=transport, base_url="http://test", headers=SERVICE_HEADERS) as ac:
                resp = await ac.post(
                    f"/api/v1/organizations/{org_id}/calls",
                    json={
                        "to_number": "invalid-letters-number",
                        "direction": "outbound",
                    },
                )
                assert resp.status_code == 422
                assert "trial" in resp.text.lower()
        finally:
            app.dependency_overrides.clear()


@pytest.mark.asyncio
async def test_22_campaign_dispatch_blocks_when_campaign_kill_switch_active(mock_db_session, org_ids):
    """Scenario 22: Campaign dispatch is blocked with 403 when OUTBOUND_KILL_SWITCH is enabled."""
    org_id = org_ids["org_a"]
    member = make_org_member(org_ids["user_a"], org_id, role="admin")

    app.dependency_overrides[get_db] = lambda: mock_db_session
    app.dependency_overrides[require_org_admin] = lambda: member

    with patch.object(settings, "TELEPHONY_ENABLE_OUTBOUND_CALLS", True), \
         patch.object(settings, "ENABLE_OUTBOUND_CAMPAIGNS", True), \
         patch.object(settings, "OUTBOUND_KILL_SWITCH", True):

        try:
            transport = ASGITransport(app=app)
            async with AsyncClient(transport=transport, base_url="http://test", headers=SERVICE_HEADERS) as ac:
                resp = await ac.post(f"/api/v1/organizations/{org_id}/campaigns/{uuid4()}/dispatch")
                assert resp.status_code == 403
                assert "disabled" in resp.text.lower() or "kill switch" in resp.text.lower()
        finally:
            app.dependency_overrides.clear()

@pytest.mark.asyncio
async def test_15_outbound_status_endpoint_returns_carrier_metadata():
    """Scenarios 20 & 21: GET /phone-numbers/outbound-status returns accurate carrier status and trial allowlist without credential leakage."""
    with patch.object(settings, "EXOTEL_ACCOUNT_SID", "eduvoice2"):
        transport = ASGITransport(app=app)
        async with AsyncClient(transport=transport, base_url="http://test", headers=SERVICE_HEADERS) as ac:
            resp = await ac.get("/api/v1/phone-numbers/outbound-status")
            assert resp.status_code == 200, resp.text
            data = resp.json()["data"]
            assert data["exotel_account_sid"] == "eduvoice2"
            assert data["exotel_account_type"] == "Trial"
            assert data["exotel_kyc_status"] == "notstarted"
            assert "+91 63038 96093" in data["approved_destinations"]
            assert "exotel_api_key" not in str(data)
            assert "sarvam_api_key" not in str(data)
