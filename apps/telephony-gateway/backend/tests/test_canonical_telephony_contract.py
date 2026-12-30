"""
Edu-Voice-Ai — Canonical Telephony Contract Tests
Validates canonical POST /register-call and POST /ingest-call endpoints,
covering authentication, ownership validation, ACID atomic transaction execution,
rollback on failure, idempotency, duplicate prevention, and backward compatibility.
"""

from typing import Any
from unittest.mock import MagicMock
from uuid import uuid4

import pytest
from app.core.config import settings
from app.db.models.agent import Agent
from app.db.models.call import Call, CallSummary, CallTranscript
from app.db.models.lead import Lead
from app.db.models.organization import Organization
from app.db.models.phone import PhoneNumber
from app.db.session import get_db
from app.main import app
from httpx import AsyncClient

TEST_SERVICE_KEY = "test_telephony_secret_key_12345"
settings.INTERNAL_SERVICE_KEY = TEST_SERVICE_KEY


@pytest.fixture
def telephony_headers() -> dict:
    return {
        "X-Internal-Service-Key": TEST_SERVICE_KEY,
        "Content-Type": "application/json",
    }


class InMemoryTestDBSession:
    """In-memory async session tracking Calls, Transcripts, Summaries, and Leads."""

    def __init__(self, organizations=None, agents=None, phones=None, calls=None):
        self.organizations = {org.id: org for org in (organizations or [])}
        self.agents = {agent.id: agent for agent in (agents or [])}
        self.phones = {phone.id: phone for phone in (phones or [])}
        self.calls = {call.id: call for call in (calls or [])}
        self.transcripts = {}
        self.summaries = {}
        self.leads = {}
        self.added = []
        self.committed = False
        self.rolled_back = False
        self.fail_on_commit = False

    def add(self, obj):
        self.added.append(obj)
        if isinstance(obj, Call):
            self.calls[obj.id] = obj
        elif isinstance(obj, CallTranscript):
            self.transcripts[obj.id] = obj
        elif isinstance(obj, CallSummary):
            self.summaries[obj.id] = obj
        elif isinstance(obj, Lead):
            self.leads[obj.id] = obj

    async def commit(self):
        if self.fail_on_commit:
            raise RuntimeError("Injected database commit failure for transaction rollback test")
        self.committed = True

    async def rollback(self):
        self.rolled_back = True
        # Clear out newly added items upon rollback
        for obj in self.added:
            if isinstance(obj, Call) and obj.id in self.calls:
                del self.calls[obj.id]
            elif isinstance(obj, CallTranscript) and obj.id in self.transcripts:
                del self.transcripts[obj.id]
            elif isinstance(obj, CallSummary) and obj.id in self.summaries:
                del self.summaries[obj.id]
            elif isinstance(obj, Lead) and obj.id in self.leads:
                del self.leads[obj.id]
        self.added.clear()

    async def refresh(self, obj):
        pass

    async def execute(self, stmt):
        stmt_str = str(stmt)
        result = MagicMock()

        if "FROM organizations" in stmt_str:
            # Check for id match in params or string
            matched = list(self.organizations.values())
            result.scalar_one_or_none.return_value = matched[0] if matched else None
            return result

        if "FROM agents" in stmt_str:
            matched = list(self.agents.values())
            result.scalar_one_or_none.return_value = matched[0] if matched else None
            return result

        if "FROM phone_numbers" in stmt_str:
            matched = list(self.phones.values())
            result.scalar_one_or_none.return_value = matched[0] if matched else None
            return result

        if "FROM calls" in stmt_str:
            # Match by provider_call_id or call_id
            matched = list(self.calls.values())
            result.scalar_one_or_none.return_value = matched[0] if matched else None
            result.scalars.return_value.all.return_value = matched
            return result

        if "FROM call_transcripts" in stmt_str:
            matched = list(self.transcripts.values())
            result.scalar_one_or_none.return_value = matched[0] if matched else None
            result.scalars.return_value.all.return_value = matched
            return result

        if "FROM call_summaries" in stmt_str:
            matched = list(self.summaries.values())
            result.scalar_one_or_none.return_value = matched[0] if matched else None
            return result

        if "FROM leads" in stmt_str:
            matched = list(self.leads.values())
            result.scalar_one_or_none.return_value = matched[0] if matched else None
            return result

        result.scalar_one_or_none.return_value = None
        result.scalars.return_value.all.return_value = []
        return result


# ==============================================================================
# 1. Canonical Registration Tests: POST /register-call
# ==============================================================================


@pytest.mark.asyncio
async def test_canonical_register_call_unauthorized_missing_key(client: AsyncClient):
    """Test that missing internal service key is rejected with 401."""
    response = await client.post(
        "/api/v1/internal/telephony/register-call",
        json={"call_sid": "test_sid_001", "organization_id": str(uuid4()), "agent_id": str(uuid4()), "caller_number": "+919876543210", "receiver_number": "+918047361234"},
    )
    assert response.status_code == 401
    assert response.json()["error"]["code"] == "UNAUTHORIZED_INTERNAL_SERVICE"


@pytest.mark.asyncio
async def test_canonical_register_call_unauthorized_wrong_key(client: AsyncClient):
    """Test that invalid internal service key is rejected with 401."""
    response = await client.post(
        "/api/v1/internal/telephony/register-call",
        json={"call_sid": "test_sid_001", "organization_id": str(uuid4()), "agent_id": str(uuid4()), "caller_number": "+919876543210", "receiver_number": "+918047361234"},
        headers={"X-Internal-Service-Key": "wrong_key_xyz"},
    )
    assert response.status_code == 401
    assert response.json()["error"]["code"] == "UNAUTHORIZED_INTERNAL_SERVICE"


@pytest.mark.asyncio
async def test_canonical_register_call_outbound_rejected(client: AsyncClient, telephony_headers: dict):
    """Test that outbound call registration is deferred to V2 and rejected with 403."""
    response = await client.post(
        "/api/v1/internal/telephony/register-call",
        json={
            "call_sid": "test_sid_outbound",
            "organization_id": str(uuid4()),
            "agent_id": str(uuid4()),
            "caller_number": "+918047361234",
            "receiver_number": "+919876543210",
            "direction": "outbound",
        },
        headers=telephony_headers,
    )
    assert response.status_code == 403
    assert response.json()["error"]["code"] == "OUTBOUND_CALLING_DEFERRED"


@pytest.mark.asyncio
async def test_canonical_register_call_valid_initializes_in_progress(client: AsyncClient, telephony_headers: dict):
    """Test valid call registration initializes with status 'in_progress' and correct IDs."""
    org_id = uuid4()
    agent_id = uuid4()
    phone_id = uuid4()

    org = Organization(id=org_id, name="Apex Institute", slug="apex", is_active=True)
    agent = Agent(id=agent_id, organization_id=org_id, name="Maya", is_active=True)
    phone = PhoneNumber(id=phone_id, organization_id=org_id, phone_number="+918047361234", status="active")

    session = InMemoryTestDBSession(organizations=[org], agents=[agent], phones=[phone])

    async def mock_get_db():
        yield session

    app.dependency_overrides[get_db] = mock_get_db

    response = await client.post(
        "/api/v1/internal/telephony/register-call",
        json={
            "call_sid": "exotel_call_sid_12345",
            "organization_id": str(org_id),
            "agent_id": str(agent_id),
            "phone_number_id": str(phone_id),
            "caller_number": "+919876543210",
            "receiver_number": "+918047361234",
            "direction": "inbound",
            "metadata": {"source": "inbound_ai_receptionist"},
        },
        headers=telephony_headers,
    )

    app.dependency_overrides.clear()
    assert response.status_code == 200
    res_data = response.json()["data"]
    assert res_data["provider_call_id"] == "exotel_call_sid_12345"
    assert res_data["organization_id"] == str(org_id)
    assert res_data["agent_id"] == str(agent_id)
    assert res_data["status"] == "in_progress"
    assert res_data["direction"] == "inbound"
    assert session.committed is True


@pytest.mark.asyncio
async def test_canonical_register_call_organization_not_found(client: AsyncClient, telephony_headers: dict):
    """Test that non-existent organization is rejected with 404 ORGANIZATION_NOT_FOUND."""
    session = InMemoryTestDBSession()  # empty DB

    async def mock_get_db():
        yield session

    app.dependency_overrides[get_db] = mock_get_db

    response = await client.post(
        "/api/v1/internal/telephony/register-call",
        json={
            "call_sid": "call_sid_missing_org",
            "organization_id": str(uuid4()),
            "agent_id": str(uuid4()),
            "caller_number": "+919876543210",
            "receiver_number": "+918047361234",
        },
        headers=telephony_headers,
    )

    app.dependency_overrides.clear()
    assert response.status_code == 404
    assert response.json()["error"]["code"] == "ORGANIZATION_NOT_FOUND"


@pytest.mark.asyncio
async def test_canonical_register_call_organization_inactive(client: AsyncClient, telephony_headers: dict):
    """Test that inactive organization is rejected with 403 ORGANIZATION_INACTIVE."""
    org_id = uuid4()
    org = Organization(id=org_id, name="Inactive College", slug="inactive", is_active=False)
    session = InMemoryTestDBSession(organizations=[org])

    async def mock_get_db():
        yield session

    app.dependency_overrides[get_db] = mock_get_db

    response = await client.post(
        "/api/v1/internal/telephony/register-call",
        json={
            "call_sid": "call_sid_inactive_org",
            "organization_id": str(org_id),
            "agent_id": str(uuid4()),
            "caller_number": "+919876543210",
            "receiver_number": "+918047361234",
        },
        headers=telephony_headers,
    )

    app.dependency_overrides.clear()
    assert response.status_code == 403
    assert response.json()["error"]["code"] == "ORGANIZATION_INACTIVE"


@pytest.mark.asyncio
async def test_canonical_register_call_agent_not_found(client: AsyncClient, telephony_headers: dict):
    """Test that non-existent agent is rejected with 404 AGENT_NOT_FOUND."""
    org_id = uuid4()
    org = Organization(id=org_id, name="Apex Institute", slug="apex", is_active=True)
    session = InMemoryTestDBSession(organizations=[org], agents=[])  # no agent

    async def mock_get_db():
        yield session

    app.dependency_overrides[get_db] = mock_get_db

    response = await client.post(
        "/api/v1/internal/telephony/register-call",
        json={
            "call_sid": "call_sid_missing_agent",
            "organization_id": str(org_id),
            "agent_id": str(uuid4()),
            "caller_number": "+919876543210",
            "receiver_number": "+918047361234",
        },
        headers=telephony_headers,
    )

    app.dependency_overrides.clear()
    assert response.status_code == 404
    assert response.json()["error"]["code"] == "AGENT_NOT_FOUND"


@pytest.mark.asyncio
async def test_canonical_register_call_agent_inactive(client: AsyncClient, telephony_headers: dict):
    """Test that inactive agent is rejected with 403 AGENT_INACTIVE."""
    org_id = uuid4()
    agent_id = uuid4()
    org = Organization(id=org_id, name="Apex Institute", slug="apex", is_active=True)
    agent = Agent(id=agent_id, organization_id=org_id, name="Inactive Agent", is_active=False)
    session = InMemoryTestDBSession(organizations=[org], agents=[agent])

    async def mock_get_db():
        yield session

    app.dependency_overrides[get_db] = mock_get_db

    response = await client.post(
        "/api/v1/internal/telephony/register-call",
        json={
            "call_sid": "call_sid_inactive_agent",
            "organization_id": str(org_id),
            "agent_id": str(agent_id),
            "caller_number": "+919876543210",
            "receiver_number": "+918047361234",
        },
        headers=telephony_headers,
    )

    app.dependency_overrides.clear()
    assert response.status_code == 403
    assert response.json()["error"]["code"] == "AGENT_INACTIVE"


@pytest.mark.asyncio
async def test_canonical_register_call_idempotent_deduplication(client: AsyncClient, telephony_headers: dict):
    """Test that repeated registration with same call_sid returns existing call without creating duplicate."""
    org_id = uuid4()
    agent_id = uuid4()
    call_id = uuid4()

    org = Organization(id=org_id, name="Apex Institute", slug="apex", is_active=True)
    agent = Agent(id=agent_id, organization_id=org_id, name="Maya", is_active=True)
    existing_call = Call(
        id=call_id,
        organization_id=org_id,
        agent_id=agent_id,
        provider_call_id="exotel_dedup_001",
        caller_number="+919876543210",
        receiver_number="+918047361234",
        direction="inbound",
        status="in_progress",
    )

    session = InMemoryTestDBSession(organizations=[org], agents=[agent], calls=[existing_call])

    async def mock_get_db():
        yield session

    app.dependency_overrides[get_db] = mock_get_db

    response = await client.post(
        "/api/v1/internal/telephony/register-call",
        json={
            "call_sid": "exotel_dedup_001",
            "organization_id": str(org_id),
            "agent_id": str(agent_id),
            "caller_number": "+919876543210",
            "receiver_number": "+918047361234",
        },
        headers=telephony_headers,
    )

    app.dependency_overrides.clear()
    assert response.status_code == 200
    res_data = response.json()["data"]
    assert res_data["call_id"] == str(call_id)
    assert res_data["provider_call_id"] == "exotel_dedup_001"
    # Ensure no extra call was added
    assert len(session.calls) == 1


# ==============================================================================
# 2. Canonical Atomic Ingestion Tests: POST /ingest-call
# ==============================================================================


@pytest.mark.asyncio
async def test_canonical_ingest_call_unauthorized_missing_key(client: AsyncClient):
    """Test that ingest-call without service key is rejected with 401."""
    response = await client.post(
        "/api/v1/internal/telephony/ingest-call",
        json={"organization_id": str(uuid4()), "call_sid": "sid_001"},
    )
    assert response.status_code == 401
    assert response.json()["error"]["code"] == "UNAUTHORIZED_INTERNAL_SERVICE"


@pytest.mark.asyncio
async def test_canonical_ingest_call_missing_call_returns_404(client: AsyncClient, telephony_headers: dict):
    """Test that ingestion for unknown call_sid returns 404 CALL_NOT_FOUND."""
    session = InMemoryTestDBSession()

    async def mock_get_db():
        yield session

    app.dependency_overrides[get_db] = mock_get_db

    response = await client.post(
        "/api/v1/internal/telephony/ingest-call",
        json={"organization_id": str(uuid4()), "call_sid": "nonexistent_sid"},
        headers=telephony_headers,
    )

    app.dependency_overrides.clear()
    assert response.status_code == 404
    assert response.json()["error"]["code"] == "CALL_NOT_FOUND"


@pytest.mark.asyncio
async def test_canonical_ingest_call_valid_atomic_persistence(client: AsyncClient, telephony_headers: dict):
    """Test that post-call ingestion atomically updates call and persists transcripts, summary, and lead."""
    org_id = uuid4()
    call_id = uuid4()
    call_sid = "exotel_atomic_ingest_001"

    existing_call = Call(
        id=call_id,
        organization_id=org_id,
        provider_call_id=call_sid,
        caller_number="+919876543210",
        receiver_number="+918047361234",
        status="in_progress",
        duration_seconds=0,
    )

    session = InMemoryTestDBSession(calls=[existing_call])

    async def mock_get_db():
        yield session

    app.dependency_overrides[get_db] = mock_get_db

    payload = {
        "organization_id": str(org_id),
        "call_sid": call_sid,
        "call_id": str(call_id),
        "status": "completed",
        "duration_seconds": 45,
        "recording_url": "https://s3.amazonaws.com/eduvoice-recordings/call_001_vb.mp3",
        "recording_status": "available",
        "recording_sid": "rec_sid_12345",
        "disconnect_reason": "normal_clearing",
        "language_detected": "en-IN",
        "transcripts": [
            {
                "speaker": "agent",
                "message": "Hello, thank you for calling Apex Institute. How may I help you?",
                "turn_index": 0,
                "confidence": 0.98,
                "audio_timestamp_offset_ms": 100,
            },
            {
                "speaker": "caller",
                "message": "Hi, I would like information regarding the B.Tech Computer Science admissions.",
                "turn_index": 1,
                "confidence": 0.95,
                "audio_timestamp_offset_ms": 3200,
            },
        ],
        "summary": {
            "summary": "Prospective student inquired about B.Tech Computer Science admissions requirements and batch availability.",
            "sentiment": "positive",
            "intent": "admission_inquiry",
            "key_topics": ["B.Tech", "Computer Science", "Admissions"],
            "action_items": ["Send brochure via WhatsApp", "Schedule campus visit"],
            "caller_satisfaction_score": 5,
        },
        "lead": {
            "full_name": "Rahul Sharma",
            "phone_number": "+919876543210",
            "email": "rahul.sharma@example.com",
            "interested_course": "B.Tech Computer Science",
            "qualification": "12th Standard PCM",
            "preferred_batch": "Morning 2027",
            "status": "interested",
            "interest_level": "high",
            "lead_score": 85,
            "notes": "Student expressed strong interest; parents are visiting next week.",
            "extracted_data": {"city": "Hyderabad", "cutoff": "92%"},
        },
    }

    response = await client.post(
        "/api/v1/internal/telephony/ingest-call",
        json=payload,
        headers=telephony_headers,
    )

    app.dependency_overrides.clear()
    assert response.status_code == 200
    res_data = response.json()["data"]
    assert res_data["call_id"] == str(call_id)
    assert res_data["status"] == "completed"
    assert res_data["duration_seconds"] == 45
    assert res_data["transcripts_count"] == 2
    assert res_data["has_summary"] is True
    assert res_data["has_lead"] is True
    assert res_data["recording_url"] == "https://s3.amazonaws.com/eduvoice-recordings/call_001_vb.mp3"

    # Verify session committed all entities
    assert session.committed is True
    assert existing_call.status == "completed"
    assert existing_call.duration_seconds == 45
    assert existing_call.recording_url == "https://s3.amazonaws.com/eduvoice-recordings/call_001_vb.mp3"
    assert len(session.transcripts) == 2
    assert len(session.summaries) == 1
    assert len(session.leads) == 1


@pytest.mark.asyncio
async def test_canonical_ingest_call_transaction_rollback_on_failure(client: AsyncClient, telephony_headers: dict):
    """Test ACID rollback: If any step fails during ingestion, entire transaction rolls back cleanly with zero partial records."""
    org_id = uuid4()
    call_id = uuid4()
    call_sid = "exotel_rollback_test_001"

    existing_call = Call(
        id=call_id,
        organization_id=org_id,
        provider_call_id=call_sid,
        caller_number="+919876543210",
        receiver_number="+918047361234",
        status="in_progress",
        duration_seconds=10,
    )

    session = InMemoryTestDBSession(calls=[existing_call])
    session.fail_on_commit = True  # Inject failure on commit

    async def mock_get_db():
        yield session

    app.dependency_overrides[get_db] = mock_get_db

    payload = {
        "organization_id": str(org_id),
        "call_sid": call_sid,
        "status": "completed",
        "duration_seconds": 99,
        "transcripts": [
            {"speaker": "caller", "message": "Failed turn", "turn_index": 0},
        ],
        "summary": {"summary": "Failed summary"},
        "lead": {"phone_number": "+919876543210", "full_name": "Failed Lead"},
    }

    response = await client.post(
        "/api/v1/internal/telephony/ingest-call",
        json=payload,
        headers=telephony_headers,
    )

    app.dependency_overrides.clear()
    assert response.status_code == 500
    assert response.json()["error"]["code"] == "INGESTION_TRANSACTION_FAILED"

    # Verify rollback was triggered
    assert session.rolled_back is True
    assert session.committed is False
    # Verify zero partial records persisted
    assert len(session.transcripts) == 0
    assert len(session.summaries) == 0
    assert len(session.leads) == 0


@pytest.mark.asyncio
async def test_canonical_ingest_call_idempotency_and_no_duplicate_records(client: AsyncClient, telephony_headers: dict):
    """Test that calling ingest-call repeatedly updates records in place without duplicating calls or transcripts."""
    org_id = uuid4()
    call_id = uuid4()
    call_sid = "exotel_idempotency_call_001"

    existing_call = Call(
        id=call_id,
        organization_id=org_id,
        provider_call_id=call_sid,
        caller_number="+919876543210",
        receiver_number="+918047361234",
        status="in_progress",
    )

    session = InMemoryTestDBSession(calls=[existing_call])

    async def mock_get_db():
        yield session

    app.dependency_overrides[get_db] = mock_get_db

    payload: dict[str, Any] = {
        "organization_id": str(org_id),
        "call_sid": call_sid,
        "status": "completed",
        "duration_seconds": 30,
        "transcripts": [
            {"speaker": "caller", "message": "First message", "turn_index": 0},
        ],
        "summary": {"summary": "Initial summary"},
        "lead": {"phone_number": "+919876543210", "full_name": "Initial Name"},
    }

    # First Ingestion
    resp1 = await client.post("/api/v1/internal/telephony/ingest-call", json=payload, headers=telephony_headers)
    assert resp1.status_code == 200

    # Second Ingestion with updated message for same turn_index
    transcripts_list: list[dict[str, Any]] = payload["transcripts"]
    summary_dict: dict[str, Any] = payload["summary"]
    transcripts_list[0]["message"] = "Updated message"
    summary_dict["summary"] = "Updated summary"
    resp2 = await client.post("/api/v1/internal/telephony/ingest-call", json=payload, headers=telephony_headers)
    assert resp2.status_code == 200

    app.dependency_overrides.clear()

    # Verify no duplicate call records, transcripts, summaries, or leads
    assert len(session.calls) == 1
    assert len(session.transcripts) == 1
    assert len(session.summaries) == 1
    assert len(session.leads) == 1
    assert next(iter(session.transcripts.values())).message == "Updated message"
    assert next(iter(session.summaries.values())).summary == "Updated summary"


@pytest.mark.asyncio
async def test_atomic_ingestion_retry_after_commit_simulated_network_drop(client: AsyncClient, telephony_headers: dict):
    """Verify acceptance requirement 1:
    1. Backend receives ingestion.
    2. Backend commits successfully.
    3. Simulate response lost or timeout occurring after commit.
    4. Gateway retries identical ingestion payload.
    5. Backend returns successful idempotent response.
    6. No duplicate call, transcript, summary or lead records are created.
    """
    org_id = uuid4()
    call_id = uuid4()
    call_sid = "exotel_retry_after_commit_sid_001"

    existing_call = Call(
        id=call_id,
        organization_id=org_id,
        provider_call_id=call_sid,
        caller_number="+919876543210",
        receiver_number="+918047361234",
        status="in_progress",
        duration_seconds=5,
    )

    session = InMemoryTestDBSession(calls=[existing_call])

    async def mock_get_db():
        yield session

    app.dependency_overrides[get_db] = mock_get_db

    payload = {
        "organization_id": str(org_id),
        "call_sid": call_sid,
        "call_id": str(call_id),
        "status": "completed",
        "duration_seconds": 42,
        "recording_url": "https://s3.amazonaws.com/eduvoice-recordings/retry_test.mp3",
        "recording_status": "available",
        "transcripts": [
            {"speaker": "agent", "message": "Welcome to Apex Institute", "turn_index": 0},
            {"speaker": "caller", "message": "I need fee structure details", "turn_index": 1},
        ],
        "summary": {
            "summary": "Caller requested fee structure details for 2026 admissions.",
            "sentiment": "positive",
        },
        "lead": {
            "full_name": "Deepak Mehta",
            "phone_number": "+919876543210",
            "interested_course": "Data Science M.Tech",
        },
    }

    # Step 1 & 2: Backend receives ingestion and commits successfully
    resp1 = await client.post("/api/v1/internal/telephony/ingest-call", json=payload, headers=telephony_headers)
    assert resp1.status_code == 200
    assert session.committed is True
    assert existing_call.status == "completed"
    assert existing_call.duration_seconds == 42
    assert len(session.calls) == 1
    assert len(session.transcripts) == 2
    assert len(session.summaries) == 1
    assert len(session.leads) == 1

    # Step 3: Simulate the HTTP response being lost or timeout occurring on client after commit.
    # The client assumes the request may not have completed and triggers its retry loop with identical payload.

    # Step 4: Gateway retries the identical ingestion payload
    resp2 = await client.post("/api/v1/internal/telephony/ingest-call", json=payload, headers=telephony_headers)

    app.dependency_overrides.clear()

    # Step 5: Backend returns a successful idempotent response
    assert resp2.status_code == 200
    res_data = resp2.json()["data"]
    assert res_data["call_id"] == str(call_id)
    assert res_data["status"] == "completed"
    assert res_data["transcripts_count"] == 2
    assert res_data["has_summary"] is True
    assert res_data["has_lead"] is True

    # Step 6: Verify strictly zero duplicate call, transcript, summary, or lead records created
    assert len(session.calls) == 1
    assert len(session.transcripts) == 2
    assert len(session.summaries) == 1
    assert len(session.leads) == 1

    # Verify uniqueness constraints:
    # 1. Transcript turn_indices (0, 1) are unique for call_id
    turn_indices = [t.turn_index for t in session.transcripts.values()]
    assert sorted(turn_indices) == [0, 1]
    assert len(set(turn_indices)) == len(turn_indices)

    # 2. Exactly one summary exists for call_id
    summary_call_ids = [s.call_id for s in session.summaries.values()]
    assert summary_call_ids == [call_id]

    # 3. Exactly one lead exists for call_id
    lead_source_calls = [lead.source_call_id for lead in session.leads.values()]
    assert lead_source_calls == [call_id]


# ==============================================================================
# 3. Backward Compatibility Tests: /calls/register
# ==============================================================================


@pytest.mark.asyncio
async def test_backward_compatibility_calls_register(client: AsyncClient, telephony_headers: dict):
    """Test that existing endpoint POST /calls/register continues to function cleanly."""
    org_id = uuid4()
    agent_id = uuid4()

    session = InMemoryTestDBSession()

    async def mock_get_db():
        yield session

    app.dependency_overrides[get_db] = mock_get_db

    response = await client.post(
        "/api/v1/internal/telephony/calls/register",
        json={
            "call_sid": "legacy_call_sid_999",
            "organization_id": str(org_id),
            "agent_id": str(agent_id),
            "caller_number": "+919876543210",
            "receiver_number": "+918047361234",
            "direction": "inbound",
        },
        headers=telephony_headers,
    )

    app.dependency_overrides.clear()
    assert response.status_code == 200
    res_data = response.json()["data"]
    assert res_data["provider_call_id"] == "legacy_call_sid_999"
    assert res_data["status"] == "initiated"
    assert session.committed is True

