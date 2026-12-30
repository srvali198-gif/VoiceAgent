"""
Edu-Voice-Ai — Internal Telephony & Voice Gateway Endpoints
Provides high-performance service-to-service DID resolution, canonical call registration,
and atomic post-call ingestion for Callwise V1 Voice Gateway.
"""

import asyncio
import re
import uuid
from datetime import datetime, timezone
from typing import Any
from uuid import UUID, uuid4

from app.core.exceptions import AppException
from app.core.logging import logger
from app.db.models.agent import Agent, AgentConfig
from app.db.models.call import Call, CallSummary, CallTranscript
from app.db.models.lead import Lead
from app.db.models.organization import Organization
from app.db.models.phone import PhoneAssignment, PhoneNumber
from app.db.session import get_db
from app.dependencies.auth import verify_internal_service_key
from app.schemas.common import SuccessResponse
from app.schemas.telephony import (
    DIDResolveRequest,
    DIDResolveResponse,
    HandoffConfig,
    OperatingHours,
    SpeechConfig,
)
from fastapi import APIRouter, Depends, status
from pydantic import BaseModel, Field
from sqlalchemy import or_, select
from sqlalchemy.exc import IntegrityError, SQLAlchemyError
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import selectinload

router = APIRouter(prefix="/internal/telephony", tags=["Internal Telephony / Voice Gateway"])


def parse_uuid_safely(val: Any) -> UUID:
    """Parse string or UUID safely; generates deterministic UUID5 if invalid UUID string."""
    if isinstance(val, UUID):
        return val
    try:
        return UUID(str(val))
    except (ValueError, AttributeError):
        return uuid.uuid5(uuid.NAMESPACE_DNS, str(val))


# ==============================================================================
# Canonical & Legacy Request/Response Schemas
# ==============================================================================


class InternalCallRegisterRequest(BaseModel):
    call_sid: str = Field(..., description="Exotel Call SID / provider call ID")
    organization_id: Any = Field(..., description="Tenant organization UUID")
    agent_id: Any = Field(..., description="AI Agent UUID assigned to call")
    phone_number_id: Any | None = Field(None, description="DID PhoneNumber record UUID")
    caller_number: str = Field(..., description="Originating caller phone number")
    receiver_number: str = Field(..., description="Destination dialed DID phone number")
    direction: str = Field(default="inbound", description="Call direction ('inbound' supported in V1)")
    metadata: dict[str, Any] | None = Field(default_factory=dict, description="Initial session metadata")


class InternalCallRegisterResponse(BaseModel):
    call_id: UUID
    organization_id: UUID
    agent_id: UUID | None
    provider_call_id: str | None
    caller_number: str
    receiver_number: str
    status: str
    direction: str


class InternalTranscriptTurnRequest(BaseModel):
    speaker: str = Field(default="caller", description="Speaker identity ('caller', 'agent', 'system', 'counselor')")
    message: str = Field(..., description="Transcribed or synthesized speech text")
    turn_index: int = Field(..., description="Sequential turn index offset (0, 1, 2...)")
    language: str | None = Field(None, description="Spoken language code")
    confidence: float | None = Field(None, description="ASR confidence score")
    audio_timestamp_offset_ms: int | None = Field(None, description="Audio offset in milliseconds")
    latency_ms: int | None = Field(None, description="Processing latency in milliseconds")


class InternalTranscriptTurnResponse(BaseModel):
    id: UUID
    call_id: UUID
    turn_index: int
    speaker: str
    message: str


class InternalCallSummaryRequest(BaseModel):
    summary: str = Field(..., description="Concise post-call AI analysis summary")
    sentiment: str | None = Field(None, description="Caller sentiment ('positive', 'neutral', 'negative')")
    intent: str | None = Field(None, description="Identified caller intent")
    key_topics: list[str] = Field(default_factory=list, description="Primary discussion topics")
    action_items: list[str] = Field(default_factory=list, description="Extracted follow-up action items")
    caller_satisfaction_score: int | None = Field(None, description="Caller satisfaction score (1-5)")


class InternalCallSummaryResponse(BaseModel):
    id: UUID
    call_id: UUID
    summary: str


class InternalLeadRequest(BaseModel):
    full_name: str | None = Field(None, description="Student caller full name")
    phone_number: str = Field(..., description="Contact phone number")
    email: str | None = Field(None, description="Contact email address")
    interested_course: str | None = Field(None, description="Course of interest")
    qualification: str | None = Field(None, description="Educational qualification")
    preferred_batch: str | None = Field(None, description="Preferred batch/timing")
    status: str = Field(default="new", description="Lead status ('new', 'interested', etc.)")
    interest_level: str = Field(default="medium", description="Interest level ('high', 'medium', 'low')")
    lead_score: int = Field(default=50, description="Admission qualification lead score")
    notes: str | None = Field(None, description="Counselor or agent notes")
    extracted_data: dict[str, Any] = Field(default_factory=dict, description="Structured extracted parameters")


class InternalLeadResponse(BaseModel):
    id: UUID
    organization_id: UUID
    source_call_id: UUID | None
    phone_number: str
    full_name: str | None


class InternalCallUpdateRequest(BaseModel):
    status: str | None = Field(None, description="Call status update")
    duration_seconds: int | None = Field(None, description="Total call duration")
    recording_url: str | None = Field(None, description="Primary audio recording URL")
    recording_status: str | None = Field(None, description="Recording status ('available', 'pending')")
    recording_sid: str | None = Field(None, description="Provider recording identifier")
    disconnect_reason: str | None = Field(None, description="Disconnection cause")
    language_detected: str | None = Field(None, description="Detected language")
    ended_at: datetime | None = Field(None, description="End timestamp")
    metadata: dict[str, Any] | None = Field(None, description="Metadata dictionary to merge")


class InternalCallIngestRequest(BaseModel):
    organization_id: Any = Field(..., description="Tenant organization UUID")
    call_sid: str = Field(..., description="Exotel Call SID / provider call ID")
    call_id: Any | None = Field(None, description="Backend call UUID if known")
    status: str = Field(default="completed", description="Final call lifecycle status ('completed', 'failed', 'transferred')")
    duration_seconds: int | None = Field(None, description="Total call duration in seconds")
    recording_url: str | None = Field(None, description="Primary audio recording URL")
    recording_status: str | None = Field(None, description="Audio recording status ('available', 'pending', 'unavailable')")
    recording_sid: str | None = Field(None, description="Provider recording identifier")
    disconnect_reason: str | None = Field(None, description="Call termination reason")
    language_detected: str | None = Field(None, description="Primary language detected")
    ended_at: datetime | None = Field(None, description="Call conclusion timestamp")
    transcripts: list[InternalTranscriptTurnRequest] = Field(default_factory=list, description="Ordered conversation transcript turns")
    summary: InternalCallSummaryRequest | None = Field(None, description="Post-call AI analysis summary")
    lead: InternalLeadRequest | None = Field(None, description="Extracted student admissions lead")
    metadata: dict[str, Any] | None = Field(default_factory=dict, description="Session metadata to merge")


class InternalCallIngestResponse(BaseModel):
    call_id: UUID
    organization_id: UUID
    provider_call_id: str | None
    status: str
    transcripts_count: int
    has_summary: bool
    has_lead: bool
    duration_seconds: int
    recording_url: str | None


# ==============================================================================
# Phone DID Normalization Utility
# ==============================================================================


def normalize_did(raw: str) -> str:
    """
    Normalizes Indian phone numbers into standard E.164 (+91XXXXXXXXXX) format.
    Accepts +918047361234, 918047361234, 08047361234, or 8047361234.
    Rejects malformed, non-numeric, or invalid length numbers with 422 INVALID_DID_FORMAT.
    """
    if not raw or not isinstance(raw, str):
        raise AppException(
            message="Phone number must be a non-empty string.",
            status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
            error_code="INVALID_DID_FORMAT",
            details={"phone_number": raw},
        )

    # Strip whitespace and common punctuation
    cleaned = re.sub(r"[\s\-\(\)\.]", "", raw.strip())

    if cleaned.startswith("+91") and len(cleaned) == 13 and cleaned[3:].isdigit():
        return cleaned
    elif cleaned.startswith("91") and len(cleaned) == 12 and cleaned[2:].isdigit():
        return f"+{cleaned}"
    elif cleaned.startswith("0") and len(cleaned) == 11 and cleaned[1:].isdigit():
        return f"+91{cleaned[1:]}"
    elif len(cleaned) == 10 and cleaned.isdigit():
        return f"+91{cleaned}"
    else:
        raise AppException(
            message=f"Malformed or unsupported DID format: '{raw}'. Expected Indian E.164 (+91XXXXXXXXXX) or 10-digit number.",
            status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
            error_code="INVALID_DID_FORMAT",
            details={"phone_number": raw},
        )


# ==============================================================================
# Endpoint 1: DID Resolution (Canonical)
# ==============================================================================


@router.post(
    "/resolve-did",
    response_model=SuccessResponse[DIDResolveResponse],
    status_code=status.HTTP_200_OK,
    dependencies=[Depends(verify_internal_service_key)],
)
async def resolve_did(
    payload: DIDResolveRequest,
    db: AsyncSession = Depends(get_db),
) -> SuccessResponse[DIDResolveResponse]:
    """
    Internal service endpoint resolving incoming DID phone number to tenant, agent, and speech parameters.
    Protected by X-Internal-Service-Key with constant-time comparison.
    Enforces strict step-by-step resolution order:
      1. DID exists? (404)
      2. DID active? (403)
      3. Organization active? (403)
      4. Assignment exists & active? (422)
      5. Agent exists & active? (422)
      6. Agent config exists? (500)
      7. SUCCESS (200)
    """
    normalized_number = normalize_did(payload.phone_number)

    # Query phone number with tenant organization, assignment, agent, and config
    try:
        stmt = (
            select(PhoneNumber)
            .where(PhoneNumber.phone_number == normalized_number)
            .options(
                selectinload(PhoneNumber.organization),
                selectinload(PhoneNumber.assignment)
                .selectinload(PhoneAssignment.agent)
                .selectinload(Agent.config),
            )
        )
        result = await db.execute(stmt)
        phone = result.scalar_one_or_none()
    except (SQLAlchemyError, OSError) as exc:
        logger.error(f"Database error during DID resolution for '{normalized_number}': {exc}")
        raise AppException(
            message="Authoritative database is currently unavailable. Please retry shortly.",
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            error_code="DATABASE_UNAVAILABLE",
            details={"phone_number": normalized_number},
        ) from exc

    # Step 1. Check DID Existence
    if not phone:
        logger.info(f"DID lookup failed: Phone number '{normalized_number}' not found.")
        raise AppException(
            message=f"Phone number '{normalized_number}' is not registered in the platform.",
            status_code=status.HTTP_404_NOT_FOUND,
            error_code="DID_NOT_FOUND",
            details={"phone_number": normalized_number},
        )

    # Step 2. Check DID Status
    if phone.status != "active":
        logger.info(f"DID lookup failed: Phone number '{normalized_number}' is {phone.status}.")
        raise AppException(
            message=f"Phone number '{normalized_number}' is currently {phone.status}.",
            status_code=status.HTTP_403_FORBIDDEN,
            error_code="DID_INACTIVE",
            details={"phone_number": normalized_number, "status": phone.status},
        )

    # Step 3. Check Organization Active Status
    org: Organization = phone.organization
    if not org or not org.is_active:
        logger.info(f"DID lookup failed: Organization '{phone.organization_id}' is inactive.")
        raise AppException(
            message="The institution associated with this phone number is currently inactive.",
            status_code=status.HTTP_403_FORBIDDEN,
            error_code="ORGANIZATION_INACTIVE",
            details={"organization_id": str(phone.organization_id)},
        )

    # Step 4. Check Active Assignment
    assignment: PhoneAssignment = phone.assignment
    if not assignment or not assignment.is_active:
        logger.info(f"DID lookup failed: Phone number '{normalized_number}' has no active assignment.")
        raise AppException(
            message=f"Phone number '{normalized_number}' does not have an active AI agent assignment.",
            status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
            error_code="NO_ACTIVE_ASSIGNMENT",
            details={"phone_number": normalized_number, "organization_id": str(phone.organization_id)},
        )

    # Step 5. Check Agent Active Status
    agent: Agent = assignment.agent
    if not agent or not agent.is_active:
        logger.info(f"DID lookup failed: Agent for phone number '{normalized_number}' is inactive.")
        raise AppException(
            message="The AI agent assigned to this phone number is currently inactive.",
            status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
            error_code="AGENT_INACTIVE",
            details={
                "phone_number": normalized_number,
                "agent_id": str(assignment.agent_id) if assignment else None,
                "organization_id": str(phone.organization_id),
            },
        )

    # Step 6. Check Agent Config
    config: AgentConfig = agent.config
    if not config:
        logger.error(f"DID resolution integrity error: Agent '{agent.id}' is missing agent_config.")
        raise AppException(
            message=f"Configuration data missing for agent '{agent.id}'.",
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            error_code="CONFIGURATION_ERROR",
            details={"agent_id": str(agent.id), "organization_id": str(phone.organization_id)},
        )

    # Step 7. Format canonical runtime response
    speech_config = SpeechConfig(
        primary_language=config.primary_language,
        supported_languages=config.supported_languages,
        voice_id=config.voice_id,
        voice_speed=float(config.voice_speed),
        allow_barge_in=config.allow_barge_in,
        vad_silence_threshold_ms=config.vad_silence_threshold_ms,
        welcome_message=config.welcome_message,
        max_call_duration_seconds=config.max_call_duration_seconds,
    )

    handoff_config = HandoffConfig(
        human_handoff_enabled=config.human_handoff_enabled,
        human_handoff_number=config.human_handoff_number,
        human_handoff_condition=config.human_handoff_condition,
    )

    operating_hours = OperatingHours(
        enabled=config.operating_hours.get("enabled", False) if config.operating_hours else False,
        timezone=config.operating_hours.get("timezone", "Asia/Kolkata") if config.operating_hours else "Asia/Kolkata",
        start_time=config.operating_hours.get("start_time", "09:00") if config.operating_hours else "09:00",
        end_time=config.operating_hours.get("end_time", "19:00") if config.operating_hours else "19:00",
        working_days=config.operating_hours.get("working_days", [1, 2, 3, 4, 5, 6]) if config.operating_hours else [1, 2, 3, 4, 5, 6],
    )

    response_data = DIDResolveResponse(
        found=True,
        phone_number=phone.phone_number,
        organization_id=org.id,
        organization_name=org.name,
        organization_slug=org.slug,
        agent_id=agent.id,
        agent_name=agent.name,
        agent_type=agent.agent_type,
        is_active=True,
        speech_config=speech_config,
        handoff_config=handoff_config,
        operating_hours=operating_hours,
    )

    return SuccessResponse(
        success=True,
        data=response_data,
        message="DID resolved successfully.",
    )


# ==============================================================================
# Shared Call Registration Service Logic
# ==============================================================================


async def _register_call_internal(
    payload: InternalCallRegisterRequest,
    db: AsyncSession,
    strict_validation: bool = True,
) -> SuccessResponse[InternalCallRegisterResponse]:
    """Shared internal service logic for call registration and idempotent deduplication."""
    # Version 1 Release Gate: Outbound Calling Rejection
    if payload.direction == "outbound":
        raise AppException(
            message="Outbound calling is deferred to Version 2 and unavailable in Version 1.",
            status_code=status.HTTP_403_FORBIDDEN,
            error_code="OUTBOUND_CALLING_DEFERRED",
            details={"direction": payload.direction},
        )

    org_uuid = parse_uuid_safely(payload.organization_id)
    agent_uuid = parse_uuid_safely(payload.agent_id) if payload.agent_id else None
    phone_uuid = parse_uuid_safely(payload.phone_number_id) if payload.phone_number_id else None

    # Strict Validation (Mandatory for Canonical /register-call)
    if strict_validation:
        # 1. Validate Organization Ownership & Active Status
        org_stmt = select(Organization).where(Organization.id == org_uuid)
        org_res = await db.execute(org_stmt)
        org = org_res.scalar_one_or_none()
        if not org:
            logger.warning(f"Call registration rejected: Organization '{org_uuid}' not found.")
            raise AppException(
                message=f"Organization '{org_uuid}' not found.",
                status_code=status.HTTP_404_NOT_FOUND,
                error_code="ORGANIZATION_NOT_FOUND",
                details={"organization_id": str(org_uuid)},
            )
        if not org.is_active:
            logger.warning(f"Call registration rejected: Organization '{org_uuid}' is inactive.")
            raise AppException(
                message=f"Organization '{org_uuid}' is currently inactive.",
                status_code=status.HTTP_403_FORBIDDEN,
                error_code="ORGANIZATION_INACTIVE",
                details={"organization_id": str(org_uuid)},
            )

        # 2. Validate Agent Ownership & Authorization
        if agent_uuid:
            agent_stmt = select(Agent).where(Agent.id == agent_uuid, Agent.organization_id == org_uuid)
            agent_res = await db.execute(agent_stmt)
            agent = agent_res.scalar_one_or_none()
            if not agent:
                logger.warning(f"Call registration rejected: Agent '{agent_uuid}' not found for organization '{org_uuid}'.")
                raise AppException(
                    message=f"Agent '{agent_uuid}' not found or does not belong to organization '{org_uuid}'.",
                    status_code=status.HTTP_404_NOT_FOUND,
                    error_code="AGENT_NOT_FOUND",
                    details={"agent_id": str(agent_uuid), "organization_id": str(org_uuid)},
                )
            if not agent.is_active:
                logger.warning(f"Call registration rejected: Agent '{agent_uuid}' is inactive.")
                raise AppException(
                    message=f"Agent '{agent_uuid}' is currently inactive.",
                    status_code=status.HTTP_403_FORBIDDEN,
                    error_code="AGENT_INACTIVE",
                    details={"agent_id": str(agent_uuid), "organization_id": str(org_uuid)},
                )

        # 3. Validate DID Assignment & Organization Association
        if phone_uuid:
            phone_stmt = select(PhoneNumber).where(PhoneNumber.id == phone_uuid, PhoneNumber.organization_id == org_uuid)
            phone_res = await db.execute(phone_stmt)
            phone = phone_res.scalar_one_or_none()
            if not phone:
                logger.warning(f"Call registration rejected: PhoneNumber '{phone_uuid}' not found for organization '{org_uuid}'.")
                raise AppException(
                    message=f"Phone number '{phone_uuid}' not found or does not belong to organization '{org_uuid}'.",
                    status_code=status.HTTP_404_NOT_FOUND,
                    error_code="PHONE_NUMBER_NOT_FOUND",
                    details={"phone_number_id": str(phone_uuid), "organization_id": str(org_uuid)},
                )
        elif payload.receiver_number and payload.receiver_number != "unknown":
            try:
                norm_receiver = normalize_did(payload.receiver_number)
                phone_stmt = select(PhoneNumber).where(PhoneNumber.phone_number == norm_receiver)
                phone_res = await db.execute(phone_stmt)
                phone = phone_res.scalar_one_or_none()
                if phone:
                    if phone.organization_id != org_uuid:
                        logger.warning(f"Call registration rejected: DID '{norm_receiver}' belongs to organization '{phone.organization_id}', not '{org_uuid}'.")
                        raise AppException(
                            message=f"Phone number '{norm_receiver}' is not associated with organization '{org_uuid}'.",
                            status_code=status.HTTP_403_FORBIDDEN,
                            error_code="DID_ORGANIZATION_MISMATCH",
                            details={"receiver_number": norm_receiver, "organization_id": str(org_uuid)},
                        )
                    phone_uuid = phone.id
            except AppException:
                raise
            except (SQLAlchemyError, OSError, ValueError) as e:
                logger.debug(f"DID normalization skipped in registration: {e}")

    # 4. Check for duplicate registration by provider_call_id (Exotel Call SID) and organization
    stmt = select(Call).where(
        Call.provider_call_id == payload.call_sid,
        Call.organization_id == org_uuid,
    )
    res = await db.execute(stmt)
    existing_call = res.scalar_one_or_none()

    if existing_call:
        logger.info(f"Retrieved existing call session for provider_call_id: {payload.call_sid} (idempotent)")
        return SuccessResponse(
            success=True,
            data=InternalCallRegisterResponse(
                call_id=existing_call.id,
                organization_id=existing_call.organization_id,
                agent_id=existing_call.agent_id,
                provider_call_id=existing_call.provider_call_id,
                caller_number=existing_call.caller_number,
                receiver_number=existing_call.receiver_number,
                status=existing_call.status,
                direction=existing_call.direction,
            ),
            message="Existing call session retrieved successfully.",
        )

    # 5. Create new call with initial status 'in_progress' for canonical /register-call
    initial_status = "in_progress" if strict_validation else "initiated"
    call = Call(
        id=uuid4(),
        organization_id=org_uuid,
        agent_id=agent_uuid,
        phone_number_id=phone_uuid,
        provider_call_id=payload.call_sid,
        caller_number=payload.caller_number,
        receiver_number=payload.receiver_number,
        direction=payload.direction,
        status=initial_status,
        started_at=datetime.now(timezone.utc),
        metadata_=payload.metadata or {},
    )
    db.add(call)
    await db.commit()
    await db.refresh(call)

    logger.info(f"Registered new call session: call_id={call.id}, provider_call_id={payload.call_sid}, status={initial_status}")
    return SuccessResponse(
        success=True,
        data=InternalCallRegisterResponse(
            call_id=call.id,
            organization_id=call.organization_id,
            agent_id=call.agent_id,
            provider_call_id=call.provider_call_id,
            caller_number=call.caller_number,
            receiver_number=call.receiver_number,
            status=call.status,
            direction=call.direction,
        ),
        message="Call session registered successfully.",
    )


# ==============================================================================
# Endpoint 2: Call Registration (Canonical)
# ==============================================================================


@router.post(
    "/register-call",
    response_model=SuccessResponse[InternalCallRegisterResponse],
    status_code=status.HTTP_200_OK,
    dependencies=[Depends(verify_internal_service_key)],
)
async def register_call_canonical(
    payload: InternalCallRegisterRequest,
    db: AsyncSession = Depends(get_db),
) -> SuccessResponse[InternalCallRegisterResponse]:
    """
    Canonical service endpoint to register or retrieve an active call session.
    Enforces strict organization ownership, active status, DID association, and agent authorization.
    Initializes call with status 'in_progress'. Deduplicates idempotently by provider_call_id.
    """
    return await _register_call_internal(payload=payload, db=db, strict_validation=True)


# ==============================================================================
# Backward-Compatibility Route: /calls/register
# ==============================================================================


@router.post(
    "/calls/register",
    response_model=SuccessResponse[InternalCallRegisterResponse],
    status_code=status.HTTP_200_OK,
    dependencies=[Depends(verify_internal_service_key)],
)
async def register_call_legacy(
    payload: InternalCallRegisterRequest,
    db: AsyncSession = Depends(get_db),
) -> SuccessResponse[InternalCallRegisterResponse]:
    """
    Backward-compatible call registration endpoint for existing internal integrations.
    Shares underlying registration logic with canonical /register-call.
    """
    return await _register_call_internal(payload=payload, db=db, strict_validation=False)


# ==============================================================================
# Endpoint 3: Atomic Post-Call Ingestion (Canonical)
# ==============================================================================


@router.post(
    "/ingest-call",
    response_model=SuccessResponse[InternalCallIngestResponse],
    status_code=status.HTTP_200_OK,
    dependencies=[Depends(verify_internal_service_key)],
)
async def ingest_call_canonical(
    payload: InternalCallIngestRequest,
    db: AsyncSession = Depends(get_db),
) -> SuccessResponse[InternalCallIngestResponse]:
    """
    Canonical atomic post-call persistence endpoint.
    Atomically updates the existing call record and persists all transcripts,
    AI analysis summary, and extracted student admissions lead within a single
    database transaction with ACID durability. Complete rollback on any failure.
    """
    org_uuid = parse_uuid_safely(payload.organization_id)
    call_uuid = parse_uuid_safely(payload.call_id) if payload.call_id else None

    # Execute updates with concurrency protection and automatic retry on race condition
    transcripts_count = 0
    has_summary = False
    has_lead = False

    for attempt in range(2):
        # Locate and lock the existing call session by organization and provider_call_id / call_id
        call_stmt = (
            select(Call)
            .where(
                Call.organization_id == org_uuid,
                or_(
                    Call.provider_call_id == payload.call_sid,
                    Call.id == (call_uuid if call_uuid else None),
                ),
            )
            .with_for_update()
        )
        call_res = await db.execute(call_stmt)
        call = call_res.scalar_one_or_none()

        if not call:
            logger.warning(f"Ingestion rejected: Call not found for call_sid '{payload.call_sid}' in organization '{org_uuid}'.")
            raise AppException(
                message=f"Call session not found for call_sid '{payload.call_sid}' in organization '{org_uuid}'.",
                status_code=status.HTTP_404_NOT_FOUND,
                error_code="CALL_NOT_FOUND",
                details={"call_sid": payload.call_sid, "organization_id": str(org_uuid)},
            )

        try:
            # 1. Update Call lifecycle fields
            if payload.status:
                call.status = payload.status
                if payload.status in ("completed", "failed", "transferred") and not call.ended_at:
                    call.ended_at = payload.ended_at or datetime.now(timezone.utc)
            if payload.duration_seconds is not None:
                call.duration_seconds = max(call.duration_seconds or 0, payload.duration_seconds)
            if payload.recording_url:
                call.recording_url = payload.recording_url
                call.recording_status = "available"
            if payload.recording_status:
                call.recording_status = payload.recording_status
            if payload.recording_sid:
                call.recording_sid = payload.recording_sid
            if payload.disconnect_reason:
                call.disconnect_reason = payload.disconnect_reason
            if payload.language_detected:
                call.language_detected = payload.language_detected
            if payload.metadata:
                curr_meta = dict(call.metadata_ or {})
                curr_meta.update(payload.metadata)
                call.metadata_ = curr_meta
            call.updated_at = datetime.now(timezone.utc)

            # 2. Persist Transcripts (Idempotent by turn_index; avoids duplicate rows)
            transcripts_count = 0
            if payload.transcripts:
                tr_stmt = select(CallTranscript).where(CallTranscript.call_id == call.id)
                tr_res = await db.execute(tr_stmt)
                existing_transcripts = {t.turn_index: t for t in tr_res.scalars().all()}

                for turn in payload.transcripts:
                    if turn.turn_index in existing_transcripts:
                        existing_t = existing_transcripts[turn.turn_index]
                        existing_t.speaker = turn.speaker
                        existing_t.message = turn.message
                        if turn.language:
                            existing_t.language = turn.language
                        if turn.confidence is not None:
                            existing_t.confidence = turn.confidence
                        if turn.audio_timestamp_offset_ms is not None:
                            existing_t.audio_timestamp_offset_ms = turn.audio_timestamp_offset_ms
                        if turn.latency_ms is not None:
                            existing_t.latency_ms = turn.latency_ms
                    else:
                        new_transcript = CallTranscript(
                            id=uuid4(),
                            call_id=call.id,
                            organization_id=call.organization_id,
                            speaker=turn.speaker,
                            message=turn.message,
                            turn_index=turn.turn_index,
                            language=turn.language,
                            confidence=turn.confidence,
                            audio_timestamp_offset_ms=turn.audio_timestamp_offset_ms,
                            latency_ms=turn.latency_ms,
                        )
                        db.add(new_transcript)
                        existing_transcripts[turn.turn_index] = new_transcript
                    transcripts_count += 1

            # 3. Persist Call Summary (Idempotent by call_id)
            has_summary = False
            if payload.summary:
                sum_stmt = select(CallSummary).where(CallSummary.call_id == call.id)
                sum_res = await db.execute(sum_stmt)
                existing_sum = sum_res.scalar_one_or_none()

                if existing_sum:
                    existing_sum.summary = payload.summary.summary
                    existing_sum.sentiment = payload.summary.sentiment
                    existing_sum.intent = payload.summary.intent
                    existing_sum.key_topics = payload.summary.key_topics
                    existing_sum.action_items = payload.summary.action_items
                    existing_sum.caller_satisfaction_score = payload.summary.caller_satisfaction_score
                else:
                    new_summary = CallSummary(
                        id=uuid4(),
                        call_id=call.id,
                        organization_id=call.organization_id,
                        summary=payload.summary.summary,
                        sentiment=payload.summary.sentiment,
                        intent=payload.summary.intent,
                        key_topics=payload.summary.key_topics,
                        action_items=payload.summary.action_items,
                        caller_satisfaction_score=payload.summary.caller_satisfaction_score,
                    )
                    db.add(new_summary)
                has_summary = True

            # 4. Persist Extracted Lead (Idempotent by source_call_id and organization_id)
            has_lead = False
            if payload.lead:
                lead_stmt = (
                    select(Lead)
                    .where(
                        Lead.source_call_id == call.id,
                        Lead.organization_id == call.organization_id,
                    )
                    .with_for_update()
                )
                lead_res = await db.execute(lead_stmt)
                existing_lead = lead_res.scalar_one_or_none()

                if existing_lead:
                    if payload.lead.full_name:
                        existing_lead.full_name = payload.lead.full_name
                    if payload.lead.email:
                        existing_lead.email = payload.lead.email
                    if payload.lead.interested_course:
                        existing_lead.interested_course = payload.lead.interested_course
                    if payload.lead.qualification:
                        existing_lead.qualification = payload.lead.qualification
                    if payload.lead.preferred_batch:
                        existing_lead.preferred_batch = payload.lead.preferred_batch
                    if payload.lead.status:
                        existing_lead.status = payload.lead.status
                    if payload.lead.interest_level:
                        existing_lead.interest_level = payload.lead.interest_level
                    if payload.lead.lead_score:
                        existing_lead.lead_score = payload.lead.lead_score
                    if payload.lead.notes:
                        existing_lead.notes = payload.lead.notes
                    if payload.lead.extracted_data:
                        existing_lead.extracted_data = payload.lead.extracted_data
                    existing_lead.updated_at = datetime.now(timezone.utc)
                else:
                    new_lead = Lead(
                        id=uuid4(),
                        organization_id=call.organization_id,
                        source_call_id=call.id,
                        phone_number=payload.lead.phone_number,
                        full_name=payload.lead.full_name,
                        email=payload.lead.email,
                        interested_course=payload.lead.interested_course,
                        qualification=payload.lead.qualification,
                        preferred_batch=payload.lead.preferred_batch,
                        status=payload.lead.status,
                        interest_level=payload.lead.interest_level,
                        lead_score=payload.lead.lead_score,
                        notes=payload.lead.notes,
                        extracted_data=payload.lead.extracted_data,
                    )
                    db.add(new_lead)
                has_lead = True

            # Single atomic commit for the complete post-call ingestion transaction
            await db.commit()
            break

        except IntegrityError as integ_exc:
            await db.rollback()
            if attempt == 0:
                logger.warning(
                    f"Concurrent ingestion race detected for call_sid={payload.call_sid}, retrying idempotently: {integ_exc}"
                )
                await asyncio.sleep(0.02)
                continue
            logger.error(f"Atomic call ingestion failed for call_sid={payload.call_sid}, rolled back: {integ_exc}")
            raise AppException(
                message=f"Atomic post-call ingestion failed: {integ_exc!s}",
                status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
                error_code="INGESTION_TRANSACTION_FAILED",
                details={"call_sid": payload.call_sid, "call_id": str(call_uuid if call_uuid else payload.call_sid)},
            ) from integ_exc

        except Exception as exc:
            await db.rollback()
            logger.error(f"Atomic call ingestion failed for call_sid={payload.call_sid}, rolled back: {exc}")
            raise AppException(
                message=f"Atomic post-call ingestion failed: {exc!s}",
                status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
                error_code="INGESTION_TRANSACTION_FAILED",
                details={"call_sid": payload.call_sid, "call_id": str(call_uuid if call_uuid else payload.call_sid)},
            ) from exc

    assert call is not None

    logger.info(
        f"Atomic post-call ingestion completed: call_id={call.id}, transcripts={transcripts_count}, "
        f"summary={has_summary}, lead={has_lead}, duration={call.duration_seconds}s"
    )

    return SuccessResponse(
        success=True,
        data=InternalCallIngestResponse(
            call_id=call.id,
            organization_id=call.organization_id,
            provider_call_id=call.provider_call_id,
            status=call.status,
            transcripts_count=transcripts_count,
            has_summary=has_summary,
            has_lead=has_lead,
            duration_seconds=call.duration_seconds,
            recording_url=call.recording_url,
        ),
        message="Post-call session ingested atomically.",
    )


# ==============================================================================
# Backward-Compatibility Granular Routes
# ==============================================================================


@router.post(
    "/calls/{call_id}/transcripts",
    response_model=SuccessResponse[InternalTranscriptTurnResponse],
    status_code=status.HTTP_201_CREATED,
    dependencies=[Depends(verify_internal_service_key)],
)
async def add_transcript_turn(
    call_id: str,
    payload: InternalTranscriptTurnRequest,
    db: AsyncSession = Depends(get_db),
) -> SuccessResponse[InternalTranscriptTurnResponse]:
    """Append or idempotently update turn-by-turn speech transcript for a call session."""
    call_uuid = parse_uuid_safely(call_id)
    call_stmt = select(Call).where(
        or_(Call.id == call_uuid, Call.provider_call_id == str(call_id))
    )
    call_res = await db.execute(call_stmt)
    call = call_res.scalar_one_or_none()
    if not call:
        raise AppException(
            message=f"Call session '{call_id}' not found.",
            status_code=status.HTTP_404_NOT_FOUND,
            error_code="CALL_NOT_FOUND",
            details={"call_id": str(call_id)},
        )

    # Check for duplicate turn index (idempotency)
    tr_stmt = select(CallTranscript).where(
        CallTranscript.call_id == call.id,
        CallTranscript.turn_index == payload.turn_index,
    )
    tr_res = await db.execute(tr_stmt)
    existing_tr = tr_res.scalar_one_or_none()

    if existing_tr:
        existing_tr.message = payload.message
        if payload.language:
            existing_tr.language = payload.language
        if payload.confidence is not None:
            existing_tr.confidence = payload.confidence
        await db.commit()
        await db.refresh(existing_tr)
        return SuccessResponse(
            success=True,
            data=InternalTranscriptTurnResponse(
                id=existing_tr.id,
                call_id=existing_tr.call_id,
                turn_index=existing_tr.turn_index,
                speaker=existing_tr.speaker,
                message=existing_tr.message,
            ),
            message="Transcript turn updated successfully.",
        )

    transcript = CallTranscript(
        id=uuid4(),
        call_id=call.id,
        organization_id=call.organization_id,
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
        data=InternalTranscriptTurnResponse(
            id=transcript.id,
            call_id=transcript.call_id,
            turn_index=transcript.turn_index,
            speaker=transcript.speaker,
            message=transcript.message,
        ),
        message="Transcript turn persisted successfully.",
    )


@router.post(
    "/calls/{call_id}/summary",
    response_model=SuccessResponse[InternalCallSummaryResponse],
    status_code=status.HTTP_201_CREATED,
    dependencies=[Depends(verify_internal_service_key)],
)
async def save_call_summary(
    call_id: str,
    payload: InternalCallSummaryRequest,
    db: AsyncSession = Depends(get_db),
) -> SuccessResponse[InternalCallSummaryResponse]:
    """Persist or update post-call AI analysis summary for a call session."""
    call_uuid = parse_uuid_safely(call_id)
    call_stmt = select(Call).where(
        or_(Call.id == call_uuid, Call.provider_call_id == str(call_id))
    )
    call_res = await db.execute(call_stmt)
    call = call_res.scalar_one_or_none()
    if not call:
        raise AppException(
            message=f"Call session '{call_id}' not found.",
            status_code=status.HTTP_404_NOT_FOUND,
            error_code="CALL_NOT_FOUND",
            details={"call_id": str(call_id)},
        )

    sum_stmt = select(CallSummary).where(CallSummary.call_id == call.id)
    sum_res = await db.execute(sum_stmt)
    existing_sum = sum_res.scalar_one_or_none()

    if existing_sum:
        existing_sum.summary = payload.summary
        existing_sum.sentiment = payload.sentiment
        existing_sum.intent = payload.intent
        existing_sum.key_topics = payload.key_topics
        existing_sum.action_items = payload.action_items
        existing_sum.caller_satisfaction_score = payload.caller_satisfaction_score
        await db.commit()
        await db.refresh(existing_sum)
        return SuccessResponse(
            success=True,
            data=InternalCallSummaryResponse(
                id=existing_sum.id,
                call_id=existing_sum.call_id,
                summary=existing_sum.summary,
            ),
            message="Call summary updated successfully.",
        )

    summary = CallSummary(
        id=uuid4(),
        call_id=call.id,
        organization_id=call.organization_id,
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
        data=InternalCallSummaryResponse(
            id=summary.id,
            call_id=summary.call_id,
            summary=summary.summary,
        ),
        message="Call summary persisted successfully.",
    )


@router.post(
    "/calls/{call_id}/lead",
    response_model=SuccessResponse[InternalLeadResponse],
    status_code=status.HTTP_201_CREATED,
    dependencies=[Depends(verify_internal_service_key)],
)
async def save_call_lead(
    call_id: str,
    payload: InternalLeadRequest,
    db: AsyncSession = Depends(get_db),
) -> SuccessResponse[InternalLeadResponse]:
    """Persist or update lead extracted from Voice Engine linked to call session."""
    call_uuid = parse_uuid_safely(call_id)
    call_stmt = select(Call).where(
        or_(Call.id == call_uuid, Call.provider_call_id == str(call_id))
    )
    call_res = await db.execute(call_stmt)
    call = call_res.scalar_one_or_none()
    if not call:
        raise AppException(
            message=f"Call session '{call_id}' not found.",
            status_code=status.HTTP_404_NOT_FOUND,
            error_code="CALL_NOT_FOUND",
            details={"call_id": str(call_id)},
        )

    lead_stmt = select(Lead).where(Lead.source_call_id == call.id)
    lead_res = await db.execute(lead_stmt)
    existing_lead = lead_res.scalar_one_or_none()

    if existing_lead:
        if payload.full_name:
            existing_lead.full_name = payload.full_name
        if payload.email:
            existing_lead.email = payload.email
        if payload.interested_course:
            existing_lead.interested_course = payload.interested_course
        if payload.qualification:
            existing_lead.qualification = payload.qualification
        if payload.preferred_batch:
            existing_lead.preferred_batch = payload.preferred_batch
        if payload.status:
            existing_lead.status = payload.status
        if payload.interest_level:
            existing_lead.interest_level = payload.interest_level
        if payload.lead_score:
            existing_lead.lead_score = payload.lead_score
        if payload.notes:
            existing_lead.notes = payload.notes
        if payload.extracted_data:
            existing_lead.extracted_data = payload.extracted_data
        await db.commit()
        await db.refresh(existing_lead)
        return SuccessResponse(
            success=True,
            data=InternalLeadResponse(
                id=existing_lead.id,
                organization_id=existing_lead.organization_id,
                source_call_id=existing_lead.source_call_id,
                phone_number=existing_lead.phone_number,
                full_name=existing_lead.full_name,
            ),
            message="Lead updated successfully.",
        )

    lead = Lead(
        id=uuid4(),
        organization_id=call.organization_id,
        source_call_id=call.id,
        phone_number=payload.phone_number,
        full_name=payload.full_name,
        email=payload.email,
        interested_course=payload.interested_course,
        qualification=payload.qualification,
        preferred_batch=payload.preferred_batch,
        status=payload.status,
        interest_level=payload.interest_level,
        lead_score=payload.lead_score,
        notes=payload.notes,
        extracted_data=payload.extracted_data,
    )
    db.add(lead)
    await db.commit()
    await db.refresh(lead)

    return SuccessResponse(
        success=True,
        data=InternalLeadResponse(
            id=lead.id,
            organization_id=lead.organization_id,
            source_call_id=lead.source_call_id,
            phone_number=lead.phone_number,
            full_name=lead.full_name,
        ),
        message="Lead persisted successfully.",
    )


@router.patch(
    "/calls/{call_id}",
    response_model=SuccessResponse[InternalCallRegisterResponse],
    status_code=status.HTTP_200_OK,
    dependencies=[Depends(verify_internal_service_key)],
)
async def update_call_status(
    call_id: str,
    payload: InternalCallUpdateRequest,
    db: AsyncSession = Depends(get_db),
) -> SuccessResponse[InternalCallRegisterResponse]:
    """Finalize or update call session status, duration, recording URL, or metadata."""
    call_uuid = parse_uuid_safely(call_id)
    call_stmt = select(Call).where(
        or_(Call.id == call_uuid, Call.provider_call_id == str(call_id))
    )
    call_res = await db.execute(call_stmt)
    call = call_res.scalar_one_or_none()
    if not call:
        raise AppException(
            message=f"Call session '{call_id}' not found.",
            status_code=status.HTTP_404_NOT_FOUND,
            error_code="CALL_NOT_FOUND",
            details={"call_id": str(call_id)},
        )

    if payload.status:
        call.status = payload.status
        if payload.status in ("completed", "failed", "transferred") and not call.ended_at:
            call.ended_at = payload.ended_at or datetime.now(timezone.utc)
    if payload.duration_seconds is not None:
        call.duration_seconds = max(call.duration_seconds or 0, payload.duration_seconds)
    if payload.recording_url:
        call.recording_url = payload.recording_url
        call.recording_status = "available"
    if payload.recording_status:
        call.recording_status = payload.recording_status
    if payload.recording_sid:
        call.recording_sid = payload.recording_sid
    if payload.disconnect_reason:
        call.disconnect_reason = payload.disconnect_reason
    if payload.language_detected:
        call.language_detected = payload.language_detected
    if payload.metadata:
        curr_meta = dict(call.metadata_ or {})
        curr_meta.update(payload.metadata)
        call.metadata_ = curr_meta

    await db.commit()
    await db.refresh(call)

    return SuccessResponse(
        success=True,
        data=InternalCallRegisterResponse(
            call_id=call.id,
            organization_id=call.organization_id,
            agent_id=call.agent_id,
            provider_call_id=call.provider_call_id,
            caller_number=call.caller_number,
            receiver_number=call.receiver_number,
            status=call.status,
            direction=call.direction,
        ),
        message="Call session updated successfully.",
    )