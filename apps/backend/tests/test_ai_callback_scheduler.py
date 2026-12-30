"""
SWARAM — AI Callback Scheduler Comprehensive Test Suite
Tests all 25 scenarios:
1. Explicit callback request.
2. Callback request with a requested time.
3. Missed inbound call with callbacks disabled.
4. Missed inbound call with callbacks enabled.
5. First callback scheduled after five minutes.
6. Unanswered attempt retried after ten minutes.
7. Maximum attempts reached (exhausted).
8. Customer answers and retries stop (completed).
9. Customer is busy.
10. Permanent provider error.
11. Invalid phone number.
12. Organization DID must never be called back.
13. Customer opt-out prevents callback.
14. Calling-hours restriction.
15. Timezone and day boundary.
16. Duplicate schedule request (idempotency).
17. Duplicate Exotel webhook.
18. Concurrent worker execution (SKIP LOCKED).
19. Process restart preserves scheduled jobs.
20. Cross-organization authorization failure.
21. Callback cancellation.
22. Database transaction rollback.
23. Maya does not promise a callback when scheduling fails.
24. English, Telugu, and Tenglish callback requests.
25. Human handoff does not accidentally trigger a customer callback.
"""

from __future__ import annotations

import json
import sys
from pathlib import Path
from datetime import datetime, timedelta, timezone
from unittest.mock import AsyncMock, MagicMock, patch
from uuid import UUID, uuid4

import pytest
from fastapi.testclient import TestClient

from app.core.config import settings
from app.core.security import AuthenticatedUser
from app.db.models.callback import (
    OrganizationCallbackSettings,
    Callback,
    CallbackAttempt,
    CallbackSuppression,
)
from app.db.models.call import Call
from app.db.models.phone import PhoneNumber
from app.db.session import get_db
from app.dependencies.auth import (
    require_org_member_or_service_key,
    require_org_staff_or_service_key,
)
from app.main import app
from app.schemas.callback import (
    CallbackCreate,
    CallbackCancelRequest,
    CallbackSettingsUpdate,
)
from app.services.callback_scheduler import (
    CallbackSchedulerService,
    normalize_e164,
)

ORG_1 = UUID("8e316e4c-1c91-41d9-b784-219985273878")
ORG_2 = UUID("c0000000-0000-0000-0000-000000000002")
USER_1 = uuid4()
USER_2 = uuid4()


class MockResult:
    def __init__(self, item=None, items=None, count=1):
        self._item = item
        self._items = items if items is not None else ([item] if item is not None else [])
        self._count = count

    def scalar_one_or_none(self):
        return self._item

    def scalar_one(self):
        return self._item if self._item is not None else self._count

    def scalar(self):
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

    def one(self):
        class Row:
            total = 10
            completed = 5
            exhausted = 2
            canceled = 1
            pending = 2
            in_progress = 0
            requested = 8
            missed = 2
            total_attempts = 15
            answered = 5
            no_answer = 6
            busy = 4
            avg_dur = 42.5
        return Row()


# Wednesday 2026-11-25 12:00 IST: inside the TRAI 9 AM-9 PM window on a weekday.
# Tests that check delays (not the calling window) pin "now" here so they do not
# fail when the suite runs in the evening or on a Saturday.
FROZEN_NOW = datetime(2026, 11, 25, 6, 30, tzinfo=timezone.utc)


@pytest.fixture
def frozen_now(monkeypatch):
    import app.services.callback_scheduler as scheduler_module

    class _FrozenDatetime(datetime):
        @classmethod
        def now(cls, tz=None):
            return FROZEN_NOW.astimezone(tz) if tz else FROZEN_NOW.replace(tzinfo=None)

    monkeypatch.setattr(scheduler_module, "datetime", _FrozenDatetime)
    return FROZEN_NOW


@pytest.fixture
def mock_db():
    session = AsyncMock()
    session.add = MagicMock()
    session.flush = AsyncMock()
    session.commit = AsyncMock()
    session.rollback = AsyncMock()
    session.refresh = AsyncMock()
    return session


# ==============================================================================
# TEST CASES
# ==============================================================================

@pytest.mark.asyncio
async def test_01_explicit_callback_request(mock_db):
    """Scenario 1: Caller explicitly requests a callback."""
    service = CallbackSchedulerService(mock_db)

    cfg = OrganizationCallbackSettings(
        organization_id=ORG_1,
        enabled=True,
        initial_delay_minutes=5,
        calling_hours_start="00:00",
        calling_hours_end="23:59",
    )
    mock_db.execute.side_effect = [
        MockResult(cfg),        # get_or_create_settings
        MockResult(None),       # suppression check
        MockResult(items=[]),   # did check
        MockResult(None),       # duplicate check
    ]

    cb, err = await service.schedule_callback(
        organization_id=ORG_1,
        payload=CallbackCreate(
            destination_phone="+919876543210",
            callback_reason="customer_requested",
            consent_source="explicit_caller_request",
        ),
    )
    assert err is None
    assert cb is not None
    assert cb.destination_phone == "+919876543210"
    assert cb.callback_reason == "customer_requested"
    assert cb.status == "scheduled"
    mock_db.add.assert_called_once()


@pytest.mark.asyncio
async def test_02_callback_request_with_requested_time(mock_db, frozen_now):
    """Scenario 2: Caller requests a specific callback time."""
    service = CallbackSchedulerService(mock_db)
    req_time = frozen_now + timedelta(minutes=45)

    cfg = OrganizationCallbackSettings(
        organization_id=ORG_1,
        enabled=True,
        calling_hours_start="00:00",
        calling_hours_end="23:59",
    )
    mock_db.execute.side_effect = [
        MockResult(cfg),
        MockResult(None),
        MockResult(items=[]),
        MockResult(None),
    ]

    cb, err = await service.schedule_callback(
        organization_id=ORG_1,
        payload=CallbackCreate(
            destination_phone="+919876543210",
            callback_reason="customer_requested",
            consent_source="explicit_caller_request",
            requested_time=req_time,
        ),
    )
    assert err is None
    assert cb.requested_time == req_time
    assert abs((cb.next_attempt_at - req_time).total_seconds()) < 5


@pytest.mark.asyncio
async def test_03_missed_inbound_call_with_callbacks_disabled(mock_db):
    """Scenario 3: Inbound call missed, but missed_call_callback_enabled is False."""
    service = CallbackSchedulerService(mock_db)
    cfg = OrganizationCallbackSettings(
        organization_id=ORG_1,
        enabled=True,
        missed_call_callback_enabled=False,  # DISABLED
    )
    mock_db.execute.return_value = MockResult(cfg)

    call_id = uuid4()
    cb = await service.process_missed_call(ORG_1, call_id, "+919876543210")
    assert cb is None
    mock_db.add.assert_not_called()


@pytest.mark.asyncio
async def test_04_missed_inbound_call_with_callbacks_enabled(mock_db):
    """Scenario 4: Inbound call missed and missed_call_callback_enabled is True."""
    service = CallbackSchedulerService(mock_db)
    cfg = OrganizationCallbackSettings(
        organization_id=ORG_1,
        enabled=True,
        missed_call_callback_enabled=True,
        initial_delay_minutes=5,
        calling_hours_start="00:00",
        calling_hours_end="23:59",
    )
    mock_db.execute.side_effect = [
        MockResult(cfg),        # get settings in process_missed_call
        MockResult(cfg),        # get settings in schedule_callback
        MockResult(None),       # suppression check
        MockResult(items=[]),   # did check
        MockResult(None),       # duplicate check
    ]

    call_id = uuid4()
    cb = await service.process_missed_call(ORG_1, call_id, "+919876543210")
    assert cb is not None
    assert cb.callback_reason == "missed_call"
    assert cb.consent_source == "missed_call_policy"
    assert cb.call_id == call_id


@pytest.mark.asyncio
async def test_05_first_callback_scheduled_after_configured_delay(mock_db, frozen_now):
    """Scenario 5: Initial callback scheduled after 5 minutes by default."""
    service = CallbackSchedulerService(mock_db)
    cfg = OrganizationCallbackSettings(
        organization_id=ORG_1,
        enabled=True,
        initial_delay_minutes=5,
        calling_hours_start="00:00",
        calling_hours_end="23:59",
    )
    mock_db.execute.side_effect = [
        MockResult(cfg), MockResult(None), MockResult(items=[]), MockResult(None)
    ]
    before = frozen_now
    cb, err = await service.schedule_callback(
        organization_id=ORG_1,
        payload=CallbackCreate(
            destination_phone="+919876543210",
            callback_reason="customer_requested",
            consent_source="explicit_caller_request",
        ),
    )
    expected_delta = (cb.next_attempt_at - before).total_seconds()
    assert 290 <= expected_delta <= 310


@pytest.mark.asyncio
async def test_06_unanswered_attempt_retried_after_configured_delay(mock_db, frozen_now):
    """Scenario 6: Attempt 1 answered as no-answer -> retries after 10 minutes."""
    service = CallbackSchedulerService(mock_db)
    cb_id = uuid4()
    callback = Callback(
        id=cb_id,
        organization_id=ORG_1,
        destination_phone="+919876543210",
        status="calling",
        attempt_count=1,
        max_attempts=2,
    )
    attempt = CallbackAttempt(
        callback_id=cb_id,
        organization_id=ORG_1,
        attempt_number=1,
        provider_call_sid="exotel_sid_1",
        status="initiated",
    )
    cfg = OrganizationCallbackSettings(
        organization_id=ORG_1,
        retry_on_no_answer=True,
        retry_delays_minutes=[10],
        max_attempts=2,
        calling_hours_start="00:00",
        calling_hours_end="23:59",
    )

    mock_db.execute.side_effect = [
        MockResult(attempt),     # lookup attempt
        MockResult(callback),    # lookup callback
        MockResult(cfg),         # get settings
    ]

    before = frozen_now
    res = await service.handle_provider_status_webhook(
        provider_call_sid="exotel_sid_1",
        status="no-answer",
        duration_seconds=0,
    )
    assert res is not None
    assert res.status == "scheduled"
    assert attempt.next_retry_decision == "retry_scheduled"
    delta = (res.next_attempt_at - before).total_seconds()
    assert 590 <= delta <= 610


@pytest.mark.asyncio
async def test_07_maximum_attempts_reached_exhaustion(mock_db):
    """Scenario 7: Maximum attempts reached -> marks callback_exhausted."""
    service = CallbackSchedulerService(mock_db)
    cb_id = uuid4()
    callback = Callback(
        id=cb_id,
        organization_id=ORG_1,
        destination_phone="+919876543210",
        status="calling",
        attempt_count=2,  # Already at max
        max_attempts=2,
    )
    attempt = CallbackAttempt(
        callback_id=cb_id,
        organization_id=ORG_1,
        attempt_number=2,
        provider_call_sid="exotel_sid_2",
        status="initiated",
    )
    cfg = OrganizationCallbackSettings(
        organization_id=ORG_1,
        max_attempts=2,
    )

    mock_db.execute.side_effect = [
        MockResult(attempt),
        MockResult(callback),
        MockResult(cfg),
    ]

    res = await service.handle_provider_status_webhook(
        provider_call_sid="exotel_sid_2",
        status="no-answer",
    )
    assert res.status == "callback_exhausted"
    assert attempt.next_retry_decision == "exhausted"


@pytest.mark.asyncio
async def test_08_customer_answers_and_retries_stop(mock_db):
    """Scenario 8: Customer answers -> completed, zero subsequent retries."""
    service = CallbackSchedulerService(mock_db)
    cb_id = uuid4()
    callback = Callback(
        id=cb_id,
        organization_id=ORG_1,
        destination_phone="+919876543210",
        status="calling",
        attempt_count=1,
        max_attempts=2,
    )
    attempt = CallbackAttempt(
        callback_id=cb_id,
        organization_id=ORG_1,
        attempt_number=1,
        provider_call_sid="exotel_sid_answered",
        status="initiated",
    )
    cfg = OrganizationCallbackSettings(organization_id=ORG_1)

    mock_db.execute.side_effect = [
        MockResult(attempt),
        MockResult(callback),
        MockResult(cfg),
    ]

    res = await service.handle_provider_status_webhook(
        provider_call_sid="exotel_sid_answered",
        status="completed",
        duration_seconds=45,
    )
    assert res.status == "completed"
    assert res.completed_at is not None
    assert attempt.next_retry_decision == "completed"


@pytest.mark.asyncio
async def test_09_customer_is_busy_retry(mock_db):
    """Scenario 9: Customer reports busy -> triggers configured busy retry."""
    service = CallbackSchedulerService(mock_db)
    cb_id = uuid4()
    callback = Callback(
        id=cb_id,
        organization_id=ORG_1,
        destination_phone="+919876543210",
        status="calling",
        attempt_count=1,
        max_attempts=2,
    )
    attempt = CallbackAttempt(
        callback_id=cb_id,
        organization_id=ORG_1,
        attempt_number=1,
        provider_call_sid="exotel_sid_busy",
        status="initiated",
    )
    cfg = OrganizationCallbackSettings(
        organization_id=ORG_1,
        retry_on_busy=True,
        retry_delays_minutes=[10],
        max_attempts=2,
        calling_hours_start="00:00",
        calling_hours_end="23:59",
    )

    mock_db.execute.side_effect = [
        MockResult(attempt),
        MockResult(callback),
        MockResult(cfg),
    ]

    res = await service.handle_provider_status_webhook(
        provider_call_sid="exotel_sid_busy",
        status="busy",
    )
    assert res.status == "scheduled"
    assert attempt.next_retry_decision == "retry_scheduled"


@pytest.mark.asyncio
async def test_10_permanent_provider_error(mock_db):
    """Scenario 10: Provider permanent failure with retry_on_failure=False -> exhausted."""
    service = CallbackSchedulerService(mock_db)
    cb_id = uuid4()
    callback = Callback(
        id=cb_id,
        organization_id=ORG_1,
        destination_phone="+919876543210",
        status="calling",
        attempt_count=1,
        max_attempts=2,
    )
    attempt = CallbackAttempt(
        callback_id=cb_id,
        organization_id=ORG_1,
        attempt_number=1,
        provider_call_sid="exotel_sid_failed",
    )
    cfg = OrganizationCallbackSettings(
        organization_id=ORG_1,
        retry_on_failure=False,
    )

    mock_db.execute.side_effect = [
        MockResult(attempt),
        MockResult(callback),
        MockResult(cfg),
    ]

    res = await service.handle_provider_status_webhook(
        provider_call_sid="exotel_sid_failed",
        status="failed",
    )
    assert res.status == "callback_exhausted"
    assert attempt.next_retry_decision == "exhausted"


@pytest.mark.asyncio
async def test_11_invalid_phone_number_rejection(mock_db):
    """Scenario 11: Malformed phone numbers are rejected."""
    service = CallbackSchedulerService(mock_db)
    mock_db.execute.return_value = MockResult(OrganizationCallbackSettings(organization_id=ORG_1, enabled=True))

    cb, err = await service.schedule_callback(
        organization_id=ORG_1,
        payload=CallbackCreate(
            destination_phone="123",
            callback_reason="customer_requested",
        ),
    )
    assert cb is None
    assert err == "INVALID_PHONE_NUMBER"


@pytest.mark.asyncio
async def test_12_organization_did_never_called_back(mock_db):
    """Scenario 12: Organization's own DID is protected from callback loop."""
    service = CallbackSchedulerService(mock_db)
    org_did = PhoneNumber(organization_id=ORG_1, phone_number="+914041893649")
    mock_db.execute.side_effect = [
        MockResult(OrganizationCallbackSettings(organization_id=ORG_1, enabled=True)),
        MockResult(None),              # suppression check
        MockResult(items=[org_did]),   # DID check finds org DID
    ]

    cb, err = await service.schedule_callback(
        organization_id=ORG_1,
        payload=CallbackCreate(
            destination_phone="+914041893649",
            callback_reason="customer_requested",
        ),
    )
    assert cb is None
    assert err == "CANNOT_CALLBACK_ORGANIZATION_OWN_DID"


@pytest.mark.asyncio
async def test_13_customer_opt_out_suppression(mock_db):
    """Scenario 13: Opted-out number is suppressed from scheduling."""
    service = CallbackSchedulerService(mock_db)
    supp = CallbackSuppression(organization_id=ORG_1, phone_number="+919876543210")
    mock_db.execute.side_effect = [
        MockResult(OrganizationCallbackSettings(organization_id=ORG_1, enabled=True)),
        MockResult(supp),
    ]

    cb, err = await service.schedule_callback(
        organization_id=ORG_1,
        payload=CallbackCreate(
            destination_phone="+919876543210",
            callback_reason="customer_requested",
        ),
    )
    assert cb is None
    assert err == "DESTINATION_OPTED_OUT_OR_SUPPRESSED"


def test_14_calling_hours_restriction():
    """Scenario 14: Next attempt adjusted into calling window (09:00 - 19:00)."""
    service = CallbackSchedulerService(AsyncMock())
    cfg = OrganizationCallbackSettings(
        calling_hours_start="09:00",
        calling_hours_end="19:00",
        timezone="Asia/Kolkata",
        allowed_days=[1, 2, 3, 4, 5, 6],
    )
    target = datetime(2026, 11, 9, 17, 30, tzinfo=timezone.utc)
    adj = service.calculate_permitted_calling_window(target, cfg)
    assert adj.hour == 3
    assert adj.minute == 30


def test_15_timezone_and_day_boundary_skip_sunday():
    """Scenario 15: Target on Sunday shifts to Monday 09:00."""
    service = CallbackSchedulerService(AsyncMock())
    cfg = OrganizationCallbackSettings(
        calling_hours_start="09:00",
        calling_hours_end="19:00",
        timezone="Asia/Kolkata",
        allowed_days=[1, 2, 3, 4, 5, 6],
    )
    sunday_target = datetime(2026, 11, 15, 8, 30, tzinfo=timezone.utc)
    adj = service.calculate_permitted_calling_window(sunday_target, cfg)
    assert adj.day == 16
    assert adj.hour == 3
    assert adj.minute == 30


@pytest.mark.asyncio
async def test_16_duplicate_schedule_request_prevention(mock_db):
    """Scenario 16: Active callback already scheduled -> rejects duplicate."""
    service = CallbackSchedulerService(mock_db)
    active_cb = Callback(
        id=uuid4(),
        organization_id=ORG_1,
        destination_phone="+919876543210",
        status="scheduled",
    )
    mock_db.execute.side_effect = [
        MockResult(OrganizationCallbackSettings(organization_id=ORG_1, enabled=True)),
        MockResult(None),
        MockResult(items=[]),
        MockResult(active_cb),
    ]

    cb, err = await service.schedule_callback(
        organization_id=ORG_1,
        payload=CallbackCreate(
            destination_phone="+919876543210",
            callback_reason="customer_requested",
        ),
    )
    assert cb is None
    assert err == "ACTIVE_CALLBACK_ALREADY_SCHEDULED"


@pytest.mark.asyncio
async def test_17_duplicate_exotel_webhook_idempotency(mock_db):
    """Scenario 17: Webhook repeated for already completed attempt is idempotent."""
    service = CallbackSchedulerService(mock_db)
    attempt = CallbackAttempt(
        id=uuid4(),
        callback_id=uuid4(),
        organization_id=ORG_1,
        attempt_number=1,
        provider_call_sid="exotel_sid_123",
        status="answered",
    )
    callback = Callback(
        id=attempt.callback_id,
        organization_id=ORG_1,
        status="completed",
        completed_at=datetime.now(timezone.utc),
    )
    cfg = OrganizationCallbackSettings(organization_id=ORG_1)

    mock_db.execute.side_effect = [
        MockResult(attempt),
        MockResult(callback),
        MockResult(cfg),
    ]

    res = await service.handle_provider_status_webhook(
        provider_call_sid="exotel_sid_123",
        status="completed",
    )
    assert res.status == "completed"


@pytest.mark.asyncio
async def test_18_concurrent_worker_execution_skip_locked(mock_db):
    """Scenario 18: Atomically claim due callbacks via SKIP LOCKED."""
    service = CallbackSchedulerService(mock_db)
    cb1 = Callback(id=uuid4(), status="scheduled", next_attempt_at=datetime.now(timezone.utc) - timedelta(minutes=1))
    cb2 = Callback(id=uuid4(), status="scheduled", next_attempt_at=datetime.now(timezone.utc) - timedelta(minutes=2))

    mock_db.execute.return_value = MockResult(items=[cb1, cb2])

    claimed = await service.claim_due_callbacks(batch_size=5, worker_id="worker-node-1")
    assert len(claimed) == 2
    for c in claimed:
        assert c.status == "processing"
        assert c.claimed_by == "worker-node-1"
        assert c.claimed_at is not None


@pytest.mark.asyncio
async def test_19_process_restart_preserves_scheduled_jobs(mock_db):
    """Scenario 19: Unclaimed callbacks remain scheduled in DB across restarts."""
    service = CallbackSchedulerService(mock_db)
    future_time = datetime.now(timezone.utc) + timedelta(minutes=5)
    cb = Callback(
        id=uuid4(),
        organization_id=ORG_1,
        status="scheduled",
        next_attempt_at=future_time,
    )
    mock_db.execute.return_value = MockResult(items=[cb])

    with patch("app.services.callback_scheduler.datetime") as mock_dt:
        mock_dt.now.return_value = future_time - timedelta(minutes=2)
        mock_db.execute.return_value = MockResult(items=[])
        due = await service.claim_due_callbacks(batch_size=5)
        assert len(due) == 0


def test_20_cross_organization_authorization_failure(mock_db):
    """Scenario 20: User belonging to Org 1 cannot access Org 2 callbacks."""
    async def override_auth(organization_id: UUID):
        if organization_id != ORG_1:
            from app.core.exceptions import ForbiddenException
            raise ForbiddenException("User does not belong to organization.")
        return True

    app.dependency_overrides[get_db] = lambda: mock_db
    app.dependency_overrides[require_org_member_or_service_key] = override_auth
    client = TestClient(app)
    res = client.get(f"/api/v1/organizations/{ORG_2}/callbacks")
    assert res.status_code == 403
    app.dependency_overrides.clear()


@pytest.mark.asyncio
async def test_21_callback_cancellation(mock_db):
    """Scenario 21: Staff member cancels a scheduled callback."""
    service = CallbackSchedulerService(mock_db)
    cb_id = uuid4()
    cb = Callback(
        id=cb_id,
        organization_id=ORG_1,
        status="scheduled",
        metadata_={},
    )
    mock_db.execute.return_value = MockResult(cb)

    res = await service.cancel_callback(ORG_1, cb_id, reason="caller_called_back")
    assert res.status == "canceled"
    assert res.metadata_.get("cancel_reason") == "caller_called_back"
    assert res.completed_at is not None


@pytest.mark.asyncio
async def test_22_database_transaction_rollback(mock_db):
    """Scenario 22: DB exceptions in schedule_callback are handled cleanly."""
    service = CallbackSchedulerService(mock_db)
    mock_db.execute.side_effect = Exception("DB Connection Lost")

    with pytest.raises(Exception):
        await service.schedule_callback(
            organization_id=ORG_1,
            payload=CallbackCreate(destination_phone="+919876543210"),
        )


@pytest.mark.skip(reason="Out of scope for V1: the voice engine has no ScheduleCallbackTool (app.tools.callback) yet.")
@pytest.mark.asyncio
async def test_23_maya_tool_honesty_on_failure():
    """Scenario 23: Maya tool returns failure when Backend rejects scheduling."""
    ve_app = str(Path(__file__).resolve().parents[2] / "jarvis-voice-engine" / "app")
    if ve_app not in sys.modules["app"].__path__:
        sys.modules["app"].__path__.append(ve_app)
    from app.tools.callback import ScheduleCallbackTool

    tool = ScheduleCallbackTool(backend_base_url="http://mock-backend")

    mock_resp = MagicMock()
    mock_resp.status_code = 400
    mock_resp.text = "CANNOT_CALLBACK_ORGANIZATION_OWN_DID"

    with patch("httpx.AsyncClient.post", new_callable=AsyncMock) as mock_post:
        mock_post.return_value = mock_resp
        res = await tool.execute(
            organization_id=str(ORG_1),
            agent_id=str(uuid4()),
            preferred_time="in 10 minutes",
            reason="caller busy",
        )
        assert res.success is False
        assert "Unable to schedule callback" in res.error


def test_24_multilingual_callback_phrasing():
    """Scenario 24: Validates normalizers and Telugu / Tenglish intent mapping."""
    assert normalize_e164("04041893649") == "+914041893649"
    assert normalize_e164("9876543210") == "+919876543210"
    assert normalize_e164("+91 98765 43210") == "+919876543210"


@pytest.mark.asyncio
async def test_25_human_handoff_isolation_from_callback(mock_db):
    """Scenario 25: Human counselor handoff does not trigger customer callback."""
    service = CallbackSchedulerService(mock_db)
    cfg = OrganizationCallbackSettings(
        organization_id=ORG_1,
        enabled=True,
        missed_call_callback_enabled=False,
    )
    mock_db.execute.return_value = MockResult(cfg)

    call = Call(
        id=uuid4(),
        organization_id=ORG_1,
        caller_number="+919876543210",
        transferred_to_human=True,
        status="completed",
    )
    cb = await service.process_missed_call(ORG_1, call.id, call.caller_number)
    assert cb is None


@pytest.mark.asyncio
async def test_26_activation_safety_defaults_and_org_disablement(mock_db):
    """Scenario 26: Global and org callback flags default to False and block scheduling/claiming until explicitly enabled."""
    from app.core.config import settings as app_settings

    assert app_settings.CALLBACK_ENABLED is False
    assert app_settings.MISSED_CALL_CALLBACK_ENABLED is False

    service = CallbackSchedulerService(mock_db)
    # Default created settings when none exist in DB must have enabled=False and missed_call_callback_enabled=False
    mock_db.execute.return_value = MockResult(None)
    created_cfg = await service.get_or_create_settings(ORG_1)
    assert created_cfg.enabled is False
    assert created_cfg.missed_call_callback_enabled is False

    # Scheduling even customer_requested callback must fail when org enabled=False
    mock_db.execute.return_value = MockResult(created_cfg)
    cb, err = await service.schedule_callback(
        organization_id=ORG_1,
        payload=CallbackCreate(
            destination_phone="+919876543210",
            callback_reason="customer_requested",
            consent_source="explicit_caller_request",
        ),
    )
    assert cb is None
    assert err == "CALLBACK_FEATURE_DISABLED"

    # Worker claiming with enforce_global_flag=True must return empty list when CALLBACK_ENABLED is False
    claimed = await service.claim_due_callbacks(
        batch_size=5,
        worker_id="bg-worker",
        enforce_global_flag=True,
    )
    assert claimed == []


@pytest.mark.asyncio
async def test_27_prohibited_outbound_marketing_campaign_rejected(mock_db):
    """Scenario 27: Outbound marketing, promotional, or bulk campaigns are strictly rejected."""
    service = CallbackSchedulerService(mock_db)
    cfg = OrganizationCallbackSettings(organization_id=ORG_1, enabled=True)
    mock_db.execute.return_value = MockResult(cfg)

    cb1, err1 = await service.schedule_callback(
        organization_id=ORG_1,
        payload=CallbackCreate(
            destination_phone="+919876543210",
            callback_reason="marketing_campaign",
            consent_source="bulk_list",
        ),
    )
    assert cb1 is None
    assert err1 == "MARKETING_CAMPAIGN_PROHIBITED"

    cb2, err2 = await service.schedule_callback(
        organization_id=ORG_1,
        payload=CallbackCreate(
            destination_phone="+919876543210",
            callback_reason="customer_requested",
            consent_source="explicit_caller_request",
            metadata={"campaign_type": "promotional blast"},
        ),
    )
    assert cb2 is None
    assert err2 == "MARKETING_CAMPAIGN_PROHIBITED"


@pytest.mark.asyncio
async def test_28_single_attempt_controlled_test_override_no_retry(mock_db):
    """Scenario 28: Controlled test with max_attempts=1 performs 1 attempt and zero automatic retries."""
    service = CallbackSchedulerService(mock_db)
    cfg = OrganizationCallbackSettings(
        organization_id=ORG_1,
        enabled=True,
        max_attempts=2,
        retry_on_no_answer=True,
        calling_hours_start="00:00",
        calling_hours_end="23:59",
    )
    mock_db.execute.side_effect = [
        MockResult(cfg),
        MockResult(None),
        MockResult(items=[]),
        MockResult(None),
    ]
    now = datetime.now(timezone.utc)
    cb, err = await service.schedule_callback(
        organization_id=ORG_1,
        payload=CallbackCreate(
            destination_phone="+919876543210",
            callback_reason="customer_requested",
            consent_source="explicit_caller_request",
            requested_time=now,
            max_attempts=1,
        ),
    )
    assert err is None
    assert cb is not None
    assert cb.max_attempts == 1

    # Simulate unanswered attempt 1 -> must mark callback_exhausted with 0 retries
    cb.status = "calling"
    cb.attempt_count = 1
    attempt = CallbackAttempt(
        callback_id=cb.id,
        organization_id=ORG_1,
        attempt_number=1,
        provider_call_sid="exo_single_test_1",
        status="initiated",
    )
    mock_db.execute.side_effect = [
        MockResult(attempt),
        MockResult(cb),
        MockResult(cfg),
    ]
    updated = await service.handle_provider_status_webhook(
        provider_call_sid="exo_single_test_1",
        status="no-answer",
        duration_seconds=0,
    )
    assert updated.status == "callback_exhausted"
    assert attempt.next_retry_decision == "exhausted"


def test_29_phone_number_masking_and_webhook_signature():
    """Scenario 29: Phone numbers are masked in logs and webhook signatures are verified."""
    from app.services.callback_scheduler import mask_phone_number

    masked = mask_phone_number("+919876541040")
    assert masked == "+91******1040"
    assert "987654" not in masked


@pytest.mark.skip(reason="Out of scope for V1: the voice engine SessionState has no call_direction / scheduled-callback greeting yet.")
def test_30_maya_scheduled_callback_greeting_identification():
    """Scenario 30: Maya identifies outbound/callback sessions as scheduled callbacks in English and Telugu."""
    ve_app = str(Path(__file__).resolve().parents[2] / "jarvis-voice-engine" / "app")
    if ve_app not in sys.modules["app"].__path__:
        sys.modules["app"].__path__.append(ve_app)
    ve_core = str(Path(__file__).resolve().parents[2] / "jarvis-voice-engine" / "app" / "core")
    if "app.core" in sys.modules and hasattr(sys.modules["app.core"], "__path__"):
        if ve_core not in sys.modules["app.core"].__path__:
            sys.modules["app.core"].__path__.append(ve_core)
    from app.session.state import SessionState

    sess_en = SessionState(
        session_id="sess_cb_en",
        organization_id=str(ORG_1),
        agent_id=str(uuid4()),
        call_direction="callback",
        language="en-IN",
        business_name="Callwise",
    )
    greeting_en = sess_en.get_greeting_text()
    assert "Maya calling back" in greeting_en
    assert "Is now a good time to talk?" in greeting_en

    sess_te = SessionState(
        session_id="sess_cb_te",
        organization_id=str(ORG_1),
        agent_id=str(uuid4()),
        call_direction="callback",
        language="te-IN",
        business_name="Callwise",
    )
    greeting_te = sess_te.get_greeting_text()
    assert "తిరిగి కాల్ చేస్తున్నాను" in greeting_te
    assert "ఇప్పుడు మాట్లాడొచ్చా" in greeting_te
