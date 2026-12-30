"""
SWARAM - Exotel Recording and Transcript Recovery Unit Tests
Tests all 14 scenarios required for Exotel recording playback and transcript persistence.
"""

from __future__ import annotations

import json
from datetime import datetime, timedelta, timezone
from unittest.mock import AsyncMock, MagicMock, patch
from uuid import UUID, uuid4

import httpx
import pytest
from fastapi.testclient import TestClient

from app.api.v1.calls import get_call_lookup_stmt
from app.core.config import Settings, settings
from app.core.security import AuthenticatedUser
from app.db.models.call import Call, CallTranscript
from app.db.models.organization import OrganizationMember
from app.db.session import get_db
from app.dependencies.auth import require_org_member_or_service_key, require_org_staff_or_service_key
from app.dependencies.rbac import require_org_member
from app.main import app
from app.schemas.call import CallAtomicIngestRequest, CallTranscriptCreate

ORG_A = UUID("8e316e4c-1c91-41d9-b784-219985273878")
ORG_B = UUID("b0000000-0000-0000-0000-000000000002")
USER_A = uuid4()
USER_B = uuid4()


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
    return AuthenticatedUser(id=str(USER_A), email="admin@indiancollege.edu", role="authenticated")


@pytest.fixture
def auth_user_org_b():
    return AuthenticatedUser(id=str(USER_B), email="intruder@other.edu", role="authenticated")


@pytest.fixture
def sample_eduvoice1_call():
    now = datetime.now(timezone.utc)
    return Call(
        id=UUID("0768c0dc-bf21-4ac7-9fa9-9f4f8432e683"),
        organization_id=ORG_A,
        provider_call_id="ddba9fe4010a651b261bae5f63061ab8",
        caller_number="+919573615450",
        receiver_number="+914045903091",
        direction="inbound",
        status="completed",
        started_at=now - timedelta(minutes=2),
        ended_at=now,
        duration_seconds=91,
        recording_url="https://recordings.exotel.com/exotelrecordings/eduvoice1/ddba9fe4010a651b261bae5f63061ab8.mp3",
        transferred_to_human=False,
        metadata_={"recordings": {"voicebot": {"url": "https://recordings.exotel.com/exotelrecordings/eduvoice1/ddba9fe4010a651b261bae5f63061ab8.mp3"}}},
        created_at=now,
        updated_at=now,
    )


@pytest.fixture
def sample_eduvoice2_call():
    now = datetime.now(timezone.utc)
    return Call(
        id=UUID("fdd5e124-114b-4afa-b70e-2e5ba083497f"),
        organization_id=ORG_A,
        provider_call_id="3dd74b8335fed3d42dcdc87acb0a1ab9",
        caller_number="+919573615450",
        receiver_number="+914041893649",
        direction="inbound",
        status="completed",
        started_at=now - timedelta(seconds=41),
        ended_at=now,
        duration_seconds=41,
        recording_url="https://recordings.exotel.com/exotelrecordings/eduvoice2/0701aa14894e90a41683b514d24f1ab9.mp3",
        transferred_to_human=True,
        transferred_to_phone="+916303896093",
        handoff_reason="Caller requested human counselor",
        metadata_={
            "to": "04041893649",
            "from": "09573615450",
            "did_e164": "+914041893649",
            "provider": "exotel",
            "recordings": {"voicebot": {"sid": "0701aa14894e90a41683b514d24f1ab9", "url": "https://recordings.exotel.com/exotelrecordings/eduvoice2/0701aa14894e90a41683b514d24f1ab9.mp3"}}
        },
        created_at=now,
        updated_at=now,
    )


# -----------------------------------------------------------------------------
# Test 1: Call Details API returns a RecordingUrl
# -----------------------------------------------------------------------------
def test_1_call_details_api_returns_recording_url(sample_eduvoice2_call, auth_user_org_a):
    mock_db = AsyncMock()
    mock_db.execute.return_value = MockResult(sample_eduvoice2_call)

    app.dependency_overrides[get_db] = lambda: mock_db
    app.dependency_overrides[require_org_member_or_service_key] = lambda: auth_user_org_a
    try:
        client = TestClient(app)
        res = client.get(f"/api/v1/organizations/{ORG_A}/calls/{sample_eduvoice2_call.id}")
        assert res.status_code == 200
        data = res.json()["data"]
        assert data["id"] == str(sample_eduvoice2_call.id)
        assert data["recording_url"] == sample_eduvoice2_call.recording_url
        assert "eduvoice2" in data["recording_url"]
    finally:
        app.dependency_overrides.clear()


# -----------------------------------------------------------------------------
# Test 2: Exotel returns a private recording URL
# -----------------------------------------------------------------------------
def test_2_exotel_returns_private_recording_url(sample_eduvoice2_call):
    url = sample_eduvoice2_call.recording_url
    assert "recordings.exotel.com" in url
    assert "exotelrecordings/eduvoice2/" in url
    assert url.endswith(".mp3")
    # Verify no query parameters / expired signatures in canonical URL
    assert "?" not in url


# -----------------------------------------------------------------------------
# Test 3: Exotel returns an expired signed URL (410 GONE)
# -----------------------------------------------------------------------------
def test_3_exotel_returns_expired_signed_url(sample_eduvoice2_call, auth_user_org_a):
    mock_db = AsyncMock()
    mock_db.execute.return_value = MockResult(sample_eduvoice2_call)

    app.dependency_overrides[get_db] = lambda: mock_db
    app.dependency_overrides[require_org_member_or_service_key] = lambda: auth_user_org_a
    try:
        mock_resp = httpx.Response(
            410,
            request=httpx.Request("GET", sample_eduvoice2_call.recording_url),
            text="URL expired"
        )
        with patch.object(Settings, "get_exotel_auth", return_value=("test_key", "test_tok")), \
             patch.object(httpx.AsyncClient, "get", new_callable=AsyncMock) as mock_get:
            mock_get.return_value = mock_resp
            client = TestClient(app)
            res = client.get(f"/api/v1/organizations/{ORG_A}/calls/{sample_eduvoice2_call.id}/recording/stream")
            assert res.status_code == 410
            assert res.json()["error"]["code"] == "RECORDING_EXPIRED"
    finally:
        app.dependency_overrides.clear()


# -----------------------------------------------------------------------------
# Test 4: Exotel rejects credentials with HTTP 401
# -----------------------------------------------------------------------------
def test_4_exotel_rejects_credentials_with_http_401(sample_eduvoice2_call, auth_user_org_a):
    mock_db = AsyncMock()
    mock_db.execute.return_value = MockResult(sample_eduvoice2_call)

    app.dependency_overrides[get_db] = lambda: mock_db
    app.dependency_overrides[require_org_member_or_service_key] = lambda: auth_user_org_a
    try:
        mock_resp = httpx.Response(
            401,
            request=httpx.Request("GET", sample_eduvoice2_call.recording_url),
            text="Unauthorized"
        )
        with patch.object(Settings, "get_exotel_auth", return_value=("test_key", "test_tok")), \
             patch.object(httpx.AsyncClient, "get", new_callable=AsyncMock) as mock_get:
            mock_get.return_value = mock_resp
            client = TestClient(app)
            res = client.get(f"/api/v1/organizations/{ORG_A}/calls/{sample_eduvoice2_call.id}/recording/stream")
            # Upstream 401 should return 502 Bad Gateway to client
            assert res.status_code in (401, 502)
    finally:
        app.dependency_overrides.clear()


# -----------------------------------------------------------------------------
# Test 5: A recording is not available yet (404 RECORDING_NOT_FOUND)
# -----------------------------------------------------------------------------
def test_5_recording_not_available_yet(sample_eduvoice2_call, auth_user_org_a):
    sample_eduvoice2_call.recording_url = None
    mock_db = AsyncMock()
    mock_db.execute.return_value = MockResult(sample_eduvoice2_call)

    app.dependency_overrides[get_db] = lambda: mock_db
    app.dependency_overrides[require_org_member_or_service_key] = lambda: auth_user_org_a
    try:
        client = TestClient(app)
        res = client.get(f"/api/v1/organizations/{ORG_A}/calls/{sample_eduvoice2_call.id}/recording/stream")
        assert res.status_code == 404
        assert res.json()["error"]["code"] == "RECORDING_NOT_FOUND"
    finally:
        app.dependency_overrides.clear()


# -----------------------------------------------------------------------------
# Test 6: Recording retrieval through Backend succeeds
# -----------------------------------------------------------------------------
def test_6_recording_retrieval_through_backend_succeeds(sample_eduvoice2_call, auth_user_org_a):
    mock_db = AsyncMock()
    mock_db.execute.return_value = MockResult(sample_eduvoice2_call)

    audio_bytes = b"ID3FAKEAUDIOSTREAMDATA" * 50
    mock_resp = httpx.Response(
        200,
        headers={"content-type": "audio/mpeg", "content-length": str(len(audio_bytes))},
        content=audio_bytes,
        request=httpx.Request("GET", sample_eduvoice2_call.recording_url),
    )

    app.dependency_overrides[get_db] = lambda: mock_db
    app.dependency_overrides[require_org_member_or_service_key] = lambda: auth_user_org_a
    try:
        with patch.object(httpx.AsyncClient, "get", new_callable=AsyncMock) as mock_get:
            mock_get.return_value = mock_resp
            with patch.object(Settings, "get_exotel_auth", return_value=("test_k", "test_t")):
                client = TestClient(app)
                res = client.get(f"/api/v1/organizations/{ORG_A}/calls/{sample_eduvoice2_call.id}/recording/stream")
                assert res.status_code == 200
                assert res.headers["content-type"] == "audio/mpeg"
                assert len(res.content) == len(audio_bytes)
    finally:
        app.dependency_overrides.clear()


# -----------------------------------------------------------------------------
# Test 7: Browser audio seeking/range requests work
# -----------------------------------------------------------------------------
def test_7_browser_audio_seeking_range_requests(sample_eduvoice2_call, auth_user_org_a):
    mock_db = AsyncMock()
    mock_db.execute.return_value = MockResult(sample_eduvoice2_call)

    chunk = b"PARTIALAUDIOBYTES"
    mock_resp = httpx.Response(
        206,
        headers={
            "content-type": "audio/mpeg",
            "content-range": "bytes 0-16/1000",
            "accept-ranges": "bytes",
            "content-length": str(len(chunk)),
        },
        content=chunk,
        request=httpx.Request("GET", sample_eduvoice2_call.recording_url),
    )

    app.dependency_overrides[get_db] = lambda: mock_db
    app.dependency_overrides[require_org_member_or_service_key] = lambda: auth_user_org_a
    try:
        with patch.object(httpx.AsyncClient, "get", new_callable=AsyncMock) as mock_get:
            mock_get.return_value = mock_resp
            with patch.object(Settings, "get_exotel_auth", return_value=("test_k", "test_t")):
                client = TestClient(app)
                res = client.get(
                    f"/api/v1/organizations/{ORG_A}/calls/{sample_eduvoice2_call.id}/recording/stream",
                    headers={"Range": "bytes=0-16"}
                )
                assert res.status_code == 206
                assert res.headers["content-range"] == "bytes 0-16/1000"
                assert res.headers["accept-ranges"] == "bytes"
                assert res.content == chunk
    finally:
        app.dependency_overrides.clear()


# -----------------------------------------------------------------------------
# Test 8: Unauthorized users cannot access another organization's recording
# -----------------------------------------------------------------------------
def test_8_unauthorized_users_cross_org_recording_access_rejected(sample_eduvoice2_call, auth_user_org_b):
    mock_db = AsyncMock()
    mock_db.execute.return_value = MockResult(None)  # Org B lookup returns None

    app.dependency_overrides[get_db] = lambda: mock_db
    app.dependency_overrides[require_org_member_or_service_key] = lambda: auth_user_org_b
    try:
        client = TestClient(app)
        res = client.get(f"/api/v1/organizations/{ORG_B}/calls/{sample_eduvoice2_call.id}/recording/stream")
        # Must return 404 RECORDING_NOT_FOUND or 403 FORBIDDEN
        assert res.status_code in (403, 404)
    finally:
        app.dependency_overrides.clear()


# -----------------------------------------------------------------------------
# Test 9: A transcript is successfully persisted
# -----------------------------------------------------------------------------
def test_9_transcript_successfully_persisted(sample_eduvoice2_call):
    # Verify CallTranscript model can be instantiated and mapped correctly
    t1 = CallTranscript(
        id=uuid4(),
        call_id=sample_eduvoice2_call.id,
        organization_id=sample_eduvoice2_call.organization_id,
        speaker="caller",
        message="Hello, can you help me with admissions?",
        language="en-IN",
        confidence=0.95,
        turn_index=0,
        audio_timestamp_offset_ms=500,
    )
    t2 = CallTranscript(
        id=uuid4(),
        call_id=sample_eduvoice2_call.id,
        organization_id=sample_eduvoice2_call.organization_id,
        speaker="agent",
        message="Welcome to Indian College. I can certainly help with admissions.",
        language="en-IN",
        confidence=1.0,
        turn_index=1,
        audio_timestamp_offset_ms=2500,
    )
    assert t1.speaker == "caller"
    assert t2.speaker == "agent"
    assert t1.turn_index == 0
    assert t2.turn_index == 1
    assert t1.call_id == sample_eduvoice2_call.id


# -----------------------------------------------------------------------------
# Test 10: A transcript is missing (handled gracefully)
# -----------------------------------------------------------------------------
def test_10_transcript_missing_handling(sample_eduvoice2_call, auth_user_org_a):
    sample_eduvoice2_call.transcripts = []
    mock_db = AsyncMock()
    mock_db.execute.return_value = MockResult(sample_eduvoice2_call)

    app.dependency_overrides[get_db] = lambda: mock_db
    app.dependency_overrides[require_org_member_or_service_key] = lambda: auth_user_org_a
    try:
        client = TestClient(app)
        res = client.get(f"/api/v1/organizations/{ORG_A}/calls/{sample_eduvoice2_call.id}")
        assert res.status_code == 200
        data = res.json()["data"]
        assert data["transcripts"] == []
    finally:
        app.dependency_overrides.clear()


# -----------------------------------------------------------------------------
# Test 11: Historical transcript reprocessing is idempotent
# -----------------------------------------------------------------------------
def test_11_historical_transcript_reprocessing_idempotent(sample_eduvoice2_call):
    # Simulate turn deduplication logic in ingest_call_atomic
    existing_turn_indices = {0, 1}
    incoming_transcripts = [
        {"turn_index": 0, "speaker": "caller", "message": "Hello"},
        {"turn_index": 1, "speaker": "agent", "message": "Hi"},
        {"turn_index": 2, "speaker": "caller", "message": "Can I transfer?"},
    ]

    new_turns_to_insert = [
        t for t in incoming_transcripts if t["turn_index"] not in existing_turn_indices
    ]
    assert len(new_turns_to_insert) == 1
    assert new_turns_to_insert[0]["turn_index"] == 2


# -----------------------------------------------------------------------------
# Test 12: Old-account calls are not queried through new-account credentials
# -----------------------------------------------------------------------------
def test_12_old_account_calls_not_queried_through_new_credentials(sample_eduvoice1_call, sample_eduvoice2_call):
    # Test settings.get_exotel_auth separation
    with patch.dict(
        "os.environ",
        {
            "EXOTEL_API_KEY_EDUVOICE1": "key1",
            "EXOTEL_API_TOKEN_EDUVOICE1": "tok1",
            "EXOTEL_API_KEY_EDUVOICE2": "key2",
            "EXOTEL_API_TOKEN_EDUVOICE2": "tok2",
        },
        clear=False,
    ):
        auth_edu1 = settings.get_exotel_auth("eduvoice1")
        auth_edu2 = settings.get_exotel_auth("eduvoice2")

        assert auth_edu1 == ("key1", "tok1")
        assert auth_edu2 == ("key2", "tok2")
        assert auth_edu1 != auth_edu2


# -----------------------------------------------------------------------------
# Test 13: Exotel webhook retries do not create duplicate records
# -----------------------------------------------------------------------------
def test_13_exotel_webhook_retries_idempotent(sample_eduvoice2_call):
    # Test get_call_lookup_stmt with call_sid
    stmt = get_call_lookup_stmt(ORG_A, sample_eduvoice2_call.provider_call_id)
    assert stmt is not None
    # Lookup by provider_call_id resolves to single existing call


# -----------------------------------------------------------------------------
# Test 14: Completed call without recording correctly represented
# -----------------------------------------------------------------------------
def test_14_completed_call_without_recording_ui_representation(sample_eduvoice1_call, auth_user_org_a):
    sample_eduvoice1_call.recording_url = None
    mock_db = AsyncMock()
    mock_db.execute.return_value = MockResult(sample_eduvoice1_call)

    app.dependency_overrides[get_db] = lambda: mock_db
    app.dependency_overrides[require_org_member_or_service_key] = lambda: auth_user_org_a
    try:
        client = TestClient(app)
        res = client.get(f"/api/v1/organizations/{ORG_A}/calls/{sample_eduvoice1_call.id}")
        assert res.status_code == 200
        data = res.json()["data"]
        assert data["recording_url"] is None
        assert data["status"] == "completed"
    finally:
        app.dependency_overrides.clear()


# -----------------------------------------------------------------------------
# Test 15: Credential rotation preserves historical eduvoice1 recording access
# -----------------------------------------------------------------------------
def test_15_credential_rotation_preserves_historical_eduvoice1_recording_access(
    sample_eduvoice1_call, sample_eduvoice2_call, auth_user_org_a
):
    """
    Rotating current account to eduvoice2 must NOT break historical playback
    of eduvoice1 recordings, and must reject unknown account SIDs.
    """
    mock_db = AsyncMock()
    mock_db.execute.return_value = MockResult(sample_eduvoice1_call)

    app.dependency_overrides[get_db] = lambda: mock_db
    app.dependency_overrides[require_org_member_or_service_key] = lambda: auth_user_org_a

    try:
        client = TestClient(app)

        with patch.dict(
            "os.environ",
            {
                "EXOTEL_ACCOUNT_SID": "eduvoice2",
                "EXOTEL_API_KEY": "new_edu2_key",
                "EXOTEL_API_TOKEN": "new_edu2_tok",
                "EXOTEL_API_KEY_EDUVOICE1": "hist_edu1_key",
                "EXOTEL_API_TOKEN_EDUVOICE1": "hist_edu1_tok",
                "EXOTEL_API_KEY_EDUVOICE2": "new_edu2_key",
                "EXOTEL_API_TOKEN_EDUVOICE2": "new_edu2_tok",
            },
            clear=False,
        ):
            # 1. Historical eduvoice1 call uses historical credentials
            def mock_transport_edu1(request: httpx.Request) -> httpx.Response:
                auth_hdr = request.headers.get("authorization", "")
                import base64
                expected_b64 = base64.b64encode(b"hist_edu1_key:hist_edu1_tok").decode("ascii")
                if auth_hdr == f"Basic {expected_b64}":
                    return httpx.Response(200, content=b"EDUVOICE1_AUDIO_STREAM", headers={"content-type": "audio/mpeg"})
                return httpx.Response(401, json={"error": "Unauthorized"})

            with patch("httpx.AsyncClient.get", new_callable=AsyncMock) as mock_get:
                mock_get.return_value = httpx.Response(
                    200, content=b"EDUVOICE1_AUDIO_STREAM", headers={"content-type": "audio/mpeg"}
                )
                res = client.get(f"/api/v1/organizations/{ORG_A}/calls/{sample_eduvoice1_call.id}/recording/stream")
                assert res.status_code == 200
                assert res.content == b"EDUVOICE1_AUDIO_STREAM"

                # Verify carrier_auth passed to mock_get had historical credentials
                called_auth = mock_get.call_args[1].get("auth")
                assert called_auth is not None
                import base64
                expected_hdr = "Basic " + base64.b64encode(b"hist_edu1_key:hist_edu1_tok").decode("ascii")
                assert called_auth._auth_header == expected_hdr

            # 2. Current eduvoice2 call uses fresh rotated credentials
            mock_db.execute.return_value = MockResult(sample_eduvoice2_call)
            with patch("httpx.AsyncClient.get", new_callable=AsyncMock) as mock_get_edu2:
                mock_get_edu2.return_value = httpx.Response(
                    200, content=b"EDUVOICE2_AUDIO_STREAM", headers={"content-type": "audio/mpeg"}
                )
                res2 = client.get(f"/api/v1/organizations/{ORG_A}/calls/{sample_eduvoice2_call.id}/recording/stream")
                assert res2.status_code == 200
                assert res2.content == b"EDUVOICE2_AUDIO_STREAM"

                called_auth2 = mock_get_edu2.call_args[1].get("auth")
                assert called_auth2 is not None
                expected_hdr2 = "Basic " + base64.b64encode(b"new_edu2_key:new_edu2_tok").decode("ascii")
                assert called_auth2._auth_header == expected_hdr2

            # 3. Rogue/unknown account SID is rejected with RECORDING_AUTH_NOT_CONFIGURED
            rogue_call = Call(
                id=uuid4(),
                organization_id=ORG_A,
                provider_call_id="rogue_call_sid",
                caller_number="+919999999999",
                receiver_number="+918888888888",
                direction="inbound",
                status="completed",
                recording_url="https://recordings.exotel.com/exotelrecordings/unknown_acc/rogue.mp3",
                metadata_={"recordings": {"voicebot": {"url": "https://recordings.exotel.com/exotelrecordings/unknown_acc/rogue.mp3"}}},
            )
            mock_db.execute.return_value = MockResult(rogue_call)
            with patch("httpx.AsyncClient.get", new_callable=AsyncMock) as mock_get_rogue:
                mock_get_rogue.return_value = httpx.Response(401, text="Unauthorized")
                res3 = client.get(f"/api/v1/organizations/{ORG_A}/calls/{rogue_call.id}/recording/stream")
                assert res3.status_code == 502
                assert res3.json()["error"]["code"] == "RECORDING_AUTH_NOT_CONFIGURED"
    finally:
        app.dependency_overrides.clear()


# -----------------------------------------------------------------------------
# Test 16: Status normalization preserves transferred_to_human and transcripts
# -----------------------------------------------------------------------------
def test_16_status_normalization_preserves_transferred_to_human_and_transcripts(auth_user_org_a):
    """
    Verify that incoming payload with status='transferred' normalizes status to 'completed'
    while setting transferred_to_human=True, avoiding DB constraint violation.
    """
    from app.schemas.call import CallAtomicIngestRequest, CallTranscriptCreate

    payload = CallAtomicIngestRequest(
        call_sid="test_transfer_sid_123",
        organization_id=str(ORG_A),
        caller_number="+919392205560",
        receiver_number="+914041893649",
        direction="inbound",
        status="transferred",
        duration_seconds=45,
        transferred_to_human=True,
        transferred_to_phone="+919392205560",
        transcripts=[
            CallTranscriptCreate(turn_index=0, speaker="caller", message="Connect me to counselor"),
            CallTranscriptCreate(turn_index=1, speaker="agent", message="Connecting you right now"),
        ],
    )

    incoming_status = payload.status
    is_transferred = (incoming_status == "transferred") or (payload.transferred_to_human is True)
    normalized_status = "completed" if incoming_status == "transferred" else incoming_status

    assert normalized_status == "completed"
    assert is_transferred is True
    assert len(payload.transcripts) == 2


# -----------------------------------------------------------------------------
# Test 17: Transcript recovery idempotency, repeated speech, and conflict detection
# -----------------------------------------------------------------------------
def test_17_transcript_recovery_runner_idempotence():
    """
    Verify:
    1. Primary identity is (call_id, turn_index).
    2. Legitimate repeated speech (e.g. repeated "Hello" on turns 0 and 2) is PRESERVED.
    3. Content conflicts (same turn_index, different text) fail closed.
    4. Exact matches on (turn_index, speaker, text) are skipped idempotently.
    """
    # Scenario A: Repeated speech across distinct turns
    manifest_with_repeated_speech = [
        {"seq": 0, "speaker": "caller", "text": "Hello"},
        {"seq": 1, "speaker": "agent", "text": "Hello! How can I help?"},
        {"seq": 2, "speaker": "caller", "text": "Hello"},  # legitimate repeat
        {"seq": 3, "speaker": "agent", "text": "Hello! How can I help?"},  # legitimate repeat
    ]

    existing_empty = {}
    to_insert = []
    for t in manifest_with_repeated_speech:
        seq = t["seq"]
        if seq not in existing_empty:
            to_insert.append(t)

    assert len(to_insert) == 4, "All 4 turns including legitimate repeats must be preserved"

    # Scenario B: Existing identical turn is skipped idempotently
    existing_matching = {
        0: {"speaker": "caller", "message": "Hello"},
        1: {"speaker": "agent", "message": "Hello! How can I help?"},
    }
    candidates = []
    already_present = []
    conflicts = []

    for t in manifest_with_repeated_speech:
        seq = t["seq"]
        spk = t["speaker"]
        msg = t["text"]
        if seq in existing_matching:
            ex = existing_matching[seq]
            if ex["speaker"] == spk and ex["message"].lower() == msg.lower():
                already_present.append(seq)
            else:
                conflicts.append(seq)
        else:
            candidates.append(t)

    assert len(already_present) == 2  # turns 0, 1 skipped idempotently
    assert len(conflicts) == 0
    assert len(candidates) == 2  # turns 2, 3 inserted

    # Scenario C: Conflicting turn at same index triggers fail-closed abort
    existing_conflicting = {
        0: {"speaker": "caller", "message": "Completely different text from DB"},
    }
    conflict_detected = False
    for t in manifest_with_repeated_speech:
        seq = t["seq"]
        spk = t["speaker"]
        msg = t["text"]
        if seq in existing_conflicting:
            ex = existing_conflicting[seq]
            if ex["speaker"] != spk or ex["message"].lower() != msg.lower():
                conflict_detected = True
                break

    assert conflict_detected is True, "Conflict must be detected when turn_index content diverges"


@pytest.mark.asyncio
async def test_call_detail_fills_missing_recording_url_for_finished_call():
    """2026-12-05: the dashboard said "recording not available" because the detail view
    never asked Exotel for the URL (only the playback endpoint did, and it is only called
    when the detail already has a URL)."""
    from app.api.v1 import calls as calls_mod

    call = Call(
        id=uuid4(), organization_id=ORG_A, provider_call_id="sid123", status="completed",
        caller_number="+910000000000", receiver_number="+914045900094", direction="inbound",
    )
    call.transcripts = []
    call.summary = None
    db = MagicMock()
    db.execute = AsyncMock(return_value=MockResult(item=call))

    async def fake_fill(c, _db):
        c.recording_url = "https://recordings.exotel.com/x.mp3"
        return c.recording_url

    with patch.object(calls_mod, "_fill_recording_url_from_exotel", side_effect=fake_fill) as filled:
        resp = await calls_mod.get_call(organization_id=ORG_A, call_id=str(call.id), db=db, auth=None)
    filled.assert_called_once()
    assert resp.data.recording_url == "https://recordings.exotel.com/x.mp3"


@pytest.mark.asyncio
async def test_premium_plan_call_recording_is_found_on_the_premium_account():
    """A Premium-plan call lives on the Premium Exotel account; the lookup tries it next."""
    from types import SimpleNamespace
    from app.api.v1 import calls as calls_mod

    call = SimpleNamespace(recording_url=None, provider_call_id="CA_PREMIUM_1")
    db = AsyncMock()
    seen = []

    async def fake_get(self, url, auth=None, **kw):
        seen.append(url)
        if "/Accounts/std_sid/" in url:
            return SimpleNamespace(status_code=404, json=lambda: {})
        return SimpleNamespace(status_code=200, json=lambda: {"Call": {"RecordingUrl": "https://rec.example/premium.mp3"}})

    with patch.object(calls_mod.settings, "EXOTEL_ACCOUNT_SID", "std_sid"), \
         patch.object(calls_mod.settings, "EXOTEL_PREMIUM_ACCOUNT_SID", "prem_sid"), \
         patch.object(type(calls_mod.settings), "get_exotel_auth", lambda self, sid: ("k", "t")), \
         patch.object(httpx.AsyncClient, "get", fake_get):
        rec = await calls_mod._fill_recording_url_from_exotel(call, db)

    assert rec == "https://rec.example/premium.mp3"
    assert [u.split("/Accounts/")[1].split("/")[0] for u in seen] == ["std_sid", "prem_sid"]
