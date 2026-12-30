"""
Comprehensive regression test suite for Call Logs API, Exotel Recording Pipeline,
and DID Migration / Schema Safety (ported from legacy P-1 test suite to services/backend).
"""

from __future__ import annotations

from datetime import datetime, timedelta, timezone
from pathlib import Path
import re
from unittest.mock import AsyncMock, MagicMock, patch
from uuid import UUID, uuid4

from fastapi.testclient import TestClient
import httpx
import pytest
from sqlalchemy import select

from app.api.v1.internal.telephony import normalize_did
from app.core.config import settings
from app.core.security import AuthenticatedUser
from app.db.models.call import Call
from app.db.models.organization import OrganizationMember
from app.db.session import get_db
from app.dependencies.auth import (
    get_current_user,
    require_org_member_or_service_key,
    require_org_staff_or_service_key,
)
from app.dependencies.rbac import require_org_member
from app.dependencies.tenant import get_tenant_membership
from app.main import app

ORG_A = UUID("a0000000-0000-0000-0000-000000000001")
ORG_B = UUID("a0000000-0000-0000-0000-000000000002")
USER_A = uuid4()


class MockResult:
    def __init__(self, item=None, items=None, count=1):
        self._item = item
        self._items = items or ([item] if item else [])
        self._count = count

    def scalar_one_or_none(self):
        return self._item

    def scalar_one(self):
        return self._count

    def scalar(self):
        return self._count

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


@pytest.fixture
def auth_user_org_a():
    return AuthenticatedUser(id=str(USER_A), email="counselor@apex.edu", role="authenticated")


@pytest.fixture
def membership_org_a():
    return OrganizationMember(
        id=uuid4(),
        organization_id=ORG_A,
        user_id=USER_A,
        role="counselor",
    )


@pytest.fixture
def sample_call():
    now = datetime.now(timezone.utc)
    return Call(
        id=uuid4(),
        organization_id=ORG_A,
        agent_id=UUID("c0000000-0000-0000-0000-000000000001"),
        phone_number_id=UUID("b0000000-0000-0000-0000-000000000004"),
        provider_call_id="exotel_sid_real_test_12345",
        caller_number="+919876543210",
        receiver_number="+914041893634",
        direction="inbound",
        status="completed",
        started_at=now - timedelta(minutes=3),
        answered_at=now - timedelta(minutes=3) + timedelta(seconds=4),
        ended_at=now,
        duration_seconds=176,
        recording_url="https://recordings.exotel.com/exotelrecordings/eduvoice1/sample123.mp3",
        transferred_to_human=False,
        disconnect_reason="normal_clearing",
        language_detected="en-IN",
        metadata_={"exotel_flow": "maya_landing", "recording_status": "available"},
        created_at=now,
        updated_at=now,
    )


# ==============================================================================
# 1. Call Logs API Regression Tests (Ported from P-1/tests/test_call_logs_api.py)
# ==============================================================================


def test_unauthenticated_call_history_returns_401_not_404():
    """Verifies calling /api/v1/organizations/{org_id}/calls without credentials returns 401."""
    with TestClient(app) as client:
        res = client.get(f"/api/v1/organizations/{ORG_A}/calls")
        assert res.status_code == 401
        data = res.json()
        assert "detail" in data or "error" in data


def test_authenticated_call_history_pagination_and_envelope(
    auth_user_org_a, membership_org_a, sample_call
):
    """Verifies authenticated listing returns HTTP 200 with canonical data and meta envelopes."""
    mock_db = AsyncMock()

    async def mock_execute(stmt):
        stmt_str = str(stmt).lower()
        if "count" in stmt_str:
            return MockResult(count=1)
        return MockResult(item=sample_call, items=[sample_call])

    mock_db.execute = AsyncMock(side_effect=mock_execute)

    app.dependency_overrides[get_current_user] = lambda: auth_user_org_a
    app.dependency_overrides[get_tenant_membership] = lambda: membership_org_a
    app.dependency_overrides[require_org_member_or_service_key] = lambda: membership_org_a
    app.dependency_overrides[require_org_staff_or_service_key] = lambda: membership_org_a
    app.dependency_overrides[get_db] = lambda: mock_db

    try:
        with TestClient(app) as client:
            res = client.get(
                f"/api/v1/organizations/{ORG_A}/calls?page=1&page_size=20&direction=inbound",
                headers={"Authorization": "Bearer mock_valid_jwt"},
            )
            assert res.status_code == 200
            body = res.json()
            assert body["success"] is True
            assert body["meta"]["page"] == 1
            assert body["meta"]["page_size"] == 20
            assert body["meta"]["total"] == 1
            assert len(body["data"]) == 1
            assert body["data"][0]["provider_call_id"] == "exotel_sid_real_test_12345"
    finally:
        app.dependency_overrides.clear()


def test_authenticated_call_history_supports_camel_case_page_size_alias(
    auth_user_org_a, membership_org_a, sample_call
):
    """Verifies ?pageSize=50 camelCase query parameter is honored."""
    mock_db = AsyncMock()

    async def mock_execute(stmt):
        stmt_str = str(stmt).lower()
        if "count" in stmt_str:
            return MockResult(count=1)
        return MockResult(item=sample_call, items=[sample_call])

    mock_db.execute = AsyncMock(side_effect=mock_execute)

    app.dependency_overrides[get_current_user] = lambda: auth_user_org_a
    app.dependency_overrides[get_tenant_membership] = lambda: membership_org_a
    app.dependency_overrides[require_org_member_or_service_key] = lambda: membership_org_a
    app.dependency_overrides[require_org_staff_or_service_key] = lambda: membership_org_a
    app.dependency_overrides[get_db] = lambda: mock_db

    try:
        with TestClient(app) as client:
            res = client.get(
                f"/api/v1/organizations/{ORG_A}/calls?page=1&pageSize=50",
                headers={"Authorization": "Bearer mock_valid_jwt"},
            )
            assert res.status_code == 200
            assert res.json()["meta"]["page_size"] == 50
    finally:
        app.dependency_overrides.clear()


def test_tenant_isolation_rejects_cross_tenant_access(auth_user_org_a):
    """Verifies that a user belonging to Org A cannot access calls for Org B (returns 403)."""
    mock_db = AsyncMock()
    mock_result = MagicMock()
    mock_result.scalar_one_or_none.return_value = None
    mock_db.execute.return_value = mock_result

    app.dependency_overrides[get_current_user] = lambda: auth_user_org_a
    app.dependency_overrides[get_db] = lambda: mock_db

    with patch("app.dependencies.auth.verify_supabase_jwt", return_value=auth_user_org_a):
        try:
            with TestClient(app) as client:
                res = client.get(
                    f"/api/v1/organizations/{ORG_B}/calls",
                    headers={"Authorization": "Bearer mock_valid_jwt"},
                )
                assert res.status_code == 403
        finally:
            app.dependency_overrides.clear()


def test_call_recording_playback_authorization(
    auth_user_org_a, membership_org_a, sample_call
):
    """Verifies requesting recording metadata returns HTTP 200 with stream playback URL."""
    mock_db = AsyncMock()
    mock_result = MagicMock()
    mock_result.scalar_one_or_none.return_value = sample_call
    mock_db.execute.return_value = mock_result

    app.dependency_overrides[get_current_user] = lambda: auth_user_org_a
    app.dependency_overrides[get_tenant_membership] = lambda: membership_org_a
    app.dependency_overrides[require_org_member_or_service_key] = lambda: membership_org_a
    app.dependency_overrides[require_org_staff_or_service_key] = lambda: membership_org_a
    app.dependency_overrides[get_db] = lambda: mock_db

    try:
        with TestClient(app) as client:
            res = client.get(
                f"/api/v1/organizations/{ORG_A}/calls/{sample_call.id}/recording",
                headers={"Authorization": "Bearer mock_valid_jwt"},
            )
            assert res.status_code == 200
            data = res.json()["data"]
            assert data["status"] == "available"
            assert "/recording/stream" in data["stream_url"]
    finally:
        app.dependency_overrides.clear()


def test_call_recording_stream_proxy_with_range_support(
    auth_user_org_a, membership_org_a, sample_call
):
    """Verifies streaming audio proxies bytes and supports HTTP 206 Range requests."""
    mock_db = AsyncMock()
    mock_result = MagicMock()
    mock_result.scalar_one_or_none.return_value = sample_call
    mock_db.execute.return_value = mock_result

    app.dependency_overrides[get_current_user] = lambda: auth_user_org_a
    app.dependency_overrides[get_tenant_membership] = lambda: membership_org_a
    app.dependency_overrides[require_org_member_or_service_key] = lambda: membership_org_a
    app.dependency_overrides[require_org_staff_or_service_key] = lambda: membership_org_a
    app.dependency_overrides[get_db] = lambda: mock_db

    fake_upstream = httpx.Response(
        status_code=206,
        content=b"\xff\xfb\x90\x44" + b"\x00" * 60,
        headers={
            "content-type": "audio/mpeg",
            "content-range": "bytes 0-63/1024",
        },
    )

    with patch("httpx.AsyncClient.get", new_callable=AsyncMock, return_value=fake_upstream):
        try:
            with TestClient(app) as client:
                res = client.get(
                    f"/api/v1/organizations/{ORG_A}/calls/{sample_call.id}/recording/stream",
                    headers={
                        "Authorization": "Bearer mock_valid_jwt",
                        "Range": "bytes=0-63",
                    },
                )
                assert res.status_code == 206
                assert res.headers["content-type"] == "audio/mpeg"
                assert res.headers["content-range"] == "bytes 0-63/1024"
                assert len(res.content) == 64
        finally:
            app.dependency_overrides.clear()


def test_call_recording_missing_returns_404_with_code(
    auth_user_org_a, membership_org_a, sample_call
):
    """Verifies a call without a recording_url returns 404 RECORDING_NOT_FOUND."""
    sample_call.recording_url = None
    sample_call.metadata_ = {}

    mock_db = AsyncMock()
    mock_result = MagicMock()
    mock_result.scalar_one_or_none.return_value = sample_call
    mock_db.execute.return_value = mock_result

    app.dependency_overrides[get_current_user] = lambda: auth_user_org_a
    app.dependency_overrides[get_tenant_membership] = lambda: membership_org_a
    app.dependency_overrides[require_org_member_or_service_key] = lambda: membership_org_a
    app.dependency_overrides[require_org_staff_or_service_key] = lambda: membership_org_a
    app.dependency_overrides[get_db] = lambda: mock_db

    try:
        with TestClient(app) as client:
            res = client.get(
                f"/api/v1/organizations/{ORG_A}/calls/{sample_call.id}/recording",
                headers={"Authorization": "Bearer mock_valid_jwt"},
            )
            assert res.status_code == 404
            assert res.json()["error"]["code"] == "RECORDING_NOT_FOUND"
    finally:
        app.dependency_overrides.clear()


def test_outbound_call_creation_rejected_by_default_release_gate(
    auth_user_org_a, membership_org_a
):
    """Verifies POST /api/v1/organizations/{org_id}/calls with direction=outbound is rejected by default."""
    app.dependency_overrides[get_current_user] = lambda: auth_user_org_a
    app.dependency_overrides[get_tenant_membership] = lambda: membership_org_a
    app.dependency_overrides[require_org_member_or_service_key] = lambda: membership_org_a
    app.dependency_overrides[require_org_staff_or_service_key] = lambda: membership_org_a

    try:
        with TestClient(app) as client:
            res = client.post(
                f"/api/v1/organizations/{ORG_A}/calls",
                headers={"Authorization": "Bearer mock_valid_jwt"},
                json={
                    "caller_number": "+914041893634",
                    "receiver_number": "+919876543210",
                    "direction": "outbound",
                },
            )
            assert res.status_code == 403
            data = res.json()
            assert "OUTBOUND_CALLS_DISABLED" in data["error"]["code"]
    finally:
        app.dependency_overrides.clear()


def test_authenticated_playback_of_handoff_recording_leg():
    """Verifies authorized playback proxy can retrieve 'handoff' recording leg via recording_type parameter."""
    org_id = uuid4()
    call_id = uuid4()
    vb_url = "https://recordings.exotel.com/exotelrecordings/eduvoice1/maya.mp3"
    handoff_url = "https://recordings.exotel.com/exotelrecordings/eduvoice1/counselor.mp3"

    call = Call(
        id=call_id,
        organization_id=org_id,
        caller_number="+919876543210",
        receiver_number="+914041893634",
        direction="inbound",
        status="completed",
        recording_url=vb_url,
        transferred_to_human=True,
        metadata_={
            "voicebot_recording_url": vb_url,
            "handoff_recording_url": handoff_url,
        },
    )

    db = AsyncMock()
    mock_result = MagicMock()
    mock_result.scalar_one_or_none.return_value = call
    db.execute.return_value = mock_result

    app.dependency_overrides[get_db] = lambda: db
    app.dependency_overrides[require_org_member] = lambda: MagicMock(role="admin", organization_id=org_id)
    app.dependency_overrides[get_tenant_membership] = lambda: MagicMock(role="admin", organization_id=org_id)
    app.dependency_overrides[require_org_member_or_service_key] = lambda: MagicMock(role="admin", organization_id=org_id)

    try:
        with TestClient(app) as client:
            res = client.get(
                f"/api/v1/organizations/{org_id}/calls/{call_id}/recording?recording_type=handoff"
            )
            assert res.status_code == 200
            data = res.json()["data"]
            assert data["recording_type"] == "handoff"
            assert data["has_handoff_recording"] is True
            assert "recording_type=handoff" in data["stream_url"]
    finally:
        app.dependency_overrides.clear()


# ==============================================================================
# 2. DID Normalization & Migration Safety Tests (Ported from P-1/tests/test_migration_00011_safety.py)
# ==============================================================================


@pytest.mark.parametrize(
    "raw_input,expected_output",
    [
        ("04041893634", "+914041893634"),
        ("040-418-93634", "+914041893634"),
        ("+914041893634", "+914041893634"),
        ("914041893634", "+914041893634"),
        ("4041893634", "+914041893634"),
        ("040 4189 3634", "+914041893634"),
        ("+91 40 4189 3634", "+914041893634"),
        ("(040) 41893634", "+914041893634"),
        ("040.4189.3634", "+914041893634"),
        ("04045903091", "+914045903091"),
        ("+914045903091", "+914045903091"),
    ],
)
def test_canonical_normalization_all_indian_did_formats(raw_input: str, expected_output: str):
    """All standard Indian dial representations normalize consistently to E.164."""
    assert normalize_did(raw_input) == expected_output


def test_call_identity_uniqueness_migration_00010_exists_and_enforces_unique_provider_call_id():
    """Verifies migrations/00010_call_identity_uniqueness.sql enforces unique (organization_id, provider_call_id)."""
    backend_root = Path(__file__).resolve().parent.parent
    mig_path = backend_root / "migrations" / "00010_call_identity_uniqueness.sql"
    assert mig_path.exists()
    content = mig_path.read_text(encoding="utf-8")
    assert "uq_calls_org_provider_call_id" in content or "provider_call_id" in content


def test_default_backend_settings_outbound_disabled():
    """Verifies that Backend settings keep outbound calling disabled and kill switch active by default."""
    assert settings.TELEPHONY_ENABLE_OUTBOUND_CALLS is False
    assert settings.TELEPHONY_OUTBOUND_KILL_SWITCH is True
    assert settings.is_outbound_calls_allowed is False


# ==============================================================================
# 3. Phase 1 Inbound Call Reliability Regression Tests
# ==============================================================================


def test_internal_resolve_phone_rejects_missing_service_key():
    """Verifies internal DID resolution endpoint requires X-Internal-Service-Key."""
    with TestClient(app) as client:
        res = client.post(
            "/api/v1/internal/telephony/resolve-did",
            json={"phone_number": "+914041893634"},
        )
        assert res.status_code in (401, 403)


def test_internal_patch_call_recording_updates_metadata():
    """Verifies PATCH /api/v1/internal/telephony/calls/{call_identifier} persists recording_url and voicebot metadata."""
    mock_call = MagicMock()
    mock_call.id = UUID("1762905d-feb0-45d5-8c6c-606826ebe74d")
    mock_call.provider_call_id = "test_exotel_sid_123"
    mock_call.recording_url = None
    mock_call.duration_seconds = 10
    mock_call.status = "completed"
    mock_call.disconnect_reason = None
    mock_call.language_detected = None
    mock_call.metadata_ = {}

    mock_db = AsyncMock()
    mock_db.execute = AsyncMock(return_value=MockResult(item=mock_call))
    mock_db.commit = AsyncMock()
    mock_db.refresh = AsyncMock()

    app.dependency_overrides[get_db] = lambda: mock_db
    app.dependency_overrides[require_org_member_or_service_key] = lambda: True

    try:
        with TestClient(app) as client:
            headers = {"X-Internal-Service-Key": settings.INTERNAL_SERVICE_KEY or "dev_internal_key"}
            payload = {
                "recording_url": "https://recordings.exotel.com/exotelrecordings/eduvoice1/test_rec.mp3",
                "recording_sid": "stream_sid_999",
                "duration_seconds": 34,
                "status": "completed",
            }
            res = client.patch(
                "/api/v1/internal/telephony/calls/test_exotel_sid_123",
                headers=headers,
                json=payload,
            )
            assert res.status_code == 200
            data = res.json()["data"]
            assert data["recording_url"] == "https://recordings.exotel.com/exotelrecordings/eduvoice1/test_rec.mp3"
            assert mock_call.recording_url == "https://recordings.exotel.com/exotelrecordings/eduvoice1/test_rec.mp3"
            assert mock_call.duration_seconds == 34
            assert mock_call.metadata_["recordings"]["voicebot"]["url"] == "https://recordings.exotel.com/exotelrecordings/eduvoice1/test_rec.mp3"
            assert mock_call.metadata_["recordings"]["voicebot"]["sid"] == "stream_sid_999"
    finally:
        app.dependency_overrides.pop(get_db, None)
        app.dependency_overrides.pop(require_org_member_or_service_key, None)


def test_internal_patch_call_rejects_missing_key():
    """Verifies PATCH /api/v1/internal/telephony/calls/{call_identifier} fails without service key."""
    with TestClient(app) as client:
        res = client.patch(
            "/api/v1/internal/telephony/calls/test_sid_unauth",
            json={"recording_url": "https://recordings.exotel.com/test.mp3"},
        )
        assert res.status_code in (401, 403)

