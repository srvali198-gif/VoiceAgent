"""
Prepaid call credits: rates, per-minute rounding, idempotent charging, overdraft blocking at -Rs 20,
Razorpay signature checks and exactly-once crediting, admin-only adjustments.
In-memory SQLite; Razorpay is faked (no network).
"""

import hashlib
import hmac
import json
from types import SimpleNamespace
from uuid import uuid4

import httpx
import pytest
import pytest_asyncio
from sqlalchemy import select
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine
from sqlalchemy.ext.compiler import compiles

from app.core.config import settings
from app.db.base import Base
from app.db.models.credits import CreditPaymentOrder, CreditTransaction, CreditWallet
from app.db.models.organization import Organization
from app.services import credits as svc


@compiles(JSONB, "sqlite")
def _jsonb_sqlite(type_, compiler, **kw):
    return "JSON"


from app.db.models.organization import OrganizationMember
from app.db.models.profile import Profile

TABLES = [Organization.__table__, OrganizationMember.__table__, Profile.__table__,
          CreditWallet.__table__, CreditTransaction.__table__, CreditPaymentOrder.__table__]


@pytest.fixture(autouse=True)
def _cfg(monkeypatch):
    monkeypatch.setattr(settings, "CREDITS_RATE_STANDARD_PAISE", 500)
    monkeypatch.setattr(settings, "CREDITS_RATE_PREMIUM_PAISE", 700)
    monkeypatch.setattr(settings, "CREDITS_FREE_SECONDS", 5)
    monkeypatch.setattr(settings, "CREDITS_DEFAULT_OVERDRAFT_PAISE", 2000)
    monkeypatch.setattr(settings, "CREDITS_ENFORCE_BLOCKING", True)
    monkeypatch.setattr(settings, "RAZORPAY_KEY_ID", "rzp_test_abc")
    monkeypatch.setattr(settings, "RAZORPAY_KEY_SECRET", "test_secret")
    monkeypatch.setattr(settings, "RAZORPAY_WEBHOOK_SECRET", "wh_secret")
    monkeypatch.setattr(settings, "PLATFORM_ADMIN_EMAILS", "owner@swaram.test")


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
    o = Organization(id=uuid4(), name="Indian College", slug=f"ic-{uuid4().hex[:6]}", address={})
    db.add(o)
    await db.commit()
    return o


def call(org, seconds):
    return SimpleNamespace(id=uuid4(), organization_id=org.id, duration_seconds=seconds)


# ---------------------------------------------------------------------------- rules

@pytest.mark.parametrize("secs,mins", [(None, 0), (0, 0), (4, 0), (5, 1), (60, 1), (61, 2), (120, 2), (121, 3), (3600, 60)])
def test_billable_minutes_per_started_minute(secs, mins):
    assert svc.billable_minutes(secs) == mins


async def test_standard_and_premium_rates(db, org):
    c = call(org, 61)  # 2 minutes
    tx = await svc.charge_call(db, c)
    assert tx.amount_paise == -1000 and tx.minutes == 2 and tx.rate_paise == 500
    await svc.set_plan(db, org.id, "premium")
    tx2 = await svc.charge_call(db, call(org, 30))
    assert tx2.amount_paise == -700
    assert (await svc.get_wallet(db, org.id)).balance_paise == -1700


async def test_charging_is_idempotent_and_charges_only_the_difference(db, org):
    c = call(org, 50)
    assert (await svc.charge_call(db, c)).minutes == 1
    assert await svc.charge_call(db, c) is None          # repeat webhook: nothing
    c.duration_seconds = 130                             # duration later corrected to 3 min
    extra = await svc.charge_call(db, c)
    assert extra.minutes == 2 and extra.amount_paise == -1000
    assert await svc.charge_call(db, c) is None
    assert (await svc.get_wallet(db, org.id)).balance_paise == -1500


async def test_short_calls_are_free(db, org):
    assert await svc.charge_call(db, call(org, 3)) is None
    assert await svc.get_wallet(db, org.id) is None


async def test_overdraft_blocks_new_calls_at_minus_20(db, org):
    await svc.admin_adjust(db, org.id, 1000, "opening balance Rs 10", None)
    await svc.charge_call(db, call(org, 120))            # Rs 10 -> Rs 0
    assert await svc.can_accept_call(db, org.id) is True
    await svc.charge_call(db, call(org, 180))            # Rs 0 -> -Rs 15 (allowed, warning)
    st = svc.wallet_status(await svc.get_wallet(db, org.id))
    assert st.is_negative and not st.is_blocked and await svc.can_accept_call(db, org.id)
    await svc.charge_call(db, call(org, 60))             # -Rs 15 -> -Rs 20: blocked
    st = svc.wallet_status(await svc.get_wallet(db, org.id))
    assert st.balance_paise == -2000 and st.is_blocked
    assert await svc.can_accept_call(db, org.id) is False


async def test_blocking_off_by_default_switch(db, org, monkeypatch):
    await svc.admin_adjust(db, org.id, -5000, "test debt", None)
    monkeypatch.setattr(settings, "CREDITS_ENFORCE_BLOCKING", False)
    assert await svc.can_accept_call(db, org.id) is True


def test_minutes_left_includes_overdraft():
    w = SimpleNamespace(balance_paise=10000, plan="standard", overdraft_limit_paise=2000, low_balance_paise=10000)
    assert svc.wallet_status(w).minutes_left == 24       # (Rs 100 + Rs 20) / Rs 5


# ---------------------------------------------------------------------------- Razorpay

def test_payment_signature():
    sig = hmac.new(b"test_secret", b"order_1|pay_1", hashlib.sha256).hexdigest()
    assert svc.verify_payment_signature("order_1", "pay_1", sig)
    assert not svc.verify_payment_signature("order_1", "pay_2", sig)


async def test_paid_order_credited_exactly_once(db, org):
    order = CreditPaymentOrder(organization_id=org.id, razorpay_order_id="order_X", amount_paise=50000, status="created")
    db.add(order)
    await db.flush()
    assert (await svc.credit_paid_order(db, order, "pay_X")).amount_paise == 50000
    assert await svc.credit_paid_order(db, order, "pay_X") is None
    assert (await svc.get_wallet(db, org.id)).balance_paise == 50000


async def test_create_order_calls_razorpay():
    seen = {}

    def handler(req):
        seen["auth"] = req.headers["authorization"]
        seen["body"] = json.loads(req.content)
        return httpx.Response(200, json={"id": "order_123", "amount": 50000})

    data = await svc.razorpay_create_order(50000, "r1", {"o": "1"}, transport=httpx.MockTransport(handler))
    assert data["id"] == "order_123" and seen["body"]["amount"] == 50000 and seen["body"]["currency"] == "INR"
    assert seen["auth"].startswith("Basic ")


# ---------------------------------------------------------------------------- API

def _app(db, email="user@college.test"):
    from app.db.session import get_db
    from app.dependencies.auth import get_current_user, require_org_member_or_service_key
    from app.dependencies.rbac import require_org_admin
    from app.main import app

    async def _db():
        yield db

    member = SimpleNamespace(user_id=uuid4(), role="owner")
    app.dependency_overrides[get_db] = _db
    app.dependency_overrides[require_org_admin] = lambda: member
    app.dependency_overrides[require_org_member_or_service_key] = lambda: member
    app.dependency_overrides[get_current_user] = lambda: SimpleNamespace(id=str(uuid4()), email=email)
    return app


async def test_api_topup_flow_and_webhook_idempotency(db, org, monkeypatch):
    app = _app(db)

    async def fake_create(amount_paise, receipt, notes, transport=None):
        return {"id": "order_live1", "amount": amount_paise}

    monkeypatch.setattr(svc, "razorpay_create_order", fake_create)
    base = f"/api/v1/organizations/{org.id}/credits"
    try:
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://t") as c:
            assert (await c.post(f"{base}/orders", json={"amount_rupees": 50})).status_code == 422   # below Rs 100
            r = await c.post(f"{base}/orders", json={"amount_rupees": 500})
            assert r.status_code == 200, r.text
            order_id = r.json()["data"]["order_id"]
            bad = await c.post(f"{base}/orders/verify", json={"razorpay_order_id": order_id, "razorpay_payment_id": "pay_1", "razorpay_signature": "x"})
            assert bad.status_code == 400
            sig = hmac.new(b"test_secret", f"{order_id}|pay_1".encode(), hashlib.sha256).hexdigest()
            ok = await c.post(f"{base}/orders/verify", json={"razorpay_order_id": order_id, "razorpay_payment_id": "pay_1", "razorpay_signature": sig})
            assert ok.json()["data"] == {"credited": True, "balance_rupees": 500.0}
            # Razorpay webhook for the same payment must not credit again
            ev = json.dumps({"event": "payment.captured", "payload": {"payment": {"entity": {"id": "pay_1", "order_id": order_id, "amount": 50000}}}}).encode()
            wsig = hmac.new(b"wh_secret", ev, hashlib.sha256).hexdigest()
            assert (await c.post("/api/v1/internal/razorpay/webhook", content=ev)).status_code == 403
            w = await c.post("/api/v1/internal/razorpay/webhook", content=ev, headers={"X-Razorpay-Signature": wsig})
            assert w.json()["status"] == "already_credited"
            info = (await c.get(base)).json()["data"]
            assert info["balance_rupees"] == 500.0 and info["rate_rupees"] == 5.0 and info["minutes_left"] == 104
            txs = (await c.get(f"{base}/transactions")).json()["data"]
            assert [t["type"] for t in txs] == ["topup"]
    finally:
        app.dependency_overrides.clear()


async def test_webhook_credits_when_browser_never_returned(db, org):
    app = _app(db)
    db.add(CreditPaymentOrder(organization_id=org.id, razorpay_order_id="order_w", amount_paise=100000, status="created"))
    await db.commit()
    ev = json.dumps({"event": "order.paid", "payload": {"payment": {"entity": {"id": "pay_w", "order_id": "order_w", "amount": 100000}}}}).encode()
    try:
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://t") as c:
            r = await c.post("/api/v1/internal/razorpay/webhook", content=ev,
                             headers={"X-Razorpay-Signature": hmac.new(b"wh_secret", ev, hashlib.sha256).hexdigest()})
            assert r.json()["status"] == "credited"
        assert (await svc.get_wallet(db, org.id)).balance_paise == 100000
    finally:
        app.dependency_overrides.clear()


async def test_admin_adjust_and_plan_are_platform_admin_only(db, org):
    try:
        app = _app(db, email="user@college.test")
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://t") as c:
            r = await c.post(f"/api/v1/admin/organizations/{org.id}/credits/adjust", json={"amount_rupees": 100, "reason": "gift"})
            assert r.status_code == 403
        app = _app(db, email="Owner@Callwise.test")
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://t") as c:
            r = await c.post(f"/api/v1/admin/organizations/{org.id}/credits/adjust", json={"amount_rupees": 250, "reason": "opening balance"})
            assert r.status_code == 200 and r.json()["data"]["balance_after_rupees"] == 250.0
            r = await c.patch(f"/api/v1/admin/organizations/{org.id}/credits/plan", json={"plan": "premium"})
            assert r.json()["data"]["rate_rupees"] == 7.0
    finally:
        app.dependency_overrides.clear()


# ---------------------------------------------------------------------------- low-balance alerts

@pytest.fixture
def sent(monkeypatch):
    """Captures alerts instead of sending email/WhatsApp."""
    from app.services import notify
    log = []

    async def fake_email(to, subject, text):
        log.append(("email", to, subject, text))
        return True, "sent"

    async def fake_wa(to, params):
        log.append(("whatsapp", to, params))
        return True, "sent"

    async def fake_recipients(db, wallet):
        return {"college": "Indian College", "email": wallet.alert_email or "owner@college.test",
                "whatsapp": wallet.alert_whatsapp or "+919876543210"}

    monkeypatch.setattr(notify, "send_email", fake_email)
    monkeypatch.setattr(notify, "send_whatsapp_template", fake_wa)
    monkeypatch.setattr(svc, "alert_recipients", fake_recipients)
    return log


async def test_alert_levels_fire_once_each_and_reset_after_recharge(db, org):
    await svc.admin_adjust(db, org.id, 15000, "opening Rs 150", None)
    db.info.pop("credit_alerts", None)
    await svc.charge_call(db, call(org, 600))       # Rs 150 -> Rs 100: not below Rs 100 yet
    assert db.info.get("credit_alerts", []) == []
    await svc.charge_call(db, call(org, 60))        # -> Rs 95: low
    await svc.charge_call(db, call(org, 60))        # -> Rs 90: still low, no repeat
    assert [lvl for _, lvl in db.info.pop("credit_alerts")] == ["low"]
    await svc.charge_call(db, call(org, 1140))      # -> -Rs 5: below zero
    await svc.charge_call(db, call(org, 180))       # -> -Rs 20: stopped
    assert [lvl for _, lvl in db.info.pop("credit_alerts")] == ["negative", "stopped"]
    order = CreditPaymentOrder(organization_id=org.id, razorpay_order_id="order_r", amount_paise=50000)
    db.add(order)
    await db.flush()
    await svc.credit_paid_order(db, order, "pay_r")  # recharge -> Rs 480: reset
    w = await svc.get_wallet(db, org.id)
    assert w.alert_level_sent is None and db.info.get("credit_alerts", []) == []


async def test_deliver_alert_respects_switches(db, org, sent):
    w = await svc.get_or_create_wallet(db, org.id)
    w.balance_paise = -500
    await svc.deliver_alert(db, w, "negative")
    kinds = [x[0] for x in sent]
    assert kinds == ["email", "whatsapp"]
    assert "below zero" in sent[0][3] and "−₹5" in sent[0][3] and "−₹20" in sent[0][3]
    assert sent[1][2][0] == "Indian College" and sent[1][2][1] == "−₹5"
    sent.clear()
    w.alert_whatsapp_enabled = False
    r = await svc.deliver_alert(db, w, "low")
    assert [x[0] for x in sent] == ["email"] and r["whatsapp"] == "off"


async def test_email_not_configured_is_reported_not_raised(monkeypatch):
    from app.services import notify
    monkeypatch.setattr(settings, "SMTP_HOST", "")
    assert await notify.send_email("a@b.com", "s", "t") == (False, "Email is not set up on the server")


async def test_alert_settings_api(db, org, sent):
    app = _app(db)
    base = f"/api/v1/organizations/{org.id}/credits"
    try:
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://t") as c:
            a = (await c.get(base)).json()["data"]["alerts"]
            assert a["alert_below_rupees"] == 100 and a["email_default"] == "owner@college.test"
            assert (await c.patch(f"{base}/alerts", json={"email": "not-an-email"})).status_code == 422
            r = await c.patch(f"{base}/alerts", json={"alert_below_rupees": 250, "email": "fees@college.test",
                                                     "whatsapp": "98765 43210", "whatsapp_on": False})
            d = r.json()["data"]
            assert d["alert_below_rupees"] == 250 and d["email"] == "fees@college.test"
            assert d["whatsapp"] == "+919876543210" and d["whatsapp_on"] is False
            t = (await c.post(f"{base}/alerts/test")).json()
            assert t["data"]["email"] == "sent" and t["data"]["whatsapp"] == "off"
            assert sent[-1][1] == "fees@college.test"
    finally:
        app.dependency_overrides.clear()
