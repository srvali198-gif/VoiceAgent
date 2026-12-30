"""
Callwise — AI Callback Scheduler API Router
Endpoints for managing callback schedules, attempts, settings, and Exotel webhooks.
"""

from typing import Optional
from uuid import UUID
from fastapi import APIRouter, Depends, Form, HTTPException, Query, Request, status
from sqlalchemy import select, func
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import selectinload

from app.core.exceptions import AppException, NotFoundException
from app.core.logging import logger
from app.db.session import get_db
from app.db.models.callback import Callback, CallbackAttempt
from app.dependencies.auth import (
    require_org_member_or_service_key,
    require_org_staff_or_service_key,
)
from app.schemas.common import PaginatedMeta, PaginatedResponse, SuccessResponse
from app.schemas.callback import (
    CallbackCancelRequest,
    CallbackCreate,
    CallbackDetailResponse,
    CallbackResponse,
    CallbackSettingsResponse,
    CallbackSettingsUpdate,
    CallbackStatsResponse,
)
from app.services.callback_scheduler import CallbackSchedulerService

router = APIRouter(prefix="/organizations/{organization_id}", tags=["AI Callback Scheduler"])


@router.post("/calls/{call_id}/callbacks", response_model=SuccessResponse[CallbackResponse], status_code=status.HTTP_201_CREATED)
async def create_callback_for_call(
    organization_id: UUID,
    call_id: UUID,
    payload: CallbackCreate,
    db: AsyncSession = Depends(get_db),
    auth=Depends(require_org_member_or_service_key),
) -> SuccessResponse[CallbackResponse]:
    """Schedule a callback tied to an active or past call session."""
    service = CallbackSchedulerService(db)
    cb, err = await service.schedule_callback(
        organization_id=organization_id,
        payload=payload,
        call_id=call_id,
    )
    if err or not cb:
        raise AppException(
            message=f"Callback could not be scheduled: {err}",
            status_code=status.HTTP_400_BAD_REQUEST,
            error_code=err or "CALLBACK_SCHEDULE_FAILED",
        )
    await db.commit()
    await db.refresh(cb)
    return SuccessResponse(data=CallbackResponse.model_validate(cb), message="Callback scheduled successfully")


@router.post("/callbacks", response_model=SuccessResponse[CallbackResponse], status_code=status.HTTP_201_CREATED)
async def create_standalone_callback(
    organization_id: UUID,
    payload: CallbackCreate,
    db: AsyncSession = Depends(get_db),
    auth=Depends(require_org_member_or_service_key),
) -> SuccessResponse[CallbackResponse]:
    """Schedule a direct customer callback."""
    service = CallbackSchedulerService(db)
    cb, err = await service.schedule_callback(
        organization_id=organization_id,
        payload=payload,
        call_id=None,
    )
    if err or not cb:
        raise AppException(
            message=f"Callback could not be scheduled: {err}",
            status_code=status.HTTP_400_BAD_REQUEST,
            error_code=err or "CALLBACK_SCHEDULE_FAILED",
        )
    await db.commit()
    await db.refresh(cb)
    return SuccessResponse(data=CallbackResponse.model_validate(cb), message="Callback scheduled successfully")


@router.get("/callbacks", response_model=PaginatedResponse[CallbackResponse])
async def list_callbacks(
    organization_id: UUID,
    page: int = Query(1, ge=1),
    page_size: int = Query(20, ge=1, le=100),
    status_filter: Optional[str] = Query(None, alias="status"),
    reason_filter: Optional[str] = Query(None, alias="reason"),
    db: AsyncSession = Depends(get_db),
    auth=Depends(require_org_member_or_service_key),
) -> PaginatedResponse[CallbackResponse]:
    """List scheduled and historical callbacks for an organization."""
    stmt = select(Callback).where(Callback.organization_id == organization_id)
    count_stmt = select(func.count(Callback.id)).where(Callback.organization_id == organization_id)

    if status_filter and status_filter != "all":
        stmt = stmt.where(Callback.status == status_filter)
        count_stmt = count_stmt.where(Callback.status == status_filter)
    if reason_filter and reason_filter != "all":
        stmt = stmt.where(Callback.callback_reason == reason_filter)
        count_stmt = count_stmt.where(Callback.callback_reason == reason_filter)

    total_count = (await db.execute(count_stmt)).scalar_one()
    offset = (page - 1) * page_size
    stmt = stmt.order_by(Callback.next_attempt_at.asc(), Callback.created_at.desc()).offset(offset).limit(page_size)
    callbacks = (await db.execute(stmt)).scalars().all()

    return PaginatedResponse(
        data=[CallbackResponse.model_validate(c) for c in callbacks],
        meta=PaginatedMeta(
            total=total_count,
            page=page,
            page_size=page_size,
            total_pages=(total_count + page_size - 1) // page_size if page_size else 1,
        ),
    )


@router.get("/callbacks/{callback_id}", response_model=SuccessResponse[CallbackDetailResponse])
async def get_callback_detail(
    organization_id: UUID,
    callback_id: UUID,
    db: AsyncSession = Depends(get_db),
    auth=Depends(require_org_member_or_service_key),
) -> SuccessResponse[CallbackDetailResponse]:
    """Retrieve detailed callback job information and complete attempt timeline."""
    stmt = (
        select(Callback)
        .where(Callback.id == callback_id, Callback.organization_id == organization_id)
        .options(selectinload(Callback.attempts))
    )
    cb = (await db.execute(stmt)).scalar_one_or_none()
    if not cb:
        raise NotFoundException("Callback not found")

    return SuccessResponse(data=CallbackDetailResponse.model_validate(cb))


@router.post("/callbacks/{callback_id}/cancel", response_model=SuccessResponse[CallbackResponse])
async def cancel_callback(
    organization_id: UUID,
    callback_id: UUID,
    payload: CallbackCancelRequest,
    db: AsyncSession = Depends(get_db),
    auth=Depends(require_org_staff_or_service_key),
) -> SuccessResponse[CallbackResponse]:
    """Cancel a pending scheduled callback."""
    service = CallbackSchedulerService(db)
    cb = await service.cancel_callback(organization_id, callback_id, reason=payload.reason)
    if not cb:
        raise NotFoundException("Callback not found")

    await db.commit()
    await db.refresh(cb)
    return SuccessResponse(data=CallbackResponse.model_validate(cb), message="Callback canceled successfully")


@router.get("/callback-settings", response_model=SuccessResponse[CallbackSettingsResponse])
async def get_callback_settings(
    organization_id: UUID,
    db: AsyncSession = Depends(get_db),
    auth=Depends(require_org_member_or_service_key),
) -> SuccessResponse[CallbackSettingsResponse]:
    """Get organization-level callback configuration."""
    service = CallbackSchedulerService(db)
    cfg = await service.get_or_create_settings(organization_id)
    return SuccessResponse(data=CallbackSettingsResponse.model_validate(cfg))


@router.put("/callback-settings", response_model=SuccessResponse[CallbackSettingsResponse])
async def update_callback_settings(
    organization_id: UUID,
    payload: CallbackSettingsUpdate,
    db: AsyncSession = Depends(get_db),
    auth=Depends(require_org_staff_or_service_key),
) -> SuccessResponse[CallbackSettingsResponse]:
    """Update organization-level callback configuration."""
    service = CallbackSchedulerService(db)
    cfg = await service.update_settings(organization_id, payload)
    await db.commit()
    await db.refresh(cfg)
    return SuccessResponse(data=CallbackSettingsResponse.model_validate(cfg), message="Settings updated successfully")


@router.get("/callback-stats", response_model=SuccessResponse[CallbackStatsResponse])
async def get_callback_stats(
    organization_id: UUID,
    db: AsyncSession = Depends(get_db),
    auth=Depends(require_org_member_or_service_key),
) -> SuccessResponse[CallbackStatsResponse]:
    """Retrieve aggregated callback analytics."""
    service = CallbackSchedulerService(db)
    stats = await service.get_stats(organization_id)
    return SuccessResponse(data=stats)


@router.post("/callbacks/exotel-status-webhook")
async def exotel_callback_status_webhook(
    organization_id: UUID,
    request: Request,
    db: AsyncSession = Depends(get_db),
):
    """
    Idempotent Exotel webhook receiver for outbound callback events.
    Validates HMAC-SHA256 webhook signature or pre-shared token when provided.
    Supports both application/x-www-form-urlencoded (Exotel standard) and JSON payloads.
    """
    import hashlib
    import hmac as _hmac
    import json
    from urllib.parse import parse_qs
    from app.core.config import settings as app_settings

    raw_body = await request.body()
    sig_header = (
        request.headers.get("X-Exotel-Signature")
        or request.headers.get("X-Telephony-Signature")
        or request.headers.get("X-Signature")
    )
    token_param = request.query_params.get("token")
    secret = (app_settings.EXOTEL_WEBHOOK_SECRET or "").strip()
    internal_key = (app_settings.INTERNAL_SERVICE_KEY or "").strip()

    if sig_header:
        if not secret:
            raise HTTPException(
                status_code=status.HTTP_401_UNAUTHORIZED,
                detail="Webhook signature verification failed: secret not configured",
            )
        expected_sig = _hmac.new(secret.encode("utf-8"), raw_body, hashlib.sha256).hexdigest()
        clean_sig = sig_header.replace("sha256=", "").strip()
        if not _hmac.compare_digest(clean_sig, expected_sig):
            raise HTTPException(
                status_code=status.HTTP_401_UNAUTHORIZED,
                detail="Invalid webhook signature",
            )
    elif token_param:
        valid_tokens = [t for t in (secret, internal_key) if t and t != "placeholder_internal_service_key"]
        if not valid_tokens or not any(_hmac.compare_digest(token_param, t) for t in valid_tokens):
            raise HTTPException(
                status_code=status.HTTP_401_UNAUTHORIZED,
                detail="Invalid webhook token",
            )
    elif secret:
        # A webhook secret is configured, so status URLs carry ?token=...; an update with
        # neither a signature nor a token is forged.
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Webhook signature or token required",
        )
    else:
        logger.warning("Exotel status webhook accepted without authentication (EXOTEL_WEBHOOK_SECRET not set)")

    payload: dict = {}
    content_type = (request.headers.get("content-type") or "").lower()
    body_text = raw_body.decode("utf-8", errors="ignore").strip()

    if "application/json" in content_type or body_text.startswith("{"):
        try:
            payload = json.loads(body_text)
        except Exception:
            payload = {}

    if not payload and body_text:
        try:
            parsed_qs = parse_qs(body_text, keep_blank_values=True)
            payload = {k: v[0] for k, v in parsed_qs.items() if v}
        except Exception:
            payload = {}

    if not payload:
        try:
            form_data = await request.form()
            payload = dict(form_data)
        except Exception:
            payload = {}

    sid = (
        payload.get("CallSid")
        or payload.get("call_sid")
        or request.query_params.get("CallSid")
    )
    stat = (
        payload.get("Status")
        or payload.get("CallStatus")
        or payload.get("status")
        or "completed"
    )
    raw_dur = (
        payload.get("DialCallDuration")
        or payload.get("Duration")
        or payload.get("ConversationDuration")
        or 0
    )
    try:
        dur = int(raw_dur)
    except (ValueError, TypeError):
        dur = 0
    recording_url = payload.get("RecordingUrl") or payload.get("recording_url")

    if not sid:
        return {"status": "ignored", "reason": "no_call_sid"}

    service = CallbackSchedulerService(db)
    cb = await service.handle_provider_status_webhook(
        provider_call_sid=sid,
        status=stat,
        duration_seconds=dur,
        recording_url=recording_url,
    )
    await db.commit()
    return {"status": "success", "callback_id": str(cb.id) if cb else None}

