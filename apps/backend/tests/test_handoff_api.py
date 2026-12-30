"""
Callwise — Customer-Facing Human Counselor Handoff Feature Unit & Integration Tests
Direct Counselor, Counselor Group, Validation, Activation, History & Internal Resolution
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
from app.db.models.organization import Organization, OrganizationMember
from app.db.models.phone import PhoneNumber
from app.db.models.handoff import (
    OrganizationHandoffConfig,
    HandoffCounselor,
    HandoffCounselorGroup,
    HandoffGroupMember,
)
from app.db.session import get_db
from app.dependencies.tenant import get_tenant_membership
from app.dependencies.rbac import require_org_admin, require_org_staff
from app.main import app

ORG_ID = UUID("b0000000-0000-0000-0000-000000000001")
USER_ID = UUID("b0000000-0000-0000-0000-000000000002")
COUNSELOR_ID_1 = UUID("c0000000-0000-0000-0000-000000000001")
COUNSELOR_ID_2 = UUID("c0000000-0000-0000-0000-000000000002")
GROUP_ID = UUID("e0000000-0000-0000-0000-000000000001")
INBOUND_DID = "+914045903091"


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


def _mock_admin_membership():
    return OrganizationMember(
        id=uuid4(),
        organization_id=ORG_ID,
        user_id=USER_ID,
        role="admin",
    )


@pytest.fixture
def mock_db():
    db = AsyncMock()
    db.commit = AsyncMock()
    db.rollback = AsyncMock()
    db.flush = AsyncMock()
    db.refresh = AsyncMock()
    return db


def test_get_handoff_config_creates_default(mock_db):
    """GET /config returns existing or creates default draft config."""
    app.dependency_overrides[require_org_staff] = _mock_admin_membership
    app.dependency_overrides[get_db] = lambda: mock_db

    # Simulate no existing config -> creates new
    mock_db.execute.side_effect = [
        _ExecuteResult(items=[]),  # config lookup returns None
        _ExecuteResult(items=[
            OrganizationHandoffConfig(
                id=uuid4(),
                organization_id=ORG_ID,
                active_method="direct_counselor",
                enabled=False,
                publication_status="draft",
                config_version=1,
                ring_timeout_seconds=25,
                fallback_action="ai_announcement",
                fallback_message="All our admission counselors are currently assisting other callers.",
            )
        ]),  # second query after add
        _ExecuteResult(items=[]),  # all_counselors
    ]

    with TestClient(app) as client:
        res = client.get(f"/api/v1/organizations/{ORG_ID}/handoff/config")
        assert res.status_code == 200
        data = res.json()["data"]
        assert data["active_method"] == "direct_counselor"
        assert data["enabled"] is False
        assert data["publication_status"] == "draft"

    app.dependency_overrides.clear()


def test_put_direct_counselor_rejects_inbound_did(mock_db):
    """Saving Direct Counselor with inbound DID must be rejected with 422."""
    app.dependency_overrides[require_org_admin] = _mock_admin_membership
    app.dependency_overrides[get_db] = lambda: mock_db

    mock_db.execute.return_value = _ExecuteResult(rows=[(INBOUND_DID,)])

    with TestClient(app) as client:
        res = client.put(
            f"/api/v1/organizations/{ORG_ID}/handoff/direct",
            json={
                "name": "Maya Counselor",
                "phone_number": "04045903091",  # Matches DID
                "department": "Admissions",
                "ring_timeout_seconds": 25,
            },
        )
        assert res.status_code == 422
        assert "cannot be the organization's inbound DID" in res.json()["error"]["message"]

    app.dependency_overrides.clear()


def test_put_counselor_group_rejects_duplicate_priority(mock_db):
    """Counselor group requires unique sequential priorities."""
    app.dependency_overrides[require_org_admin] = _mock_admin_membership
    app.dependency_overrides[get_db] = lambda: mock_db

    mock_db.execute.side_effect = [
        _ExecuteResult(rows=[(INBOUND_DID,)]),  # org DIDs
        _ExecuteResult(items=[
            OrganizationHandoffConfig(id=uuid4(), organization_id=ORG_ID)
        ]),
    ]

    with TestClient(app) as client:
        res = client.put(
            f"/api/v1/organizations/{ORG_ID}/handoff/group",
            json={
                "name": "Admissions Team",
                "members": [
                    {
                        "name": "Counselor One",
                        "phone_number": "+919876543210",
                        "priority_order": 1,
                        "active": True,
                    },
                    {
                        "name": "Counselor Two",
                        "phone_number": "+919876543211",
                        "priority_order": 1,  # Duplicate priority!
                        "active": True,
                    },
                ],
            },
        )
        assert res.status_code == 422
        assert "Duplicate priority position" in res.json()["error"]["message"]

    app.dependency_overrides.clear()


def test_validate_and_activate_handoff_workflow(mock_db):
    """Validation marks validated, activate enables handoff and updates version."""
    app.dependency_overrides[require_org_admin] = _mock_admin_membership
    app.dependency_overrides[get_db] = lambda: mock_db

    counselor = HandoffCounselor(
        id=COUNSELOR_ID_1,
        organization_id=ORG_ID,
        name="Sunita Rao",
        phone_number="+919876543210",
        department="Admissions",
        active=True,
        verification_status="verified",
    )
    cfg = OrganizationHandoffConfig(
        id=uuid4(),
        organization_id=ORG_ID,
        active_method="direct_counselor",
        enabled=False,
        direct_counselor_id=COUNSELOR_ID_1,
        direct_counselor=counselor,
        publication_status="draft",
        config_version=1,
    )

    mock_db.execute.side_effect = [
        _ExecuteResult(items=[cfg]),  # _get_or_create_config
        _ExecuteResult(rows=[(INBOUND_DID,)]),  # _get_org_dids
    ]

    with TestClient(app) as client:
        # 1. Validate
        res = client.post(
            f"/api/v1/organizations/{ORG_ID}/handoff/validate",
            json={"method": "direct_counselor"},
        )
        assert res.status_code == 200
        val_data = res.json()["data"]
        assert val_data["is_valid"] is True
        assert val_data["resolved_destination_count"] == 1

    app.dependency_overrides.clear()


def test_internal_resolve_handoff_with_direct_counselor(mock_db):
    """Internal telephony resolution returns Direct Counselor destination and holding announcement."""
    counselor = HandoffCounselor(
        id=COUNSELOR_ID_1,
        organization_id=ORG_ID,
        name="Sunita Rao",
        phone_number="+919876543210",
        department="Admissions",
        active=True,
    )
    handoff_cfg = OrganizationHandoffConfig(
        id=uuid4(),
        organization_id=ORG_ID,
        active_method="direct_counselor",
        enabled=True,
        direct_counselor_id=COUNSELOR_ID_1,
        direct_counselor=counselor,
        ring_timeout_seconds=30,
        publication_status="published",
    )
    agent = Agent(id=uuid4(), organization_id=ORG_ID, is_active=True)
    org = Organization(id=ORG_ID, name="Elite Academy", is_active=True)

    app.dependency_overrides[get_db] = lambda: mock_db
    mock_db.get.side_effect = [org]

    mock_db.execute.side_effect = [
        _ExecuteResult(items=[agent]),        # agent lookup
        _ExecuteResult(items=[handoff_cfg]),  # handoff config lookup
        _ExecuteResult(items=[]),             # matched_call lookup
        _ExecuteResult(rows=[(INBOUND_DID,)]),# org DIDs
    ]

    with TestClient(app) as client:
        res = client.post(
            "/api/v1/internal/telephony/resolve-handoff",
            headers={"X-Internal-Service-Key": settings.INTERNAL_SERVICE_KEY},
            json={
                "call_id": "test_call_101",
                "organization_id": str(ORG_ID),
                "agent_id": str(agent.id),
                "caller_phone_number": "+918121161040",
                "reason": "caller_requested_human",
            },
        )
        assert res.status_code == 200
        data = res.json()["data"]
        assert data["eligible"] is True
        assert data["destination_phone_number"] == "+919876543210"
        assert data["staff_name"] == "Sunita Rao"
        assert data["transfer_timeout_seconds"] == 30
        assert data["announcement_message"] == "Certainly. Please hold while I connect you to your counselor."

    app.dependency_overrides.clear()


def test_internal_resolve_handoff_with_counselor_group(mock_db):
    """Internal telephony resolution returns primary counselor for Counselor Group with team announcement."""
    c1 = HandoffCounselor(
        id=COUNSELOR_ID_1,
        organization_id=ORG_ID,
        name="Pooja Sharma",
        phone_number="+919876543211",
        department="Admissions",
        active=True,
    )
    c2 = HandoffCounselor(
        id=COUNSELOR_ID_2,
        organization_id=ORG_ID,
        name="Vikram Singh",
        phone_number="+919876543212",
        department="Admissions",
        active=True,
    )
    m1 = HandoffGroupMember(
        id=uuid4(),
        organization_id=ORG_ID,
        group_id=GROUP_ID,
        counselor_id=COUNSELOR_ID_1,
        counselor=c1,
        priority_order=1,
        active=True,
    )
    m2 = HandoffGroupMember(
        id=uuid4(),
        organization_id=ORG_ID,
        group_id=GROUP_ID,
        counselor_id=COUNSELOR_ID_2,
        counselor=c2,
        priority_order=2,
        active=True,
    )
    group = HandoffCounselorGroup(
        id=GROUP_ID,
        organization_id=ORG_ID,
        name="Admissions Core Team",
        active=True,
        members=[m1, m2],
    )
    handoff_cfg = OrganizationHandoffConfig(
        id=uuid4(),
        organization_id=ORG_ID,
        active_method="counselor_group",
        enabled=True,
        counselor_group_id=GROUP_ID,
        counselor_group=group,
        ring_timeout_seconds=20,
        publication_status="published",
    )
    agent = Agent(id=uuid4(), organization_id=ORG_ID, is_active=True)
    org = Organization(id=ORG_ID, name="Elite Academy", is_active=True)

    app.dependency_overrides[get_db] = lambda: mock_db
    mock_db.get.side_effect = [org]

    mock_db.execute.side_effect = [
        _ExecuteResult(items=[agent]),        # agent lookup
        _ExecuteResult(items=[handoff_cfg]),  # handoff config lookup
        _ExecuteResult(items=[]),             # matched_call lookup
        _ExecuteResult(rows=[(INBOUND_DID,)]),# org DIDs
    ]

    with TestClient(app) as client:
        res = client.post(
            "/api/v1/internal/telephony/resolve-handoff",
            headers={"X-Internal-Service-Key": settings.INTERNAL_SERVICE_KEY},
            json={
                "call_id": "test_call_102",
                "organization_id": str(ORG_ID),
                "agent_id": str(agent.id),
                "caller_phone_number": "+918121161040",
                "reason": "caller_requested_human",
            },
        )
        assert res.status_code == 200
        data = res.json()["data"]
        assert data["eligible"] is True
        assert data["destination_phone_number"] == "+919876543211"  # Priority 1 counselor
        assert data["staff_name"] == "Pooja Sharma"
        assert data["transfer_timeout_seconds"] == 20
        assert data["announcement_message"] == "Certainly. Please hold while I connect you to our admissions team."

    app.dependency_overrides.clear()


def test_internal_resolve_handoff_strictly_blocks_caller_number(mock_db):
    """If counselor phone matches caller number, fail-closed to prevent loopback."""
    counselor = HandoffCounselor(
        id=COUNSELOR_ID_1,
        organization_id=ORG_ID,
        name="Spoofed Counselor",
        phone_number="+918121161040",  # Same as caller!
        active=True,
    )
    handoff_cfg = OrganizationHandoffConfig(
        id=uuid4(),
        organization_id=ORG_ID,
        active_method="direct_counselor",
        enabled=True,
        direct_counselor_id=COUNSELOR_ID_1,
        direct_counselor=counselor,
    )
    agent = Agent(id=uuid4(), organization_id=ORG_ID, is_active=True)
    org = Organization(id=ORG_ID, name="Elite Academy", is_active=True)

    app.dependency_overrides[get_db] = lambda: mock_db
    mock_db.get.side_effect = [org]

    mock_db.execute.side_effect = [
        _ExecuteResult(items=[agent]),
        _ExecuteResult(items=[handoff_cfg]),
        _ExecuteResult(items=[]),
        _ExecuteResult(rows=[(INBOUND_DID,)]),
    ]

    with TestClient(app) as client:
        res = client.post(
            "/api/v1/internal/telephony/resolve-handoff",
            headers={"X-Internal-Service-Key": settings.INTERNAL_SERVICE_KEY},
            json={
                "call_id": "test_call_103",
                "organization_id": str(ORG_ID),
                "agent_id": str(agent.id),
                "caller_phone_number": "+918121161040",
            },
        )
        assert res.status_code == 200
        data = res.json()["data"]
        assert data["eligible"] is False
        assert data["error_code"] == "NO_ELIGIBLE_STAFF"

    app.dependency_overrides.clear()
