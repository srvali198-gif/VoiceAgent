"""
Edu-Voice-Ai - Calls, Transcripts and Summaries API Router
"""

import re
from datetime import datetime, timezone
from typing import Any, Optional, Union
from uuid import UUID, uuid4

from fastapi import APIRouter, Body, Depends, Path, Query, Request, Response, status
import httpx
from sqlalchemy import and_, func, or_, select
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import selectinload

from app.core.config import settings
from app.core.exceptions import AppException, NotFoundException
from app.core.logging import logger
from app.db.models.agent import Agent, AgentConfig
from app.db.models.call import Call, CallSummary, CallTranscript
from app.db.models.credits import CreditTransaction
from app.db.models.lead import Lead
from app.db.session import get_db
from app.dependencies.auth import (
    require_org_member_or_service_key,
    require_org_staff_or_service_key,
)
from app.dependencies.rbac import require_org_member, require_org_staff
from app.dependencies.tenant import get_tenant_membership
from app.schemas.call import (
    CallAtomicIngestRequest,
    CallCreate,
    CallDetailResponse,
    CallLeadIngest,
    CallResponse,
    CallSummaryCreate,
    CallSummaryResponse,
    CallTranscriptCreate,
    CallTranscriptResponse,
    CallUpdate,
)
from app.schemas.common import PaginatedMeta, PaginatedResponse, SuccessResponse

router = APIRouter(prefix="/organizations/{organization_id}/calls", tags=["Calls & Transcripts"])


def get_call_lookup_stmt(organization_id: UUID, call_identifier: str):
    """
    Returns query matching call by either its internal UUID or external provider Call SID (Exotel).
    """
    try:
        call_uuid = UUID(call_identifier)
        return select(Call).where(
            Call.organization_id == organization_id,
            or_(Call.id == call_uuid, Call.provider_call_id == call_identifier),
        )
    except (ValueError, AttributeError):
        return select(Call).where(
            Call.organization_id == organization_id,
            Call.provider_call_id == call_identifier,
        )


async def _agent_names_and_credits(db: AsyncSession, organization_id: UUID, calls) -> tuple[dict, dict]:
    """Agent names and credits used for a page of calls, in two small queries.

    Credits are the call's charges net of refunds (positive paise = money spent). A call that
    was never charged (under the billable minimum, or billing failed) is left out.
    """
    agent_ids = {c.agent_id for c in calls if c.agent_id}
    call_ids = [c.id for c in calls]
    names: dict = {}
    credits: dict = {}
    # Extra detail only: never let it break the call list.
    try:
        if agent_ids:
            rows = await db.execute(
                select(Agent.id, Agent.name).where(Agent.organization_id == organization_id, Agent.id.in_(agent_ids))
            )
            names = {r[0]: r[1] for r in rows.all()}
        if call_ids:
            rows = await db.execute(
                select(
                    CreditTransaction.call_id,
                    func.sum(CreditTransaction.amount_paise),
                    func.sum(CreditTransaction.minutes).filter(CreditTransaction.type == "call_charge"),
                )
                .where(
                    CreditTransaction.organization_id == organization_id,
                    CreditTransaction.call_id.in_(call_ids),
                    CreditTransaction.type.in_(("call_charge", "refund")),
                )
                .group_by(CreditTransaction.call_id)
            )
            credits = {r[0]: (-int(r[1] or 0), int(r[2] or 0)) for r in rows.all()}
    except Exception as e:  # noqa: BLE001
        logger.warning(f"Call list: agent names / credits lookup failed: {type(e).__name__}")
        return {}, {}
    return names, credits


@router.get("", response_model=PaginatedResponse[CallResponse])
@router.get("/", response_model=PaginatedResponse[CallResponse], include_in_schema=False)
async def list_calls(
    organization_id: UUID,
    page: int = Query(1, ge=1),
    page_size: int | None = Query(None, ge=1, le=100),
    page_size_alias: int | None = Query(None, ge=1, le=100, alias="pageSize"),
    status_filter: str | None = Query(None, alias="status"),
    direction_filter: str | None = Query(None, alias="direction"),
    agent_id_filter: UUID | None = Query(None, alias="agent_id"),
    db: AsyncSession = Depends(get_db),
    auth=Depends(require_org_member_or_service_key),
) -> PaginatedResponse[CallResponse]:
    """List calls for the organization with pagination and filters."""
    effective_page_size = page_size_alias or page_size or 20
    stmt = select(Call).where(Call.organization_id == organization_id)
    count_stmt = select(func.count(Call.id)).where(Call.organization_id == organization_id)

    if status_filter:
        stmt = stmt.where(Call.status == status_filter)
        count_stmt = count_stmt.where(Call.status == status_filter)
    if direction_filter:
        stmt = stmt.where(Call.direction == direction_filter)
        count_stmt = count_stmt.where(Call.direction == direction_filter)
    if agent_id_filter:
        stmt = stmt.where(Call.agent_id == agent_id_filter)
        count_stmt = count_stmt.where(Call.agent_id == agent_id_filter)

    total_count_res = await db.execute(count_stmt)
    total_count = total_count_res.scalar_one()

    offset = (page - 1) * effective_page_size
    stmt = stmt.order_by(Call.created_at.desc()).offset(offset).limit(effective_page_size)
    result = await db.execute(stmt)
    calls = result.scalars().all()

    agent_names, credits = await _agent_names_and_credits(db, organization_id, calls)

    items = [
        CallResponse(
            id=c.id,
            organization_id=c.organization_id,
            agent_id=c.agent_id,
            phone_number_id=c.phone_number_id,
            provider_call_id=c.provider_call_id,
            caller_number=c.caller_number,
            receiver_number=c.receiver_number,
            direction=c.direction,
            status=c.status,
            started_at=c.started_at,
            answered_at=c.answered_at,
            ended_at=c.ended_at,
            duration_seconds=c.duration_seconds,
            recording_url=c.recording_url,
            transferred_to_human=c.transferred_to_human,
            transferred_to_phone=c.transferred_to_phone,
            handoff_reason=c.handoff_reason,
            handoff_at=c.handoff_at,
            disconnect_reason=c.disconnect_reason,
            language_detected=c.language_detected,
            created_at=c.created_at,
            updated_at=c.updated_at,
            outcome=(c.metadata_ or {}).get("outcome"),
            agent_name=agent_names.get(c.agent_id),
            credits_used_paise=credits.get(c.id, (None, None))[0],
            credit_minutes=credits.get(c.id, (None, None))[1],
        )
        for c in calls
    ]

    return PaginatedResponse(
        success=True,
        data=items,
        meta=PaginatedMeta(
            total=total_count,
            page=page,
            page_size=effective_page_size,
            total_pages=(total_count + effective_page_size - 1) // effective_page_size if effective_page_size else 1,
        ),
    )


@router.post("", response_model=SuccessResponse[CallResponse], status_code=status.HTTP_201_CREATED)
async def create_call(
    organization_id: UUID,
    payload: CallCreate,
    db: AsyncSession = Depends(get_db),
    auth=Depends(require_org_staff_or_service_key),
) -> SuccessResponse[CallResponse]:
    """Register/start a call session (supports UI staff and S2S Voice Engine/Gateway)."""
    caller_num = payload.caller_number or payload.customer_phone_number or payload.from_number or "unknown"
    receiver_num = payload.receiver_number or payload.to_number or "unknown"
    direction = (payload.direction or payload.call_direction or "inbound").strip().lower()
    call_status = payload.status or payload.call_status or "initiated"
    meta = payload.metadata or payload.session_metadata or {}

    # Unconditional Outbound Restriction for V1 (outbound calling deferred to Version 2, OUTBOUND_CALLING_DEFERRED),
    # EXCEPT for authorized single-customer scheduled callbacks tracked in callback_attempts:
    if payload.direction == "outbound" or direction == "outbound":
        is_authorized_callback = bool(meta.get("is_scheduled_callback"))
        if not is_authorized_callback and payload.provider_call_id:
            try:
                from app.db.models.callback import CallbackAttempt
                cb_att = (
                    await db.execute(
                        select(CallbackAttempt).where(
                            CallbackAttempt.organization_id == organization_id,
                            CallbackAttempt.provider_call_sid == payload.provider_call_id,
                        )
                    )
                ).scalar_one_or_none()
                if cb_att is not None:
                    is_authorized_callback = True
            except Exception:
                is_authorized_callback = False

        if not is_authorized_callback:
            if not settings.is_outbound_calls_allowed:
                raise AppException(
                    message="Outbound calling is currently disabled by application configuration or kill switch.",
                    status_code=status.HTTP_403_FORBIDDEN,
                    error_code="OUTBOUND_CALLS_DISABLED",
                )
            if getattr(settings, "DEMO_EXOTEL_ACCOUNT_IN_TRIAL", True):
                norm_dest = receiver_num.replace(" ", "").replace("-", "").strip()
                verified_nums = ["+916303896093", "916303896093", "6303896093"]
                extra_allowed = [n.strip().replace(" ", "").replace("-", "") for n in getattr(settings, "DEMO_TRIAL_ALLOWED_NUMBERS", "").split(",") if n.strip()]
                all_allowed = set(verified_nums + extra_allowed)
                if norm_dest not in all_allowed:
                    raise AppException(
                        message=f"Carrier Trial Restriction: Destination number '{receiver_num}' is not in the approved Exotel trial allowlist. Complete Exotel KYC to enable unrestricted public calling.",
                        status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
                        error_code="EXOTEL_TRIAL_DESTINATION_RESTRICTED",
                        details={"allowed_destinations": ["+91 63038 96093"], "kyc_status": "notstarted", "account_type": "Trial"},
                    )

    if payload.provider_call_id:
        existing = await db.execute(
            select(Call).where(
                Call.provider_call_id == payload.provider_call_id,
                Call.organization_id == organization_id,
            )
        )
        call = existing.scalar_one_or_none()
        if call:
            if payload.agent_id:
                call.agent_id = payload.agent_id
            if caller_num != "unknown":
                call.caller_number = caller_num
            if receiver_num != "unknown":
                call.receiver_number = receiver_num
            call.direction = direction
            if call_status != "initiated":
                call.status = call_status
            if payload.phone_number_id:
                call.phone_number_id = payload.phone_number_id
            if meta:
                call.metadata_ = meta
            await db.commit()
            await db.refresh(call)
            return SuccessResponse(
                success=True,
                data=CallResponse.model_validate(call),
                message="Call session updated successfully.",
            )

    now_dt = datetime.now(timezone.utc)
    call = Call(
        id=uuid4(),
        organization_id=organization_id,
        caller_number=caller_num,
        receiver_number=receiver_num,
        direction=direction,
        agent_id=payload.agent_id,
        phone_number_id=payload.phone_number_id,
        provider_call_id=payload.provider_call_id,
        metadata_=meta,
        status=call_status,
        created_at=now_dt,
        updated_at=now_dt,
    )
    db.add(call)
    await db.commit()
    await db.refresh(call)

    return SuccessResponse(
        success=True,
        data=CallResponse.model_validate(call),
        message="Call session created successfully.",
    )


async def _agent_label(db: AsyncSession, organization_id: UUID, agent_id) -> tuple[Optional[str], Optional[str]]:
    """(agents.name, spoken name from agent_voice.persona_name) for one call's agent."""
    if not agent_id:
        return None, None
    try:
        row = (
            await db.execute(
                select(Agent.name, AgentConfig.custom_settings)
                .outerjoin(AgentConfig, AgentConfig.agent_id == Agent.id)
                .where(Agent.organization_id == organization_id, Agent.id == agent_id)
            )
        ).first()
    except Exception as e:  # noqa: BLE001  (labels only: never break the call view)
        logger.warning(f"Call detail: agent label lookup failed: {type(e).__name__}")
        return None, None
    if not row:
        return None, None
    name, custom = row[0], row[1] if isinstance(row[1], dict) else {}
    voice = custom.get("agent_voice") if isinstance(custom.get("agent_voice"), dict) else {}
    spoken = voice.get("persona_name") or (str(voice.get("speaker")).title() if voice.get("speaker") else None)
    if not spoken and name:
        spoken = re.split(r"\s+[-\u2013|]\s+", name, maxsplit=1)[0].strip() or None
    return name, spoken


def format_call_detail_response(call: Call) -> CallDetailResponse:
    """Safely format CallDetailResponse avoiding SQLAlchemy metadata conflict."""
    transcripts_data = [
        CallTranscriptResponse(
            id=t.id,
            call_id=t.call_id,
            organization_id=t.organization_id,
            speaker=t.speaker,
            message=t.message,
            language=t.language,
            confidence=float(t.confidence) if t.confidence is not None else None,
            turn_index=t.turn_index,
            audio_timestamp_offset_ms=t.audio_timestamp_offset_ms,
            latency_ms=t.latency_ms,
            created_at=t.created_at,
        )
        for t in sorted(call.transcripts or [], key=lambda x: x.turn_index)
    ]

    summary_data = None
    if call.summary:
        s = call.summary
        summary_data = CallSummaryResponse(
            id=s.id,
            call_id=s.call_id,
            organization_id=s.organization_id,
            summary=s.summary,
            sentiment=s.sentiment,
            intent=s.intent,
            key_topics=s.key_topics or [],
            action_items=s.action_items or [],
            caller_satisfaction_score=s.caller_satisfaction_score,
            created_at=s.created_at,
        )

    return CallDetailResponse(
        id=call.id,
        organization_id=call.organization_id,
        agent_id=call.agent_id,
        phone_number_id=call.phone_number_id,
        provider_call_id=call.provider_call_id,
        caller_number=call.caller_number,
        receiver_number=call.receiver_number,
        direction=call.direction,
        status=call.status,
        started_at=call.started_at,
        answered_at=call.answered_at,
        ended_at=call.ended_at,
        duration_seconds=call.duration_seconds,
        recording_url=call.recording_url,
        transferred_to_human=call.transferred_to_human,
        transferred_to_phone=call.transferred_to_phone,
        handoff_reason=call.handoff_reason,
        handoff_at=call.handoff_at,
        disconnect_reason=call.disconnect_reason,
        language_detected=call.language_detected,
        created_at=call.created_at,
        updated_at=call.updated_at,
        metadata=dict(call.metadata_ or {}),
        transcripts=transcripts_data,
        summary=summary_data,
    )


@router.get("/{call_id}", response_model=SuccessResponse[CallDetailResponse])
@router.get("/{call_id}/", response_model=SuccessResponse[CallDetailResponse], include_in_schema=False)
async def get_call(
    organization_id: UUID,
    call_id: str = Path(..., description="Call UUID or Exotel Call SID"),
    db: AsyncSession = Depends(get_db),
    auth=Depends(require_org_member_or_service_key),
) -> SuccessResponse[CallDetailResponse]:
    """Get full call details with transcripts and post-call summary (supports UUID or provider CallSid)."""
    stmt = (
        get_call_lookup_stmt(organization_id, call_id)
        .options(
            selectinload(Call.transcripts),
            selectinload(Call.summary),
        )
    )
    result = await db.execute(stmt)
    call = result.scalar_one_or_none()
    if not call:
        raise NotFoundException(f"Call with ID/SID '{call_id}' not found.")

    # The dashboard shows the player only when the call has a recording URL, and the
    # post-call ingest never has one (Exotel publishes it after the call ends). Look it up
    # once here for finished calls; it is stored on the call, so later views are instant.
    if not call.recording_url and call.provider_call_id and (call.status or "").lower() in (
        "completed", "ended", "answered", "failed", "no_answer", "busy",
    ):
        if await _fill_recording_url_from_exotel(call, db):
            # The commit inside expired the loaded transcripts/summary; load them again.
            reloaded = (await db.execute(stmt.execution_options(populate_existing=True))).scalar_one_or_none()
            call = reloaded if isinstance(reloaded, Call) else call

    detail = format_call_detail_response(call)
    detail.agent_name, detail.agent_spoken_name = await _agent_label(db, organization_id, call.agent_id)
    return SuccessResponse(success=True, data=detail, message="Call details retrieved successfully.")


async def _fill_recording_url_from_exotel(call: Call, db: AsyncSession) -> Optional[str]:
    """Look up the Exotel recording for a finished call that has none stored yet.

    Exotel publishes RecordingUrl on the call record a little after the call ends, so the
    post-call ingest usually has no URL. The first time the recording is requested we ask
    Exotel's Calls API (account credentials stay on the backend) and store the URL on the call.
    """
    if call.recording_url or not call.provider_call_id:
        return call.recording_url
    # Standard and Premium plans use separate Exotel accounts; a call lives on one of them.
    rec = None
    base = (settings.EXOTEL_BASE_URL or "https://api.exotel.com").rstrip("/")
    for account_sid in dict.fromkeys(
        (s or "").strip() for s in (settings.EXOTEL_ACCOUNT_SID, settings.EXOTEL_PREMIUM_ACCOUNT_SID)
    ):
        creds = settings.get_exotel_auth(account_sid) if account_sid else None
        if not creds:
            continue
        url = f"{base}/v1/Accounts/{account_sid}/Calls/{call.provider_call_id}.json"
        try:
            async with httpx.AsyncClient(timeout=10.0) as client:
                resp = await client.get(url, auth=httpx.BasicAuth(creds[0], creds[1]))
            if resp.status_code == 404:
                continue
            if resp.status_code != 200:
                logger.warning(f"Exotel call lookup for recording failed: HTTP {resp.status_code}")
                continue
            data = resp.json()
            rec = ((data.get("Call") or data) if isinstance(data, dict) else {}).get("RecordingUrl")
            break
        except Exception as e:  # noqa: BLE001
            logger.warning(f"Exotel call lookup for recording failed: {type(e).__name__}")
            continue
    if rec and isinstance(rec, str) and rec.startswith("https://"):
        call.recording_url = rec
        await db.commit()
        await db.refresh(call)
        return rec
    return None


async def _ensure_recording_allowed(db: AsyncSession, call: Call) -> None:
    """Refuse playback when the caller objected to the recording or asked for erasure (migration 00018).

    Before 00018 is applied the check function does not exist; playback is then allowed
    and a warning logged, so deploying this code first does not break the Calls page.
    """
    from sqlalchemy import text

    try:
        async with db.begin_nested():
            allowed = (await db.execute(
                text("SELECT public.compliance_recording_allowed(CAST(:cid AS uuid))"), {"cid": str(call.id)}
            )).scalar()
    except Exception as e:
        logger.warning(f"Recording consent check unavailable ({type(e).__name__}); is migration 00018 applied?")
        return
    if allowed is False:
        raise AppException(
            message="This recording is not available: the caller declined recording or asked for their data to be deleted.",
            status_code=status.HTTP_403_FORBIDDEN,
            error_code="RECORDING_CONSENT_WITHDRAWN",
        )


@router.get("/{call_id}/recording")
@router.get("/{call_id}/recording/", include_in_schema=False)
async def get_call_recording(
    organization_id: UUID,
    call_id: str = Path(..., description="Call UUID or Exotel Call SID"),
    recording_type: str | None = Query("voicebot", description="Target recording: 'voicebot' or 'handoff'"),
    db: AsyncSession = Depends(get_db),
    auth=Depends(require_org_member_or_service_key),
) -> SuccessResponse[dict[str, Any]]:
    """Retrieve recording metadata and stream accessibility for a call."""
    stmt = get_call_lookup_stmt(organization_id, call_id)
    result = await db.execute(stmt)
    call = result.scalar_one_or_none()
    if not call:
        raise NotFoundException(f"Call with ID/SID '{call_id}' not found.")
    await _ensure_recording_allowed(db, call)

    call_meta = call.metadata_ or {}
    target_recording_url: str | None = None
    if recording_type == "handoff":
        target_recording_url = call_meta.get("handoff_recording_url") or call_meta.get("agent_recording_url")
        if not target_recording_url:
            raise AppException(
                message=f"Handoff recording is not available for call '{call_id}'.",
                status_code=status.HTTP_404_NOT_FOUND,
                error_code="RECORDING_NOT_FOUND",
            )
    else:
        # Default to voicebot recording leg
        target_recording_url = (
            call_meta.get("bot_recording_url")
            or call_meta.get("voicebot_recording_url")
            or call.recording_url
            or await _fill_recording_url_from_exotel(call, db)
        )
        if not target_recording_url:
            raise AppException(
                message=f"Recording is not available for call '{call_id}'.",
                status_code=status.HTTP_404_NOT_FOUND,
                error_code="RECORDING_NOT_FOUND",
            )

    return SuccessResponse(
        success=True,
        data={
            "call_id": str(call.id),
            "recording_url": target_recording_url,
            "stream_url": f"/api/v1/organizations/{organization_id}/calls/{call.id}/recording/stream{f'?recording_type={recording_type}' if recording_type != 'voicebot' else ''}",
            "status": "available",
            "duration_seconds": call.duration_seconds,
            "recording_type": recording_type,
            "has_handoff_recording": bool(call_meta.get("handoff_recording_url")),
        },
        message="Recording metadata retrieved successfully.",
    )


@router.get("/{call_id}/recording/stream")
@router.get("/{call_id}/recording/stream/", include_in_schema=False)
async def stream_call_recording(
    organization_id: UUID,
    call_id: str = Path(..., description="Call UUID or Exotel Call SID"),
    recording_type: str | None = Query("voicebot", description="Target recording: 'voicebot' or 'handoff'"),
    request: Request = None,  # type: ignore[assignment]
    db: AsyncSession = Depends(get_db),
    auth=Depends(require_org_member_or_service_key),
):
    """Stream authorized call recording audio with Range request support."""
    stmt = get_call_lookup_stmt(organization_id, call_id)
    result = await db.execute(stmt)
    call = result.scalar_one_or_none()
    if not call:
        raise NotFoundException(f"Call with ID/SID '{call_id}' not found.")
    await _ensure_recording_allowed(db, call)

    call_meta = call.metadata_ or {}
    target_recording_url: str | None = None
    if recording_type == "handoff":
        target_recording_url = call_meta.get("handoff_recording_url") or call_meta.get("agent_recording_url")
        if not target_recording_url:
            raise AppException(
                message="Handoff recording not found or human transfer did not record audio for this call.",
                status_code=status.HTTP_404_NOT_FOUND,
                error_code="RECORDING_NOT_FOUND",
            )
    else:
        # Default to voicebot recording leg
        target_recording_url = (
            call_meta.get("bot_recording_url")
            or call_meta.get("voicebot_recording_url")
            or call.recording_url
            or await _fill_recording_url_from_exotel(call, db)
        )
        if not target_recording_url:
            raise AppException(
                message="Recording not found or not yet processed for this call.",
                status_code=status.HTTP_404_NOT_FOUND,
                error_code="RECORDING_NOT_FOUND",
            )

    try:
        carrier_auth = None
        account_sid = None
        carrier_creds = None
        if "recordings.exotel.com" in target_recording_url:
            m = re.search(r"exotelrecordings/([^/]+)/", target_recording_url)
            account_sid = m.group(1) if m else None
            carrier_creds = settings.get_exotel_auth(account_sid)
            if carrier_creds:
                carrier_auth = httpx.BasicAuth(carrier_creds[0], carrier_creds[1])

        client = httpx.AsyncClient(timeout=15.0, follow_redirects=True)
        req_headers = {}
        if request and "range" in request.headers:
            req_headers["Range"] = request.headers["range"]

        upstream_resp = await client.get(target_recording_url, auth=carrier_auth, headers=req_headers)
        if upstream_resp.status_code == 401:
            await client.aclose()
            if not carrier_creds:
                raise AppException(
                    message=f"Telephony credentials for account '{account_sid}' not configured on backend.",
                    status_code=status.HTTP_502_BAD_GATEWAY,
                    error_code="RECORDING_AUTH_NOT_CONFIGURED",
                )
            raise AppException(
                message=f"Telephony recording access unauthorized: credentials for account '{account_sid}' rejected.",
                status_code=status.HTTP_502_BAD_GATEWAY,
                error_code="RECORDING_AUTH_FAILED",
            )
        if upstream_resp.status_code in (403, 410):
            await client.aclose()
            raise AppException(
                message="Recording URL has expired or access was revoked by telephony carrier.",
                status_code=status.HTTP_410_GONE,
                error_code="RECORDING_EXPIRED",
            )
        if upstream_resp.status_code == 404:
            await client.aclose()
            raise AppException(
                message="Recording file not found on telephony storage provider.",
                status_code=status.HTTP_404_NOT_FOUND,
                error_code="RECORDING_NOT_FOUND",
            )
        if upstream_resp.status_code == 416:
            await client.aclose()
            raise AppException(
                message="Requested byte range not satisfiable by telephony carrier.",
                status_code=status.HTTP_416_REQUESTED_RANGE_NOT_SATISFIABLE,
                error_code="RANGE_NOT_SATISFIABLE",
            )
        if upstream_resp.status_code >= 400:
            await client.aclose()
            raise AppException(
                message=f"Telephony carrier failed to deliver recording audio (status {upstream_resp.status_code}).",
                status_code=status.HTTP_502_BAD_GATEWAY,
                error_code="RECORDING_PLAYBACK_FAILED",
            )

        content_type = upstream_resp.headers.get("content-type", "audio/mpeg")
        resp_headers = {
            "Accept-Ranges": "bytes",
            "Content-Length": str(len(upstream_resp.content)),
            "Cache-Control": "private, max-age=3600",
        }
        if "content-range" in upstream_resp.headers:
            resp_headers["Content-Range"] = upstream_resp.headers["content-range"]

        status_code = upstream_resp.status_code if upstream_resp.status_code in (200, 206) else 200
        await client.aclose()
        return Response(
            content=upstream_resp.content,
            status_code=status_code,
            media_type=content_type,
            headers=resp_headers,
        )
    except AppException:
        raise
    except Exception as exc:
        logger.error(f"Recording streaming error for call {call_id}: {exc}")
        raise AppException(
            message=f"Failed to stream recording: {exc}",
            status_code=status.HTTP_502_BAD_GATEWAY,
            error_code="RECORDING_PLAYBACK_FAILED",
        )


@router.patch("/{call_id}", response_model=SuccessResponse[CallResponse])
async def update_call(
    organization_id: UUID,
    call_id: str = Path(..., description="Call UUID or Exotel Call SID"),
    payload: CallUpdate | None = None,
    db: AsyncSession = Depends(get_db),
    auth=Depends(require_org_staff_or_service_key),
) -> SuccessResponse[CallResponse]:
    """Update call session status, metrics, duration, recording URL, or handoff info."""
    stmt = get_call_lookup_stmt(organization_id, call_id)
    result = await db.execute(stmt)
    call = result.scalar_one_or_none()
    if not call:
        call = Call(
            organization_id=organization_id,
            provider_call_id=str(call_id),
            caller_number="unknown",
            receiver_number="unknown",
            direction="inbound",
            status=payload.status if payload and payload.status else "completed",
        )
        db.add(call)
        await db.flush()

    if payload:
        update_dict = payload.model_dump(exclude_unset=True)
        if "metadata" in update_dict:
            call.metadata_ = update_dict.pop("metadata")

        for key, value in update_dict.items():
            setattr(call, key, value)

    await db.commit()
    await db.refresh(call)

    return SuccessResponse(
        success=True,
        data=CallResponse.model_validate(call),
        message="Call updated successfully.",
    )


@router.post("/{call_id}/transcripts", response_model=SuccessResponse[Any], status_code=status.HTTP_201_CREATED)
async def add_call_transcript(
    organization_id: UUID,
    call_id: str = Path(..., description="Call UUID or Exotel Call SID"),
    payload: Any = Body(...),
    db: AsyncSession = Depends(get_db),
    auth=Depends(require_org_staff_or_service_key),
) -> SuccessResponse[Any]:
    """Append single or batch turn-by-turn speech transcript(s) to a call session."""
    stmt = get_call_lookup_stmt(organization_id, call_id)
    result = await db.execute(stmt)
    call = result.scalar_one_or_none()
    if not call:
        call = Call(
            organization_id=organization_id,
            provider_call_id=str(call_id),
            caller_number="unknown",
            receiver_number="unknown",
            direction="inbound",
            status="in_progress",
        )
        db.add(call)
        await db.flush()

    if isinstance(payload, list):
        items = payload
    else:
        items = [payload]

    # Deduplicate against existing turns for idempotency
    existing_turns_res = await db.execute(
        select(CallTranscript.turn_index, CallTranscript.speaker).where(CallTranscript.call_id == call.id)
    )
    existing_turns = set(existing_turns_res.all())

    created_transcripts = []
    for item in items:
        if hasattr(item, "model_dump"):
            d = item.model_dump()
        elif isinstance(item, dict):
            d = item
        else:
            d = {}

        spk = d.get("speaker", "caller")
        if spk in ["customer", "user"]:
            spk = "caller"
        elif spk in ["assistant", "bot"]:
            spk = "agent"
        msg = d.get("message") or d.get("content") or d.get("text") or ""
        turn = d.get("turn_index") if d.get("turn_index") is not None else d.get("turn_order", 0)

        if (turn, spk) in existing_turns:
            continue

        transcript = CallTranscript(
            organization_id=organization_id,
            call_id=call.id,
            speaker=spk,
            message=msg,
            language=d.get("language", "en-IN"),
            confidence=d.get("confidence"),
            turn_index=turn,
            audio_timestamp_offset_ms=d.get("audio_timestamp_offset_ms"),
            latency_ms=d.get("latency_ms"),
        )
        db.add(transcript)
        existing_turns.add((turn, spk))
        created_transcripts.append(transcript)

    await db.commit()
    for t in created_transcripts:
        await db.refresh(t)

    # If all items were duplicates, return all existing transcripts for this call
    if not created_transcripts:
        all_trans_res = await db.execute(
            select(CallTranscript).where(CallTranscript.call_id == call.id).order_by(CallTranscript.turn_index.asc())
        )
        created_transcripts = list(all_trans_res.scalars().all())

    result_data = [CallTranscriptResponse.model_validate(t) for t in created_transcripts]
    return SuccessResponse(
        success=True,
        data=result_data if isinstance(payload, list) else result_data[0],
        message="Transcript turn(s) added successfully.",
    )


@router.post("/{call_id}/summary", response_model=SuccessResponse[CallSummaryResponse], status_code=status.HTTP_201_CREATED)
async def create_call_summary(
    organization_id: UUID,
    call_id: str = Path(..., description="Call UUID or Exotel Call SID"),
    payload: CallSummaryCreate = Body(...),
    db: AsyncSession = Depends(get_db),
    auth=Depends(require_org_staff_or_service_key),
) -> SuccessResponse[CallSummaryResponse]:
    """Save post-call AI analysis summary for a call session."""
    stmt = get_call_lookup_stmt(organization_id, call_id)
    result = await db.execute(stmt)
    call = result.scalar_one_or_none()
    if not call:
        call = Call(
            organization_id=organization_id,
            provider_call_id=str(call_id),
            caller_number="unknown",
            receiver_number="unknown",
            direction="inbound",
            status="completed",
        )
        db.add(call)
        await db.flush()

    summary_res = await db.execute(
        select(CallSummary).where(CallSummary.call_id == call.id, CallSummary.organization_id == organization_id)
    )
    summary = summary_res.scalar_one_or_none()

    resolved_summary = payload.summary or payload.summary_text or "Call completed."

    if summary:
        summary.summary = resolved_summary
        summary.sentiment = payload.sentiment
        summary.intent = payload.intent
        summary.key_topics = payload.key_topics
        summary.action_items = payload.action_items
        summary.caller_satisfaction_score = payload.caller_satisfaction_score
    else:
        summary = CallSummary(
            organization_id=organization_id,
            call_id=call.id,
            summary=resolved_summary,
            sentiment=payload.sentiment,
            intent=payload.intent,
            key_topics=payload.key_topics,
            action_items=payload.action_items,
            caller_satisfaction_score=payload.caller_satisfaction_score,
        )
        db.add(summary)

    await db.commit()
    await db.refresh(summary)

    return SuccessResponse(
        success=True,
        data=CallSummaryResponse.model_validate(summary),
        message="Call summary saved successfully.",
    )


@router.post("/ingest", response_model=SuccessResponse[CallDetailResponse], status_code=status.HTTP_201_CREATED)
@router.post("/ingest/", response_model=SuccessResponse[CallDetailResponse], include_in_schema=False)
async def ingest_call_atomic(
    organization_id: UUID,
    payload: CallAtomicIngestRequest,
    db: AsyncSession = Depends(get_db),
    auth=Depends(require_org_staff_or_service_key),
) -> SuccessResponse[CallDetailResponse]:
    """
    Atomic Post-Call Ingestion Endpoint:
    Persists call metadata, turn transcripts, AI summary, and extracted lead data
    in a single atomic database transaction. Idempotent on call_sid.
    """
    caller_num = payload.caller_number or payload.customer_phone_number or payload.from_number or "unknown"
    receiver_num = payload.receiver_number or payload.to_number or "unknown"

    # Normalize status for database constraint safety
    # Constraint calls_status_check permits: ('initiated', 'ringing', 'in_progress', 'completed', 'busy', 'no_answer', 'failed', 'canceled')
    # If Gateway/caller sends 'transferred', normalize to 'completed' and record transferred_to_human=True
    incoming_status = payload.status
    is_transferred = (incoming_status == "transferred") or (payload.transferred_to_human is True)
    normalized_status = "completed" if incoming_status == "transferred" else incoming_status

    # 1. Lookup or create Call session (Idempotent on provider_call_id / call_sid)
    call_lookup = get_call_lookup_stmt(organization_id, payload.call_sid)
    result = await db.execute(call_lookup.options(selectinload(Call.transcripts), selectinload(Call.summary)))
    call = result.scalar_one_or_none()

    if call:
        if payload.agent_id:
            call.agent_id = payload.agent_id
        if caller_num != "unknown":
            call.caller_number = caller_num
        if receiver_num != "unknown":
            call.receiver_number = receiver_num
        call.direction = payload.direction
        call.status = normalized_status
        if payload.duration_seconds is not None:
            call.duration_seconds = max(call.duration_seconds or 0, payload.duration_seconds)
        if payload.recording_url:
            call.recording_url = payload.recording_url
        if payload.started_at:
            call.started_at = payload.started_at
        if payload.answered_at:
            call.answered_at = payload.answered_at
        if payload.ended_at:
            call.ended_at = payload.ended_at
        if is_transferred or payload.transferred_to_human is not None:
            call.transferred_to_human = is_transferred
        if payload.transferred_to_phone:
            call.transferred_to_phone = payload.transferred_to_phone
        if payload.handoff_reason:
            call.handoff_reason = payload.handoff_reason
        if payload.disconnect_reason:
            call.disconnect_reason = payload.disconnect_reason
        if payload.language_detected:
            call.language_detected = payload.language_detected
        if payload.metadata:
            meta = dict(call.metadata_ or {})
            meta.update(payload.metadata)
            call.metadata_ = meta
    else:
        call = Call(
            organization_id=organization_id,
            provider_call_id=payload.call_sid,
            caller_number=caller_num,
            receiver_number=receiver_num,
            direction=payload.direction,
            status=normalized_status,
            agent_id=payload.agent_id,
            started_at=payload.started_at,
            answered_at=payload.answered_at,
            ended_at=payload.ended_at,
            duration_seconds=payload.duration_seconds or 0,
            recording_url=payload.recording_url,
            transferred_to_human=is_transferred,
            transferred_to_phone=payload.transferred_to_phone,
            handoff_reason=payload.handoff_reason,
            disconnect_reason=payload.disconnect_reason,
            language_detected=payload.language_detected,
            metadata_=payload.metadata or {},
        )
        db.add(call)
        await db.flush()

    # 2. Append turn-by-turn Transcripts
    if payload.transcripts:
        existing_turns_res = await db.execute(
            select(CallTranscript.turn_index).where(CallTranscript.call_id == call.id)
        )
        existing_turn_indices = set(existing_turns_res.scalars().all())

        for item in payload.transcripts:
            raw_spk = str(item.speaker or "caller").lower()
            if raw_spk in ["customer", "user", "caller", "student"]:
                spk = "caller"
            elif raw_spk in ["counselor", "counsellor", "human", "staff"]:
                spk = "counselor"
            elif raw_spk in ["agent", "assistant", "bot", "ai", "maya", "system"]:
                spk = "agent"
            else:
                spk = "agent"

            msg = item.message or item.content or item.text or ""
            turn = item.turn_index if item.turn_index is not None else (item.turn_order or 0)

            if turn not in existing_turn_indices:
                transcript = CallTranscript(
                    organization_id=organization_id,
                    call_id=call.id,
                    speaker=spk,
                    message=msg,
                    language=item.language or "en-IN",
                    confidence=item.confidence,
                    turn_index=turn,
                    audio_timestamp_offset_ms=item.audio_timestamp_offset_ms,
                    latency_ms=item.latency_ms,
                )
                db.add(transcript)
                existing_turn_indices.add(turn)

    # 3. Upsert Post-Call Summary
    if payload.summary:
        resolved_summary = payload.summary.summary or payload.summary.summary_text or "Call completed."
        summary_res = await db.execute(
            select(CallSummary).where(CallSummary.call_id == call.id)
        )
        existing_summary = summary_res.scalars().first()

        if existing_summary:
            existing_summary.summary = resolved_summary
            if payload.summary.sentiment:
                existing_summary.sentiment = payload.summary.sentiment
            if payload.summary.intent:
                existing_summary.intent = payload.summary.intent
            if payload.summary.key_topics:
                existing_summary.key_topics = payload.summary.key_topics
            if payload.summary.action_items:
                existing_summary.action_items = payload.summary.action_items
            if payload.summary.caller_satisfaction_score is not None:
                existing_summary.caller_satisfaction_score = payload.summary.caller_satisfaction_score
        else:
            summary = CallSummary(
                organization_id=organization_id,
                call_id=call.id,
                summary=resolved_summary,
                sentiment=payload.summary.sentiment,
                intent=payload.summary.intent,
                key_topics=payload.summary.key_topics or [],
                action_items=payload.summary.action_items or [],
                caller_satisfaction_score=payload.summary.caller_satisfaction_score,
            )
            db.add(summary)

    # 4. Upsert Extracted Lead & Link to Call
    if payload.lead:
        lead_phone = payload.lead.phone or payload.lead.phone_number or caller_num
        if lead_phone and lead_phone != "unknown":
            lead_stmt = (
                select(Lead)
                .where(
                    Lead.organization_id == organization_id,
                    Lead.phone_number == lead_phone,
                )
                .order_by(Lead.created_at.desc())
            )
            lead_res = await db.execute(lead_stmt)
            lead = lead_res.scalars().first()

            lead_name = payload.lead.name or payload.lead.full_name
            lead_course = payload.lead.course_interested or payload.lead.interested_course

            if lead:
                if lead_name:
                    lead.full_name = lead_name
                if lead_course:
                    lead.interested_course = lead_course
                if payload.lead.email:
                    lead.email = payload.lead.email
                if payload.lead.qualification:
                    lead.qualification = payload.lead.qualification
                if payload.lead.notes:
                    lead.notes = payload.lead.notes
                lead.source_call_id = call.id
            else:
                lead = Lead(
                    organization_id=organization_id,
                    source_call_id=call.id,
                    phone_number=lead_phone,
                    full_name=lead_name,
                    interested_course=lead_course,
                    email=payload.lead.email,
                    qualification=payload.lead.qualification,
                    status=payload.lead.status or "new",
                    interest_level=payload.lead.interest_level or "medium",
                    notes=payload.lead.notes,
                    extracted_data=payload.lead.metadata or {},
                )
                db.add(lead)
                await db.flush()

            meta = dict(call.metadata_ or {})
            meta["lead_id"] = str(lead.id)
            call.metadata_ = meta

    # 4.1 Auto-schedule missed-call callback if enabled by policy
    if payload.direction == "inbound" and (
        normalized_status in ("no_answer", "busy", "failed")
        or (payload.answered_at is None and (payload.duration_seconds or 0) == 0)
    ):
        try:
            from app.services.callback_scheduler import CallbackSchedulerService
            scheduler = CallbackSchedulerService(db)
            await scheduler.process_missed_call(
                organization_id=organization_id,
                call_id=call.id,
                caller_number=caller_num,
            )
        except Exception as cb_err:
            logger.warning(f"Failed checking missed call callback policy: {cb_err}")

    # 4.2 Synchronize scheduled callback attempt completion if this call_sid belongs to a CallbackAttempt
    if payload.call_sid:
        try:
            from app.services.callback_scheduler import CallbackSchedulerService
            scheduler = CallbackSchedulerService(db)
            await scheduler.handle_provider_status_webhook(
                provider_call_sid=payload.call_sid,
                status=normalized_status,
                duration_seconds=payload.duration_seconds or 0,
                recording_url=payload.recording_url,
            )
        except Exception as sync_err:
            logger.debug(f"Callback attempt sync notice for {payload.call_sid}: {sync_err}")

    await db.commit()

    # 5. Reload complete call with transcripts and summary
    final_stmt = (
        select(Call)
        .where(Call.id == call.id)
        .options(selectinload(Call.transcripts), selectinload(Call.summary))
    )
    final_res = await db.execute(final_stmt)
    persisted_call = final_res.scalar_one()

    return SuccessResponse(
        success=True,
        data=format_call_detail_response(persisted_call),
        message="Post-call data ingested atomically and persisted successfully.",
    )

