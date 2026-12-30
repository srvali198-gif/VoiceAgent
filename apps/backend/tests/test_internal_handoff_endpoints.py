"""
End-to-End Backend Integration Tests for Human Handoff Resolution & Status Tracking:
- POST /api/v1/internal/telephony/resolve-handoff
- POST /api/v1/internal/telephony/handoff-status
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
from app.db.models.profile import Profile
from app.db.session import get_db
from app.main import app

ORG_ID = UUID("a0000000-0000-0000-0000-000000000001")
AGENT_ID = UUID("c0000000-0000-0000-0000-000000000001")
STAFF_ID = UUID("d0000000-0000-0000-0000-000000000001")
CALL_UUID = UUID("e0000000-0000-0000-0000-000000000001")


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


def test_resolve_handoff_requires_internal_service_key():
    """Missing X-Internal-Service-Key is rejected with 401/403."""
    with TestClient(app) as client:
        res = client.post(
            "/api/v1/internal/telephony/resolve-handoff",
            json={
                "call_id": "exotel_call_123",
                "organization_id": str(ORG_ID),
                "agent_id": str(AGENT_ID),
            },
        )
        assert res.status_code in (401, 403)


def test_resolve_handoff_selects_eligible_staff_and_ignores_caller_injection():
    """Verifies resolve-handoff selects tenant counselor E.164 phone, ignores caller number, and creates CallHandoff."""
    org = Organization(
        id=ORG_ID,
        name="Apex University",
        slug="apex-univ",
        is_active=True,
    )
    cfg = AgentConfig(
        id=uuid4(),
        agent_id=AGENT_ID,
        organization_id=ORG_ID,
        system_prompt="You are Maya.",
        human_handoff_enabled=True,
        human_handoff_number="04045903091",
    )
    agent = Agent(
        id=AGENT_ID,
        organization_id=ORG_ID,
        name="Maya",
        is_active=True,
    )
    agent.config = cfg

    member = OrganizationMember(
        id=uuid4(),
        organization_id=ORG_ID,
        user_id=STAFF_ID,
        role="counselor",
    )
    profile = Profile(
        id=STAFF_ID,
        email="counselor@apex.edu",
        full_name="Dr. Ramesh Rao",
        phone_number="9848012345",
    )
    call_rec = Call(
        id=CALL_UUID,
        organization_id=ORG_ID,
        agent_id=AGENT_ID,
        provider_call_id="exotel_call_handoff_001",
        caller_number="+919999999999",
        receiver_number="+914041893634",
        direction="inbound",
        status="in_progress",
        transferred_to_human=False,
        metadata_={},
    )

    added_objects = []
    mock_db = AsyncMock()
    mock_db.get = AsyncMock(side_effect=lambda model, pk: org if model is Organization else None)

    async def _execute(stmt):
        s = str(stmt).lower()
        if "from agents" in s:
            return _ExecuteResult(items=[agent])
        if "from organization_members" in s:
            return _ExecuteResult(rows=[(member, profile)])
        if "from calls" in s:
            return _ExecuteResult(items=[call_rec])
        return _ExecuteResult()

    mock_db.execute = AsyncMock(side_effect=_execute)

    def _add(obj):
        if getattr(obj, "id", None) is None:
            obj.id = uuid4()
        added_objects.append(obj)

    mock_db.add = MagicMock(side_effect=_add)

    app.dependency_overrides[get_db] = lambda: mock_db
    try:
        with TestClient(app) as client:
            res = client.post(
                "/api/v1/internal/telephony/resolve-handoff",
                headers={"X-Internal-Service-Key": settings.INTERNAL_SERVICE_KEY},
                json={
                    "call_id": "exotel_call_handoff_001",
                    "organization_id": str(ORG_ID),
                    "agent_id": str(AGENT_ID),
                    "requested_role": "admission_counselor",
                    "requested_department": "admissions",
                    "caller_phone_number": "+919999999999",
                    "reason": "caller_requested_human",
                },
            )
            assert res.status_code == 200
            body = res.json()
            assert body["success"] is True
            data = body["data"]
            assert data["eligible"] is True
            assert data["destination_phone_number"] == "+919848012345"
            assert data["destination_phone_number"] != "+919999999999"
            assert data["staff_name"] == "Dr. Ramesh Rao"
            assert data["handoff_id"] is not None
            # Call is NOT marked transferred_to_human=True until transfer is completed
            assert call_rec.transferred_to_human is False
            assert call_rec.transferred_to_phone == "+919848012345"
            assert any(isinstance(o, CallHandoff) and o.status == "initiated" for o in added_objects)
    finally:
        app.dependency_overrides.clear()


def test_resolve_handoff_disabled_agent_returns_handoff_disabled():
    """When AgentConfig.human_handoff_enabled is False, returns eligible=False with HANDOFF_DISABLED."""
    org = Organization(id=ORG_ID, name="Apex University", slug="apex-univ", is_active=True)
    cfg = AgentConfig(
        id=uuid4(),
        agent_id=AGENT_ID,
        organization_id=ORG_ID,
        system_prompt="You are Maya.",
        human_handoff_enabled=False,
    )
    agent = Agent(id=AGENT_ID, organization_id=ORG_ID, name="Maya", is_active=True)
    agent.config = cfg

    mock_db = AsyncMock()
    mock_db.get = AsyncMock(return_value=org)
    mock_db.execute = AsyncMock(return_value=_ExecuteResult(items=[agent]))

    app.dependency_overrides[get_db] = lambda: mock_db
    try:
        with TestClient(app) as client:
            res = client.post(
                "/api/v1/internal/telephony/resolve-handoff",
                headers={"X-Internal-Service-Key": settings.INTERNAL_SERVICE_KEY},
                json={
                    "call_id": "exotel_call_disabled",
                    "organization_id": str(ORG_ID),
                    "agent_id": str(AGENT_ID),
                },
            )
            assert res.status_code == 200
            data = res.json()["data"]
            assert data["eligible"] is False
            assert data["error_code"] == "HANDOFF_DISABLED"
    finally:
        app.dependency_overrides.clear()


def test_handoff_status_marks_transferred_to_human_only_on_completed():
    """Verifies /handoff-status updates CallHandoff and only sets Call.transferred_to_human=True on 'completed'."""
    handoff_id = uuid4()
    handoff_rec = CallHandoff(
        id=handoff_id,
        call_id=CALL_UUID,
        organization_id=ORG_ID,
        agent_id=AGENT_ID,
        destination_phone_number="+919848012345",
        status="initiated",
        metadata_={"provider_call_id": "exotel_call_status_001"},
    )
    call_rec = Call(
        id=CALL_UUID,
        organization_id=ORG_ID,
        agent_id=AGENT_ID,
        provider_call_id="exotel_call_status_001",
        caller_number="+919876543210",
        receiver_number="+914041893634",
        direction="inbound",
        status="in_progress",
        transferred_to_human=False,
        metadata_={},
    )

    mock_db = AsyncMock()
    mock_db.get = AsyncMock(return_value=call_rec)
    mock_db.execute = AsyncMock(return_value=_ExecuteResult(items=[handoff_rec]))

    app.dependency_overrides[get_db] = lambda: mock_db
    try:
        with TestClient(app) as client:
            # 1. Ringing -> transferred_to_human remains False
            res_ring = client.post(
                "/api/v1/internal/telephony/handoff-status",
                headers={"X-Internal-Service-Key": settings.INTERNAL_SERVICE_KEY},
                json={
                    "handoff_id": str(handoff_id),
                    "call_id": "exotel_call_status_001",
                    "organization_id": str(ORG_ID),
                    "status": "ringing",
                },
            )
            assert res_ring.status_code == 200
            assert handoff_rec.status == "ringing"
            assert call_rec.transferred_to_human is False

            # 2. Failed -> transferred_to_human remains False
            res_fail = client.post(
                "/api/v1/internal/telephony/handoff-status",
                headers={"X-Internal-Service-Key": settings.INTERNAL_SERVICE_KEY},
                json={
                    "handoff_id": str(handoff_id),
                    "call_id": "exotel_call_status_001",
                    "organization_id": str(ORG_ID),
                    "status": "failed",
                    "failure_reason": "no_answer",
                },
            )
            assert res_fail.status_code == 200
            assert handoff_rec.status == "failed"
            assert call_rec.transferred_to_human is False

            # 3. Completed -> transferred_to_human becomes True
            res_comp = client.post(
                "/api/v1/internal/telephony/handoff-status",
                headers={"X-Internal-Service-Key": settings.INTERNAL_SERVICE_KEY},
                json={
                    "handoff_id": str(handoff_id),
                    "call_id": "exotel_call_status_001",
                    "organization_id": str(ORG_ID),
                    "status": "completed",
                    "provider_transfer_sid": "exotel_leg_2",
                    "duration_seconds": 95,
                },
            )
            assert res_comp.status_code == 200
            assert handoff_rec.status == "completed"
            assert handoff_rec.metadata_.get("completed_at") is not None
            assert call_rec.transferred_to_human is True
            assert call_rec.transferred_to_phone == "+919848012345"
    finally:
        app.dependency_overrides.clear()


def test_resolve_handoff_rejects_caller_number_and_inbound_did_as_counselor():
    """Security verification:
    1. Reject caller's own phone number as destination.
    2. Reject organization's inbound DID as destination.
    3. Fail closed with NO_ELIGIBLE_STAFF if no other valid number exists.
    """
    org = Organization(id=ORG_ID, name="Apex University", slug="apex-univ", is_active=True)
    # Configure human_handoff_number as the inbound DID (invalid loopback)
    cfg = AgentConfig(
        id=uuid4(),
        agent_id=AGENT_ID,
        organization_id=ORG_ID,
        system_prompt="You are Maya.",
        human_handoff_enabled=True,
        human_handoff_number="+914045903091",  # Matches DID
    )
    agent = Agent(id=AGENT_ID, organization_id=ORG_ID, name="Maya", is_active=True)
    agent.config = cfg

    # Staff member phone matches caller's number (invalid self-loop)
    member = OrganizationMember(id=uuid4(), organization_id=ORG_ID, user_id=STAFF_ID, role="counselor")
    profile = Profile(id=STAFF_ID, email="c@apex.edu", full_name="Counselor", phone_number="+917981206026")

    call_rec = Call(
        id=CALL_UUID,
        organization_id=ORG_ID,
        agent_id=AGENT_ID,
        provider_call_id="exotel_call_handoff_sec_01",
        caller_number="+917981206026",
        receiver_number="+914045903091",
        direction="inbound",
        status="in_progress",
        transferred_to_human=False,
        metadata_={},
    )

    mock_db = AsyncMock()
    mock_db.get = AsyncMock(side_effect=lambda model, pk: org if model is Organization else None)

    async def _execute(stmt):
        s = str(stmt).lower()
        if "from agents" in s:
            return _ExecuteResult(items=[agent])
        if "from phone_numbers" in s:
            # Returns inbound DID
            return _ExecuteResult(rows=[("+914045903091",)])
        if "from organization_members" in s:
            return _ExecuteResult(rows=[(member, profile)])
        if "from calls" in s:
            return _ExecuteResult(items=[call_rec])
        return _ExecuteResult()

    mock_db.execute = AsyncMock(side_effect=_execute)
    added = []
    mock_db.add = MagicMock(side_effect=lambda o: added.append(o))

    app.dependency_overrides[get_db] = lambda: mock_db
    try:
        with TestClient(app) as client:
            res = client.post(
                "/api/v1/internal/telephony/resolve-handoff",
                headers={"X-Internal-Service-Key": settings.INTERNAL_SERVICE_KEY},
                json={
                    "call_id": "exotel_call_handoff_sec_01",
                    "organization_id": str(ORG_ID),
                    "agent_id": str(AGENT_ID),
                    "requested_role": "admission_counselor",
                    "requested_department": "admissions",
                    "caller_phone_number": "+917981206026",
                    "reason": "caller_requested_human",
                },
            )
            assert res.status_code == 200
            body = res.json()
            assert body["success"] is True
            data = body["data"]
            # Must be rejected and return NO_ELIGIBLE_STAFF
            assert data["eligible"] is False
            assert data["error_code"] == "NO_ELIGIBLE_STAFF"
            assert "assisting other callers" in data["fallback_message"]
            assert len(added) == 1
            assert isinstance(added[0], CallHandoff)
            assert added[0].status == "failed"
            assert added[0].failure_reason == "NO_ELIGIBLE_STAFF"
    finally:
        app.dependency_overrides.clear()


