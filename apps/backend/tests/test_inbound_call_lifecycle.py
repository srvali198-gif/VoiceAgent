"""
Edu-Voice-Ai — Inbound Call Start Registration & Complete Lifecycle Test Suite
"""

from __future__ import annotations

import os
import sys

_root = os.path.abspath(os.path.join(os.path.dirname(__file__), "..", ".."))
_backend_dir = os.path.join(_root, "services", "backend")
_gateway_dir = os.path.join(_root, "services", "telephony-gateway")
if _backend_dir not in sys.path:
    sys.path.insert(0, _backend_dir)
if _gateway_dir not in sys.path:
    sys.path.append(_gateway_dir)

import asyncio
from datetime import UTC, datetime
from unittest.mock import AsyncMock, MagicMock, patch
from uuid import uuid4

import pytest
from app.core.config import settings
from app.db.models.agent import Agent
from app.db.models.call import Call, CallSummary, CallTranscript
from app.db.models.lead import Lead
from app.db.models.organization import Organization, OrganizationMember
from app.db.models.phone import PhoneNumber
from app.db.session import get_db, get_db_readonly
from app.dependencies.auth import require_org_member_or_service_key
from app.main import app
from httpx import AsyncClient
from sqlalchemy.exc import IntegrityError

TEST_INTERNAL_KEY = "test_telephony_secret_key_12345"
settings.INTERNAL_SERVICE_KEY = TEST_INTERNAL_KEY


@pytest.fixture
def telephony_headers() -> dict[str, str]:
    settings.INTERNAL_SERVICE_KEY = TEST_INTERNAL_KEY
    return {
        "X-Internal-Service-Key": TEST_INTERNAL_KEY,
        "Content-Type": "application/json",
    }


class MockDBResult:
    def __init__(self, item=None, items=None, count=1):
        self._item = item
        self._items = items or ([item] if item else [])
        self._count = count

    def scalar_one_or_none(self):
        return self._item

    def scalar_one(self):
        return self._item if self._item is not None else self._count

    def scalars(self):
        class S:
            def __init__(self, data):
                self._data = data

            def all(self):
                return self._data

            def first(self):
                return self._data[0] if self._data else None

        return S(self._items)

    def all(self):
        return self._items


# ==============================================================================
# 1. Successful Call Start Registration
# ==============================================================================
@pytest.mark.asyncio
async def test_call_start_registration_success(client: AsyncClient, telephony_headers: dict):
    """Test POST /api/v1/internal/telephony/register-call sets status to in_progress."""
    org_id = uuid4()
    agent_id = uuid4()
    call_sid = f"exotel_{uuid4().hex[:16]}"

    mock_org = Organization(id=org_id, name="Apex Institute", slug="apex-inst", is_active=True)
    mock_phone = PhoneNumber(id=uuid4(), organization_id=org_id, phone_number="+918047361234", status="active")
    mock_agent = Agent(id=agent_id, organization_id=org_id, name="Admissions Agent", is_active=True)
    calls_db: dict[str, Call] = {}

    class MockSession:
        async def execute(self, stmt):
            stmt_str = str(stmt).lower()
            if "phone_numbers" in stmt_str:
                return MockDBResult(item=mock_phone)
            if "calls" in stmt_str:
                return MockDBResult(item=calls_db.get(call_sid))
            return MockDBResult()

        async def get(self, model, ident):
            if model == Organization and ident == org_id:
                return mock_org
            if model == Agent and ident == agent_id:
                return mock_agent
            return None

        def add(self, obj):
            if isinstance(obj, Call):
                now = datetime.now(UTC)
                obj.id = obj.id or uuid4()
                obj.created_at = obj.created_at or now
                obj.updated_at = obj.updated_at or now
                calls_db[obj.provider_call_id] = obj

        async def commit(self):
            pass

        async def refresh(self, obj):
            pass

        async def rollback(self):
            pass

    app.dependency_overrides[get_db] = lambda: MockSession()

    try:
        payload = {
            "call_sid": call_sid,
            "organization_id": str(org_id),
            "agent_id": str(agent_id),
            "caller_number": "+919876543210",
            "receiver_number": "+918047361234",
            "direction": "inbound",
            "status": "in_progress",
        }
        resp = await client.post(
            "/api/v1/internal/telephony/register-call",
            json=payload,
            headers=telephony_headers,
        )
        assert resp.status_code == 201
        data = resp.json()
        assert data["success"] is True
        assert data["data"]["status"] == "in_progress"
        assert data["data"]["provider_call_id"] == call_sid
        assert data["data"]["organization_id"] == str(org_id)
        assert data["data"]["agent_id"] == str(agent_id)
    finally:
        app.dependency_overrides.pop(get_db, None)


# ==============================================================================
# 2. Organization and Agent Association
# ==============================================================================
@pytest.mark.asyncio
async def test_call_registration_org_agent_association(client: AsyncClient, telephony_headers: dict):
    """Verify that caller, receiver, organization, and agent are correctly linked."""
    org_id = uuid4()
    agent_id = uuid4()
    call_sid = f"exotel_{uuid4().hex[:16]}"
    mock_org = Organization(id=org_id, name="Global Tech", slug="global-tech", is_active=True)
    mock_phone = PhoneNumber(id=uuid4(), organization_id=org_id, phone_number="+918047369999", status="active")
    mock_agent = Agent(id=agent_id, organization_id=org_id, name="Tech Agent", is_active=True)

    captured_call = None

    class MockSession:
        async def execute(self, stmt):
            stmt_str = str(stmt).lower()
            if "phone_numbers" in stmt_str:
                return MockDBResult(item=mock_phone)
            return MockDBResult(item=None)

        async def get(self, model, ident):
            if model == Organization:
                return mock_org
            if model == Agent:
                return mock_agent
            return None

        def add(self, obj):
            nonlocal captured_call
            captured_call = obj
            now = datetime.now(UTC)
            obj.id = obj.id or uuid4()
            obj.created_at = obj.created_at or now
            obj.updated_at = obj.updated_at or now

        async def commit(self):
            pass

        async def refresh(self, obj):
            pass

        async def rollback(self):
            pass

    app.dependency_overrides[get_db] = lambda: MockSession()

    try:
        payload = {
            "call_sid": call_sid,
            "organization_id": str(org_id),
            "agent_id": str(agent_id),
            "caller_number": "+919123456789",
            "receiver_number": "+918047369999",
            "direction": "inbound",
            "status": "in_progress",
            "metadata": {"stream_sid": "stream_abc123"},
        }
        resp = await client.post(
            "/api/v1/internal/telephony/register-call",
            json=payload,
            headers=telephony_headers,
        )
        assert resp.status_code == 201
        assert captured_call is not None
        assert captured_call.organization_id == org_id
        assert captured_call.agent_id == agent_id
        assert captured_call.caller_number == "+919123456789"
        assert captured_call.receiver_number == "+918047369999"
        assert captured_call.phone_number_id == mock_phone.id
        assert captured_call.metadata_ == {"stream_sid": "stream_abc123"}
    finally:
        app.dependency_overrides.pop(get_db, None)


# ==============================================================================
# 3. Internal Service Authentication Verification
# ==============================================================================
@pytest.mark.asyncio
async def test_call_registration_service_auth(client: AsyncClient):
    """Verify that requests without or with invalid X-Internal-Service-Key return 401."""
    payload = {
        "call_sid": "exotel_unauthorized_123",
        "organization_id": str(uuid4()),
        "agent_id": str(uuid4()),
        "caller_number": "+919876543210",
        "receiver_number": "+918047361234",
    }

    # Missing Key
    resp_missing = await client.post("/api/v1/internal/telephony/register-call", json=payload)
    assert resp_missing.status_code == 401
    assert "UNAUTHORIZED_INTERNAL_SERVICE" in resp_missing.text

    # Invalid Key
    resp_invalid = await client.post(
        "/api/v1/internal/telephony/register-call",
        json=payload,
        headers={"X-Internal-Service-Key": "wrong_spoofed_key_value"},
    )
    assert resp_invalid.status_code == 401


# ==============================================================================
# 4. Organization Validation (Nonexistent, Inactive)
# ==============================================================================
@pytest.mark.asyncio
async def test_call_registration_org_validation(client: AsyncClient, telephony_headers: dict):
    """Test rejection when organization is nonexistent or inactive."""
    org_id = uuid4()
    mock_inactive_org = Organization(id=org_id, name="Inactive Org", slug="inactive", is_active=False)

    class MockSession:
        async def execute(self, stmt):
            return MockDBResult(item=None)

        async def get(self, model, ident):
            if model == Organization and ident == org_id:
                return mock_inactive_org
            return None

    app.dependency_overrides[get_db] = lambda: MockSession()

    try:
        # 1. Inactive organization -> 403
        payload = {
            "call_sid": "call_inactive_org",
            "organization_id": str(org_id),
            "agent_id": str(uuid4()),
            "caller_number": "+919876543210",
            "receiver_number": "+918047361234",
        }
        resp = await client.post("/api/v1/internal/telephony/register-call", json=payload, headers=telephony_headers)
        assert resp.status_code == 403
        assert resp.json()["error"]["code"] == "ORGANIZATION_INACTIVE"

        # 2. Nonexistent organization -> 404
        payload_nonexistent = {
            "call_sid": "call_nonexistent_org",
            "organization_id": str(uuid4()),
            "agent_id": str(uuid4()),
            "caller_number": "+919876543210",
            "receiver_number": "+918047361234",
        }
        resp_404 = await client.post("/api/v1/internal/telephony/register-call", json=payload_nonexistent, headers=telephony_headers)
        assert resp_404.status_code == 404
        assert resp_404.json()["error"]["code"] == "ORGANIZATION_NOT_FOUND"
    finally:
        app.dependency_overrides.pop(get_db, None)


# ==============================================================================
# 5. DID Validation (Unregistered, Mismatched Tenant, Inactive)
# ==============================================================================
@pytest.mark.asyncio
async def test_call_registration_did_validation(client: AsyncClient, telephony_headers: dict):
    """Test rejection when DID is unregistered, belongs to another tenant, or inactive."""
    org_id = uuid4()
    other_org_id = uuid4()
    mock_org = Organization(id=org_id, name="Apex Org", slug="apex", is_active=True)

    other_phone = PhoneNumber(id=uuid4(), organization_id=other_org_id, phone_number="+918047365555", status="active")
    inactive_phone = PhoneNumber(id=uuid4(), organization_id=org_id, phone_number="+918047366666", status="suspended")

    current_phone = None

    class MockSession:
        async def execute(self, stmt):
            stmt_str = str(stmt).lower()
            if "phone_numbers" in stmt_str:
                return MockDBResult(item=current_phone)
            return MockDBResult(item=None)

        async def get(self, model, ident):
            if model == Organization and ident == org_id:
                return mock_org
            return None

    app.dependency_overrides[get_db] = lambda: MockSession()

    try:
        # Unregistered DID -> 404
        current_phone = None
        payload_unreg = {
            "call_sid": "call_unreg_did",
            "organization_id": str(org_id),
            "agent_id": str(uuid4()),
            "caller_number": "+919876543210",
            "receiver_number": "+918047360000",
        }
        r1 = await client.post("/api/v1/internal/telephony/register-call", json=payload_unreg, headers=telephony_headers)
        assert r1.status_code == 404
        assert r1.json()["error"]["code"] == "DID_NOT_FOUND"

        # Mismatched Tenant DID -> 403
        current_phone = other_phone
        payload_mismatch = {
            "call_sid": "call_mismatch_did",
            "organization_id": str(org_id),
            "agent_id": str(uuid4()),
            "caller_number": "+919876543210",
            "receiver_number": "+918047365555",
        }
        r2 = await client.post("/api/v1/internal/telephony/register-call", json=payload_mismatch, headers=telephony_headers)
        assert r2.status_code == 403
        assert r2.json()["error"]["code"] == "DID_ORGANIZATION_MISMATCH"

        # Inactive DID -> 403
        current_phone = inactive_phone
        payload_inactive = {
            "call_sid": "call_inactive_did",
            "organization_id": str(org_id),
            "agent_id": str(uuid4()),
            "caller_number": "+919876543210",
            "receiver_number": "+918047366666",
        }
        r3 = await client.post("/api/v1/internal/telephony/register-call", json=payload_inactive, headers=telephony_headers)
        assert r3.status_code == 403
        assert r3.json()["error"]["code"] == "DID_INACTIVE"
    finally:
        app.dependency_overrides.pop(get_db, None)


# ==============================================================================
# 6. Agent Validation (Nonexistent, Mismatched Tenant, Inactive)
# ==============================================================================
@pytest.mark.asyncio
async def test_call_registration_agent_validation(client: AsyncClient, telephony_headers: dict):
    """Test rejection when agent does not exist, belongs to another tenant, or is inactive."""
    org_id = uuid4()
    other_org_id = uuid4()
    mock_org = Organization(id=org_id, name="Apex Org", slug="apex", is_active=True)
    mock_phone = PhoneNumber(id=uuid4(), organization_id=org_id, phone_number="+918047361234", status="active")

    other_agent_id = uuid4()
    inactive_agent_id = uuid4()
    mock_other_agent = Agent(id=other_agent_id, organization_id=other_org_id, name="Other Agent", is_active=True)
    mock_inactive_agent = Agent(id=inactive_agent_id, organization_id=org_id, name="Inactive Agent", is_active=False)

    class MockSession:
        async def execute(self, stmt):
            stmt_str = str(stmt).lower()
            if "phone_numbers" in stmt_str:
                return MockDBResult(item=mock_phone)
            return MockDBResult(item=None)

        async def get(self, model, ident):
            if model == Organization and ident == org_id:
                return mock_org
            if model == Agent and ident == other_agent_id:
                return mock_other_agent
            if model == Agent and ident == inactive_agent_id:
                return mock_inactive_agent
            return None

    app.dependency_overrides[get_db] = lambda: MockSession()

    try:
        # Agent Nonexistent -> 404
        payload_nonexistent_agent = {
            "call_sid": "call_no_agent",
            "organization_id": str(org_id),
            "agent_id": str(uuid4()),
            "caller_number": "+919876543210",
            "receiver_number": "+918047361234",
        }
        r1 = await client.post("/api/v1/internal/telephony/register-call", json=payload_nonexistent_agent, headers=telephony_headers)
        assert r1.status_code == 404
        assert r1.json()["error"]["code"] == "AGENT_NOT_FOUND"

        # Agent Mismatch Tenant -> 403
        payload_mismatch_agent = {
            "call_sid": "call_mismatch_agent",
            "organization_id": str(org_id),
            "agent_id": str(other_agent_id),
            "caller_number": "+919876543210",
            "receiver_number": "+918047361234",
        }
        r2 = await client.post("/api/v1/internal/telephony/register-call", json=payload_mismatch_agent, headers=telephony_headers)
        assert r2.status_code == 403
        assert r2.json()["error"]["code"] == "AGENT_ORGANIZATION_MISMATCH"

        # Agent Inactive -> 403
        payload_inactive_agent = {
            "call_sid": "call_inactive_agent",
            "organization_id": str(org_id),
            "agent_id": str(inactive_agent_id),
            "caller_number": "+919876543210",
            "receiver_number": "+918047361234",
        }
        r3 = await client.post("/api/v1/internal/telephony/register-call", json=payload_inactive_agent, headers=telephony_headers)
        assert r3.status_code == 403
        assert r3.json()["error"]["code"] == "AGENT_INACTIVE"
    finally:
        app.dependency_overrides.pop(get_db, None)


# ==============================================================================
# 7. Duplicate Call Registration Idempotency
# ==============================================================================
@pytest.mark.asyncio
async def test_call_registration_duplicate_idempotency(client: AsyncClient, telephony_headers: dict):
    """Submitting the same call_sid twice returns the existing record without creating a duplicate."""
    org_id = uuid4()
    agent_id = uuid4()
    call_sid = f"exotel_idempotent_{uuid4().hex[:16]}"
    call_id = uuid4()

    now = datetime.now(UTC)
    existing_call = Call(
        id=call_id,
        organization_id=org_id,
        agent_id=agent_id,
        provider_call_id=call_sid,
        caller_number="+919876543210",
        receiver_number="+918047361234",
        direction="inbound",
        status="in_progress",
        created_at=now,
        updated_at=now,
    )

    class MockSession:
        async def execute(self, stmt):
            stmt_str = str(stmt).lower()
            if "calls" in stmt_str:
                return MockDBResult(item=existing_call)
            return MockDBResult()

        async def get(self, model, ident):
            return None

        def add(self, obj):
            pytest.fail("Database add() should not be invoked on idempotent duplicate!")

        async def commit(self):
            pass

        async def refresh(self, obj):
            pass

    app.dependency_overrides[get_db] = lambda: MockSession()

    try:
        payload = {
            "call_sid": call_sid,
            "organization_id": str(org_id),
            "agent_id": str(agent_id),
            "caller_number": "+919876543210",
            "receiver_number": "+918047361234",
            "direction": "inbound",
            "status": "in_progress",
        }
        resp = await client.post(
            "/api/v1/internal/telephony/register-call",
            json=payload,
            headers=telephony_headers,
        )
        assert resp.status_code == 201
        data = resp.json()
        assert data["success"] is True
        assert data["data"]["id"] == str(call_id)
        assert "already registered" in data["message"]
    finally:
        app.dependency_overrides.pop(get_db, None)


# ==============================================================================
# 7b. Concurrent Simultaneous Duplicate Registration Requests
# ==============================================================================
@pytest.mark.asyncio
async def test_concurrent_simultaneous_duplicate_registration_requests(
    client: AsyncClient, telephony_headers: dict
):
    """
    Verifies that simultaneous duplicate registration requests for the same
    (organization_id, provider_call_id) safely resolve:
    - Exactly one call record is created.
    - All concurrent requests return HTTP 201/200 with identical call_id.
    - PostgreSQL uniqueness violation recovers safely via savepoint/rollback.
    """
    org_id = uuid4()
    agent_id = uuid4()
    call_sid = f"exotel_concurrent_{uuid4().hex[:16]}"
    call_id = uuid4()

    mock_org = Organization(id=org_id, name="Concurrency College", slug="concurrency", is_active=True)
    mock_phone = PhoneNumber(id=uuid4(), organization_id=org_id, phone_number="+918047361234", status="active")
    mock_agent = Agent(id=agent_id, organization_id=org_id, name="Concurrency Agent", is_active=True)

    calls_store: dict[str, Call] = {}
    lock = asyncio.Lock()

    class ConcurrencyMockSession:
        def __init__(self):
            self._nested_failed = False

        async def execute(self, stmt):
            stmt_str = str(stmt).lower()
            if "phone_numbers" in stmt_str:
                return MockDBResult(item=mock_phone)
            if "calls" in stmt_str:
                async with lock:
                    existing = calls_store.get(call_sid)
                return MockDBResult(item=existing)
            return MockDBResult()

        async def get(self, model, ident):
            if model == Organization and ident == org_id:
                return mock_org
            if model == Agent and ident == agent_id:
                return mock_agent
            return None

        from contextlib import asynccontextmanager

        @asynccontextmanager
        async def begin_nested(self):
            # Simulate atomic savepoint
            async with lock:
                if call_sid in calls_store:
                    raise IntegrityError(
                        "duplicate key value violates unique constraint",
                        params=None,
                        orig=Exception("unique violation"),
                    )
            yield self

        def add(self, obj):
            if isinstance(obj, Call):
                now = datetime.now(UTC)
                obj.id = call_id
                obj.created_at = obj.created_at or now
                obj.updated_at = obj.updated_at or now
                calls_store[call_sid] = obj

        async def flush(self):
            pass

        async def commit(self):
            pass

        async def refresh(self, obj):
            pass

        async def rollback(self):
            pass

    app.dependency_overrides[get_db] = lambda: ConcurrencyMockSession()

    try:
        payload = {
            "call_sid": call_sid,
            "organization_id": str(org_id),
            "agent_id": str(agent_id),
            "caller_number": "+919876543210",
            "receiver_number": "+918047361234",
            "direction": "inbound",
            "status": "in_progress",
        }

        # Send 8 concurrent registration requests simultaneously
        tasks = [
            client.post(
                "/api/v1/internal/telephony/register-call",
                json=payload,
                headers=telephony_headers,
            )
            for _ in range(8)
        ]
        responses = await asyncio.gather(*tasks)

        # Verify all 8 responses succeeded and received the exact same call_id
        returned_call_ids = set()
        for resp in responses:
            assert resp.status_code in (200, 201), f"Unexpected status {resp.status_code}: {resp.text}"
            data = resp.json()
            assert data["success"] is True
            returned_call_ids.add(data["data"]["id"])

        assert len(returned_call_ids) == 1, f"Expected exactly 1 call_id, got: {returned_call_ids}"
        assert next(iter(returned_call_ids)) == str(call_id)
        assert len(calls_store) == 1, f"Expected exactly 1 call stored, got: {len(calls_store)}"
    finally:
        app.dependency_overrides.pop(get_db, None)


# ==============================================================================
# 8. Active Call Listing Visibility (Dashboard Visibility)
# ==============================================================================
@pytest.mark.asyncio
async def test_active_call_listing_visibility(client: AsyncClient):
    """GET /api/v1/organizations/{org_id}/calls returns registered in_progress calls."""
    org_id = uuid4()
    agent_id = uuid4()
    call_sid = f"exotel_{uuid4().hex[:16]}"
    call_id = uuid4()

    now = datetime.now(UTC)
    in_progress_call = Call(
        id=call_id,
        organization_id=org_id,
        agent_id=agent_id,
        provider_call_id=call_sid,
        caller_number="+919876543210",
        receiver_number="+918047361234",
        direction="inbound",
        status="in_progress",
        started_at=now,
        duration_seconds=0,
        created_at=now,
        updated_at=now,
    )
    in_progress_call.transcripts = []
    in_progress_call.summary = None

    class MockSession:
        async def execute(self, stmt):
            stmt_str = str(stmt).lower()
            if "count" in stmt_str:
                return MockDBResult(count=1)
            return MockDBResult(items=[in_progress_call])

    mock_member = OrganizationMember(
        id=uuid4(),
        organization_id=org_id,
        user_id=uuid4(),
        role="admin",
    )

    app.dependency_overrides[get_db] = lambda: MockSession()
    app.dependency_overrides[get_db_readonly] = lambda: MockSession()
    app.dependency_overrides[require_org_member_or_service_key] = lambda: mock_member

    try:
        resp = await client.get(
            f"/api/v1/organizations/{org_id}/calls",
            params={"status": "in_progress", "direction": "inbound"},
        )
        assert resp.status_code == 200
        data = resp.json()
        assert data["success"] is True
        items = data["data"]
        assert len(items) == 1
        active_call = items[0]
        assert active_call["id"] == str(call_id)
        assert active_call["status"] == "in_progress"
        assert active_call["caller_number"] == "+919876543210"
        assert active_call["receiver_number"] == "+918047361234"
        assert active_call["started_at"] is not None
    finally:
        app.dependency_overrides.pop(get_db, None)
        app.dependency_overrides.pop(get_db_readonly, None)
        app.dependency_overrides.pop(require_org_member_or_service_key, None)


# ==============================================================================
# 9. Post-Call Ingestion Updates Existing Record (Zero Duplicate Rows)
# ==============================================================================
@pytest.mark.asyncio
async def test_post_call_ingestion_updates_existing_record_no_duplicate(
    client: AsyncClient, telephony_headers: dict
):
    """POST /api/v1/internal/telephony/ingest-call updates status to completed without duplicating rows."""
    org_id = uuid4()
    agent_id = uuid4()
    call_sid = f"exotel_{uuid4().hex[:16]}"
    call_id = uuid4()

    now = datetime.now(UTC)
    call_record = Call(
        id=call_id,
        organization_id=org_id,
        agent_id=agent_id,
        provider_call_id=call_sid,
        caller_number="+919876543210",
        receiver_number="+918047361234",
        direction="inbound",
        status="in_progress",
        started_at=now,
        duration_seconds=0,
        created_at=now,
        updated_at=now,
    )
    call_record.transcripts = []
    call_record.summary = None

    class MockSession:
        async def execute(self, stmt):
            stmt_str = str(stmt).lower()
            if "calls" in stmt_str:
                return MockDBResult(item=call_record)
            if "call_transcripts" in stmt_str:
                return MockDBResult(item=None, items=[])
            if "call_summaries" in stmt_str:
                return MockDBResult(item=None)
            if "leads" in stmt_str:
                return MockDBResult(item=None)
            return MockDBResult()

        def add(self, obj):
            if isinstance(obj, Call):
                pytest.fail("Duplicate Call object added during post-call ingestion!")

        async def flush(self):
            pass

        async def commit(self):
            pass

        async def refresh(self, obj):
            pass

    app.dependency_overrides[get_db] = lambda: MockSession()

    try:
        payload = {
            "call_sid": call_sid,
            "organization_id": str(org_id),
            "status": "completed",
            "duration_seconds": 142,
            "recording_url": "https://s3.ap-south-1.amazonaws.com/edu-voice-recordings/call_123.mp3",
            "transcripts": [
                {"speaker": "caller", "message": "Hi, what are the fees?", "turn_index": 0},
                {"speaker": "agent", "message": "The annual tuition is 1,20,000 INR.", "turn_index": 1},
            ],
            "summary": {
                "summary": "Caller inquired regarding fee structure.",
                "sentiment": "positive",
                "intent": "admission_inquiry",
                "key_topics": ["fees", "tuition"],
            },
        }

        resp = await client.post(
            "/api/v1/internal/telephony/ingest-call",
            json=payload,
            headers=telephony_headers,
        )
        assert resp.status_code == 201
        data = resp.json()
        assert data["success"] is True
        assert data["data"]["id"] == str(call_id)
        assert data["data"]["status"] == "completed"
        assert data["data"]["duration_seconds"] == 142
        assert call_record.status == "completed"
        assert call_record.duration_seconds == 142
        assert call_record.recording_url == "https://s3.ap-south-1.amazonaws.com/edu-voice-recordings/call_123.mp3"
    finally:
        app.dependency_overrides.pop(get_db, None)


# ==============================================================================
# 10. Failed Call Handling
# ==============================================================================
@pytest.mark.asyncio
async def test_failed_call_persistence_update(client: AsyncClient, telephony_headers: dict):
    """If a call terminates prematurely with error, status is updated to failed with disconnect_reason."""
    org_id = uuid4()
    call_sid = f"exotel_{uuid4().hex[:16]}"
    call_id = uuid4()

    now = datetime.now(UTC)
    existing_call = Call(
        id=call_id,
        organization_id=org_id,
        provider_call_id=call_sid,
        caller_number="+919876543210",
        receiver_number="+918047361234",
        status="in_progress",
        created_at=now,
        updated_at=now,
    )
    existing_call.transcripts = []
    existing_call.summary = None

    class MockSession:
        async def execute(self, stmt):
            return MockDBResult(item=existing_call)

        def add(self, obj):
            pass

        async def flush(self):
            pass

        async def commit(self):
            pass

        async def refresh(self, obj):
            pass

    app.dependency_overrides[get_db] = lambda: MockSession()

    try:
        payload = {
            "call_sid": call_sid,
            "organization_id": str(org_id),
            "status": "failed",
            "disconnect_reason": "voice_engine_disconnect",
        }
        resp = await client.post(
            "/api/v1/internal/telephony/ingest-call",
            json=payload,
            headers=telephony_headers,
        )
        assert resp.status_code == 201
        assert existing_call.status == "failed"
        assert existing_call.disconnect_reason == "voice_engine_disconnect"
    finally:
        app.dependency_overrides.pop(get_db, None)


# ==============================================================================
# 11. Transferred Call Handling
# ==============================================================================
@pytest.mark.asyncio
async def test_transferred_call_persistence_update(client: AsyncClient, telephony_headers: dict):
    """Test human counselor handoff persistence on call record."""
    org_id = uuid4()
    call_sid = f"exotel_transfer_{uuid4().hex[:16]}"
    call_id = uuid4()

    now = datetime.now(UTC)
    existing_call = Call(
        id=call_id,
        organization_id=org_id,
        provider_call_id=call_sid,
        caller_number="+919876543210",
        receiver_number="+918047361234",
        status="in_progress",
        created_at=now,
        updated_at=now,
    )
    existing_call.transcripts = []
    existing_call.summary = None

    class MockSession:
        async def execute(self, stmt):
            return MockDBResult(item=existing_call)

        def add(self, obj):
            pass

        async def flush(self):
            pass

        async def commit(self):
            pass

        async def refresh(self, obj):
            pass

    app.dependency_overrides[get_db] = lambda: MockSession()

    try:
        payload = {
            "call_sid": call_sid,
            "organization_id": str(org_id),
            "status": "completed",
            "transferred_to_human": True,
            "transferred_to_phone": "+918047369999",
            "handoff_reason": "complex_scholarship_inquiry",
        }
        resp = await client.post(
            "/api/v1/internal/telephony/ingest-call",
            json=payload,
            headers=telephony_headers,
        )
        assert resp.status_code == 201
        assert existing_call.transferred_to_human is True
        assert existing_call.transferred_to_phone == "+918047369999"
        assert existing_call.handoff_reason == "complex_scholarship_inquiry"
    finally:
        app.dependency_overrides.pop(get_db, None)


# ==============================================================================
# 14. Transcript, Summary and Lead Persistence
# ==============================================================================
@pytest.mark.asyncio
async def test_transcript_summary_lead_persistence(client: AsyncClient, telephony_headers: dict):
    """Post-call payload atomically saves transcripts, summary, and lead onto registered Call."""
    org_id = uuid4()
    agent_id = uuid4()
    call_sid = f"exotel_{uuid4().hex[:16]}"
    call_id = uuid4()

    now = datetime.now(UTC)
    existing_call = Call(
        id=call_id,
        organization_id=org_id,
        agent_id=agent_id,
        provider_call_id=call_sid,
        caller_number="+919876543210",
        receiver_number="+918047361234",
        status="in_progress",
        created_at=now,
        updated_at=now,
    )
    existing_call.transcripts = []
    existing_call.summary = None

    added_items = []

    class MockSession:
        async def execute(self, stmt):
            stmt_str = str(stmt).lower()
            if "calls" in stmt_str:
                return MockDBResult(item=existing_call)
            if "call_transcripts" in stmt_str:
                return MockDBResult(item=None, items=[])
            return MockDBResult()

        def add(self, obj):
            added_items.append(obj)

        async def flush(self):
            pass

        async def commit(self):
            pass

        async def refresh(self, obj):
            pass

    app.dependency_overrides[get_db] = lambda: MockSession()

    try:
        payload = {
            "call_sid": call_sid,
            "organization_id": str(org_id),
            "status": "completed",
            "duration_seconds": 60,
            "transcripts": [
                {"speaker": "caller", "message": "Can I apply for MBA?", "turn_index": 0},
                {"speaker": "agent", "message": "Yes, admissions are open.", "turn_index": 1},
            ],
            "summary": {
                "summary": "Candidate inquired about MBA admissions.",
                "sentiment": "positive",
                "key_topics": ["mba", "admissions"],
                "action_items": ["Follow up with fee breakdown"],
            },
            "lead": {
                "full_name": "Ramesh Kumar",
                "phone": "+919876543210",
                "course_interested": "MBA",
            },
        }

        resp = await client.post(
            "/api/v1/internal/telephony/ingest-call",
            json=payload,
            headers=telephony_headers,
        )
        assert resp.status_code == 201

        # Check transcript objects
        transcripts = [it for it in added_items if isinstance(it, CallTranscript)]
        assert len(transcripts) == 2

        # Check summary object
        summaries = [it for it in added_items if isinstance(it, CallSummary)]
        assert len(summaries) == 1
        assert summaries[0].summary == "Candidate inquired about MBA admissions."
        assert summaries[0].sentiment == "positive"

        # Check lead object
        leads = [it for it in added_items if isinstance(it, Lead)]
        assert len(leads) == 1
        assert leads[0].full_name == "Ramesh Kumar"
        assert leads[0].interested_course == "MBA"
    finally:
        app.dependency_overrides.pop(get_db, None)


# ==============================================================================
# 15. Tenant RBAC Isolation Boundary
# ==============================================================================
@pytest.mark.asyncio
async def test_tenant_isolation_boundary_on_calls(client: AsyncClient):
    """Users of Organization A cannot access calls belonging to Organization B."""
    from tests.conftest import create_test_jwt

    _org_a = uuid4()
    org_b = uuid4()
    user_id = uuid4()
    token = create_test_jwt(user_id=str(user_id))

    class MockSession:
        async def execute(self, stmt):
            # No membership found for org_b
            return MockDBResult(item=None)

    app.dependency_overrides[get_db] = lambda: MockSession()
    app.dependency_overrides[get_db_readonly] = lambda: MockSession()

    try:
        resp = await client.get(
            f"/api/v1/organizations/{org_b}/calls",
            headers={"Authorization": f"Bearer {token}"},
        )
        assert resp.status_code == 403
        assert "Access denied" in resp.text
    finally:
        app.dependency_overrides.pop(get_db, None)
        app.dependency_overrides.pop(get_db_readonly, None)


# ==============================================================================
# 16. Recording Playback & Streaming Verification
# ==============================================================================
@pytest.mark.asyncio
async def test_recording_metadata_and_streaming(client: AsyncClient):
    """Test recording metadata retrieval, streaming, unavailable, and expired states."""
    org_id = uuid4()
    call_id = uuid4()
    mock_member = OrganizationMember(
        id=uuid4(),
        organization_id=org_id,
        user_id=uuid4(),
        role="admin",
    )

    now = datetime.now(UTC)
    call_with_rec = Call(
        id=call_id,
        organization_id=org_id,
        provider_call_id="exotel_rec_1",
        caller_number="+919876543210",
        receiver_number="+918047361234",
        status="completed",
        duration_seconds=120,
        recording_url="https://carrier-s3.com/rec/call_1.mp3",
        metadata_={"handoff_recording_url": "https://carrier-s3.com/rec/handoff_1.mp3"},
        created_at=now,
        updated_at=now,
    )
    call_no_rec = Call(
        id=uuid4(),
        organization_id=org_id,
        provider_call_id="exotel_no_rec",
        caller_number="+919876543210",
        receiver_number="+918047361234",
        status="completed",
        duration_seconds=30,
        recording_url=None,
        created_at=now,
        updated_at=now,
    )

    current_lookup_call = call_with_rec

    class MockSession:
        async def execute(self, stmt):
            return MockDBResult(item=current_lookup_call)

    app.dependency_overrides[get_db] = lambda: MockSession()
    app.dependency_overrides[require_org_member_or_service_key] = lambda: mock_member

    try:
        # 1. Metadata available -> 200 OK
        current_lookup_call = call_with_rec
        resp_meta = await client.get(f"/api/v1/organizations/{org_id}/calls/{call_id}/recording")
        assert resp_meta.status_code == 200
        data = resp_meta.json()
        assert data["success"] is True
        assert data["data"]["status"] == "available"
        assert data["data"]["recording_url"] == "https://carrier-s3.com/rec/call_1.mp3"
        assert data["data"]["duration_seconds"] == 120

        # 2. Recording unavailable -> 404
        current_lookup_call = call_no_rec
        resp_none = await client.get(f"/api/v1/organizations/{org_id}/calls/{call_no_rec.id}/recording")
        assert resp_none.status_code == 404
        assert resp_none.json()["error"]["code"] == "RECORDING_NOT_FOUND"

        # 2b. Human handoff recording separation
        current_lookup_call = call_with_rec
        resp_handoff_meta = await client.get(f"/api/v1/organizations/{org_id}/calls/{call_id}/recording?recording_type=handoff")
        assert resp_handoff_meta.status_code == 200
        assert resp_handoff_meta.json()["data"]["recording_url"] == "https://carrier-s3.com/rec/handoff_1.mp3"
        assert resp_handoff_meta.json()["data"]["recording_type"] == "handoff"

        # 3. Audio Streaming Success -> 200 with audio bytes
        current_lookup_call = call_with_rec

        mock_ok_resp = MagicMock()
        mock_ok_resp.status_code = 200
        mock_ok_resp.content = b"ID3_MPEG_AUDIO_STREAM_BYTES_SAMPLE"
        mock_ok_resp.headers = {"content-type": "audio/mpeg"}

        mock_client_ok = AsyncMock()
        mock_client_ok.get.return_value = mock_ok_resp

        with patch("app.api.v1.calls.httpx.AsyncClient", return_value=mock_client_ok):
            resp_stream = await client.get(f"/api/v1/organizations/{org_id}/calls/{call_id}/recording/stream")
            assert resp_stream.status_code == 200
            assert resp_stream.headers["content-type"] == "audio/mpeg"
            assert resp_stream.headers["accept-ranges"] == "bytes"
            assert resp_stream.content == b"ID3_MPEG_AUDIO_STREAM_BYTES_SAMPLE"

        # 3b. Range request streaming -> 206 Partial Content
        mock_206_resp = MagicMock()
        mock_206_resp.status_code = 206
        mock_206_resp.content = b"BYTES_RANGE_CHUNK"
        mock_206_resp.headers = {
            "content-type": "audio/mpeg",
            "content-range": "bytes 0-16/1024",
            "accept-ranges": "bytes",
        }
        mock_client_206 = AsyncMock()
        mock_client_206.get.return_value = mock_206_resp

        with patch("app.api.v1.calls.httpx.AsyncClient", return_value=mock_client_206):
            resp_range = await client.get(
                f"/api/v1/organizations/{org_id}/calls/{call_id}/recording/stream",
                headers={"Range": "bytes=0-16"},
            )
            assert resp_range.status_code == 206
            assert resp_range.headers["content-range"] == "bytes 0-16/1024"
            assert resp_range.headers["accept-ranges"] == "bytes"
            assert resp_range.content == b"BYTES_RANGE_CHUNK"

        # 4. Audio Streaming Expired Upstream -> 410 RECORDING_EXPIRED
        mock_expired_resp = MagicMock()
        mock_expired_resp.status_code = 410
        mock_client_expired = AsyncMock()
        mock_client_expired.get.return_value = mock_expired_resp

        with patch("app.api.v1.calls.httpx.AsyncClient", return_value=mock_client_expired):
            resp_expired = await client.get(f"/api/v1/organizations/{org_id}/calls/{call_id}/recording/stream")
            assert resp_expired.status_code == 410
            assert resp_expired.json()["error"]["code"] == "RECORDING_EXPIRED"

    finally:
        app.dependency_overrides.pop(get_db, None)
        app.dependency_overrides.pop(require_org_member_or_service_key, None)


# ==============================================================================
# 17. Call History Pagination & Transcript Turn Verification
# ==============================================================================
@pytest.mark.asyncio
async def test_call_history_pagination_and_11_transcripts(client: AsyncClient):
    """Verify pageSize=100 and page_size=100 pagination aliases and 11 transcript turns."""
    org_id = uuid4()
    call_id = uuid4()
    now = datetime.now(UTC)

    mock_member = OrganizationMember(
        id=uuid4(),
        organization_id=org_id,
        user_id=uuid4(),
        role="admin",
    )

    sample_call = Call(
        id=call_id,
        organization_id=org_id,
        provider_call_id="exotel_sid_nov2",
        caller_number="+919876543210",
        receiver_number="+918047361234",
        direction="inbound",
        status="completed",
        started_at=now,
        duration_seconds=86,
        recording_url="https://recordings.exotel.com/exotelrecordings/care_health_rec.mp3",
        created_at=now,
        updated_at=now,
    )

    sample_transcripts = [
        CallTranscript(
            id=uuid4(),
            call_id=call_id,
            organization_id=org_id,
            speaker="agent" if i % 2 == 0 else "caller",
            message=f"Turn message content {i}",
            turn_index=i,
            created_at=now,
        )
        for i in range(11)
    ]
    sample_call.transcripts = sample_transcripts

    sample_summary = CallSummary(
        id=uuid4(),
        organization_id=org_id,
        call_id=call_id,
        summary="Caller inquired about MBA admission deadlines and scholarship criteria.",
        sentiment="positive",
        intent="admission_inquiry",
        key_topics=["MBA Admission", "Scholarship", "Fee Structure"],
        action_items=["Send brochure on WhatsApp", "Follow up tomorrow"],
        caller_satisfaction_score=5,
        created_at=now,
    )
    sample_call.summary = sample_summary

    class MockSession:
        async def execute(self, stmt):
            stmt_str = str(stmt).lower()
            if "count" in stmt_str:
                return MockDBResult(item=22)
            return MockDBResult(items=[sample_call], item=sample_call)

    app.dependency_overrides[get_db] = lambda: MockSession()
    app.dependency_overrides[require_org_member_or_service_key] = lambda: mock_member

    try:
        # A. Verify page_size=100
        resp_snake = await client.get(
            f"/api/v1/organizations/{org_id}/calls",
            params={"page": 1, "page_size": 100},
        )
        assert resp_snake.status_code == 200
        snake_data = resp_snake.json()
        assert snake_data["meta"]["page_size"] == 100
        assert snake_data["meta"]["total"] == 22

        # B. Verify pageSize=100 (camelCase alias)
        resp_camel = await client.get(
            f"/api/v1/organizations/{org_id}/calls",
            params={"page": 1, "pageSize": 100},
        )
        assert resp_camel.status_code == 200
        camel_data = resp_camel.json()
        assert camel_data["meta"]["page_size"] == 100
        assert camel_data["meta"]["total"] == 22

        # C. Verify Call Detail endpoint with 11 transcript turns and summary
        resp_detail = await client.get(
            f"/api/v1/organizations/{org_id}/calls/{call_id}"
        )
        assert resp_detail.status_code == 200
        detail_data = resp_detail.json()["data"]
        assert detail_data["id"] == str(call_id)
        assert detail_data["duration_seconds"] == 86
        assert len(detail_data["transcripts"]) == 11
        assert detail_data["transcripts"][0]["speaker"] == "agent"
        assert detail_data["transcripts"][10]["speaker"] == "agent"
        assert detail_data["summary"]["sentiment"] == "positive"
        assert detail_data["summary"]["intent"] == "admission_inquiry"
        assert detail_data["summary"]["caller_satisfaction_score"] == 5
        assert len(detail_data["summary"]["key_topics"]) == 3
        assert len(detail_data["summary"]["action_items"]) == 2

    finally:
        app.dependency_overrides.pop(get_db, None)
        app.dependency_overrides.pop(require_org_member_or_service_key, None)


# ==============================================================================
# 18. Recording Streaming Comprehensive Security & Failure Modes
# ==============================================================================
@pytest.mark.asyncio
async def test_recording_streaming_comprehensive_matrix(client: AsyncClient):
    """Verify HTTP 200, HTTP 206 byte-range, 416 invalid range, 404 missing, 401 unauthorized, wrong org."""
    org_id = uuid4()
    wrong_org_id = uuid4()
    call_id = uuid4()
    now = datetime.now(UTC)

    mock_member = OrganizationMember(
        id=uuid4(),
        organization_id=org_id,
        user_id=uuid4(),
        role="admin",
    )

    call_with_both_recordings = Call(
        id=call_id,
        organization_id=org_id,
        provider_call_id="exotel_rec_stream_test",
        caller_number="+919876543210",
        receiver_number="+918047361234",
        status="completed",
        duration_seconds=120,
        recording_url="https://recordings.exotel.com/exotelrecordings/ACC123/voicebot.mp3",
        metadata_={
            "handoff_recording_url": "https://recordings.exotel.com/exotelrecordings/ACC123/handoff.mp3",
            "bot_recording_url": "https://recordings.exotel.com/exotelrecordings/ACC123/voicebot.mp3",
        },
        created_at=now,
        updated_at=now,
    )

    current_lookup_call = call_with_both_recordings

    class MockSession:
        async def execute(self, stmt):
            return MockDBResult(item=current_lookup_call)

    app.dependency_overrides[get_db] = lambda: MockSession()
    app.dependency_overrides[require_org_member_or_service_key] = lambda: mock_member

    try:
        # 1. HTTP 200 Full response
        mock_200_resp = MagicMock()
        mock_200_resp.status_code = 200
        mock_200_resp.content = b"FULL_AUDIO_BINARY_STREAM_CONTENT"
        mock_200_resp.headers = {"content-type": "audio/mpeg"}

        mock_client_200 = AsyncMock()
        mock_client_200.get.return_value = mock_200_resp

        with patch("app.api.v1.calls.httpx.AsyncClient", return_value=mock_client_200):
            resp = await client.get(f"/api/v1/organizations/{org_id}/calls/{call_id}/recording/stream")
            assert resp.status_code == 200
            assert resp.headers["content-type"] == "audio/mpeg"
            assert resp.headers["accept-ranges"] == "bytes"
            assert resp.content == b"FULL_AUDIO_BINARY_STREAM_CONTENT"

        # 2. HTTP 206 Byte-range response
        mock_206_resp = MagicMock()
        mock_206_resp.status_code = 206
        mock_206_resp.content = b"PARTIAL_BYTE_CHUNK"
        mock_206_resp.headers = {
            "content-type": "audio/mpeg",
            "content-range": "bytes 0-17/1024",
            "accept-ranges": "bytes",
        }

        mock_client_206 = AsyncMock()
        mock_client_206.get.return_value = mock_206_resp

        with patch("app.api.v1.calls.httpx.AsyncClient", return_value=mock_client_206):
            resp_206 = await client.get(
                f"/api/v1/organizations/{org_id}/calls/{call_id}/recording/stream",
                headers={"Range": "bytes=0-17"},
            )
            assert resp_206.status_code == 206
            assert resp_206.headers["content-range"] == "bytes 0-17/1024"
            assert resp_206.content == b"PARTIAL_BYTE_CHUNK"

        # 3. Invalid range request -> Upstream 416 Range Not Satisfiable
        mock_416_resp = MagicMock()
        mock_416_resp.status_code = 416
        mock_client_416 = AsyncMock()
        mock_client_416.get.return_value = mock_416_resp

        with patch("app.api.v1.calls.httpx.AsyncClient", return_value=mock_client_416):
            resp_416 = await client.get(
                f"/api/v1/organizations/{org_id}/calls/{call_id}/recording/stream",
                headers={"Range": "bytes=99999-999999"},
            )
            assert resp_416.status_code == 416
            assert resp_416.json()["error"]["code"] == "RANGE_NOT_SATISFIABLE"

        # 4. Wrong organization -> 404 NOT FOUND
        current_lookup_call = None
        resp_wrong_org = await client.get(
            f"/api/v1/organizations/{wrong_org_id}/calls/{call_id}/recording/stream"
        )
        assert resp_wrong_org.status_code == 404
        current_lookup_call = call_with_both_recordings

        # 5. Non-overlapping isolation: Voicebot leg vs Human-handoff leg
        with patch("app.api.v1.calls.httpx.AsyncClient", return_value=mock_client_200):
            # Default is voicebot
            resp_bot = await client.get(f"/api/v1/organizations/{org_id}/calls/{call_id}/recording/stream")
            assert resp_bot.status_code == 200
            call_url = mock_client_200.get.call_args[0][0]
            assert "voicebot.mp3" in call_url

            # Explicit handoff leg
            resp_handoff = await client.get(
                f"/api/v1/organizations/{org_id}/calls/{call_id}/recording/stream?recording_type=handoff"
            )
            assert resp_handoff.status_code == 200
            handoff_url = mock_client_200.get.call_args[0][0]
            assert "handoff.mp3" in handoff_url
            assert handoff_url != call_url, "Voicebot and handoff recordings must not collide or overwrite each other"

    finally:
        app.dependency_overrides.pop(get_db, None)
        app.dependency_overrides.pop(require_org_member_or_service_key, None)

    # 6. Unauthorized user (no dependency override for auth)
    resp_unauth = await client.get(f"/api/v1/organizations/{org_id}/calls/{call_id}/recording/stream")
    assert resp_unauth.status_code in (401, 403)
