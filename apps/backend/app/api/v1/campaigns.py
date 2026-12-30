"""
Edu-Voice-Ai — Campaign & Suppression APIs (V2 Outbound Orchestration)
"""

from datetime import datetime, timezone
from typing import List, Optional
from uuid import UUID, uuid4

from fastapi import APIRouter, Depends, status
import httpx
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import settings
from app.core.exceptions import AppException, NotFoundException
from app.core.logging import logger
from app.db.models.call import Call
from app.db.models.campaign import Campaign, CampaignRecipient, OutboundAttempt, SuppressionRecord
from app.db.session import get_db
from app.dependencies.auth import require_org_member_or_service_key, require_org_staff_or_service_key
from app.schemas.campaign import (
    CampaignCreate,
    CampaignResponse,
    DryRunPreviewResponse,
    OutboundAttemptCommand,
    RecipientImportRequest,
    SuppressionCreate,
    SuppressionResponse,
)
from app.schemas.common import SuccessResponse
from app.services.campaign_eligibility import (
    check_campaign_readiness,
    check_recipient_eligibility,
    normalize_indian_phone,
)

router = APIRouter(prefix="/organizations/{organization_id}", tags=["Outbound Campaigns & Compliance"])


@router.get("/campaigns", response_model=SuccessResponse[List[CampaignResponse]])
async def list_campaigns(
    organization_id: UUID,
    db: AsyncSession = Depends(get_db),
    auth=Depends(require_org_member_or_service_key),
):
    """Lists all outbound campaigns for the organization."""
    res = await db.execute(
        select(Campaign)
        .where(Campaign.organization_id == organization_id)
        .order_by(Campaign.created_at.desc())
    )
    campaigns = res.scalars().all()
    return SuccessResponse(
        data=[CampaignResponse.model_validate(c) for c in campaigns],
        message="Campaigns retrieved successfully.",
    )


@router.get("/campaigns/{campaign_id}", response_model=SuccessResponse[CampaignResponse])
async def get_campaign(
    organization_id: UUID,
    campaign_id: UUID,
    db: AsyncSession = Depends(get_db),
    auth=Depends(require_org_member_or_service_key),
):
    """Retrieves a single outbound campaign by ID."""
    res = await db.execute(
        select(Campaign).where(
            Campaign.id == campaign_id,
            Campaign.organization_id == organization_id,
        )
    )
    campaign = res.scalar_one_or_none()
    if not campaign:
        raise NotFoundException("Campaign not found.")
    return SuccessResponse(
        data=CampaignResponse.model_validate(campaign),
        message="Campaign retrieved successfully.",
    )


@router.post("/campaigns", response_model=SuccessResponse[CampaignResponse], status_code=status.HTTP_201_CREATED)
async def create_campaign(
    organization_id: UUID,
    payload: CampaignCreate,
    db: AsyncSession = Depends(get_db),
    auth=Depends(require_org_staff_or_service_key),
):
    """Creates a new outbound calling campaign draft."""
    ready, reason = await check_campaign_readiness(db, organization_id, payload.agent_id, payload.caller_id)
    if not ready:
        raise AppException(
            message=f"Campaign creation rejected: {reason}",
            status_code=status.HTTP_400_BAD_REQUEST,
            error_code=reason,
        )

    created_by = getattr(auth, "user_id", None) if auth else None
    campaign = Campaign(
        organization_id=organization_id,
        agent_id=payload.agent_id,
        name=payload.name,
        description=payload.description,
        caller_id=payload.caller_id,
        max_concurrent_calls=payload.max_concurrent_calls,
        allowed_window_start=payload.allowed_window_start,
        allowed_window_end=payload.allowed_window_end,
        scheduled_start_at=payload.scheduled_start_at,
        created_by=created_by,
        status="draft",
    )
    db.add(campaign)
    await db.commit()
    await db.refresh(campaign)

    return SuccessResponse(data=CampaignResponse.model_validate(campaign), message="Campaign draft created successfully.")


@router.post("/campaigns/{campaign_id}/recipients", response_model=SuccessResponse[dict])
async def import_recipients(
    organization_id: UUID,
    campaign_id: UUID,
    payload: RecipientImportRequest,
    db: AsyncSession = Depends(get_db),
    auth=Depends(require_org_staff_or_service_key),
):
    """Imports target recipients into campaign."""
    res = await db.execute(select(Campaign).where(Campaign.id == campaign_id, Campaign.organization_id == organization_id))
    campaign = res.scalar_one_or_none()
    if not campaign:
        raise NotFoundException("Campaign not found.")
    if campaign.status not in ["draft", "validated"]:
        raise AppException("Recipients can only be added to draft or validated campaigns.", status_code=400, error_code="INVALID_STATUS")

    added_count = 0
    for item in payload.recipients:
        norm = normalize_indian_phone(item.phone_number)
        if not norm:
            continue
        rec = CampaignRecipient(
            campaign_id=campaign_id,
            organization_id=organization_id,
            phone_number=norm,
            contact_name=item.contact_name,
            variables=item.variables or {},
            consent_reference=item.consent_reference,
            status="pending",
        )
        db.add(rec)
        added_count += 1

    campaign.total_recipients += added_count
    await db.commit()
    return SuccessResponse(data={"added": added_count, "total": campaign.total_recipients}, message="Recipients imported successfully.")


@router.post("/campaigns/{campaign_id}/preview", response_model=SuccessResponse[DryRunPreviewResponse])
async def dry_run_preview(
    organization_id: UUID,
    campaign_id: UUID,
    db: AsyncSession = Depends(get_db),
    auth=Depends(require_org_staff_or_service_key),
):
    """Executes a dry-run eligibility preview check across imported recipients."""
    res = await db.execute(select(Campaign).where(Campaign.id == campaign_id, Campaign.organization_id == organization_id))
    campaign = res.scalar_one_or_none()
    if not campaign:
        raise NotFoundException("Campaign not found.")

    rec_res = await db.execute(select(CampaignRecipient).where(CampaignRecipient.campaign_id == campaign_id))
    recipients = rec_res.scalars().all()

    eligible_c, suppressed_c, invalid_c = 0, 0, 0
    for r in recipients:
        is_elig, reason = await check_recipient_eligibility(
            db, organization_id, r.phone_number, campaign.allowed_window_start, campaign.allowed_window_end,
            caller_id=campaign.caller_id, purpose=campaign.call_purpose, dlt_template_id=campaign.dlt_template_id,
        )
        if is_elig:
            eligible_c += 1
            r.status = "eligible"
        elif reason == "RECIPIENT_SUPPRESSED_OPT_OUT":
            suppressed_c += 1
            r.status = "suppressed"
        else:
            invalid_c += 1

    campaign.eligible_recipients = eligible_c
    campaign.suppressed_recipients = suppressed_c
    campaign.status = "validated"
    await db.commit()

    est_duration = (eligible_c * 2.0) / max(campaign.max_concurrent_calls, 1)
    preview = DryRunPreviewResponse(
        campaign_id=campaign_id,
        total_imported=len(recipients),
        eligible_count=eligible_c,
        suppressed_count=suppressed_c,
        invalid_format_count=invalid_c,
        duplicate_count=0,
        blocked_count=suppressed_c + invalid_c,
        estimated_duration_minutes=round(est_duration, 1),
        ready_for_approval=eligible_c > 0,
    )

    return SuccessResponse(data=preview, message="Dry-run preview analysis complete.")


@router.post("/campaigns/{campaign_id}/dispatch", response_model=SuccessResponse[dict])
async def dispatch_campaign(
    organization_id: UUID,
    campaign_id: UUID,
    db: AsyncSession = Depends(get_db),
    auth=Depends(require_org_staff_or_service_key),
):
    """Dispatches eligible recipients for an outbound campaign when outbound calling is enabled."""
    if not settings.is_outbound_calls_allowed:
        raise AppException(
            message="Outbound calling is disabled in the current environment or blocked by the global kill switch.",
            status_code=status.HTTP_403_FORBIDDEN,
            error_code="OUTBOUND_CALLS_DISABLED",
        )

    from app.services.credits import can_accept_call
    if not await can_accept_call(db, organization_id):
        raise AppException(
            message="Call credits are exhausted. Please recharge before starting outbound calls.",
            status_code=status.HTTP_402_PAYMENT_REQUIRED,
            error_code="CREDITS_EXHAUSTED",
        )

    res = await db.execute(select(Campaign).where(Campaign.id == campaign_id, Campaign.organization_id == organization_id))
    campaign = res.scalar_one_or_none()
    if not campaign:
        raise NotFoundException("Campaign not found.")

    rec_res = await db.execute(
        select(CampaignRecipient).where(
            CampaignRecipient.campaign_id == campaign_id,
            CampaignRecipient.organization_id == organization_id,
            CampaignRecipient.status.in_(["pending", "eligible"]),
        )
    )
    recipients = rec_res.scalars().all()

    dispatched_count = 0
    skipped_count = 0
    gateway_url = getattr(settings, "TELEPHONY_GATEWAY_URL", "http://localhost:8080").rstrip("/")

    for r in recipients:
        if r.retry_count > r.max_retries:
            r.status = "failed"
            skipped_count += 1
            continue

        # Enforce Exotel Trial account verified destination check
        if getattr(settings, "DEMO_EXOTEL_ACCOUNT_IN_TRIAL", True):
            norm_dest = r.phone_number.replace(" ", "").replace("-", "").strip()
            verified_nums = ["+916303896093", "916303896093", "6303896093"]
            extra_allowed = [n.strip().replace(" ", "").replace("-", "") for n in getattr(settings, "DEMO_TRIAL_ALLOWED_NUMBERS", "").split(",") if n.strip()]
            all_allowed = set(verified_nums + extra_allowed)
            if norm_dest not in all_allowed:
                r.status = "skipped"
                r.last_error = "Carrier Trial Restriction: Phone number is not in Exotel trial allowlist (+91 63038 96093). KYC completion required."
                skipped_count += 1
                continue

        is_elig, reason = await check_recipient_eligibility(
            db, organization_id, r.phone_number, campaign.allowed_window_start, campaign.allowed_window_end,
            caller_id=campaign.caller_id, purpose=campaign.call_purpose, dlt_template_id=campaign.dlt_template_id,
        )
        if not is_elig:
            if reason == "RECIPIENT_SUPPRESSED_OPT_OUT":
                r.status = "suppressed"
            skipped_count += 1
            continue

        attempt_num = r.retry_count + 1
        idem_key = f"{campaign.id}:{r.id}:{attempt_num}"
        existing_att = await db.execute(
            select(OutboundAttempt).where(OutboundAttempt.idempotency_key == idem_key)
        )
        if existing_att.scalar_one_or_none():
            skipped_count += 1
            continue

        call_uuid = uuid4()
        attempt_uuid = uuid4()
        call_rec = Call(
            id=call_uuid,
            organization_id=organization_id,
            agent_id=campaign.agent_id,
            caller_number=campaign.caller_id,
            receiver_number=r.phone_number,
            direction="outbound",
            status="initiated",
            started_at=datetime.now(timezone.utc),
            metadata_={
                "campaign_id": str(campaign.id),
                "recipient_id": str(r.id),
                "attempt_id": str(attempt_uuid),
            },
        )
        attempt_rec = OutboundAttempt(
            id=attempt_uuid,
            call_id=call_uuid,
            campaign_id=campaign.id,
            recipient_id=r.id,
            organization_id=organization_id,
            attempt_number=attempt_num,
            idempotency_key=idem_key,
            status="accepted",
        )
        db.add(call_rec)
        db.add(attempt_rec)
        r.status = "dispatched"
        r.last_attempt_at = datetime.now(timezone.utc)

        cmd = OutboundAttemptCommand(
            call_id=call_uuid,
            attempt_id=attempt_uuid,
            organization_id=organization_id,
            agent_id=campaign.agent_id,
            destination=r.phone_number,
            caller_id_ref=campaign.caller_id,
            voice_session={"variables": r.variables or {}, "contact_name": r.contact_name},
            idempotency_key=idem_key,
            callback_correlation_id=attempt_uuid,
        )
        try:
            async with httpx.AsyncClient(timeout=5.0) as client:
                gw_resp = await client.post(
                    f"{gateway_url}/api/v1/internal/telephony/outbound-attempts",
                    json=cmd.model_dump(mode="json"),
                    headers={"X-Internal-Service-Key": settings.INTERNAL_SERVICE_KEY},
                )
                if gw_resp.status_code == 200:
                    gw_data = gw_resp.json().get("data", {})
                    if gw_data.get("provider_call_id"):
                        attempt_rec.provider_call_id = gw_data["provider_call_id"]
                        call_rec.provider_call_id = gw_data["provider_call_id"]
        except Exception as exc:
            logger.warning(f"Gateway outbound dispatch HTTP notice: {exc}")

        dispatched_count += 1

    campaign.status = "running" if dispatched_count > 0 else campaign.status
    await db.commit()
    return SuccessResponse(
        data={
            "campaign_id": str(campaign.id),
            "dispatched": dispatched_count,
            "skipped": skipped_count,
            "status": campaign.status,
        },
        message="Campaign dispatch processed.",
    )


@router.get("/suppressions", response_model=SuccessResponse[List[SuppressionResponse]])
async def list_suppressions(
    organization_id: UUID,
    db: AsyncSession = Depends(get_db),
    auth=Depends(require_org_member_or_service_key),
):
    """Lists all suppressed/DNC phone numbers for the organization."""
    res = await db.execute(
        select(SuppressionRecord)
        .where(SuppressionRecord.organization_id == organization_id)
        .order_by(SuppressionRecord.created_at.desc())
    )
    records = res.scalars().all()
    return SuccessResponse(
        data=[SuppressionResponse.model_validate(r) for r in records],
        message="Suppressions retrieved successfully.",
    )


@router.post("/suppressions", response_model=SuccessResponse[SuppressionResponse], status_code=status.HTTP_201_CREATED)
async def add_suppression(
    organization_id: UUID,
    payload: SuppressionCreate,
    db: AsyncSession = Depends(get_db),
    auth=Depends(require_org_staff_or_service_key),
):
    """Adds a phone number to organization opt-out / suppression list."""
    norm = normalize_indian_phone(payload.phone_number)
    if not norm:
        raise AppException("Invalid phone number format.", status_code=422, error_code="INVALID_DID_FORMAT")

    supp = SuppressionRecord(
        organization_id=organization_id,
        phone_number=norm,
        source=payload.source,
        reason=payload.reason,
    )
    db.add(supp)
    await db.commit()
    await db.refresh(supp)
    return SuccessResponse(data=SuppressionResponse.model_validate(supp), message="Phone number added to suppression list.")
