"""
Outbound call lists (CSV): consent required, names and phones cleaned, bad rows skipped with a reason,
each person scheduled as a 'lead_followup' callback carrying their name, at most N calls at once,
the marketing guard still blocks normal callbacks, cancel stops waiting calls.
In-memory SQLite; nothing is dialled.
"""

from datetime import datetime, timedelta, timezone
from types import SimpleNamespace
from uuid import uuid4

import httpx
import pytest
import pytest_asyncio
from sqlalchemy import select
from sqlalchemy.dialects.postgresql import ARRAY, JSONB
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine
from sqlalchemy.ext.compiler import compiles

from app.core.config import settings
from app.db.base import Base
from app.db.models.callback import Callback, CallbackSuppression, OrganizationCallbackSettings
from app.db.models.organization import Organization
from app.db.models.outbound import OutboundBatch
from app.db.models.phone import PhoneAssignment, PhoneNumber
from app.services import callback_scheduler as cs
from app.api.v1.outbound import clean_name, clean_phone


@compiles(JSONB, "sqlite")
def _jsonb(type_, compiler, **kw):
    return "JSON"


@compiles(ARRAY, "sqlite")
def _array(type_, compiler, **kw):
    return "JSON"


TABLES = [Organization.__table__, PhoneNumber.__table__, PhoneAssignment.__table__, Callback.__table__,
          CallbackSuppression.__table__, OrganizationCallbackSettings.__table__, OutboundBatch.__table__]


@pytest.fixture(autouse=True)
def _cfg(monkeypatch):
    monkeypatch.setattr(settings, "OUTBOUND_MAX_CONCURRENT_CALLS", 2)
    fake_cfg = SimpleNamespace(enabled=False, missed_call_callback_enabled=False, initial_delay_minutes=5, retry_delays_minutes=[10],
                               max_attempts=2, calling_hours_start="00:00", calling_hours_end="23:59", timezone="Asia/Kolkata",
                               allowed_days=[1, 2, 3, 4, 5, 6, 7], retry_on_no_answer=True, retry_on_busy=True, retry_on_failure=True)

    async def fake_settings(self, organization_id):
        return fake_cfg

    monkeypatch.setattr(cs.CallbackSchedulerService, "get_or_create_settings", fake_settings)


@pytest_asyncio.fixture
async def db():
    engine = create_async_engine("sqlite+aiosqlite:///:memory:")
    async with engine.begin() as conn:
        await conn.run_sync(lambda c: Base.metadata.create_all(c, tables=TABLES))
    Session = async_sessionmaker(engine, expire_on_commit=False)
    async with Session() as s:
        yield s
    await engine.dispose()


@pytest_asyncio.fixture
async def org(db):
    o = Organization(id=uuid4(), name="New College", slug=f"nc-{uuid4().hex[:6]}", address={})
    db.add(o)
    await db.flush()
    db.add(PhoneNumber(id=uuid4(), organization_id=o.id, phone_number="+914045903897", provider="exotel", country_code="IN", status="active"))
    await db.commit()
    return o


def _app(db):
    from app.db.session import get_db
    from app.dependencies.auth import require_org_member_or_service_key
    from app.dependencies.rbac import require_org_admin
    from app.main import app

    async def _db():
        yield db

    m = SimpleNamespace(user_id=uuid4(), role="owner")
    app.dependency_overrides[get_db] = _db
    app.dependency_overrides[require_org_admin] = lambda: m
    app.dependency_overrides[require_org_member_or_service_key] = lambda: m
    return app


@pytest.mark.parametrize("raw,out", [
    ("9876543210", "+919876543210"), ("98765 43210", "+919876543210"), ("+91 98765-43210", "+919876543210"),
    ("09876543210", "+919876543210"), ("919876543210", "+919876543210"), ("+14155550100", "+14155550100"),
    ("12345", None), ("5876543210", None), ("", None),
])
def test_clean_phone(raw, out):
    assert clean_phone(raw) == out


def test_clean_name_keeps_indian_scripts():
    assert clean_name("  Ravi   Kumar <script> ") == "Ravi Kumar script"
    assert clean_name("రవి") == "రవి" and clean_name("राम") == "राम"


async def test_upload_list_schedules_people_with_names_and_skips_bad_rows(db, org):
    app = _app(db)
    db.add(CallbackSuppression(id=uuid4(), organization_id=org.id, phone_number="+919000000003", reason="opted_out"))
    await db.commit()
    body = {
        "name": "B.Tech enquiries", "purpose": "They asked about B.Tech admissions.", "consent_confirmed": True,
        "tries_per_person": 2,
        "people": [
            {"name": "Ravi Kumar", "phone": "9876543210"},
            {"name": "Sita", "phone": "+91 90000 00002"},
            {"name": "Opted Out", "phone": "9000000003"},
            {"name": "Ravi again", "phone": "98765 43210"},
            {"name": "", "phone": "9000000005"},
            {"name": "Bad number", "phone": "12345"},
            {"name": "Own number", "phone": "04045903897"},
        ],
    }
    base = f"/api/v1/organizations/{org.id}/outbound"
    try:
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://t") as c:
            no = await c.post(f"{base}/lists", json={**body, "consent_confirmed": False})
            assert no.status_code == 422
            r = await c.post(f"{base}/lists", json=body)
            assert r.status_code == 200, r.text
            data = r.json()["data"]
            assert data["scheduled"] == 2 and data["skipped"] == 5 and data["progress"]["waiting"] == 2
            detail = (await c.get(f"{base}/lists/{data['id']}")).json()["data"]
            assert [p["name"] for p in detail["people"]] == ["Ravi Kumar", "Sita"]
            assert {s["reason"] for s in detail["skipped_people"]} == {
                "Asked not to be called", "Repeated in the file", "Name missing", "Wrong phone number"}
            assert len(detail["skipped_people"]) == 5
            lists = (await c.get(f"{base}/lists")).json()["data"]
            assert lists[0]["name"] == "B.Tech enquiries"
            st = (await c.get(f"{base}/status")).json()["data"]
            assert st["calls_at_once"] == 2
        cbs = (await db.execute(select(Callback))).scalars().all()
        assert {c.callback_reason for c in cbs} == {"lead_followup"}
        assert {c.consent_source for c in cbs} == {"lead_consent"}
        assert sorted(c.metadata_["visitor_name"] for c in cbs) == ["Ravi Kumar", "Sita"]
        assert all(c.max_attempts == 2 for c in cbs)
    finally:
        app.dependency_overrides.clear()


async def test_marketing_guard_still_blocks_other_callbacks(db, org):
    svc = cs.CallbackSchedulerService(db)
    from app.schemas.callback import CallbackCreate
    cb, err = await svc.schedule_callback(org.id, CallbackCreate(destination_phone="+919876543210", callback_reason="bulk_campaign",
                                                                consent_source="lead_consent"))
    assert cb is None and err == "MARKETING_CAMPAIGN_PROHIBITED"


async def test_claim_respects_two_calls_at_a_time(db, org):
    now = datetime.now(timezone.utc)
    for i in range(5):
        db.add(Callback(id=uuid4(), organization_id=org.id, destination_phone=f"+91987654320{i}", callback_reason="lead_followup",
                        consent_source="lead_consent", status="scheduled", next_attempt_at=now - timedelta(minutes=1),
                        attempt_count=0, max_attempts=2, idempotency_key=f"k{i}", metadata_={"visitor_name": f"P{i}"}))
    await db.commit()
    svc = cs.CallbackSchedulerService(db)
    first = await svc.claim_due_callbacks(batch_size=5)
    assert len(first) == 2
    await db.commit()
    assert await svc.claim_due_callbacks(batch_size=5) == []   # 2 already calling
    for c in first:
        c.status = "completed"
    await db.commit()
    assert len(await svc.claim_due_callbacks(batch_size=5)) == 2


async def test_cancel_stops_waiting_calls(db, org):
    app = _app(db)
    base = f"/api/v1/organizations/{org.id}/outbound"
    try:
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://t") as c:
            r = await c.post(f"{base}/lists", json={"name": "Test list", "purpose": "Follow up on enquiry.", "consent_confirmed": True,
                                                    "people": [{"name": "A", "phone": "9876543210"}, {"name": "B", "phone": "9876543211"}]})
            lid = r.json()["data"]["id"]
            x = await c.post(f"{base}/lists/{lid}/cancel")
            assert x.json()["data"]["progress"]["cancelled"] == 2 and x.json()["data"]["status"] == "cancelled"
    finally:
        app.dependency_overrides.clear()
