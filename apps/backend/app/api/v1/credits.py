"""
Prepaid call credits API.

  GET  /organizations/{org}/credits                    balance, plan, rate, warnings
  GET  /organizations/{org}/credits/transactions       ledger (top-ups, call charges, adjustments)
  POST /organizations/{org}/credits/orders             start a Razorpay top-up (owner/admin)
  POST /organizations/{org}/credits/orders/verify      confirm payment after Razorpay Checkout
  POST /internal/razorpay/webhook                      Razorpay server-to-server confirmation
  POST /admin/organizations/{org}/credits/adjust       Callwise platform admin: add/remove credits
  PATCH /admin/organizations/{org}/credits/plan        Callwise platform admin: standard | premium
"""

import json
import logging
from typing import Optional
from uuid import UUID

from fastapi import APIRouter, Depends, Header, Query, Request
from pydantic import BaseModel, Field
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import settings
from app.core.exceptions import AppException, ForbiddenException, NotFoundException, ValidationException
from app.core.security import AuthenticatedUser
from app.db.models.credits import CreditPaymentOrder, CreditTransaction
from app.db.models.organization import Organization
from app.db.session import get_db
from app.dependencies.auth import get_current_user, require_org_member_or_service_key
from app.dependencies.rbac import require_org_admin
from app.schemas.common import SuccessResponse
from app.services import credits as svc

logger = logging.getLogger("edu_voice_backend.credits.api")
router = APIRouter(tags=["Credits"])
webhook_router = APIRouter(prefix="/internal/razorpay", tags=["Credits Webhooks"])


def _iso(dt):
    return dt.isoformat() if dt else None


def _bad(message: str, code: str) -> AppException:
    return AppException(message=message, status_code=400, error_code=code)


def tx_view(t: CreditTransaction) -> dict:
    return {
        "id": str(t.id), "type": t.type, "amount_rupees": t.amount_paise / 100,
        "balance_after_rupees": t.balance_after_paise / 100, "minutes": t.minutes,
        "rate_rupees": (t.rate_paise / 100) if t.rate_paise else None,
        "call_id": str(t.call_id) if t.call_id else None, "description": t.description,
        "created_at": _iso(t.created_at),
    }


@router.get("/organizations/{organization_id}/credits")
async def get_credits(organization_id: UUID, db: AsyncSession = Depends(get_db), auth=Depends(require_org_member_or_service_key)):
    status = svc.wallet_status(await svc.get_wallet(db, organization_id))
    from datetime import datetime, timedelta, timezone
    ist = timezone(timedelta(hours=5, minutes=30))  # billing months follow Indian time
    month_start = datetime.now(ist).replace(day=1, hour=0, minute=0, second=0, microsecond=0)
    month = (
        await db.execute(
            select(func.coalesce(func.sum(-CreditTransaction.amount_paise), 0), func.coalesce(func.sum(CreditTransaction.minutes), 0))
            .where(CreditTransaction.organization_id == organization_id, CreditTransaction.type == "call_charge",
                   CreditTransaction.created_at >= month_start)
        )
    ).first()
    data = status.as_dict()
    data["this_month"] = {"spent_rupees": (month[0] or 0) / 100, "minutes": int(month[1] or 0)}
    data["online_payments_enabled"] = svc.razorpay_configured()
    data["razorpay_key_id"] = settings.RAZORPAY_KEY_ID or None  # public key for Checkout
    data["topup_limits_rupees"] = {"min": settings.CREDITS_MIN_TOPUP_RUPEES, "max": settings.CREDITS_MAX_TOPUP_RUPEES}
    data["alerts"] = await _alerts_view(db, organization_id)
    return SuccessResponse(data=data)


async def _alerts_view(db: AsyncSession, organization_id: UUID) -> dict:
    from app.services import notify
    wallet = await svc.get_or_create_wallet(db, organization_id)
    who = await svc.alert_recipients(db, wallet)
    await db.commit()
    return {
        "alert_below_rupees": wallet.low_balance_paise / 100,
        "email": wallet.alert_email or "",
        "whatsapp": wallet.alert_whatsapp or "",
        "email_on": wallet.alert_email_enabled,
        "whatsapp_on": wallet.alert_whatsapp_enabled,
        "email_default": who["email"] or "",         # used when the email box is left blank
        "whatsapp_default": who["whatsapp"] or "",   # used when the WhatsApp box is left blank
        "email_ready": notify.email_configured(),
        "whatsapp_ready": notify.whatsapp_configured(),
        "last_alert": wallet.alert_level_sent,
        "last_alert_at": _iso(wallet.last_alert_at),
    }


class AlertSettings(BaseModel):
    alert_below_rupees: Optional[int] = Field(None, ge=10, le=100000)
    email: Optional[str] = Field(None, max_length=200)
    whatsapp: Optional[str] = Field(None, max_length=20)
    email_on: Optional[bool] = None
    whatsapp_on: Optional[bool] = None


@router.patch("/organizations/{organization_id}/credits/alerts")
async def update_alerts(organization_id: UUID, body: AlertSettings, db: AsyncSession = Depends(get_db), membership=Depends(require_org_admin)):
    wallet = await svc.get_or_create_wallet(db, organization_id, lock=True)
    if body.alert_below_rupees is not None:
        wallet.low_balance_paise = body.alert_below_rupees * 100
    if body.email is not None:
        e = body.email.strip()
        if e and ("@" not in e or " " in e):
            raise ValidationException("Please enter a valid email address.")
        wallet.alert_email = e or None
    if body.whatsapp is not None:
        w = body.whatsapp.strip()
        if w:
            from app.services.whatsapp.conversations import to_e164
            try:
                w = to_e164(w)
            except ValueError:
                raise ValidationException("Please enter a valid WhatsApp number.")
        wallet.alert_whatsapp = w or None
    if body.email_on is not None:
        wallet.alert_email_enabled = body.email_on
    if body.whatsapp_on is not None:
        wallet.alert_whatsapp_enabled = body.whatsapp_on
    # A new alert amount may change the current level; don't re-alert, just record where we are.
    level = svc.alert_level(wallet)
    if level is None or svc.ALERT_ORDER[level] < svc.ALERT_ORDER.get(wallet.alert_level_sent, 0):
        wallet.alert_level_sent = level
    await db.commit()
    return SuccessResponse(data=await _alerts_view(db, organization_id), message="Alert settings saved.")


@router.post("/organizations/{organization_id}/credits/alerts/test")
async def test_alert(organization_id: UUID, db: AsyncSession = Depends(get_db), membership=Depends(require_org_admin)):
    """Sends a sample low-balance alert now, so the college can check it arrives."""
    wallet = await svc.get_or_create_wallet(db, organization_id)
    await db.commit()
    result = await svc.deliver_alert(db, wallet, "low")
    return SuccessResponse(data=result, message="Test alert sent." if "sent" in (result["email"], result["whatsapp"]) else "Test alert not sent.")


@router.get("/organizations/{organization_id}/credits/transactions")
async def list_transactions(
    organization_id: UUID,
    type: Optional[str] = Query(None, pattern="^(topup|call_charge|adjustment|refund)$"),
    limit: int = Query(50, ge=1, le=200),
    offset: int = Query(0, ge=0),
    db: AsyncSession = Depends(get_db),
    auth=Depends(require_org_member_or_service_key),
):
    q = select(CreditTransaction).where(CreditTransaction.organization_id == organization_id)
    if type:
        q = q.where(CreditTransaction.type == type)
    rows = (await db.execute(q.order_by(CreditTransaction.created_at.desc()).offset(offset).limit(limit))).scalars().all()
    return SuccessResponse(data=[tx_view(t) for t in rows])


class OrderCreate(BaseModel):
    amount_rupees: int = Field(..., ge=1)


@router.post("/organizations/{organization_id}/credits/orders")
async def create_order(organization_id: UUID, body: OrderCreate, db: AsyncSession = Depends(get_db), membership=Depends(require_org_admin)):
    if not (settings.CREDITS_MIN_TOPUP_RUPEES <= body.amount_rupees <= settings.CREDITS_MAX_TOPUP_RUPEES):
        raise ValidationException(f"Top-up must be between Rs {settings.CREDITS_MIN_TOPUP_RUPEES} and Rs {settings.CREDITS_MAX_TOPUP_RUPEES}.")
    org = await db.get(Organization, organization_id)
    amount_paise = body.amount_rupees * 100
    try:
        rp = await svc.razorpay_create_order(
            amount_paise, receipt=f"swaram-{str(organization_id)[:8]}", notes={"organization_id": str(organization_id)},
        )
    except svc.RazorpayError as exc:
        raise _bad(str(exc), "PAYMENTS_UNAVAILABLE")
    order = CreditPaymentOrder(organization_id=organization_id, razorpay_order_id=rp["id"], amount_paise=amount_paise,
                               status="created", created_by_user_id=getattr(membership, "user_id", None))
    db.add(order)
    await db.commit()
    return SuccessResponse(data={
        "order_id": rp["id"], "amount_paise": amount_paise, "currency": "INR", "key_id": settings.RAZORPAY_KEY_ID,
        "name": "Callwise AI", "description": f"Call credits Rs {body.amount_rupees}",
        "organization_name": getattr(org, "name", "") or "",
    })


class OrderVerify(BaseModel):
    razorpay_order_id: str = Field(..., max_length=64)
    razorpay_payment_id: str = Field(..., max_length=64)
    razorpay_signature: str = Field(..., max_length=128)


@router.post("/organizations/{organization_id}/credits/orders/verify")
async def verify_order(organization_id: UUID, body: OrderVerify, db: AsyncSession = Depends(get_db), membership=Depends(require_org_admin)):
    order = (
        await db.execute(select(CreditPaymentOrder).where(
            CreditPaymentOrder.razorpay_order_id == body.razorpay_order_id,
            CreditPaymentOrder.organization_id == organization_id,
        ).with_for_update())
    ).scalar_one_or_none()
    if not order:
        raise NotFoundException("Payment order not found.")
    if not svc.verify_payment_signature(body.razorpay_order_id, body.razorpay_payment_id, body.razorpay_signature):
        raise _bad("Payment could not be verified. If money was deducted it will be credited automatically.", "PAYMENT_SIGNATURE_INVALID")
    tx = await svc.credit_paid_order(db, order, body.razorpay_payment_id)
    await db.commit()
    status = svc.wallet_status(await svc.get_wallet(db, organization_id))
    return SuccessResponse(data={"credited": tx is not None, "balance_rupees": status.balance_paise / 100},
                           message="Credits added." if tx else "Payment already credited.")


@webhook_router.post("/webhook")
async def razorpay_webhook(request: Request, db: AsyncSession = Depends(get_db),
                           x_razorpay_signature: Optional[str] = Header(None, alias="X-Razorpay-Signature")):
    body = await request.body()
    if not svc.verify_webhook_signature(body, x_razorpay_signature):
        raise ForbiddenException(message="Invalid Razorpay signature.")
    try:
        event = json.loads(body)
    except ValueError:
        raise ValidationException("Invalid JSON.")
    name = event.get("event")
    payload = event.get("payload") or {}
    payment = (payload.get("payment") or {}).get("entity") or {}
    order_entity = (payload.get("order") or {}).get("entity") or {}
    order_id = payment.get("order_id") or order_entity.get("id")
    if name not in ("payment.captured", "order.paid") or not order_id or not payment.get("id"):
        return {"status": "ignored", "event": name}
    order = (
        await db.execute(select(CreditPaymentOrder).where(CreditPaymentOrder.razorpay_order_id == order_id).with_for_update())
    ).scalar_one_or_none()
    if not order:
        logger.warning("razorpay webhook for unknown order %s", order_id)
        return {"status": "unknown_order"}
    if int(payment.get("amount") or 0) != int(order.amount_paise):
        logger.error("razorpay amount mismatch order=%s paid=%s expected=%s", order_id, payment.get("amount"), order.amount_paise)
        return {"status": "amount_mismatch"}
    tx = await svc.credit_paid_order(db, order, payment["id"])
    await db.commit()
    return {"status": "credited" if tx else "already_credited"}


# ---------------------------------------------------------------------------- Callwise platform admin

def require_platform_admin(user: AuthenticatedUser = Depends(get_current_user)) -> AuthenticatedUser:
    if not svc.is_platform_admin(user.email):
        raise ForbiddenException(message="Only Callwise administrators can do this.")
    return user


class AdjustBody(BaseModel):
    amount_rupees: float = Field(..., ge=-100000, le=100000)
    reason: str = Field(..., min_length=3, max_length=300)


@router.post("/admin/organizations/{organization_id}/credits/adjust")
async def admin_adjust(organization_id: UUID, body: AdjustBody, db: AsyncSession = Depends(get_db), user=Depends(require_platform_admin)):
    if not await db.get(Organization, organization_id):
        raise NotFoundException("Organization not found.")
    try:
        tx = await svc.admin_adjust(db, organization_id, round(body.amount_rupees * 100), body.reason, UUID(user.id))
    except svc.CreditsError as exc:
        raise ValidationException(str(exc))
    await db.commit()
    svc.dispatch_pending_alerts(db)
    return SuccessResponse(data=tx_view(tx), message="Balance adjusted.")


class PlanBody(BaseModel):
    plan: str = Field(..., pattern="^(standard|premium)$")


@router.patch("/admin/organizations/{organization_id}/credits/plan")
async def admin_set_plan(organization_id: UUID, body: PlanBody, db: AsyncSession = Depends(get_db), user=Depends(require_platform_admin)):
    if not await db.get(Organization, organization_id):
        raise NotFoundException("Organization not found.")
    wallet = await svc.set_plan(db, organization_id, body.plan)
    await db.commit()
    return SuccessResponse(data=svc.wallet_status(wallet).as_dict(), message=f"Plan set to {body.plan}.")
