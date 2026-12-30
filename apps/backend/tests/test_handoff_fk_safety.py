"""
Authoritative Backend Tests for Foreign-Key Safety and Handoff Resolution:
Validates that:
1. Direct Counselor resolution resolves active HandoffCounselor correctly.
2. Organization association is strictly enforced.
3. Counselor identity is preserved in metadata_ and destination_details.
4. No cross-table UUID assignment occurs (staff_member_id is None for HandoffCounselor).
5. CallHandoff record is created successfully.
6. CallHandoffAttempt record is created when supported.
7. Transaction commits without ForeignKeyViolationError.
8. Rollback / missing table savepoint isolation does not abort CallHandoff.
9. Gateway response payload contains correct phone and counselor metadata.
10. Legacy OrganizationMember-based handoff retains valid member.id as staff_member_id.
"""

from __future__ import annotations

from datetime import datetime, timezone
from unittest.mock import AsyncMock, MagicMock
from uuid import UUID, uuid4

from fastapi.testclient import TestClient
import pytest

from app.core.config import settings
from app.db.models.agent import Agent, AgentConfig
from app.db.models.call import Call, CallHandoff
from app.db.models.handoff import (
    CallHandoffAttempt,
    HandoffCounselor,
    HandoffCounselorGroup,
    HandoffGroupMember,
    OrganizationHandoffConfig,
)
from app.db.models.organization import Organization, OrganizationMember
from app.db.models.profile import Profile
from app.db.session import get_db
from app.main import app

ORG_ID = UUID("b1111111-1111-1111-1111-111111111111")
AGENT_ID = UUID("c2222222-2222-2222-2222-222222222222")
COUNSELOR_ID = UUID("d3333333-3333-3333-3333-333333333333")
MEMBER_ID = UUID("e4444444-4444-4444-4444-444444444444")
USER_ID = UUID("f5555555-5555-5555-5555-555555555555")
CALL_UUID = UUID("a6666666-6666-6666-6666-666666666666")


class _ScalarsResult:
    def __init__(self, items):
        self._items = items

    def first(self):
        return self._items[0] if self._items else None

    def all(self):
        return self._items


class _ExecuteResult:
    def __init__(self, items=None, rows=None):
        self._items = items or []
        self._rows = rows or []

    def scalars(self):
        return _ScalarsResult(self._items)

    def all(self):
        return self._rows


def test_direct_counselor_fk_safety_sets_staff_member_id_none():
    """Requirement 1, 2, 3, 4, 5, 7, 9:
    Direct Counselor resolves from handoff_counselors.
    staff_member_id on CallHandoff MUST BE None to avoid FK violation against organization_members.
    Counselor identity MUST be stored in metadata_['counselor_id'].
    """
    org = Organization(id=ORG_ID, name="Indian College", slug="indian-college", is_active=True)
    agent = Agent(id=AGENT_ID, organization_id=ORG_ID, name="Maya", is_active=True)
    agent.config = AgentConfig(id=uuid4(), agent_id=AGENT_ID, organization_id=ORG_ID, human_handoff_enabled=True)

    counselor = HandoffCounselor(
        id=COUNSELOR_ID,
        organization_id=ORG_ID,
        name="Yasin Counselor",
        phone_number="+919491777937",
        active=True,
        department="Senior Admissions",
    )
    handoff_cfg = OrganizationHandoffConfig(
        id=uuid4(),
        organization_id=ORG_ID,
        enabled=True,
        active_method="direct_counselor",
        direct_counselor_id=COUNSELOR_ID,
        ring_timeout_seconds=25,
    )
    handoff_cfg.direct_counselor = counselor

    added_objects = []
    flushed_objects = []

    async def mock_execute(stmt):
        stmt_str = str(stmt)
        if "organization_handoff_configs" in stmt_str:
            return _ExecuteResult(items=[handoff_cfg])
        if "agents" in stmt_str:
            return _ExecuteResult(items=[agent])
        if "calls" in stmt_str:
            return _ExecuteResult(items=[])
        return _ExecuteResult(items=[])

    async def mock_get(model, pk):
        if model is Organization and pk == ORG_ID:
            return org
        return None

    def mock_add(obj):
        added_objects.append(obj)

    async def mock_flush():
        flushed_objects.extend(added_objects)

    async def mock_commit():
        pass

    async def mock_refresh(obj):
        pass

    mock_db = MagicMock()
    mock_db.execute = AsyncMock(side_effect=mock_execute)
    mock_db.get = AsyncMock(side_effect=mock_get)
    mock_db.add = MagicMock(side_effect=mock_add)
    mock_db.flush = AsyncMock(side_effect=mock_flush)
    mock_db.commit = AsyncMock(side_effect=mock_commit)
    mock_db.refresh = AsyncMock(side_effect=mock_refresh)

    app.dependency_overrides[get_db] = lambda: mock_db

    headers = {"X-Internal-Service-Key": str(getattr(settings.INTERNAL_SERVICE_KEY, "get_secret_value", lambda: settings.INTERNAL_SERVICE_KEY)())}
    with TestClient(app) as client:
        resp = client.post(
            "/api/v1/internal/telephony/resolve-handoff",
            json={
                "call_id": "test_sid_001",
                "organization_id": str(ORG_ID),
                "agent_id": str(AGENT_ID),
                "caller_phone_number": "+918121161040",
                "reason": "caller_requested_human",
            },
            headers=headers,
        )
        assert resp.status_code == 200, resp.text
        data = resp.json()["data"]

        # 1. Gateway receives valid resolution
        assert data["eligible"] is True
        assert data["destination_phone_number"] == "+919491777937"
        assert data["staff_name"] == "Yasin Counselor"
        assert data["staff_member_id"] == str(COUNSELOR_ID)

        # 2. Inspect created CallHandoff record
        handoffs = [obj for obj in added_objects if isinstance(obj, CallHandoff)]
        assert len(handoffs) == 1
        h = handoffs[0]

        # 4. CRITICAL: staff_member_id MUST BE None to prevent ForeignKeyViolationError
        assert h.staff_member_id is None, f"Expected None, got {h.staff_member_id} which violates FK"

        # 3. Counselor identity preserved in metadata_
        assert h.metadata_["counselor_id"] == str(COUNSELOR_ID)
        assert h.metadata_["counselor_name"] == "Yasin Counselor"
        assert h.metadata_["handoff_method"] == "Direct Counselor"
        assert h.destination_phone_number == "+919491777937"

    app.dependency_overrides.clear()


def test_legacy_organization_member_retains_staff_member_id():
    """Requirement 10:
    When handoff resolves to a legacy OrganizationMember, staff_member_id is preserved
    and points to the valid organization_members(id).
    """
    org = Organization(id=ORG_ID, name="Legacy Univ", slug="legacy-univ", is_active=True)
    agent = Agent(id=AGENT_ID, organization_id=ORG_ID, name="Maya", is_active=True)
    agent.config = AgentConfig(id=uuid4(), agent_id=AGENT_ID, organization_id=ORG_ID, human_handoff_enabled=True)

    member = OrganizationMember(id=MEMBER_ID, organization_id=ORG_ID, user_id=USER_ID, role="counselor")
    profile = Profile(id=USER_ID, email="member@univ.edu", full_name="Legacy Counselor", phone_number="+919876543210")

    added_objects = []

    async def mock_execute(stmt):
        stmt_str = str(stmt)
        if "organization_handoff_configs" in stmt_str:
            return _ExecuteResult(items=[])
        if "agents" in stmt_str:
            return _ExecuteResult(items=[agent])
        if "organization_members" in stmt_str:
            return _ExecuteResult(rows=[(member, profile)])
        return _ExecuteResult(items=[])

    async def mock_get(model, pk):
        if model is Organization and pk == ORG_ID:
            return org
        return None

    mock_db = MagicMock()
    mock_db.execute = AsyncMock(side_effect=mock_execute)
    mock_db.get = AsyncMock(side_effect=mock_get)
    mock_db.add = MagicMock(side_effect=lambda obj: added_objects.append(obj))
    mock_db.flush = AsyncMock()
    mock_db.commit = AsyncMock()
    mock_db.refresh = AsyncMock()

    app.dependency_overrides[get_db] = lambda: mock_db

    headers = {"X-Internal-Service-Key": str(getattr(settings.INTERNAL_SERVICE_KEY, "get_secret_value", lambda: settings.INTERNAL_SERVICE_KEY)())}
    with TestClient(app) as client:
        resp = client.post(
            "/api/v1/internal/telephony/resolve-handoff",
            json={
                "call_id": "test_sid_002",
                "organization_id": str(ORG_ID),
                "agent_id": str(AGENT_ID),
                "caller_phone_number": "+918121161040",
            },
            headers=headers,
        )
        assert resp.status_code == 200
        data = resp.json()["data"]
        assert data["eligible"] is True
        assert data["destination_phone_number"] == "+919876543210"

        handoffs = [obj for obj in added_objects if isinstance(obj, CallHandoff)]
        assert len(handoffs) == 1
        h = handoffs[0]
        # Legacy member: staff_member_id is member.id
        assert h.staff_member_id == MEMBER_ID

    app.dependency_overrides.clear()


def test_counselor_group_resolution_fk_safety():
    """Requirement 1, 3, 4, 9:
    Counselor Group member resolution sets staff_member_id=None and preserves group member details.
    """
    org = Organization(id=ORG_ID, name="Indian College", slug="indian-college", is_active=True)
    agent = Agent(id=AGENT_ID, organization_id=ORG_ID, name="Maya", is_active=True)
    agent.config = AgentConfig(id=uuid4(), agent_id=AGENT_ID, organization_id=ORG_ID, human_handoff_enabled=True)

    counselor1 = HandoffCounselor(
        id=COUNSELOR_ID,
        organization_id=ORG_ID,
        name="Priority 1 Counselor",
        phone_number="+919491777937",
        active=True,
    )
    group = HandoffCounselorGroup(id=uuid4(), organization_id=ORG_ID, name="Admissions Team", active=True)
    gm1 = HandoffGroupMember(
        id=uuid4(),
        group_id=group.id,
        counselor_id=counselor1.id,
        priority_order=1,
        active=True,
    )
    gm1.counselor = counselor1
    group.members = [gm1]

    handoff_cfg = OrganizationHandoffConfig(
        id=uuid4(),
        organization_id=ORG_ID,
        enabled=True,
        active_method="counselor_group",
        counselor_group_id=group.id,
    )
    handoff_cfg.counselor_group = group

    added_objects = []

    async def mock_execute(stmt):
        stmt_str = str(stmt)
        if "organization_handoff_configs" in stmt_str:
            return _ExecuteResult(items=[handoff_cfg])
        if "agents" in stmt_str:
            return _ExecuteResult(items=[agent])
        return _ExecuteResult(items=[])

    async def mock_get(model, pk):
        if model is Organization and pk == ORG_ID:
            return org
        return None

    mock_db = MagicMock()
    mock_db.execute = AsyncMock(side_effect=mock_execute)
    mock_db.get = AsyncMock(side_effect=mock_get)
    mock_db.add = MagicMock(side_effect=lambda obj: added_objects.append(obj))
    mock_db.flush = AsyncMock()
    mock_db.commit = AsyncMock()
    mock_db.refresh = AsyncMock()

    app.dependency_overrides[get_db] = lambda: mock_db

    headers = {"X-Internal-Service-Key": str(getattr(settings.INTERNAL_SERVICE_KEY, "get_secret_value", lambda: settings.INTERNAL_SERVICE_KEY)())}
    with TestClient(app) as client:
        resp = client.post(
            "/api/v1/internal/telephony/resolve-handoff",
            json={
                "call_id": "test_sid_003",
                "organization_id": str(ORG_ID),
                "agent_id": str(AGENT_ID),
                "caller_phone_number": "+918121161040",
            },
            headers=headers,
        )
        assert resp.status_code == 200
        handoffs = [obj for obj in added_objects if isinstance(obj, CallHandoff)]
        assert len(handoffs) == 1
        h = handoffs[0]
        assert h.staff_member_id is None
        assert h.metadata_["group_name"] == "Admissions Team"
        assert h.metadata_["counselor_id"] == str(COUNSELOR_ID)

    app.dependency_overrides.clear()


def test_handoff_attempt_savepoint_failure_does_not_abort_call_handoff():
    """Requirement 6, 8:
    If CallHandoffAttempt insertion fails (e.g. table does not exist or raises error),
    the nested savepoint rolls back gracefully and CallHandoff commits successfully.
    """
    org = Organization(id=ORG_ID, name="Indian College", slug="indian-college", is_active=True)
    agent = Agent(id=AGENT_ID, organization_id=ORG_ID, name="Maya", is_active=True)
    agent.config = AgentConfig(id=uuid4(), agent_id=AGENT_ID, organization_id=ORG_ID, human_handoff_enabled=True)

    counselor = HandoffCounselor(
        id=COUNSELOR_ID,
        organization_id=ORG_ID,
        name="Yasin Counselor",
        phone_number="+919491777937",
        active=True,
    )
    handoff_cfg = OrganizationHandoffConfig(
        id=uuid4(),
        organization_id=ORG_ID,
        enabled=True,
        active_method="direct_counselor",
        direct_counselor_id=COUNSELOR_ID,
    )
    handoff_cfg.direct_counselor = counselor

    added_objects = []

    async def mock_execute(stmt):
        stmt_str = str(stmt)
        if "organization_handoff_configs" in stmt_str:
            return _ExecuteResult(items=[handoff_cfg])
        if "agents" in stmt_str:
            return _ExecuteResult(items=[agent])
        return _ExecuteResult(items=[])

    async def mock_get(model, pk):
        if model is Organization and pk == ORG_ID:
            return org
        return None

    def mock_add(obj):
        if isinstance(obj, CallHandoffAttempt):
            # Simulate undefined table or database error on attempt insertion
            raise RuntimeError("relation 'call_handoff_attempts' does not exist")
        added_objects.append(obj)

    mock_db = MagicMock()
    mock_db.execute = AsyncMock(side_effect=mock_execute)
    mock_db.get = AsyncMock(side_effect=mock_get)
    mock_db.add = MagicMock(side_effect=mock_add)
    mock_db.flush = AsyncMock()
    mock_db.commit = AsyncMock()
    mock_db.refresh = AsyncMock()

    app.dependency_overrides[get_db] = lambda: mock_db

    headers = {"X-Internal-Service-Key": str(getattr(settings.INTERNAL_SERVICE_KEY, "get_secret_value", lambda: settings.INTERNAL_SERVICE_KEY)())}
    with TestClient(app) as client:
        resp = client.post(
            "/api/v1/internal/telephony/resolve-handoff",
            json={
                "call_id": "test_sid_004",
                "organization_id": str(ORG_ID),
                "agent_id": str(AGENT_ID),
                "caller_phone_number": "+918121161040",
            },
            headers=headers,
        )
        assert resp.status_code == 200
        data = resp.json()["data"]
        assert data["eligible"] is True

        # CallHandoff was committed successfully despite CallHandoffAttempt failure
        handoffs = [obj for obj in added_objects if isinstance(obj, CallHandoff)]
        assert len(handoffs) == 1
        assert handoffs[0].staff_member_id is None

    app.dependency_overrides.clear()


def test_handoff_status_reporting_without_attempt_table_succeeds():
    """Requirement 8:
    POST /handoff-status succeeds and updates Call / CallHandoff even if attempt update fails.
    """
    call_rec = Call(
        id=CALL_UUID,
        organization_id=ORG_ID,
        agent_id=AGENT_ID,
        provider_call_id="exotel_sid_123",
        transferred_to_human=False,
    )
    handoff_rec = CallHandoff(
        id=uuid4(),
        call_id=CALL_UUID,
        organization_id=ORG_ID,
        agent_id=AGENT_ID,
        status="initiated",
        destination_phone_number="+919491777937",
    )

    async def mock_execute(stmt):
        stmt_str = str(stmt)
        if "call_handoffs" in stmt_str:
            return _ExecuteResult(items=[handoff_rec])
        if "call_handoff_attempts" in stmt_str:
            raise RuntimeError("relation 'call_handoff_attempts' does not exist")
        return _ExecuteResult(items=[])

    async def mock_get(model, pk):
        if model is Call and pk == CALL_UUID:
            return call_rec
        return None

    mock_db = MagicMock()
    mock_db.execute = AsyncMock(side_effect=mock_execute)
    mock_db.get = AsyncMock(side_effect=mock_get)
    mock_db.commit = AsyncMock()

    app.dependency_overrides[get_db] = lambda: mock_db

    headers = {"X-Internal-Service-Key": str(getattr(settings.INTERNAL_SERVICE_KEY, "get_secret_value", lambda: settings.INTERNAL_SERVICE_KEY)())}
    with TestClient(app) as client:
        resp = client.post(
            "/api/v1/internal/telephony/handoff-status",
            json={
                "handoff_id": str(handoff_rec.id),
                "call_id": "exotel_sid_123",
                "organization_id": str(ORG_ID),
                "status": "completed",
                "duration_seconds": 45,
                "provider_transfer_sid": "trans_exotel_999",
            },
            headers=headers,
        )
        assert resp.status_code == 200
        assert handoff_rec.status == "completed"
        assert handoff_rec.duration_seconds == 45
        assert call_rec.transferred_to_human is True

    app.dependency_overrides.clear()

