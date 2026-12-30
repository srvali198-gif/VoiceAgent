"""
Edu-Voice-Ai - Calls, Transcripts and Summaries API Router
"""

from datetime import datetime, timezone
from typing import List, Optional, Any, Dict
from uuid import UUID
from fastapi import APIRouter, Depends, Query, status
from fastapi.responses import StreamingResponse
from sqlalchemy import select, func, or_
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import selectinload

from app.core.exceptions import NotFoundException, AppException
from app.db.models.call import Call, CallTranscript, CallSummary
from app.db.models.phone import PhoneNumber
from app.db.session import get_db
from app.dependencies.tenant import get_tenant_membership
from app.dependencies.rbac import require_org_member, require_org_staff
from app.schemas.common import SuccessResponse, PaginatedResponse, PaginatedMeta
from app.schemas.call import (
    CallCreate,
    CallUpdate,
    CallResponse,
    CallDetailResponse,
    CallTranscriptCreate,
    CallTranscriptResponse,
    CallSummaryCreate,
    CallSummaryResponse,
)
from backend.app.services.telephony.clients.exotel_client import ExotelApiClient
from backend.app.services.telephony.normalization import normalize_phone_number_e164

router = APIRouter(prefix="/organizations/{organization_id}/calls", tags=["Calls & Transcripts"])


@router.get("", response_model=PaginatedResponse[CallResponse])
async def list_calls(
    organization_id: UUID,
    page: int = Query(1, ge=1),
    page_size: int = Query(20, ge=1, le=100),
    status_filter: Optional[str] = Query(None, alias="status"),
    direction_filter: Optional[str] = Query(None, alias="direction"),
    agent_id_filter: Optional[UUID] = Query(None, alias="agent_id"),
    search: Optional[str] = Query(None, alias="search"),
    recording_status_filter: Optional[str] = Query(None, alias="recording_status"),
    recording_only: Optional[bool] = Query(None, alias="recording_only"),
    date_from: Optional[datetime] = Query(None, alias="date_from"),
    date_to: Optional[datetime] = Query(None, alias="date_to"),
    db: AsyncSession = Depends(get_db),
    membership=Depends(require_org_member),
) -> PaginatedResponse[CallResponse]:
    """List calls for the organization with pagination and filters."""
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
    if recording_status_filter:
        stmt = stmt.where(Call.recording_status == recording_status_filter)
        count_stmt = count_stmt.where(Call.recording_status == recording_status_filter)
    if recording_only:
        stmt = stmt.where(Call.recording_status == "available")
        count_stmt = count_stmt.where(Call.recording_status == "available")
    if search:
        search_pattern = f"%{search.strip()}%"
        search_filter = or_(
            Call.caller_number.ilike(search_pattern),
            Call.receiver_number.ilike(search_pattern),
            Call.provider_call_id.ilike(search_pattern),
        )
        stmt = stmt.where(search_filter)
        count_stmt = count_stmt.where(search_filter)
    if date_from:
        stmt = stmt.where(Call.created_at >= date_from)
        count_stmt = count_stmt.where(Call.created_at >= date_from)
    if date_to:
        stmt = stmt.where(Call.created_at <= date_to)
        count_stmt = count_stmt.where(Call.created_at <= date_to)

    total_count_res = await db.execute(count_stmt)
    total_count = total_count_res.scalar_one()

    offset = (page - 1) * page_size
    stmt = stmt.order_by(Call.created_at.desc()).offset(offset).limit(page_size)
    result = await db.execute(stmt)
    calls = result.scalars().all()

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
            recording_status=c.recording_status or ("available" if c.recording_url else "pending"),
            recording_sid=c.recording_sid,
            recording_duration_seconds=c.recording_duration_seconds,
            recording_last_checked_at=c.recording_last_checked_at,
            synced_at=c.synced_at,
            transferred_to_human=c.transferred_to_human,
            transferred_to_phone=c.transferred_to_phone,
            handoff_reason=c.handoff_reason,
            handoff_at=c.handoff_at,
            disconnect_reason=c.disconnect_reason,
            language_detected=c.language_detected,
            created_at=c.created_at,
            updated_at=c.updated_at,
        )
        for c in calls
    ]

    return PaginatedResponse(
        success=True,
        data=items,
        meta=PaginatedMeta(
            total=total_count,
            page=page,
            page_size=page_size,
            total_pages=(total_count + page_size - 1) // page_size if page_size else 1,
        ),
    )


@router.post("", response_model=SuccessResponse[CallResponse], status_code=status.HTTP_201_CREATED)
async def create_call(
    organization_id: UUID,
    payload: CallCreate,
    db: AsyncSession = Depends(get_db),
    membership=Depends(require_org_staff),
) -> SuccessResponse[CallResponse]:
    """Register/start a call session."""
    # Version 1 Release Gate: Outbound Calling Rejection
    if payload.direction == "outbound":
        raise AppException(
            message="Outbound calling is deferred to Version 2 and unavailable in Version 1.",
            status_code=status.HTTP_403_FORBIDDEN,
            error_code="OUTBOUND_CALLING_DEFERRED",
            details={"direction": payload.direction},
        )

    call = Call(
        organization_id=organization_id,
        caller_number=payload.caller_number,
        receiver_number=payload.receiver_number,
        direction=payload.direction,
        agent_id=payload.agent_id,
        phone_number_id=payload.phone_number_id,
        provider_call_id=payload.provider_call_id,
        metadata_=payload.metadata,
        status="initiated",
    )
    db.add(call)
    await db.commit()
    await db.refresh(call)

    return SuccessResponse(
        success=True,
        data=CallResponse(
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
            duration_seconds=call.duration_seconds or 0,
            recording_url=call.recording_url,
            recording_status=call.recording_status or ("available" if call.recording_url else "pending"),
            recording_sid=call.recording_sid,
            recording_duration_seconds=call.recording_duration_seconds,
            recording_last_checked_at=call.recording_last_checked_at,
            synced_at=call.synced_at,
            transferred_to_human=bool(call.transferred_to_human),
            transferred_to_phone=call.transferred_to_phone,
            handoff_reason=call.handoff_reason,
            handoff_at=call.handoff_at,
            disconnect_reason=call.disconnect_reason,
            language_detected=call.language_detected,
            created_at=call.created_at or datetime.now(timezone.utc),
            updated_at=call.updated_at or datetime.now(timezone.utc),
        ),
        message="Call session created successfully.",
    )


@router.get("/{call_id}", response_model=SuccessResponse[CallDetailResponse])
async def get_call(
    organization_id: UUID,
    call_id: UUID,
    db: AsyncSession = Depends(get_db),
    membership=Depends(require_org_member),
) -> SuccessResponse[CallDetailResponse]:
    """Get full call details with transcripts and post-call summary."""
    stmt = (
        select(Call)
        .where(Call.id == call_id, Call.organization_id == organization_id)
        .options(
            selectinload(Call.transcripts),
            selectinload(Call.summary),
        )
    )
    result = await db.execute(stmt)
    call = result.scalar_one_or_none()
    if not call:
        raise NotFoundException(f"Call with ID '{call_id}' not found.")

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
        for t in sorted(call.transcripts, key=lambda x: x.turn_index)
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

    detail = CallDetailResponse(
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
        recording_status=call.recording_status or ("available" if call.recording_url else "pending"),
        recording_sid=call.recording_sid,
        recording_duration_seconds=call.recording_duration_seconds,
        recording_last_checked_at=call.recording_last_checked_at,
        synced_at=call.synced_at,
        transferred_to_human=call.transferred_to_human,
        transferred_to_phone=call.transferred_to_phone,
        handoff_reason=call.handoff_reason,
        handoff_at=call.handoff_at,
        disconnect_reason=call.disconnect_reason,
        language_detected=call.language_detected,
        created_at=call.created_at,
        updated_at=call.updated_at,
        metadata=call.metadata_,
        transcripts=transcripts_data,
        summary=summary_data,
    )

    return SuccessResponse(success=True, data=detail, message="Call details retrieved successfully.")


@router.patch("/{call_id}", response_model=SuccessResponse[CallResponse])
async def update_call(
    organization_id: UUID,
    call_id: UUID,
    payload: CallUpdate,
    db: AsyncSession = Depends(get_db),
    membership=Depends(require_org_staff),
) -> SuccessResponse[CallResponse]:
    """Update call session status, metrics, duration, recording URL, or handoff info."""
    stmt = select(Call).where(Call.id == call_id, Call.organization_id == organization_id)
    result = await db.execute(stmt)
    call = result.scalar_one_or_none()
    if not call:
        raise NotFoundException("Call not found.")

    update_dict = payload.model_dump(exclude_unset=True)
    if "metadata" in update_dict:
        call.metadata_ = update_dict.pop("metadata")

    for key, value in update_dict.items():
        setattr(call, key, value)

    await db.commit()
    await db.refresh(call)

    return SuccessResponse(
        success=True,
        data=CallResponse(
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
            recording_status=call.recording_status or ("available" if call.recording_url else "pending"),
            recording_sid=call.recording_sid,
            recording_duration_seconds=call.recording_duration_seconds,
            recording_last_checked_at=call.recording_last_checked_at,
            synced_at=call.synced_at,
            transferred_to_human=call.transferred_to_human,
            transferred_to_phone=call.transferred_to_phone,
            handoff_reason=call.handoff_reason,
            handoff_at=call.handoff_at,
            disconnect_reason=call.disconnect_reason,
            language_detected=call.language_detected,
            created_at=call.created_at,
            updated_at=call.updated_at,
        ),
        message="Call updated successfully.",
    )


@router.post("/{call_id}/transcripts", response_model=SuccessResponse[CallTranscriptResponse], status_code=status.HTTP_201_CREATED)
async def add_call_transcript(
    organization_id: UUID,
    call_id: UUID,
    payload: CallTranscriptCreate,
    db: AsyncSession = Depends(get_db),
    membership=Depends(require_org_staff),
) -> SuccessResponse[CallTranscriptResponse]:
    """Append a turn-by-turn speech transcript to a call session."""
    # Verify call exists in organization
    call_res = await db.execute(select(Call).where(Call.id == call_id, Call.organization_id == organization_id))
    if not call_res.scalar_one_or_none():
        raise NotFoundException("Call not found.")

    transcript = CallTranscript(
        organization_id=organization_id,
        call_id=call_id,
        speaker=payload.speaker,
        message=payload.message,
        language=payload.language,
        confidence=payload.confidence,
        turn_index=payload.turn_index,
        audio_timestamp_offset_ms=payload.audio_timestamp_offset_ms,
        latency_ms=payload.latency_ms,
    )
    db.add(transcript)
    await db.commit()
    await db.refresh(transcript)

    return SuccessResponse(
        success=True,
        data=CallTranscriptResponse(
            id=transcript.id,
            call_id=transcript.call_id,
            organization_id=transcript.organization_id,
            speaker=transcript.speaker,
            message=transcript.message,
            language=transcript.language,
            confidence=float(transcript.confidence) if transcript.confidence is not None else None,
            turn_index=transcript.turn_index,
            audio_timestamp_offset_ms=transcript.audio_timestamp_offset_ms,
            latency_ms=transcript.latency_ms,
            created_at=transcript.created_at,
        ),
        message="Transcript turn added successfully.",
    )


@router.post("/{call_id}/summary", response_model=SuccessResponse[CallSummaryResponse], status_code=status.HTTP_201_CREATED)
async def create_call_summary(
    organization_id: UUID,
    call_id: UUID,
    payload: CallSummaryCreate,
    db: AsyncSession = Depends(get_db),
    membership=Depends(require_org_staff),
) -> SuccessResponse[CallSummaryResponse]:
    """Save post-call AI analysis summary for a call session."""
    call_res = await db.execute(select(Call).where(Call.id == call_id, Call.organization_id == organization_id))
    if not call_res.scalar_one_or_none():
        raise NotFoundException("Call not found.")

    # Check if summary already exists
    summary_res = await db.execute(select(CallSummary).where(CallSummary.call_id == call_id, CallSummary.organization_id == organization_id))
    summary = summary_res.scalar_one_or_none()

    if summary:
        summary.summary = payload.summary
        summary.sentiment = payload.sentiment
        summary.intent = payload.intent
        summary.key_topics = payload.key_topics
        summary.action_items = payload.action_items
        summary.caller_satisfaction_score = payload.caller_satisfaction_score
    else:
        summary = CallSummary(
            organization_id=organization_id,
            call_id=call_id,
            summary=payload.summary,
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
        data=CallSummaryResponse(
            id=summary.id,
            call_id=summary.call_id,
            organization_id=summary.organization_id,
            summary=summary.summary,
            sentiment=summary.sentiment,
            intent=summary.intent,
            key_topics=summary.key_topics or [],
            action_items=summary.action_items or [],
            caller_satisfaction_score=summary.caller_satisfaction_score,
            created_at=summary.created_at,
        ),
        message="Call summary saved successfully.",
    )


@router.get("/{call_id}/recording")
async def get_call_recording(
    organization_id: UUID,
    call_id: UUID,
    stream: bool = Query(False, description="Whether to stream audio bytes directly through backend proxy"),
    recording_type: str = Query("voicebot", description="Recording leg to play: 'voicebot' (default AI dialogue) or 'connect' (human counselor transfer)"),
    db: AsyncSession = Depends(get_db),
    membership=Depends(require_org_member),
):
    """Retrieve authorized call recording playback details or stream audio bytes.

    Playback security:
    - Verifies user authentication and organization membership.
    - Ensures call record belongs to the authorized tenant.
    - Never exposes long-lived provider credentials or private S3 keys to frontend.
    """
    stmt = select(Call).where(Call.id == call_id, Call.organization_id == organization_id)
    result = await db.execute(stmt)
    call = result.scalar_one_or_none()
    if not call:
        raise NotFoundException(f"Call with ID '{call_id}' not found.")

    meta = dict(call.metadata_ or {})
    recordings_meta = dict(meta.get("recordings") or {})

    # Select target recording URL based on requested leg ('voicebot' or 'connect')
    target_rec_url: str | None = None
    if recording_type == "connect":
        connect_entry = recordings_meta.get("connect")
        if isinstance(connect_entry, dict):
            target_rec_url = connect_entry.get("url")
        if not target_rec_url:
            target_rec_url = meta.get("connect_recording_url")
        if not target_rec_url:
            raise AppException(
                message="No human counselor handoff recording available for this call session.",
                status_code=status.HTTP_404_NOT_FOUND,
                error_code="RECORDING_UNAVAILABLE",
                details={"call_id": str(call_id), "status": "unavailable", "type": "connect"},
            )
    else:
        # Default: voicebot
        target_rec_url = call.recording_url
        if not target_rec_url:
            vb_entry = recordings_meta.get("voicebot")
            if isinstance(vb_entry, dict):
                target_rec_url = vb_entry.get("url")
            if not target_rec_url:
                target_rec_url = meta.get("voicebot_recording_url")

    if not target_rec_url or call.recording_status != "available":
        if call.recording_status == "pending":
            raise AppException(
                message="Call recording is still processing and not yet available.",
                status_code=status.HTTP_404_NOT_FOUND,
                error_code="RECORDING_PENDING",
                details={"call_id": str(call_id), "status": "pending"},
            )
        raise AppException(
            message="No audio recording available for this call session.",
            status_code=status.HTTP_404_NOT_FOUND,
            error_code="RECORDING_UNAVAILABLE",
            details={"call_id": str(call_id), "status": "unavailable"},
        )

    if stream:
        client = ExotelApiClient()
        try:
            resp = await client.fetch_recording_stream(target_rec_url)
            content_type = resp.headers.get("content-type", "audio/mpeg")
            return StreamingResponse(
                resp.aiter_bytes(),
                media_type=content_type,
                headers={
                    "Accept-Ranges": "bytes",
                    "Content-Disposition": f'inline; filename="recording_{call.id}_{recording_type}.mp3"',
                },
            )
        except Exception as exc:
            raise AppException(
                message="Could not retrieve recording stream from telephony provider.",
                status_code=status.HTTP_502_BAD_GATEWAY,
                error_code="RECORDING_STREAM_FAILED",
            ) from exc

    return SuccessResponse(
        success=True,
        data={
            "call_id": call.id,
            "organization_id": call.organization_id,
            "recording_status": call.recording_status,
            "recording_type": recording_type,
            "recording_sid": call.recording_sid,
            "duration_seconds": call.duration_seconds,
            "playback_url": f"/api/v1/organizations/{organization_id}/calls/{call_id}/recording?stream=true&recording_type={recording_type}",
            "stream_url": f"/api/v1/organizations/{organization_id}/calls/{call_id}/recording?stream=true&recording_type={recording_type}",
            "has_dual_recording": bool(recordings_meta.get("connect") or meta.get("connect_recording_url")),
        },
        message="Recording access authorized successfully.",
    )


@router.post("/sync", status_code=status.HTTP_200_OK)
async def sync_organization_calls(
    organization_id: UUID,
    date_from: Optional[str] = Query(None, description="Start date filter (YYYY-MM-DD)"),
    date_to: Optional[str] = Query(None, description="End date filter (YYYY-MM-DD)"),
    page_size: int = Query(50, ge=1, le=100),
    db: AsyncSession = Depends(get_db),
    membership=Depends(require_org_staff),
) -> SuccessResponse[dict]:
    """Admin-only historical call-log and recording synchronization via Exotel Bulk Call API."""
    client = ExotelApiClient()
    if not client.settings.is_exotel_configured:
        raise AppException(
            message="Cannot sync: Exotel credentials not configured on backend.",
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            error_code="EXOTEL_NOT_CONFIGURED",
        )

    # 1. Fetch active ExoPhones assigned to this organization
    pn_stmt = select(PhoneNumber).where(PhoneNumber.organization_id == organization_id)
    pn_res = await db.execute(pn_stmt)
    phones = pn_res.scalars().all()
    assigned_numbers = [p.phone_number for p in phones if p.phone_number]
    if not assigned_numbers and client.exophone:
        assigned_numbers = [client.exophone]

    total_synced = 0
    records_created = 0
    records_updated = 0
    recordings_found = 0

    for phone_num in (assigned_numbers or [None]):
        sync_result = await client.sync_calls_bulk(
            start_date=date_from,
            end_date=date_to,
            to_number=phone_num,
            page_size=page_size,
        )
        fetched_calls = sync_result.get("calls", [])

        for raw_c in fetched_calls:
            call_sid = raw_c.get("Sid") or raw_c.get("CallSid")
            if not call_sid:
                continue

            total_synced += 1
            rec_url = raw_c.get("RecordingUrl") or raw_c.get("recording_url")
            if rec_url and str(rec_url).strip():
                recordings_found += 1

            stmt = select(Call).where(
                Call.provider_call_id == call_sid,
                Call.organization_id == organization_id,
            )
            call_res = await db.execute(stmt)
            existing = call_res.scalar_one_or_none()

            st_val = str(raw_c.get("Status", "completed")).lower().replace("-", "_")
            dur_raw = raw_c.get("Duration")
            dur = int(dur_raw) if dur_raw and str(dur_raw).isdigit() else 0

            if existing:
                records_updated += 1
                existing.status = st_val
                if dur:
                    existing.duration_seconds = max(existing.duration_seconds or 0, dur)
                if rec_url and str(rec_url).strip():
                    existing.recording_url = str(rec_url).strip()
                    existing.recording_status = "available"
                existing.synced_at = datetime.now(timezone.utc)
            else:
                records_created += 1
                rec_stat = "available" if (rec_url and str(rec_url).strip()) else ("pending" if st_val == "completed" else "unavailable")
                now_utc = datetime.now(timezone.utc)
                meta_dict = dict(raw_c or {})
                meta_dict["recording_status"] = rec_stat
                meta_dict["synced_at"] = now_utc.isoformat()
                if rec_url and str(rec_url).strip():
                    meta_dict["recording_url"] = str(rec_url).strip()
                if raw_c.get("Sid") or raw_c.get("CallSid"):
                    meta_dict["recording_sid"] = raw_c.get("Sid") or raw_c.get("CallSid")

                new_c = Call(
                    organization_id=organization_id,
                    provider_call_id=call_sid,
                    caller_number=raw_c.get("From") or "anonymous",
                    receiver_number=raw_c.get("To") or (phone_num or "unknown"),
                    direction=str(raw_c.get("Direction", "inbound")).lower(),
                    status=st_val,
                    duration_seconds=dur,
                    recording_url=str(rec_url).strip() if rec_url else None,
                    metadata_=meta_dict,
                )
                db.add(new_c)

    await db.commit()

    return SuccessResponse(
        success=True,
        data={
            "total_synced": total_synced,
            "records_created": records_created,
            "records_updated": records_updated,
            "recordings_found": recordings_found,
            "date_from": date_from,
            "date_to": date_to,
        },
        message=f"Historical synchronization completed: {total_synced} calls processed, {recordings_found} recordings.",
    )

