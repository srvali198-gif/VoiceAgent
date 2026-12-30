"""
Outbound call lists: staff upload a CSV of people who gave their number; Maya calls each one
by name during calling hours.

Each person becomes a scheduled call in `callbacks` (reason 'lead_followup'), so the existing
callback worker handles dialing through Exotel, retries, calling hours, opt-outs and credits.

  GET  /organizations/{org}/outbound/status             is calling switched on, hours, limits
  POST /organizations/{org}/outbound/lists              upload a list (rows already parsed from CSV)
  GET  /organizations/{org}/outbound/lists              lists with progress
  GET  /organizations/{org}/outbound/lists/{id}         people in a list and their call status
  POST /organizations/{org}/outbound/lists/{id}/cancel  stop calls not yet made
"""

import logging
import re
from collections import Counter
from datetime import datetime, timezone
from typing import Any, Dict, List, Optional
from uuid import UUID

from fastapi import APIRouter, Depends
from pydantic import BaseModel, Field
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import settings
from app.core.exceptions import NotFoundException, ValidationException
from app.db.models.callback import Callback
from app.db.models.outbound import OutboundBatch
from app.db.session import get_db
from app.dependencies.auth import require_org_member_or_service_key
from app.dependencies.rbac import require_org_admin
from app.schemas.callback import CallbackCreate
from app.schemas.common import SuccessResponse
from app.services.callback_scheduler import LEAD_FOLLOWUP_REASON, CallbackSchedulerService

logger = logging.getLogger("edu_voice_backend.outbound")
router = APIRouter(tags=["Outbound Calls"])
PREFIX = "/organizations/{organization_id}/outbound"

# Simple words for the dashboard
STATUS_LABEL = {
    "scheduled": "Waiting",
    "processing": "Calling",
    "calling": "Calling",
    "completed": "Done",
    "failed": "Not reached",
    "exhausted": "Not reached",
    "callback_exhausted": "Not reached",
    "canceled": "Cancelled",
    "cancelled": "Cancelled",
}
SKIP_LABEL = {
    "DESTINATION_OPTED_OUT_OR_SUPPRESSED": "Asked not to be called",
    "ACTIVE_CALLBACK_ALREADY_SCHEDULED": "Already in a list",
    "CANNOT_CALLBACK_ORGANIZATION_OWN_DID": "This is your own number",
    "CANNOT_CALLBACK_SYSTEM_INBOUND_DID": "This is your own number",
    "MARKETING_CAMPAIGN_PROHIBITED": "Name not allowed",
    "INVALID_PHONE": "Wrong phone number",
    "MISSING_NAME": "Name missing",
    "DUPLICATE_IN_FILE": "Repeated in the file",
}


def _iso(dt):
    return dt.isoformat() if dt else None


def _last4(phone: str) -> str:
    d = re.sub(r"\D", "", phone or "")
    return d[-4:] if d else ""


def clean_phone(raw: str) -> Optional[str]:
    """Indian mobile numbers in any common format -> +91XXXXXXXXXX; other countries need a '+'."""
    raw = (raw or "").strip()
    digits = re.sub(r"\D", "", raw)
    if raw.startswith("+") and 10 <= len(digits) <= 15:
        return f"+{digits}"
    if len(digits) == 11 and digits.startswith("0"):
        digits = digits[1:]
    if len(digits) == 12 and digits.startswith("91"):
        digits = digits[2:]
    if len(digits) == 10 and digits[0] in "6789":
        return f"+91{digits}"
    return None


def clean_name(raw: str) -> str:
    name = re.sub(r"\s+", " ", str(raw or "")).strip()
    name = re.sub(r"[^\w .'\-ऀ-ॿఀ-౿]", "", name)  # letters incl. Hindi/Telugu
    return name[:60]


async def _default_agent_id(db: AsyncSession, organization_id: UUID) -> Optional[UUID]:
    """The agent that answers the organization's active number (Maya)."""
    from app.db.models.phone import PhoneAssignment

    row = (
        await db.execute(
            select(PhoneAssignment.agent_id).where(
                PhoneAssignment.organization_id == organization_id, PhoneAssignment.is_active.is_(True)
            ).limit(1)
        )
    ).first()
    return row[0] if row else None


@router.get(PREFIX + "/status")
async def outbound_status(organization_id: UUID, db: AsyncSession = Depends(get_db), auth=Depends(require_org_member_or_service_key)):
    svc = CallbackSchedulerService(db)
    cfg = await svc.get_or_create_settings(organization_id)
    await db.commit()
    return SuccessResponse(data={
        "calling_on": bool(settings.CALLBACK_ENABLED),
        "calling_hours": {"start": cfg.calling_hours_start, "end": cfg.calling_hours_end, "days": cfg.allowed_days, "timezone": cfg.timezone},
        "calls_at_once": settings.OUTBOUND_MAX_CONCURRENT_CALLS,
        "max_rows": settings.OUTBOUND_MAX_ROWS,
        "tries_per_person": cfg.max_attempts,
    })


class PersonRow(BaseModel):
    name: str = Field("", max_length=200)
    phone: str = Field("", max_length=40)


class ListCreate(BaseModel):
    name: str = Field(..., min_length=2, max_length=120)
    purpose: str = Field(..., min_length=5, max_length=500)
    people: List[PersonRow] = Field(..., min_length=1)
    consent_confirmed: bool
    start_at: Optional[datetime] = None
    tries_per_person: int = Field(2, ge=1, le=3)


@router.post(PREFIX + "/lists")
async def create_list(organization_id: UUID, body: ListCreate, db: AsyncSession = Depends(get_db), membership=Depends(require_org_admin)):
    if not body.consent_confirmed:
        raise ValidationException("Please confirm that everyone on this list agreed to be called.")
    if len(body.people) > settings.OUTBOUND_MAX_ROWS:
        raise ValidationException(f"A list can have at most {settings.OUTBOUND_MAX_ROWS} people.")
    start_at = body.start_at
    if start_at and start_at.tzinfo is None:
        start_at = start_at.replace(tzinfo=timezone.utc)

    batch = OutboundBatch(
        organization_id=organization_id, agent_id=await _default_agent_id(db, organization_id),
        name=body.name.strip(), purpose=body.purpose.strip(), status="active", total_rows=len(body.people),
        consent_confirmed=True, start_at=start_at, created_by_user_id=getattr(membership, "user_id", None),
    )
    db.add(batch)
    await db.flush()

    svc = CallbackSchedulerService(db)
    seen: set = set()
    skipped: List[Dict[str, Any]] = []
    scheduled = 0
    for i, person in enumerate(body.people, start=1):
        phone = clean_phone(person.phone)
        name = clean_name(person.name)
        reason = None
        if not phone:
            reason = "INVALID_PHONE"
        elif not name:
            reason = "MISSING_NAME"
        elif phone in seen:
            reason = "DUPLICATE_IN_FILE"
        if reason is None:
            seen.add(phone)
            cb, err = await svc.schedule_callback(
                organization_id,
                CallbackCreate(
                    destination_phone=phone,
                    callback_reason=LEAD_FOLLOWUP_REASON,
                    consent_source="lead_consent",
                    requested_time=start_at,
                    delay_minutes=0,
                    max_attempts=body.tries_per_person,
                    agent_id=batch.agent_id,
                    metadata={
                        "outbound_batch_id": str(batch.id),
                        "visitor_name": name,
                        "row": i,
                        "idempotency_key": f"outbound:{batch.id}:{phone}",
                    },
                ),
            )
            if cb:
                scheduled += 1
                continue
            reason = err or "NOT_SCHEDULED"
        skipped.append({"row": i, "name": name, "phone_last4": _last4(person.phone), "reason": SKIP_LABEL.get(reason, reason)})

    batch.scheduled_count = scheduled
    batch.skipped_count = len(skipped)
    batch.skipped_details = skipped[:500]
    await db.commit()
    logger.info("outbound list %s org=%s scheduled=%s skipped=%s", batch.id, organization_id, scheduled, len(skipped))
    return SuccessResponse(data=await _list_view(db, batch), message=f"{scheduled} people will be called.")


async def _batch_calls(db: AsyncSession, organization_id: UUID, batch_ids: List[str]) -> Dict[str, List[Callback]]:
    rows = (
        await db.execute(
            select(Callback).where(Callback.organization_id == organization_id, Callback.callback_reason == LEAD_FOLLOWUP_REASON)
            .order_by(Callback.scheduled_at.desc()).limit(20000)
        )
    ).scalars().all()
    out: Dict[str, List[Callback]] = {b: [] for b in batch_ids}
    for cb in rows:
        bid = str((cb.metadata_ or {}).get("outbound_batch_id") or "")
        if bid in out:
            out[bid].append(cb)
    return out


def _progress(calls: List[Callback]) -> Dict[str, int]:
    counts = Counter(STATUS_LABEL.get(c.status, c.status) for c in calls)
    return {"waiting": counts.get("Waiting", 0), "calling": counts.get("Calling", 0), "done": counts.get("Done", 0),
            "not_reached": counts.get("Not reached", 0), "cancelled": counts.get("Cancelled", 0)}


async def _list_view(db: AsyncSession, batch: OutboundBatch, calls: Optional[List[Callback]] = None) -> Dict[str, Any]:
    if calls is None:
        calls = (await _batch_calls(db, batch.organization_id, [str(batch.id)]))[str(batch.id)]
    return {
        "id": str(batch.id), "name": batch.name, "purpose": batch.purpose, "status": batch.status,
        "total_rows": batch.total_rows, "scheduled": batch.scheduled_count, "skipped": batch.skipped_count,
        "start_at": _iso(batch.start_at), "created_at": _iso(batch.created_at), "progress": _progress(calls),
    }


@router.get(PREFIX + "/lists")
async def list_lists(organization_id: UUID, db: AsyncSession = Depends(get_db), auth=Depends(require_org_member_or_service_key)):
    batches = (
        await db.execute(select(OutboundBatch).where(OutboundBatch.organization_id == organization_id)
                         .order_by(OutboundBatch.created_at.desc()).limit(50))
    ).scalars().all()
    calls = await _batch_calls(db, organization_id, [str(b.id) for b in batches])
    return SuccessResponse(data=[await _list_view(db, b, calls[str(b.id)]) for b in batches])


async def _get_batch(db: AsyncSession, organization_id: UUID, list_id: UUID) -> OutboundBatch:
    b = (await db.execute(select(OutboundBatch).where(OutboundBatch.id == list_id, OutboundBatch.organization_id == organization_id))).scalar_one_or_none()
    if not b:
        raise NotFoundException("List not found.")
    return b


@router.get(PREFIX + "/lists/{list_id}")
async def list_detail(organization_id: UUID, list_id: UUID, db: AsyncSession = Depends(get_db), auth=Depends(require_org_member_or_service_key)):
    b = await _get_batch(db, organization_id, list_id)
    calls = (await _batch_calls(db, organization_id, [str(b.id)]))[str(b.id)]
    people = sorted(
        ({
            "name": (c.metadata_ or {}).get("visitor_name"), "phone": c.destination_phone,
            "status": STATUS_LABEL.get(c.status, c.status), "tries": c.attempt_count, "max_tries": c.max_attempts,
            "next_try_at": _iso(c.next_attempt_at) if c.status == "scheduled" else None,
            "last_result": c.last_attempt_status, "row": (c.metadata_ or {}).get("row"),
        } for c in calls),
        key=lambda x: x["row"] or 0,
    )
    return SuccessResponse(data={**await _list_view(db, b, calls), "people": people, "skipped_people": b.skipped_details})


@router.post(PREFIX + "/lists/{list_id}/cancel")
async def cancel_list(organization_id: UUID, list_id: UUID, db: AsyncSession = Depends(get_db), membership=Depends(require_org_admin)):
    b = await _get_batch(db, organization_id, list_id)
    calls = (await _batch_calls(db, organization_id, [str(b.id)]))[str(b.id)]
    stopped = 0
    for c in calls:
        if c.status == "scheduled":
            c.status = "canceled"
            c.completed_at = datetime.now(timezone.utc)
            stopped += 1
    b.status = "cancelled"
    await db.commit()
    return SuccessResponse(data=await _list_view(db, b), message=f"Stopped {stopped} calls that had not started.")
