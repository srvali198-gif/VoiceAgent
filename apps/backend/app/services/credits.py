"""
Prepaid call credits.

Rules (agreed 2026-11-17):
  * 1 credit = Rs 1. Organization plan: standard = Rs 5/min, premium = Rs 7/min.
  * Charged per started minute (1-60 s = 1 min). Calls under CREDITS_FREE_SECONDS are free.
  * Balance may go negative down to -overdraft (default Rs 20); at or below that, new calls are
    blocked (only when CREDITS_ENFORCE_BLOCKING is on). Calls already in progress always finish.
  * Top-ups by Razorpay (each payment credited exactly once) or by a Callwise platform admin.

All money is integer paise. Every balance change writes a credit_transactions row in the same
transaction, with the wallet row locked (SELECT ... FOR UPDATE), so concurrent call endings and
top-ups never lose updates.
"""

import asyncio
import hashlib
import hmac
import logging
import math
from datetime import datetime, timezone
from dataclasses import dataclass
from typing import Any, Dict, Optional
from uuid import UUID

import httpx
from sqlalchemy import func, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import settings
from app.db.models.credits import CreditPaymentOrder, CreditTransaction, CreditWallet

logger = logging.getLogger("edu_voice_backend.credits")

PLANS = ("standard", "premium")


class CreditsError(ValueError):
    pass


def rate_for_plan(plan: str) -> int:
    return settings.CREDITS_RATE_PREMIUM_PAISE if plan == "premium" else settings.CREDITS_RATE_STANDARD_PAISE


def billable_minutes(duration_seconds: Optional[int]) -> int:
    secs = int(duration_seconds or 0)
    if secs < max(1, settings.CREDITS_FREE_SECONDS):
        return 0
    return math.ceil(secs / 60)


def is_platform_admin(email: Optional[str]) -> bool:
    allowed = {e.strip().lower() for e in (settings.PLATFORM_ADMIN_EMAILS or "").split(",") if e.strip()}
    return bool(email) and email.strip().lower() in allowed


# ---------------------------------------------------------------------------- wallet

async def get_wallet(db: AsyncSession, organization_id: UUID, *, lock: bool = False) -> Optional[CreditWallet]:
    q = select(CreditWallet).where(CreditWallet.organization_id == organization_id)
    if lock:
        q = q.with_for_update()
    return (await db.execute(q)).scalar_one_or_none()


async def get_or_create_wallet(db: AsyncSession, organization_id: UUID, *, lock: bool = False) -> CreditWallet:
    wallet = await get_wallet(db, organization_id, lock=lock)
    if wallet:
        return wallet
    try:
        async with db.begin_nested():
            db.add(CreditWallet(
                organization_id=organization_id,
                balance_paise=0,
                plan="standard",
                overdraft_limit_paise=settings.CREDITS_DEFAULT_OVERDRAFT_PAISE,
                low_balance_paise=settings.CREDITS_DEFAULT_LOW_BALANCE_PAISE,
            ))
    except IntegrityError:
        pass  # created concurrently
    return await get_wallet(db, organization_id, lock=lock)


@dataclass
class WalletStatus:
    balance_paise: int
    plan: str
    rate_paise: int
    overdraft_limit_paise: int
    low_balance_paise: int
    is_low: bool
    is_negative: bool
    is_blocked: bool
    enforcement_enabled: bool
    minutes_left: int

    def as_dict(self) -> Dict[str, Any]:
        return {
            "balance_paise": self.balance_paise,
            "balance_rupees": round(self.balance_paise / 100, 2),
            "plan": self.plan,
            "rate_paise": self.rate_paise,
            "rate_rupees": self.rate_paise / 100,
            "overdraft_limit_rupees": self.overdraft_limit_paise / 100,
            "low_balance_rupees": self.low_balance_paise / 100,
            "is_low": self.is_low,
            "is_negative": self.is_negative,
            "is_blocked": self.is_blocked,
            "enforcement_enabled": self.enforcement_enabled,
            "minutes_left": self.minutes_left,
            "rates": {"standard_rupees": settings.CREDITS_RATE_STANDARD_PAISE / 100, "premium_rupees": settings.CREDITS_RATE_PREMIUM_PAISE / 100},
        }


def wallet_status(wallet: Optional[CreditWallet]) -> WalletStatus:
    balance = wallet.balance_paise if wallet else 0
    plan = wallet.plan if wallet else "standard"
    overdraft = wallet.overdraft_limit_paise if wallet else settings.CREDITS_DEFAULT_OVERDRAFT_PAISE
    low = wallet.low_balance_paise if wallet else settings.CREDITS_DEFAULT_LOW_BALANCE_PAISE
    rate = rate_for_plan(plan)
    blocked = balance <= -overdraft
    return WalletStatus(
        balance_paise=balance, plan=plan, rate_paise=rate, overdraft_limit_paise=overdraft, low_balance_paise=low,
        is_low=balance < low, is_negative=balance < 0, is_blocked=blocked,
        enforcement_enabled=settings.CREDITS_ENFORCE_BLOCKING,
        minutes_left=max(0, (balance + overdraft) // rate) if rate else 0,
    )


async def can_accept_call(db: AsyncSession, organization_id: UUID) -> bool:
    """False only when blocking is enforced and the balance is at or below -overdraft."""
    if not settings.CREDITS_ENFORCE_BLOCKING:
        return True
    return not wallet_status(await get_wallet(db, organization_id)).is_blocked


ALERT_ORDER = {None: 0, "low": 1, "negative": 2, "stopped": 3}


def alert_level(wallet: CreditWallet) -> Optional[str]:
    """Which warning the balance is at: stopped (at/below -overdraft) > negative (< 0) > low (< alert amount)."""
    b = int(wallet.balance_paise)
    if b <= -int(wallet.overdraft_limit_paise):
        return "stopped"
    if b < 0:
        return "negative"
    if b < int(wallet.low_balance_paise):
        return "low"
    return None


def _note_alert(db: AsyncSession, wallet: CreditWallet) -> None:
    """Queues one alert when the balance reaches a worse level than the last alert sent.
    Recharging back above the alert amount resets it, so the next drop alerts again."""
    level = alert_level(wallet)
    if level is None:
        wallet.alert_level_sent = None
        return
    if ALERT_ORDER[level] > ALERT_ORDER.get(wallet.alert_level_sent, 0):
        wallet.alert_level_sent = level
        wallet.last_alert_at = datetime.now(timezone.utc)
        db.info.setdefault("credit_alerts", []).append((wallet.organization_id, level))


def dispatch_pending_alerts(db: AsyncSession) -> None:
    """Call after commit: sends queued alerts in the background (never delays the request)."""
    pending = db.info.pop("credit_alerts", [])
    for org_id, level in pending:
        try:
            asyncio.get_running_loop().create_task(send_balance_alert(org_id, level))
        except RuntimeError:
            pass


async def _apply(db: AsyncSession, wallet: CreditWallet, amount_paise: int, **tx_fields) -> CreditTransaction:
    wallet.balance_paise = int(wallet.balance_paise) + int(amount_paise)
    _note_alert(db, wallet)
    tx = CreditTransaction(
        organization_id=wallet.organization_id,
        amount_paise=int(amount_paise),
        balance_after_paise=wallet.balance_paise,
        **tx_fields,
    )
    db.add(tx)
    await db.flush()
    return tx


# ---------------------------------------------------------------------------- calls

async def charge_call(db: AsyncSession, call) -> Optional[CreditTransaction]:
    """Charges (or tops up the charge for) one call. Idempotent: if the call was already charged for
    N minutes and its duration now says M > N, only M - N minutes are charged; repeats charge nothing.
    The caller commits."""
    if not getattr(call, "organization_id", None) or not getattr(call, "id", None):
        return None
    minutes = billable_minutes(getattr(call, "duration_seconds", None))
    if minutes <= 0:
        return None
    wallet = await get_or_create_wallet(db, call.organization_id, lock=True)
    already = (
        await db.execute(
            select(func.coalesce(func.sum(CreditTransaction.minutes), 0)).where(
                CreditTransaction.call_id == call.id, CreditTransaction.type == "call_charge"
            )
        )
    ).scalar() or 0
    extra = minutes - int(already)
    if extra <= 0:
        return None
    rate = rate_for_plan(wallet.plan)
    tx = await _apply(
        db, wallet, -extra * rate, type="call_charge", call_id=call.id, minutes=extra, rate_paise=rate,
        description=f"Call: {extra} min × ₹{rate / 100:g}" + (" (extra time)" if already else ""),
    )
    logger.info("credits: charged org=%s call=%s minutes=%s rate=%s balance=%s",
                call.organization_id, call.id, extra, rate, wallet.balance_paise)
    return tx


async def charge_call_safely(db: AsyncSession, call) -> None:
    """Call-lifecycle hook: billing must never break call persistence."""
    try:
        if await charge_call(db, call):
            await db.commit()
            dispatch_pending_alerts(db)
    except Exception:
        logger.exception("credits: failed to charge call %s", getattr(call, "id", None))
        try:
            await db.rollback()
        except Exception:
            pass


# ---------------------------------------------------------------------------- admin / top-ups

async def admin_adjust(db: AsyncSession, organization_id: UUID, amount_paise: int, reason: str, user_id: Optional[UUID]) -> CreditTransaction:
    if amount_paise == 0:
        raise CreditsError("Amount must not be zero.")
    wallet = await get_or_create_wallet(db, organization_id, lock=True)
    return await _apply(db, wallet, amount_paise, type="adjustment", description=reason[:300], created_by_user_id=user_id)


async def set_plan(db: AsyncSession, organization_id: UUID, plan: str) -> CreditWallet:
    if plan not in PLANS:
        raise CreditsError("Plan must be 'standard' or 'premium'.")
    wallet = await get_or_create_wallet(db, organization_id, lock=True)
    wallet.plan = plan
    return wallet


async def credit_paid_order(db: AsyncSession, order: CreditPaymentOrder, razorpay_payment_id: str) -> Optional[CreditTransaction]:
    """Adds the order amount to the wallet once per Razorpay payment. Returns None if already credited."""
    existing = (
        await db.execute(select(CreditTransaction).where(CreditTransaction.razorpay_payment_id == razorpay_payment_id))
    ).scalar_one_or_none()
    if existing or order.status == "paid":
        order.status = "paid"
        return None
    wallet = await get_or_create_wallet(db, order.organization_id, lock=True)
    order.status = "paid"
    order.razorpay_payment_id = razorpay_payment_id
    return await _apply(
        db, wallet, int(order.amount_paise), type="topup", payment_order_id=order.id,
        razorpay_payment_id=razorpay_payment_id, created_by_user_id=order.created_by_user_id,
        description=f"Online payment ₹{order.amount_paise / 100:,.0f}",
    )


# ---------------------------------------------------------------------------- Razorpay

class RazorpayError(RuntimeError):
    pass


def razorpay_configured() -> bool:
    return bool(settings.RAZORPAY_KEY_ID and settings.RAZORPAY_KEY_SECRET)


async def razorpay_create_order(amount_paise: int, receipt: str, notes: Dict[str, str], transport: Optional[httpx.AsyncBaseTransport] = None) -> Dict[str, Any]:
    if not razorpay_configured():
        raise RazorpayError("Online payments are not set up yet (Razorpay keys missing).")
    async with httpx.AsyncClient(timeout=20, transport=transport) as client:
        resp = await client.post(
            "https://api.razorpay.com/v1/orders",
            auth=(settings.RAZORPAY_KEY_ID, settings.RAZORPAY_KEY_SECRET),
            json={"amount": int(amount_paise), "currency": "INR", "receipt": receipt[:40], "notes": notes, "payment_capture": 1},
        )
    data = resp.json() if resp.content else {}
    if resp.status_code >= 400 or not data.get("id"):
        raise RazorpayError((data.get("error") or {}).get("description") or f"Razorpay error {resp.status_code}")
    return data


def verify_payment_signature(order_id: str, payment_id: str, signature: str) -> bool:
    if not settings.RAZORPAY_KEY_SECRET or not signature:
        return False
    expected = hmac.new(settings.RAZORPAY_KEY_SECRET.encode(), f"{order_id}|{payment_id}".encode(), hashlib.sha256).hexdigest()
    return hmac.compare_digest(expected, signature)


def verify_webhook_signature(body: bytes, signature: Optional[str]) -> bool:
    if not settings.RAZORPAY_WEBHOOK_SECRET or not signature:
        return False
    expected = hmac.new(settings.RAZORPAY_WEBHOOK_SECRET.encode(), body, hashlib.sha256).hexdigest()
    return hmac.compare_digest(expected, signature)


# ---------------------------------------------------------------------------- low-balance alerts

def _rupees(paise: int) -> str:
    r = paise / 100
    txt = f"{abs(r):,.0f}" if float(r).is_integer() else f"{abs(r):,.2f}"
    return ("−" if r < 0 else "") + "₹" + txt


ALERT_TEXT = {
    "low": ("Your Callwise balance is low",
            "Your call balance is low: {bal}. Please recharge to keep calls running."),
    "negative": ("Your Callwise balance is below zero",
                 "Your call balance is below zero: {bal}. Calls will stop at {stop}. Please recharge now."),
    "stopped": ("Calls are stopped: please recharge",
                "Calls are stopped because your balance reached {bal}. Recharge to start calls again."),
}


async def alert_recipients(db: AsyncSession, wallet: CreditWallet) -> Dict[str, Optional[str]]:
    """Where alerts go: the saved address, else the owner's profile, else the college's main contact."""
    from app.db.models.organization import Organization, OrganizationMember
    from app.db.models.profile import Profile

    org = await db.get(Organization, wallet.organization_id)
    owner = (
        await db.execute(
            select(Profile).join(OrganizationMember, OrganizationMember.user_id == Profile.id)
            .where(OrganizationMember.organization_id == wallet.organization_id, OrganizationMember.role.in_(["owner", "admin"]))
            .order_by(OrganizationMember.role.desc())  # 'owner' before 'admin'
            .limit(1)
        )
    ).scalar_one_or_none()
    return {
        "college": getattr(org, "name", "") or "your college",
        "email": wallet.alert_email or getattr(owner, "email", None) or getattr(org, "primary_contact_email", None),
        "whatsapp": wallet.alert_whatsapp or getattr(owner, "phone_number", None) or getattr(org, "primary_contact_phone", None),
    }


async def deliver_alert(db: AsyncSession, wallet: CreditWallet, level: str) -> Dict[str, Any]:
    """Sends the alert by email and WhatsApp (each only if switched on). Returns what happened."""
    from app.services import notify

    who = await alert_recipients(db, wallet)
    subject, body = ALERT_TEXT[level]
    text = body.format(bal=_rupees(int(wallet.balance_paise)), stop=_rupees(-int(wallet.overdraft_limit_paise)))
    result: Dict[str, Any] = {"level": level, "email": "off", "whatsapp": "off"}
    if wallet.alert_email_enabled:
        ok, detail = await notify.send_email(
            who["email"] or "", f"{subject} ({who['college']})",
            f"Hello,\n\n{text}\n\nRecharge here: {settings.BILLING_PAGE_URL}\n\n- Callwise",
        )
        result["email"] = "sent" if ok else detail
    if wallet.alert_whatsapp_enabled:
        ok, detail = await notify.send_whatsapp_template(who["whatsapp"] or "", [who["college"], _rupees(int(wallet.balance_paise)), text])
        result["whatsapp"] = "sent" if ok else detail
    logger.info("credits: alert org=%s level=%s result=%s", wallet.organization_id, level, result)
    return result


async def send_balance_alert(organization_id: UUID, level: str) -> None:
    """Background task with its own DB session."""
    try:
        from app.db.session import AsyncSessionLocal
        async with AsyncSessionLocal() as session:
            wallet = await get_wallet(session, organization_id)
            if wallet:
                await deliver_alert(session, wallet, level)
    except Exception:
        logger.exception("credits: alert failed for org %s", organization_id)
