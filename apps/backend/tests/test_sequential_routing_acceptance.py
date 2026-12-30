"""
Backend acceptance tests for Callwise Human Counselor Sequential Routing,
Ordered Destination Resolution, Attempt Persistence, and Bridge Completion.
"""

import pytest
from uuid import uuid4, UUID
from datetime import datetime, timezone
from unittest.mock import AsyncMock, patch, MagicMock

from fastapi import status
from fastapi.testclient import TestClient

from app.main import app
from app.api.v1.internal.telephony import (
    HandoffResolveInternalRequest,
    HandoffStatusInternalRequest,
    resolve_handoff_internal,
    report_handoff_status_internal,
)
from app.db.models.organization import Organization
from app.db.models.agent import Agent, AgentConfig
from app.db.models.call import Call, CallHandoff
from app.db.models.phone import PhoneNumber
from app.db.models.handoff import (
    OrganizationHandoffConfig,
    HandoffCounselor,
    HandoffCounselorGroup,
    HandoffGroupMember,
    CallHandoffAttempt,
)


@pytest.mark.asyncio
async def test_resolve_handoff_group_returns_ordered_destinations():
    """Group resolution returns counselors ordered strictly by priority ascending."""
    org_id = uuid4()
    agent_id = uuid4()
    group_id = uuid4()

    mock_org = Organization(id=org_id, name="Apex University", is_active=True)
    mock_agent = Agent(id=agent_id, organization_id=org_id, is_active=True)
    mock_agent.config = AgentConfig(human_handoff_enabled=True)

    # 3 Counselors
    c1 = HandoffCounselor(id=uuid4(), organization_id=org_id, name="Counselor 1", phone_number="+918121161040", active=True)
    c2 = HandoffCounselor(id=uuid4(), organization_id=org_id, name="Counselor 2", phone_number="+919876543210", active=True)
    c3 = HandoffCounselor(id=uuid4(), organization_id=org_id, name="Counselor 3", phone_number="+919811122233", active=True)

    # Group with priorities 1, 2, 3
    m1 = HandoffGroupMember(group_id=group_id, counselor_id=c1.id, priority_order=1, active=True)
    m1.counselor = c1
    m2 = HandoffGroupMember(group_id=group_id, counselor_id=c2.id, priority_order=2, active=True)
    m2.counselor = c2
    m3 = HandoffGroupMember(group_id=group_id, counselor_id=c3.id, priority_order=3, active=True)
    m3.counselor = c3

    group = HandoffCounselorGroup(id=group_id, organization_id=org_id, name="Admissions Team", active=True)
    group.members = [m3, m1, m2]  # Intentionally out of order to verify sorting

    cfg = OrganizationHandoffConfig(
        organization_id=org_id,
        active_method="counselor_group",
        enabled=True,
        counselor_group_id=group_id,
        counselor_group=group,
    )

    mock_db = AsyncMock()
    mock_db.get = AsyncMock(return_value=mock_org)

    # Mock DB executions
    call_rec = Call(id=uuid4(), organization_id=org_id, provider_call_id="call_test_123")
    
    async def mock_execute(stmt):
        mock_result = MagicMock()
        stmt_str = str(stmt)
        if "FROM agents" in stmt_str:
            mock_result.scalars.return_value.first.return_value = mock_agent
        elif "FROM organization_handoff_configs" in stmt_str:
            mock_result.scalars.return_value.first.return_value = cfg
        elif "FROM phone_numbers" in stmt_str:
            mock_result.all.return_value = [("+914045903091",)]
        elif "FROM calls" in stmt_str:
            mock_result.scalars.return_value.first.return_value = call_rec
        else:
            mock_result.scalars.return_value.first.return_value = None
            mock_result.all.return_value = []
        return mock_result

    mock_db.execute = AsyncMock(side_effect=mock_execute)
    mock_db.add = MagicMock()
    mock_db.commit = AsyncMock()
    mock_db.refresh = AsyncMock()
    mock_db.flush = AsyncMock()

    payload = HandoffResolveInternalRequest(
        call_id="call_test_123",
        organization_id=str(org_id),
        agent_id=str(agent_id),
        caller_phone_number="+917981206026",
    )

    res = await resolve_handoff_internal(payload=payload, db=mock_db)
    assert res.success is True
    assert res.data.eligible is True
    # Priority 1 is first
    assert res.data.destination_phone_number == "+918121161040"
    # Ordered destinations strictly in priority order: 1, 2, 3
    assert res.data.ordered_destinations == ["+918121161040", "+919876543210", "+919811122233"]
    assert len(res.data.destination_details) == 3
    assert res.data.destination_details[0]["priority"] == 1
    assert res.data.destination_details[1]["priority"] == 2
    assert res.data.destination_details[2]["priority"] == 3


@pytest.mark.asyncio
async def test_resolve_handoff_direct_counselor():
    """Direct mode resolves exactly one destination."""
    org_id = uuid4()
    agent_id = uuid4()
    mock_org = Organization(id=org_id, name="Apex University", is_active=True)
    mock_agent = Agent(id=agent_id, organization_id=org_id, is_active=True)
    mock_agent.config = AgentConfig(human_handoff_enabled=True)

    c1 = HandoffCounselor(id=uuid4(), organization_id=org_id, name="Direct Counselor", phone_number="+918121161040", active=True)
    cfg = OrganizationHandoffConfig(
        organization_id=org_id,
        active_method="direct_counselor",
        enabled=True,
        direct_counselor_id=c1.id,
        direct_counselor=c1,
    )

    mock_db = AsyncMock()
    mock_db.get = AsyncMock(return_value=mock_org)
    call_rec = Call(id=uuid4(), organization_id=org_id, provider_call_id="call_test_456")

    async def mock_execute(stmt):
        mock_result = MagicMock()
        stmt_str = str(stmt)
        if "FROM agents" in stmt_str:
            mock_result.scalars.return_value.first.return_value = mock_agent
        elif "FROM organization_handoff_configs" in stmt_str:
            mock_result.scalars.return_value.first.return_value = cfg
        elif "FROM phone_numbers" in stmt_str:
            mock_result.all.return_value = [("+914045903091",)]
        elif "FROM calls" in stmt_str:
            mock_result.scalars.return_value.first.return_value = call_rec
        else:
            mock_result.scalars.return_value.first.return_value = None
            mock_result.all.return_value = []
        return mock_result

    mock_db.execute = AsyncMock(side_effect=mock_execute)
    mock_db.add = MagicMock()
    mock_db.commit = AsyncMock()
    mock_db.refresh = AsyncMock()
    mock_db.flush = AsyncMock()

    payload = HandoffResolveInternalRequest(
        call_id="call_test_456",
        organization_id=str(org_id),
        agent_id=str(agent_id),
        caller_phone_number="+917981206026",
    )

    res = await resolve_handoff_internal(payload=payload, db=mock_db)
    assert res.success is True
    assert res.data.eligible is True
    assert res.data.destination_phone_number == "+918121161040"
    assert res.data.ordered_destinations == ["+918121161040"]


@pytest.mark.asyncio
async def test_resolve_handoff_loopback_protection():
    """DID and caller numbers are strictly rejected as transfer destinations."""
    org_id = uuid4()
    agent_id = uuid4()
    mock_org = Organization(id=org_id, name="Apex University", is_active=True)
    mock_agent = Agent(id=agent_id, organization_id=org_id, is_active=True)
    mock_agent.config = AgentConfig(human_handoff_enabled=True)

    # Inbound DID matching destination
    c_did = HandoffCounselor(id=uuid4(), organization_id=org_id, name="DID loopback", phone_number="+914045903091", active=True)
    cfg = OrganizationHandoffConfig(
        organization_id=org_id,
        active_method="direct_counselor",
        enabled=True,
        direct_counselor_id=c_did.id,
        direct_counselor=c_did,
    )

    mock_db = AsyncMock()
    mock_db.get = AsyncMock(return_value=mock_org)

    async def mock_execute(stmt):
        mock_result = MagicMock()
        stmt_str = str(stmt)
        if "FROM agents" in stmt_str:
            mock_result.scalars.return_value.first.return_value = mock_agent
        elif "FROM organization_handoff_configs" in stmt_str:
            mock_result.scalars.return_value.first.return_value = cfg
        elif "FROM phone_numbers" in stmt_str:
            mock_result.all.return_value = [("+914045903091",)]
        else:
            mock_result.scalars.return_value.first.return_value = None
            mock_result.all.return_value = []
        return mock_result

    mock_db.execute = AsyncMock(side_effect=mock_execute)
    mock_db.add = MagicMock()
    mock_db.commit = AsyncMock()

    payload = HandoffResolveInternalRequest(
        call_id="call_test_loopback",
        organization_id=str(org_id),
        agent_id=str(agent_id),
        caller_phone_number="+917981206026",
    )

    res = await resolve_handoff_internal(payload=payload, db=mock_db)
    assert res.success is True
    # Inbound DID loopback is rejected; fails closed to fallback announcement
    assert res.data.eligible is False
    assert res.data.error_code == "NO_ELIGIBLE_STAFF"


@pytest.mark.asyncio
async def test_report_handoff_status_answered_marks_call_transferred():
    """Call.transferred_to_human is ONLY set to True when status is completed/answered."""
    org_id = uuid4()
    call_id = uuid4()
    handoff_id = uuid4()

    mock_call = Call(id=call_id, organization_id=org_id, provider_call_id="call_bridge_001", transferred_to_human=False)
    mock_handoff = CallHandoff(id=handoff_id, organization_id=org_id, call_id=call_id, destination_phone_number="+918121161040")

    mock_db = AsyncMock()
    mock_db.get = AsyncMock(return_value=mock_call)

    async def mock_execute(stmt):
        mock_result = MagicMock()
        stmt_str = str(stmt)
        if "FROM call_handoffs" in stmt_str:
            mock_result.scalars.return_value.first.return_value = mock_handoff
        elif "FROM call_handoff_attempts" in stmt_str:
            mock_att = CallHandoffAttempt(id=uuid4(), handoff_id=handoff_id, organization_id=org_id, destination_phone_number="+918121161040", priority=1)
            mock_result.scalars.return_value.first.return_value = mock_att
        else:
            mock_result.scalars.return_value.first.return_value = mock_call
        return mock_result

    mock_db.execute = AsyncMock(side_effect=mock_execute)
    mock_db.commit = AsyncMock()

    # Reporting status completed
    payload = HandoffStatusInternalRequest(
        handoff_id=str(handoff_id),
        call_id="call_bridge_001",
        organization_id=str(org_id),
        status="completed",
        dialed_number="+918121161040",
        dial_call_status="completed",
        duration_seconds=50,
    )

    res = await report_handoff_status_internal(payload=payload, db=mock_db)
    assert res.success is True
    assert mock_call.transferred_to_human is True
    assert mock_handoff.status == "completed"


@pytest.mark.asyncio
async def test_report_handoff_status_busy_does_not_mark_call_transferred():
    """Reporting a failed leg (busy) does not mark Call.transferred_to_human as True."""
    org_id = uuid4()
    call_id = uuid4()
    handoff_id = uuid4()

    mock_call = Call(id=call_id, organization_id=org_id, provider_call_id="call_busy_002", transferred_to_human=False)
    mock_handoff = CallHandoff(id=handoff_id, organization_id=org_id, call_id=call_id, destination_phone_number="+918121161040")

    mock_db = AsyncMock()
    mock_db.get = AsyncMock(return_value=mock_call)

    async def mock_execute(stmt):
        mock_result = MagicMock()
        stmt_str = str(stmt)
        if "FROM call_handoffs" in stmt_str:
            mock_result.scalars.return_value.first.return_value = mock_handoff
        elif "FROM call_handoff_attempts" in stmt_str:
            mock_att = CallHandoffAttempt(id=uuid4(), handoff_id=handoff_id, organization_id=org_id, destination_phone_number="+918121161040", priority=1)
            mock_result.scalars.return_value.first.return_value = mock_att
        else:
            mock_result.scalars.return_value.first.return_value = mock_call
        return mock_result

    mock_db.execute = AsyncMock(side_effect=mock_execute)
    mock_db.commit = AsyncMock()

    payload = HandoffStatusInternalRequest(
        handoff_id=str(handoff_id),
        call_id="call_busy_002",
        organization_id=str(org_id),
        status="busy",
        dialed_number="+918121161040",
        dial_call_status="busy",
        failure_reason="busy",
    )

    res = await report_handoff_status_internal(payload=payload, db=mock_db)
    assert res.success is True
    # Still False!
    assert mock_call.transferred_to_human is False
    assert mock_handoff.status == "busy"

