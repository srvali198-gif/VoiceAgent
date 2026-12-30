"""
Edu-Voice-Ai — Internal Telephony Outbound Callback Endpoint
Consumes normalized events emitted by the Telephony Gateway with monotonic state transition guards,
Call record synchronization, retry scheduling, and UsageRecord metering.
"""

from decimal import Decimal
from fastapi import APIRouter, Depends, status
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.exceptions import AppException
from app.core.logging import logger
from app.db.models.call import Call
from app.db.models.campaign import Campaign, CampaignRecipient, OutboundAttempt, SuppressionRecord
from app.db.models.usage import UsageRecord
from app.db.session import get_db
from app.dependencies.auth import verify_internal_service_key
from app.schemas.campaign import GatewayEventCallback
from app.schemas.common import SuccessResponse

router = APIRouter(prefix="/internal/telephony", tags=["Internal Telephony / Voice Gateway"])

_OUTBOUND_STATUS_RANK = {
    "accepted": 1,
    "ringing": 2,
    "answered": 3,
    "completed": 4,
    "failed": 4,
    "no_answer": 4,
    "busy": 4,
    "cancelled": 4,
    "rejected": 4,
}


@router.post("/outbound-events", response_model=SuccessResponse[dict], dependencies=[Depends(verify_internal_service_key)])
async def ingest_gateway_event(
    event: GatewayEventCallback,
    db: AsyncSession = Depends(get_db),
):
    """
    Consumes normalized lifecycle callbacks from Telephony Gateway.
    Enforces monotonic state transitions, updates Call & CampaignRecipient state,
    applies retry rules, records opt-out suppressions, and meters voice usage.
    """
    logger.info(f"[OUTBOUND EVENT] Received event {event.event_type} for call {event.call_id} (attempt {event.attempt_id})")

    res = await db.execute(select(OutboundAttempt).where(OutboundAttempt.id == event.attempt_id))
    attempt = res.scalar_one_or_none()
    if not attempt:
        raise AppException(message=f"Attempt {event.attempt_id} not found.", status_code=status.HTTP_404_NOT_FOUND, error_code="ATTEMPT_NOT_FOUND")

    incoming_status = str(event.status.value if hasattr(event.status, "value") else event.status)
    current_rank = _OUTBOUND_STATUS_RANK.get(attempt.status, 0)
    incoming_rank = _OUTBOUND_STATUS_RANK.get(incoming_status, 0)

    # Monotonic guard: never regress a terminal attempt back to an earlier non-terminal status
    if current_rank >= 4 and incoming_rank < 4:
        return SuccessResponse(
            data={"event_id": str(event.event_id), "processed": False, "reason": "monotonic_guard_ignored_regression"},
            message="Out-of-order status regression ignored.",
        )

    attempt.status = incoming_status
    if event.provider_call_id:
        attempt.provider_call_id = event.provider_call_id
    if incoming_status == "answered" and not attempt.answered_at:
        attempt.answered_at = event.timestamp
    elif incoming_status in ["completed", "failed", "no_answer", "busy", "cancelled", "rejected"]:
        attempt.completed_at = event.timestamp
        if event.duration_ms:
            attempt.duration_seconds = int(event.duration_ms / 1000)
        if event.error_code:
            attempt.failure_reason = event.error_code

    # Synchronize corresponding Call record if present
    call_res = await db.execute(select(Call).where(Call.id == attempt.call_id))
    call_rec = call_res.scalar_one_or_none()
    if call_rec:
        if event.provider_call_id:
            call_rec.provider_call_id = event.provider_call_id
        if incoming_status == "ringing":
            call_rec.status = "ringing"
        elif incoming_status == "answered":
            call_rec.status = "in_progress"
            call_rec.answered_at = event.timestamp
        elif incoming_status in ["completed", "failed", "no_answer", "busy", "cancelled"]:
            call_rec.status = "canceled" if incoming_status == "cancelled" else incoming_status
            call_rec.ended_at = event.timestamp
            if attempt.duration_seconds:
                call_rec.duration_seconds = attempt.duration_seconds

    rec_res = await db.execute(select(CampaignRecipient).where(CampaignRecipient.id == attempt.recipient_id))
    rec = rec_res.scalar_one_or_none()

    camp_res = await db.execute(select(Campaign).where(Campaign.id == attempt.campaign_id))
    campaign = camp_res.scalar_one_or_none()

    if event.recipient_opt_out or event.event_type == "outbound.recipient.opt_out":
        if rec:
            rec.status = "opt_out"
            supp = SuppressionRecord(
                organization_id=rec.organization_id,
                phone_number=rec.phone_number,
                source="recipient_opt_out",
                reason=f"Opt-out recorded during call attempt {attempt.id}",
            )
            db.add(supp)
            if campaign:
                campaign.suppressed_recipients = (campaign.suppressed_recipients or 0) + 1
    elif rec:
        if incoming_status == "completed":
            rec.status = "completed"
            if campaign:
                campaign.completed_recipients = (campaign.completed_recipients or 0) + 1
            if attempt.duration_seconds and attempt.duration_seconds > 0:
                minutes_qty = Decimal(str(round(attempt.duration_seconds / 60.0, 4)))
                usage = UsageRecord(
                    organization_id=attempt.organization_id,
                    call_id=call_rec.id if call_rec else None,
                    metric_type="voice_minutes",
                    quantity=minutes_qty,
                    cost_cents=Decimal(str(round(float(minutes_qty) * 2.5, 4))),
                    metadata_={"direction": "outbound", "attempt_id": str(attempt.id)},
                )
                db.add(usage)
        elif incoming_status in ["no_answer", "busy"]:
            rec.retry_count = (rec.retry_count or 0) + 1
            if rec.retry_count < (rec.max_retries or 2):
                rec.status = "eligible"
            else:
                rec.status = "failed"
                if campaign:
                    campaign.failed_recipients = (campaign.failed_recipients or 0) + 1
        elif incoming_status in ["failed", "cancelled", "rejected"]:
            rec.retry_count = (rec.retry_count or 0) + 1
            rec.status = "failed"
            if campaign:
                campaign.failed_recipients = (campaign.failed_recipients or 0) + 1

    await db.commit()

    # Prepaid credits: charge completed outbound calls (idempotent per call).
    finished_call = locals().get("call_rec")
    if finished_call is not None and getattr(finished_call, "duration_seconds", None):
        from app.services.credits import charge_call_safely
        await charge_call_safely(db, finished_call)
    return SuccessResponse(data={"event_id": str(event.event_id), "processed": True}, message="Gateway event processed successfully.")
