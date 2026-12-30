"""
Edu-Voice-Ai — Internal Telephony & Voice Gateway Endpoints
Provides high-performance service-to-service DID resolution and call routing for Yasin's Voice Gateway.
"""

import re
from datetime import UTC
from datetime import datetime as dt
from typing import Any, Optional
from uuid import UUID, uuid4

from pydantic import BaseModel, Field

from app.core.config import settings
from app.core.exceptions import AppException
from app.core.logging import logger
from app.db.models.agent import Agent, AgentConfig
from app.db.models.call import Call
from app.db.models.organization import Organization
from app.db.models.phone import PhoneAssignment, PhoneNumber
from app.db.session import get_db, get_db_readonly
from app.dependencies.auth import verify_internal_service_key
from app.schemas.call import (
    CallAtomicIngestRequest,
    CallDetailResponse,
    CallRegisterRequest,
    CallResponse,
)
from app.schemas.common import SuccessResponse
from app.schemas.telephony import (
    DIDResolveRequest,
    DIDResolveResponse,
    HandoffConfig,
    OperatingHours,
    SpeechConfig,
)
from fastapi import APIRouter, Depends, status
from sqlalchemy import func, or_, select
from sqlalchemy.exc import IntegrityError, SQLAlchemyError
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import joinedload

router = APIRouter(prefix="/internal/telephony", tags=["Internal Telephony / Voice Gateway"])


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


_PLANS = ("standard", "premium")


async def _resolve_plan(db: AsyncSession, organization_id: UUID, custom_cfg: dict) -> str:
    """Calling plan (standard | premium) for TTS routing and the Exotel account.

    An agent can be pinned with custom_settings["plan"]; otherwise the organization's
    subscription tier in credit_wallets.plan decides. Anything unknown is standard.
    """
    pinned = str((custom_cfg or {}).get("plan") or "").strip().lower()
    if pinned in _PLANS:
        return pinned
    try:
        from app.db.models.credits import CreditWallet

        res = await db.execute(select(CreditWallet.plan).where(CreditWallet.organization_id == organization_id))
        plan = res.scalar_one_or_none() if hasattr(res, "scalar_one_or_none") else None
        plan = str(plan or "").strip().lower()
        return plan if plan in _PLANS else "standard"
    except Exception as exc:  # noqa: BLE001
        logger.debug(f"Plan lookup failed during resolve-did; using standard: {exc}")
        return "standard"


@router.post(
    "/resolve-did",
    response_model=SuccessResponse[DIDResolveResponse],
    status_code=status.HTTP_200_OK,
    dependencies=[Depends(verify_internal_service_key)],
)
async def resolve_did(
    payload: DIDResolveRequest,
    db: AsyncSession = Depends(get_db_readonly),  # noqa: B008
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
            .where(
                or_(
                    PhoneNumber.phone_number == normalized_number,
                    func.replace(PhoneNumber.phone_number, " ", "") == normalized_number,
                )
            )
            .options(
                joinedload(PhoneNumber.organization),
                joinedload(PhoneNumber.assignment).joinedload(PhoneAssignment.agent).joinedload(Agent.config),
            )
        )

        result = await db.execute(stmt)
        if hasattr(result, "unique"):
            result = result.unique()
        phone = result.scalar_one_or_none()
    except (SQLAlchemyError, OSError) as exc:
        logger.error(f"Database error during DID resolution for '{normalized_number}': {exc}")
        raise AppException(
            message="Authoritative database is currently unavailable. Please retry shortly.",
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            error_code="DATABASE_UNAVAILABLE",
            details={"phone_number": normalized_number},
        )

    # Step 1. Check DID Existence
    if not phone:
        logger.info(f"DID lookup failed: Phone number '{normalized_number}' not found.")
        raise AppException(
            message=f"The requested phone number '{normalized_number}' is not registered to any institution.",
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

    # Step 3b. Prepaid credits: refuse new calls once the balance is at/below -overdraft (only when enforced)
    from app.services.credits import can_accept_call
    if not await can_accept_call(db, phone.organization_id):
        logger.warning(f"DID lookup refused: organization '{phone.organization_id}' is out of call credits.")
        raise AppException(
            message="This institution's call credits are exhausted. Please recharge to resume calls.",
            status_code=status.HTTP_402_PAYMENT_REQUIRED,
            error_code="CREDITS_EXHAUSTED",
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

    # Step 7. Format canonical runtime response (enriching with callback/demo context if call_sid matches a scheduled callback)
    cb_reason: Optional[str] = None
    cb_topic: Optional[str] = None
    cb_summary: Optional[str] = None
    is_demo_call: bool = False
    visitor_name: Optional[str] = None
    override_lang: Optional[str] = None
    override_max_dur: Optional[int] = None

    if getattr(payload, "call_sid", None):
        try:
            from app.db.models.callback import Callback, CallbackAttempt

            cb_stmt = (
                select(Callback)
                .outerjoin(CallbackAttempt, CallbackAttempt.callback_id == Callback.id)
                .where(
                    or_(
                        Callback.last_provider_call_sid == payload.call_sid,
                        CallbackAttempt.provider_call_sid == payload.call_sid,
                    )
                )
                .limit(1)
            )
            cb_res = await db.execute(cb_stmt)
            if hasattr(cb_res, "scalars"):
                matched_cb = cb_res.scalars().first()
            else:
                matched_cb = None
            if matched_cb and getattr(matched_cb, "organization_id", None) == org.id:
                cb_reason = getattr(matched_cb, "callback_reason", None)
                cb_meta = getattr(matched_cb, "metadata_", None) or {}
                if isinstance(cb_meta, dict):
                    cb_topic = cb_meta.get("callback_topic") or cb_meta.get("topic")
                    cb_summary = cb_meta.get("callback_context_summary") or cb_meta.get("previous_summary") or cb_meta.get("notes")
                    is_demo_call = bool(cb_meta.get("is_demo_call", False) or cb_reason == "investor_demo")
                    visitor_name = cb_meta.get("visitor_name")
                    override_lang = cb_meta.get("preferred_language")
                    if cb_meta.get("max_duration_seconds"):
                        override_max_dur = int(cb_meta["max_duration_seconds"])
                    # Outbound list call: tell Maya why she is calling (the list's purpose)
                    if cb_reason == "lead_followup" and cb_meta.get("outbound_batch_id"):
                        from app.db.models.outbound import OutboundBatch
                        batch = await db.get(OutboundBatch, UUID(str(cb_meta["outbound_batch_id"])))
                        if batch and batch.organization_id == org.id:
                            cb_summary = batch.purpose
        except Exception as cb_lookup_err:
            logger.debug(f"Callback context lookup skipped during resolve-did: {cb_lookup_err}")

    custom_cfg = config.custom_settings if isinstance(config.custom_settings, dict) else {}
    voice_cfg = custom_cfg.get("voice_config", {}) if isinstance(custom_cfg, dict) else {}
    speech_config = SpeechConfig(
        primary_language=override_lang or config.primary_language,
        supported_languages=config.supported_languages,
        response_language_policy=custom_cfg.get("response_language_policy", "locked_with_explicit_switch"),
        allowed_switch_languages=custom_cfg.get("allowed_switch_languages", config.supported_languages),
        system_prompt=config.system_prompt,
        voice_id=config.voice_id or "ishita",
        voice_speed=float(config.voice_speed),
        allow_barge_in=config.allow_barge_in,
        vad_silence_threshold_ms=config.vad_silence_threshold_ms,
        welcome_message=None if (cb_reason or is_demo_call) else config.welcome_message,
        max_call_duration_seconds=override_max_dur or config.max_call_duration_seconds,
        callback_reason=cb_reason,
        callback_topic=cb_topic,
        callback_context_summary=cb_summary,
        is_demo_call=is_demo_call,
        visitor_name=visitor_name,
        ambient_profile=voice_cfg.get("ambient_profile", "natural_office"),
        ambient_enabled=voice_cfg.get("ambient_enabled", True),
        custom_settings=custom_cfg,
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

    plan = await _resolve_plan(db, org.id, custom_cfg)

    response_data = DIDResolveResponse(
        found=True,
        plan=plan,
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


def _inbound_insert(payload, did):
    """Validate route and create the dashboard row in one round trip.
    Duplicate SIDs fall through to the original metadata reconciliation.
    """
    from sqlalchemy import literal
    from sqlalchemy.dialects.postgresql import insert, JSONB
    source = (
        select(
            literal(uuid4()), Organization.id, Agent.id, PhoneNumber.id,
            literal(payload.call_sid), literal(payload.caller_number), literal(payload.receiver_number),
            literal(payload.direction), literal(payload.status), literal(payload.started_at or dt.now(UTC)),
            literal(0), literal(False), literal(payload.metadata or {}, type_=JSONB)
        )
        .select_from(Organization)
        .join(Agent, Agent.organization_id == Organization.id)
        .join(PhoneNumber, PhoneNumber.organization_id == Organization.id)
        .join(PhoneAssignment, (PhoneAssignment.phone_number_id == PhoneNumber.id)
              & (PhoneAssignment.agent_id == Agent.id))
        .where(Organization.id == payload.organization_id, Organization.is_active.is_(True),
               Agent.id == payload.agent_id, Agent.is_active.is_(True),
               PhoneNumber.phone_number == did, PhoneNumber.status == "active",
               PhoneAssignment.is_active.is_(True))
        .limit(1)
    )
    return (insert(Call).from_select(
        ["id", "organization_id", "agent_id", "phone_number_id", "provider_call_id",
         "caller_number", "receiver_number", "direction", "status", "started_at",
         "duration_seconds", "transferred_to_human", "metadata"], source, include_defaults=False)
        .on_conflict_do_nothing(index_elements=["organization_id", "provider_call_id"])
        .returning(Call))


def _fast_routes():
    import json
    from pathlib import Path
    path = Path(__file__).with_name("fast_inbound.json")
    return json.loads(path.read_text()) if path.is_file() else {}


_FAST_INBOUND = _fast_routes()


@router.post(
    "/register-call",
    response_model=SuccessResponse[CallResponse],
    status_code=status.HTTP_201_CREATED,
    dependencies=[Depends(verify_internal_service_key)],
)
async def register_call_internal(
    payload: CallRegisterRequest,
    db: AsyncSession = Depends(get_db),  # noqa: B008
) -> SuccessResponse[CallResponse]:
    """
    Service-to-Service Inbound Call Start Registration Endpoint.
    Invoked by Voice Gateway immediately after DID resolution succeeds.
    Registers the call with status='in_progress' so the active call is immediately visible
    in the tenant's Callwise dashboard.
    Idempotent: duplicate calls for same provider_call_id return existing record without raising errors.
    Protected via X-Internal-Service-Key.
    """
    # 0. Outbound Restriction for V1 (Permits authorized scheduled callbacks / demo calls)
    req_direction = (payload.direction or "inbound").strip().lower()
    if req_direction == "outbound":
        meta_dict = payload.metadata if isinstance(payload.metadata, dict) else {}
        is_scheduled_cb = bool(meta_dict.get("is_scheduled_callback")) or str(
            meta_dict.get("call_direction", "")
        ).lower() in ("callback", "outbound-api", "outbound-dial")
        if not is_scheduled_cb and payload.call_sid:
            try:
                from app.db.models.callback import CallbackAttempt

                cb_att_res = await db.execute(
                    select(CallbackAttempt.id).where(CallbackAttempt.provider_call_sid == payload.call_sid).limit(1)
                )
                is_scheduled_cb = cb_att_res.scalar_one_or_none() is not None
            except Exception:
                is_scheduled_cb = False
        if not is_scheduled_cb:
            if settings.VERSION.startswith("1."):
                raise AppException(
                    message="Outbound calls are strictly prohibited in Callwise V1.",
                    status_code=status.HTTP_403_FORBIDDEN,
                    error_code="OUTBOUND_CALLS_DISABLED_IN_V1",
                )
            if not settings.is_outbound_calls_allowed:
                raise AppException(
                    message="Outbound calling is currently disabled.",
                    status_code=status.HTTP_403_FORBIDDEN,
                    error_code="OUTBOUND_CALLS_DISABLED",
                )

    if req_direction == "inbound" and payload.call_sid:
        route = _FAST_INBOUND.get(f"{payload.organization_id}/{payload.agent_id}")
        if route and payload.receiver_number and payload.receiver_number.lower() != "unknown" and normalize_did(payload.receiver_number) == route:
            registered = (await db.execute(_inbound_insert(payload, route))).scalar_one_or_none()
            if registered is not None:
                result = CallResponse.model_validate(registered)
                await db.commit()
                return SuccessResponse(success=True, data=result, message="Inbound call registered successfully with status 'in_progress'.")

    # 1. Check if call with same provider_call_id already exists in organization
    existing_stmt = select(Call).where(
        Call.organization_id == payload.organization_id,
        Call.provider_call_id == payload.call_sid,
    )
    existing_res = await db.execute(existing_stmt)
    existing_call = existing_res.scalar_one_or_none()

    if existing_call:
        if payload.agent_id:
            existing_call.agent_id = payload.agent_id
        if payload.caller_number != "unknown":
            existing_call.caller_number = payload.caller_number
        if payload.receiver_number != "unknown":
            existing_call.receiver_number = payload.receiver_number
        if payload.metadata:
            meta = dict(existing_call.metadata_ or {})
            meta.update(payload.metadata)
            existing_call.metadata_ = meta
        await db.commit()
        await db.refresh(existing_call)
        return SuccessResponse(
            success=True,
            data=CallResponse.model_validate(existing_call),
            message="Call session already registered, state synchronized.",
        )

    # 2. Check tenant organization exists and is active
    org = await db.get(Organization, payload.organization_id)
    if not org:
        raise AppException(
            message=f"Organization '{payload.organization_id}' does not exist.",
            status_code=status.HTTP_404_NOT_FOUND,
            error_code="ORGANIZATION_NOT_FOUND",
        )
    if not org.is_active:
        raise AppException(
            message=f"Organization '{payload.organization_id}' is inactive.",
            status_code=status.HTTP_403_FORBIDDEN,
            error_code="ORGANIZATION_INACTIVE",
        )

    # 3. Verify resolved DID belongs to organization and is active
    resolved_phone_id = payload.phone_number_id
    if payload.receiver_number and payload.receiver_number.lower() != "unknown":
        normalized_receiver = normalize_did(payload.receiver_number)
        phone_stmt = select(PhoneNumber).where(
            or_(
                PhoneNumber.phone_number == normalized_receiver,
                func.replace(PhoneNumber.phone_number, " ", "") == normalized_receiver,
            )
        )
        phone_res = await db.execute(phone_stmt)
        phone = phone_res.scalar_one_or_none()
        if not phone:
            raise AppException(
                message=f"Phone number '{normalized_receiver}' is not registered to any institution.",
                status_code=status.HTTP_404_NOT_FOUND,
                error_code="DID_NOT_FOUND",
            )
        if phone.organization_id != payload.organization_id:
            raise AppException(
                message=f"Phone number '{normalized_receiver}' does not belong to organization '{payload.organization_id}'.",
                status_code=status.HTTP_403_FORBIDDEN,
                error_code="DID_ORGANIZATION_MISMATCH",
            )
        if phone.status != "active":
            raise AppException(
                message=f"Phone number '{normalized_receiver}' is {phone.status}.",
                status_code=status.HTTP_403_FORBIDDEN,
                error_code="DID_INACTIVE",
            )
        resolved_phone_id = phone.id

    # 4. Verify assigned Agent belongs to organization and is active
    if payload.agent_id:
        agent = await db.get(Agent, payload.agent_id)
        if not agent:
            raise AppException(
                message=f"Agent '{payload.agent_id}' does not exist.",
                status_code=status.HTTP_404_NOT_FOUND,
                error_code="AGENT_NOT_FOUND",
            )
        if agent.organization_id != payload.organization_id:
            raise AppException(
                message=f"Agent '{payload.agent_id}' does not belong to organization '{payload.organization_id}'.",
                status_code=status.HTTP_403_FORBIDDEN,
                error_code="AGENT_ORGANIZATION_MISMATCH",
            )
        if not agent.is_active:
            raise AppException(
                message=f"Agent '{payload.agent_id}' is inactive.",
                status_code=status.HTTP_403_FORBIDDEN,
                error_code="AGENT_INACTIVE",
            )

    # 5. Insert new in_progress Call record with transaction savepoint / rollback recovery
    call = Call(
        organization_id=payload.organization_id,
        agent_id=payload.agent_id,
        phone_number_id=resolved_phone_id,
        provider_call_id=payload.call_sid,
        caller_number=payload.caller_number,
        receiver_number=payload.receiver_number,
        direction=payload.direction,
        status=payload.status,
        started_at=payload.started_at or dt.now(UTC),
        metadata_=payload.metadata or {},
    )

    try:
        # Use a transaction savepoint if available to isolate concurrent duplicate uniqueness collisions
        if hasattr(db, "begin_nested"):
            async with db.begin_nested():
                db.add(call)
                await db.flush()
        else:
            db.add(call)
            if hasattr(db, "flush"):
                await db.flush()
        await db.commit()
        await db.refresh(call)
        return SuccessResponse(
            success=True,
            data=CallResponse.model_validate(call),
            message="Inbound call registered successfully with status 'in_progress'.",
        )
    except IntegrityError as err:
        # IntegrityError represents a constraint or uniqueness collision (e.g. concurrent race on provider_call_id).
        # When db.begin_nested() is used, the nested context manager safely rolls back to the savepoint
        # leaving the outer transaction and any transaction-local tenant context intact.
        if not hasattr(db, "begin_nested"):
            await db.rollback()
        # Fallback check in case of concurrent insert race condition on unique provider_call_id
        race_res = await db.execute(existing_stmt)
        race_call = race_res.scalar_one_or_none()
        if race_call:
            await db.commit()
            return SuccessResponse(
                success=True,
                data=CallResponse.model_validate(race_call),
                message="Call session already registered, state synchronized.",
            )
        # If no existing call was found to reconcile the integrity violation, roll back outer transaction
        await db.rollback()
        logger.error(f"Integrity violation during call registration: {err}")
        raise AppException(
            message=f"Failed to register call session due to integrity violation: {err}",
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            error_code="DATABASE_ERROR",
            details={"call_sid": payload.call_sid},
        )
    except SQLAlchemyError as err:
        # Genuine database / connection / IO failures abort the transaction immediately without duplicate fallback
        await db.rollback()
        logger.error(f"Database error during call registration: {err}")
        raise AppException(
            message=f"Failed to register call session: {err}",
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            error_code="DATABASE_ERROR",
            details={"call_sid": payload.call_sid},
        )


@router.post("/ingest-call", response_model=SuccessResponse[CallDetailResponse], status_code=status.HTTP_201_CREATED)
async def ingest_call_internal(
    payload: CallAtomicIngestRequest,
    db: AsyncSession = Depends(get_db),  # noqa: B008
    _: None = Depends(verify_internal_service_key),
) -> SuccessResponse[CallDetailResponse]:
    """
    Service-to-Service Atomic Post-Call Ingestion Endpoint for Voice Gateway & Voice Engine.
    Authenticated via X-Internal-Service-Key. Idempotent on call_sid.
    """
    from app.api.v1.calls import ingest_call_atomic

    org_id = payload.organization_id
    if not org_id and payload.receiver_number:
        try:
            normalized = normalize_did(payload.receiver_number)
            phone_res = await db.execute(select(PhoneNumber).where(PhoneNumber.phone_number == normalized))
            phone = phone_res.scalar_one_or_none()
            if phone:
                org_id = phone.organization_id
        except (SQLAlchemyError, AppException):
            logger.debug("Organization lookup skipped during ingest")

    if not org_id and payload.call_sid:
        existing_call_res = await db.execute(select(Call).where(Call.provider_call_id == payload.call_sid))
        existing_call = existing_call_res.scalars().first()
        if existing_call:
            org_id = existing_call.organization_id

    if not org_id:
        raise AppException(
            message="organization_id is required, receiver_number must map to a registered DID, or call_sid must match an existing call.",
            status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
            error_code="ORGANIZATION_REQUIRED",
        )

    result = await ingest_call_atomic(organization_id=org_id, payload=payload, db=db, auth=None)

    # Prepaid credits: charge the call once its duration is known (idempotent, never blocks ingestion).
    if payload.call_sid:
        from app.services.credits import charge_call_safely
        ingested = (await db.execute(
            select(Call).where(Call.organization_id == org_id, Call.provider_call_id == payload.call_sid)
        )).scalars().first()
        if ingested:
            await charge_call_safely(db, ingested)
            # What happened on the call (interested / not interested / opted out / dropped...) + do-not-call list.
            from app.services.call_outcome import apply_call_outcome_safely
            await apply_call_outcome_safely(db, ingested)
    return result


class CallSessionUpdateInternalRequest(BaseModel):
    status: Optional[str] = None
    duration_seconds: Optional[int] = None
    recording_url: Optional[str] = None
    recording_status: Optional[str] = None
    recording_sid: Optional[str] = None
    disconnect_reason: Optional[str] = None
    language_detected: Optional[str] = None
    ended_at: Optional[Any] = None
    metadata: Optional[dict[str, Any]] = None


@router.patch(
    "/calls/{call_identifier}",
    response_model=SuccessResponse[dict[str, Any]],
    status_code=status.HTTP_200_OK,
    dependencies=[Depends(verify_internal_service_key)],
)
async def update_call_internal(
    call_identifier: str,
    payload: CallSessionUpdateInternalRequest,
    db: AsyncSession = Depends(get_db),
) -> SuccessResponse[dict[str, Any]]:
    """
    Authoritative service-to-service endpoint for updating call session metrics,
    recording metadata, and status. Authenticated via X-Internal-Service-Key.
    Lookup supports Call UUID and Exotel provider CallSid.
    """
    call: Optional[Call] = None
    try:
        call_uuid = UUID(call_identifier)
        stmt = select(Call).where(Call.id == call_uuid)
        res = await db.execute(stmt)
        call = res.scalar_one_or_none()
    except (ValueError, TypeError):
        pass

    if not call:
        stmt = select(Call).where(Call.provider_call_id == call_identifier)
        res = await db.execute(stmt)
        call = res.scalar_one_or_none()

    if not call:
        raise AppException(
            message=f"Call '{call_identifier}' not found for internal update.",
            status_code=status.HTTP_404_NOT_FOUND,
            error_code="CALL_NOT_FOUND",
        )

    if payload.recording_url:
        call.recording_url = payload.recording_url
    if payload.duration_seconds is not None:
        call.duration_seconds = max(call.duration_seconds or 0, payload.duration_seconds)
    if payload.status and call.status != "completed":
        call.status = payload.status
    if payload.disconnect_reason and not call.disconnect_reason:
        call.disconnect_reason = payload.disconnect_reason
    if payload.language_detected and not call.language_detected:
        call.language_detected = payload.language_detected

    if payload.metadata or payload.recording_sid or payload.recording_url:
        existing_meta = dict(call.metadata_ or {})
        if payload.metadata:
            existing_meta.update(payload.metadata)
        if payload.recording_url:
            recs = dict(existing_meta.get("recordings") or {})
            recs["voicebot"] = {
                "url": payload.recording_url,
                "source": "exotel_voicebot",
                "status": "available",
            }
            if payload.recording_sid:
                recs["voicebot"]["sid"] = payload.recording_sid
            existing_meta["recordings"] = recs
            existing_meta["recording_url"] = payload.recording_url
        if payload.recording_sid and "stream_sid" not in existing_meta:
            existing_meta["stream_sid"] = payload.recording_sid
        call.metadata_ = existing_meta

    await db.commit()
    await db.refresh(call)

    # Prepaid credits: charge (or top up the charge for) this call now that its duration may be final.
    from app.services.credits import charge_call_safely
    await charge_call_safely(db, call)
    if (call.status or "").lower() in ("completed", "no_answer", "busy", "failed", "canceled"):
        from app.services.call_outcome import apply_call_outcome_safely
        await apply_call_outcome_safely(db, call)

    return SuccessResponse(
        success=True,
        message="Call session updated successfully.",
        data={
            "call_id": str(call.id),
            "provider_call_id": call.provider_call_id,
            "status": call.status,
            "recording_url": call.recording_url,
            "duration_seconds": call.duration_seconds,
        },
    )


# ==============================================================================
# HUMAN HANDOFF RESOLUTION & LIFECYCLE TRACKING ENDPOINTS
# ==============================================================================

from pydantic import BaseModel, Field
from typing import Optional, Any
from uuid import UUID, uuid4
from app.db.models.call import CallHandoff
from app.db.models.organization import OrganizationMember
from app.db.models.profile import Profile
from app.db.models.handoff import (
    OrganizationHandoffConfig,
    HandoffCounselor,
    HandoffCounselorGroup,
    HandoffGroupMember,
    CallHandoffAttempt,
)


class HandoffResolveInternalRequest(BaseModel):
    call_id: str
    organization_id: str
    agent_id: str
    requested_role: str = "admission_counselor"
    requested_department: str = "admissions"
    requested_staff_id: Optional[str] = None
    caller_phone_number: Optional[str] = None
    reason: str = "caller_requested_human"
    confidence: Optional[float] = None


class HandoffStaffInternalData(BaseModel):
    eligible: bool
    handoff_id: Optional[str] = None
    organization_id: Optional[str] = None
    agent_id: Optional[str] = None
    staff_member_id: Optional[str] = None
    staff_name: Optional[str] = None
    staff_role: Optional[str] = None
    staff_department: Optional[str] = None
    destination_phone_number: Optional[str] = None
    ordered_destinations: list[str] = Field(default_factory=list)
    destination_details: list[dict[str, Any]] = Field(default_factory=list)
    transfer_timeout_seconds: int = 25
    announcement_message: Optional[str] = None
    holding_announcement: Optional[str] = None
    error_code: Optional[str] = None
    fallback_action: Optional[str] = None
    fallback_message: Optional[str] = None


class HandoffStatusInternalRequest(BaseModel):
    handoff_id: Optional[str] = None
    call_id: str
    organization_id: str
    status: str = Field(..., description="One of: initiated, ringing, answered, completed, busy, no_answer, failed, canceled, bridged")
    provider_transfer_sid: Optional[str] = None
    staff_member_id: Optional[str] = None
    duration_seconds: Optional[int] = None
    failure_reason: Optional[str] = None
    dialed_number: Optional[str] = None
    dial_call_status: Optional[str] = None
    attempt_priority: Optional[int] = None


@router.post(
    "/resolve-handoff",
    response_model=SuccessResponse[HandoffStaffInternalData],
    status_code=status.HTTP_200_OK,
    dependencies=[Depends(verify_internal_service_key)],
)
async def resolve_handoff_internal(
    payload: HandoffResolveInternalRequest,
    db: AsyncSession = Depends(get_db),
) -> SuccessResponse[HandoffStaffInternalData]:
    """
    Authoritative internal service endpoint to resolve an eligible human counselor
    for mid-call transfer. Strictly enforces tenant isolation, agent handoff settings,
    and Indian E.164 phone number normalization. Never accepts caller-supplied target numbers.
    """
    default_fallback_msg = (
        "All our admission counselors are currently assisting other callers. "
        "Your contact details and inquiry have been noted for our admissions team to follow up."
    )

    try:
        org_uuid = UUID(str(payload.organization_id))
    except (ValueError, TypeError):
        return SuccessResponse(
            success=True,
            message="Invalid organization_id",
            data=HandoffStaffInternalData(
                eligible=False,
                error_code="INVALID_ORGANIZATION",
                fallback_action="ai_announcement",
                fallback_message=default_fallback_msg,
            ),
        )

    org = await db.get(Organization, org_uuid)
    if not org or not org.is_active:
        return SuccessResponse(
            success=True,
            message="Organization not found or inactive",
            data=HandoffStaffInternalData(
                eligible=False,
                organization_id=str(org_uuid),
                error_code="ORGANIZATION_INACTIVE",
                fallback_action="ai_announcement",
                fallback_message=default_fallback_msg,
            ),
        )

    agent = None
    agent_cfg = None
    try:
        agent_uuid = UUID(str(payload.agent_id))
        stmt = (
            select(Agent)
            .options(joinedload(Agent.config))
            .where(Agent.id == agent_uuid, Agent.organization_id == org_uuid)
        )
        res = await db.execute(stmt)
        agent = res.scalars().first()
        if agent:
            agent_cfg = agent.config
    except (ValueError, TypeError):
        agent_uuid = None

    if not agent or not agent.is_active:
        return SuccessResponse(
            success=True,
            message="Agent not found or inactive for organization",
            data=HandoffStaffInternalData(
                eligible=False,
                organization_id=str(org_uuid),
                error_code="AGENT_INACTIVE",
                fallback_action="ai_announcement",
                fallback_message=default_fallback_msg,
            ),
        )

    # 0. Check OrganizationHandoffConfig first (Customer Handoff Feature)
    handoff_cfg_stmt = (
        select(OrganizationHandoffConfig)
        .options(
            joinedload(OrganizationHandoffConfig.direct_counselor),
            joinedload(OrganizationHandoffConfig.counselor_group)
            .joinedload(HandoffCounselorGroup.members)
            .joinedload(HandoffGroupMember.counselor),
        )
        .where(OrganizationHandoffConfig.organization_id == org_uuid)
    )
    handoff_cfg_res = await db.execute(handoff_cfg_stmt)
    org_handoff_cfg = handoff_cfg_res.scalars().first()

    if org_handoff_cfg is not None and isinstance(org_handoff_cfg, OrganizationHandoffConfig):
        if not org_handoff_cfg.enabled:
            return SuccessResponse(
                success=True,
                message="Human counselor handoff is disabled for this organization",
                data=HandoffStaffInternalData(
                    eligible=False,
                    organization_id=str(org_uuid),
                    agent_id=str(agent.id) if agent else None,
                    error_code="HANDOFF_DISABLED",
                    fallback_action=org_handoff_cfg.fallback_action or "ai_announcement",
                    fallback_message=org_handoff_cfg.fallback_message or default_fallback_msg,
                ),
            )
    elif agent_cfg and not agent_cfg.human_handoff_enabled:
        return SuccessResponse(
            success=True,
            message="Human handoff is disabled for this agent",
            data=HandoffStaffInternalData(
                eligible=False,
                organization_id=str(org_uuid),
                agent_id=str(agent.id),
                error_code="HANDOFF_DISABLED",
                fallback_action="ai_announcement",
                fallback_message="Human counselor transfer is not enabled for this line.",
            ),
        )

    # Look up matching Call record (by UUID id or provider_call_id)
    matched_call: Optional[Call] = None
    try:
        call_uuid = UUID(str(payload.call_id))
        c_res = await db.execute(
            select(Call).where(Call.id == call_uuid, Call.organization_id == org_uuid)
        )
        matched_call = c_res.scalars().first()
    except (ValueError, TypeError):
        pass

    if not matched_call:
        c_res = await db.execute(
            select(Call).where(
                Call.provider_call_id == payload.call_id,
                Call.organization_id == org_uuid,
            )
        )
        matched_call = c_res.scalars().first()

    # Pre-fetch organization DIDs to prevent routing back to inbound line
    dids_stmt = select(PhoneNumber.phone_number).where(
        PhoneNumber.organization_id == org_uuid
    )
    dids_res = await db.execute(dids_stmt)
    org_dids = set()
    for (num,) in dids_res.all():
        if num:
            try:
                org_dids.add(normalize_did(num))
            except Exception:
                org_dids.add(num.strip())

    # Caller normalized phone to prevent routing back to caller themselves
    caller_phone_norm: Optional[str] = None
    if payload.caller_phone_number:
        try:
            caller_phone_norm = normalize_did(payload.caller_phone_number)
        except Exception:
            caller_phone_norm = payload.caller_phone_number.strip()

    def is_valid_counselor_destination(num: Optional[str]) -> tuple[bool, Optional[str]]:
        if not num:
            return False, None
        try:
            norm = normalize_did(num)
        except AppException:
            return False, None
        # Strict security rules:
        # 1. Never treat caller's own phone number as counselor destination
        if caller_phone_norm and norm == caller_phone_norm:
            return False, None
        # 2. Never use organization inbound DID as counselor destination
        if norm in org_dids:
            return False, None
        # 3. Must be valid Indian E.164 phone number
        if norm.startswith("+91") and len(norm) == 13 and norm[3:].isdigit():
            return True, norm
        return False, None

    # Resolve eligible counselor destination within the tenant
    resolved_phone: Optional[str] = None
    resolved_staff_member_id: Optional[UUID] = None  # Valid organization_members(id) only
    resolved_counselor_id: Optional[UUID] = None     # Valid handoff_counselors(id) only
    resolved_staff_name: Optional[str] = None
    resolved_staff_role: Optional[str] = payload.requested_role or "admission_counselor"
    holding_msg = "Please hold while we connect you to an admission counselor."
    transfer_timeout = 25
    handoff_method_name = "Direct Counselor"
    group_name: Optional[str] = None
    routing_attempts: list[dict[str, Any]] = []

    # Priority 1: Check active OrganizationHandoffConfig (Callwise Customer Feature)
    if org_handoff_cfg is not None and isinstance(org_handoff_cfg, OrganizationHandoffConfig) and org_handoff_cfg.enabled:
        transfer_timeout = org_handoff_cfg.ring_timeout_seconds or 25
        if org_handoff_cfg.active_method == "direct_counselor":
            handoff_method_name = "Direct Counselor"
            c = org_handoff_cfg.direct_counselor
            if c and c.active:
                valid, norm = is_valid_counselor_destination(c.phone_number)
                if valid and norm:
                    resolved_phone = norm
                    resolved_counselor_id = c.id
                    resolved_staff_member_id = None  # c.id is in handoff_counselors, NOT organization_members
                    resolved_staff_name = c.name
                    resolved_staff_role = c.department or "Admissions Counselor"
                    holding_msg = "Certainly. Please hold while I connect you to your counselor."
                    routing_attempts = [
                        {"counselor_id": str(c.id), "counselor_name": c.name, "phone_number": norm, "priority": 1, "status": "initiated"}
                    ]
        elif org_handoff_cfg.active_method == "counselor_group":
            handoff_method_name = "Counselor Group"
            group = org_handoff_cfg.counselor_group
            if group and group.active and group.members:
                group_name = group.name
                sorted_members = sorted(group.members, key=lambda m: m.priority_order)
                valid_members = []
                for m in sorted_members:
                    if m.active and m.counselor and m.counselor.active:
                        valid, norm = is_valid_counselor_destination(m.counselor.phone_number)
                        if valid and norm:
                            valid_members.append((m, norm))
                if valid_members:
                    first_m, first_norm = valid_members[0]
                    resolved_phone = first_norm
                    resolved_counselor_id = first_m.counselor.id
                    resolved_staff_member_id = None  # counselor.id is in handoff_counselors, NOT organization_members
                    resolved_staff_name = first_m.counselor.name
                    resolved_staff_role = f"{group.name} - {first_m.counselor.department or 'Admissions Counselor'}"
                    holding_msg = "Certainly. Please hold while I connect you to our admissions team."
                    routing_attempts = [
                        {
                            "counselor_id": str(m.counselor.id),
                            "counselor_name": m.counselor.name,
                            "phone_number": norm,
                            "priority": m.priority_order,
                            "status": "initiated" if i == 0 else "pending",
                        }
                        for i, (m, norm) in enumerate(valid_members)
                    ]

    # Priority 2: If no OrganizationHandoffConfig or none resolved, fallback to legacy staff
    if not resolved_phone and org_handoff_cfg is None:
        # Tier 1. Check active organization staff members with valid E.164 phone numbers
        staff_stmt = (
            select(OrganizationMember, Profile)
            .join(Profile, Profile.id == OrganizationMember.user_id)
            .where(
                OrganizationMember.organization_id == org_uuid,
                OrganizationMember.role.in_(["counselor", "admin", "owner"]),
                Profile.phone_number.isnot(None),
            )
        )
        if payload.requested_staff_id:
            try:
                req_staff_uuid = UUID(str(payload.requested_staff_id))
                staff_stmt = staff_stmt.where(OrganizationMember.user_id == req_staff_uuid)
            except (ValueError, TypeError):
                pass

        staff_res = await db.execute(staff_stmt)
        for member, profile in staff_res.all():
            valid, norm = is_valid_counselor_destination(profile.phone_number)
            if valid and norm:
                resolved_phone = norm
                resolved_staff_member_id = member.id  # member.id satisfies organization_members foreign key
                resolved_counselor_id = None
                resolved_staff_name = profile.full_name or "Admissions Counselor"
                resolved_staff_role = member.role
                holding_msg = "Please hold while we connect you to an admission counselor."
                routing_attempts = [
                    {"staff_member_id": str(member.id), "counselor_name": resolved_staff_name, "phone_number": norm, "priority": 1, "status": "initiated"}
                ]
                break

        # Tier 2. Fallback to AgentConfig.human_handoff_number if configured on the tenant's agent
        if not resolved_phone and agent_cfg and agent_cfg.human_handoff_number:
            valid, norm = is_valid_counselor_destination(agent_cfg.human_handoff_number)
            if valid and norm:
                resolved_phone = norm
                resolved_staff_member_id = None
                resolved_counselor_id = None
                resolved_staff_name = f"{org.name} Counselor"
                routing_attempts = [
                    {"counselor_name": resolved_staff_name, "phone_number": norm, "priority": 1, "status": "initiated"}
                ]

        # Tier 3. Fallback to Organization.primary_contact_phone if configured on the tenant
        if not resolved_phone and org.primary_contact_phone:
            valid, norm = is_valid_counselor_destination(org.primary_contact_phone)
            if valid and norm:
                resolved_phone = norm
                resolved_staff_member_id = None
                resolved_counselor_id = None
                resolved_staff_name = org.primary_contact_name or f"{org.name} Counselor"
                routing_attempts = [
                    {"counselor_name": resolved_staff_name, "phone_number": norm, "priority": 1, "status": "initiated"}
                ]

    # Note: Organization inbound DID is explicitly NEVER used as counselor destination.

    effective_fallback_action = (
        org_handoff_cfg.fallback_action if org_handoff_cfg else "ai_announcement"
    )
    effective_fallback_message = (
        org_handoff_cfg.fallback_message if org_handoff_cfg else default_fallback_msg
    )

    if not resolved_phone:
        meta_dict = {
            "provider_call_id": payload.call_id,
            "caller_phone_number": payload.caller_phone_number,
            "reason": payload.reason,
            "requested_at": dt.now(UTC).isoformat(),
            "handoff_method": handoff_method_name,
            "group_name": group_name,
        }
        handoff_rec = CallHandoff(
            call_id=matched_call.id if matched_call else None,
            organization_id=org_uuid,
            agent_id=agent.id,
            requested_role=payload.requested_role,
            requested_department=payload.requested_department,
            status="failed",
            failure_reason="NO_ELIGIBLE_STAFF",
            metadata_=meta_dict,
        )
        db.add(handoff_rec)
        await db.commit()
        return SuccessResponse(
            success=True,
            message="No eligible staff member with a valid E.164 phone number available",
            data=HandoffStaffInternalData(
                eligible=False,
                handoff_id=str(handoff_rec.id),
                organization_id=str(org_uuid),
                agent_id=str(agent.id),
                error_code="NO_ELIGIBLE_STAFF",
                fallback_action=effective_fallback_action,
                fallback_message=effective_fallback_message,
            ),
        )

    ordered_destinations = [att["phone_number"] for att in routing_attempts if att.get("phone_number")]
    if not ordered_destinations and resolved_phone:
        ordered_destinations = [resolved_phone]

    meta_dict = {
        "provider_call_id": payload.call_id,
        "caller_phone_number": payload.caller_phone_number,
        "staff_name": resolved_staff_name,
        "counselor_id": str(resolved_counselor_id) if resolved_counselor_id else None,
        "counselor_name": resolved_staff_name if resolved_counselor_id else None,
        "reason": payload.reason,
        "requested_at": dt.now(UTC).isoformat(),
        "handoff_method": handoff_method_name,
        "group_name": group_name,
        "routing_attempts": routing_attempts,
        "ordered_destinations": ordered_destinations,
    }
    handoff_rec = CallHandoff(
        call_id=matched_call.id if matched_call else None,
        organization_id=org_uuid,
        agent_id=agent.id,
        staff_member_id=resolved_staff_member_id,
        requested_role=resolved_staff_role,
        requested_department=payload.requested_department,
        destination_phone_number=resolved_phone,
        status="initiated",
        metadata_=meta_dict,
    )
    db.add(handoff_rec)
    await db.flush()

    # Safely persist CallHandoffAttempt rows inside a nested savepoint
    # If the call_handoff_attempts table does not exist (migration 00012 on hold),
    # the savepoint rolls back gracefully without aborting the main CallHandoff transaction.
    try:
        if hasattr(db, "begin_nested"):
            nested_ctx = db.begin_nested()
            if hasattr(nested_ctx, "__aenter__"):
                async with nested_ctx:
                    for att_item in routing_attempts:
                        if att_item.get("phone_number"):
                            attempt_entry = CallHandoffAttempt(
                                handoff_id=handoff_rec.id,
                                organization_id=org_uuid,
                                counselor_id=UUID(att_item["counselor_id"]) if att_item.get("counselor_id") else None,
                                counselor_name=att_item.get("counselor_name"),
                                destination_phone_number=att_item["phone_number"],
                                priority=att_item.get("priority", 1),
                                status=att_item.get("status", "initiated"),
                            )
                            db.add(attempt_entry)
                    await db.flush()
            else:
                for att_item in routing_attempts:
                    if att_item.get("phone_number"):
                        attempt_entry = CallHandoffAttempt(
                            handoff_id=handoff_rec.id,
                            organization_id=org_uuid,
                            counselor_id=UUID(att_item["counselor_id"]) if att_item.get("counselor_id") else None,
                            counselor_name=att_item.get("counselor_name"),
                            destination_phone_number=att_item["phone_number"],
                            priority=att_item.get("priority", 1),
                            status=att_item.get("status", "initiated"),
                        )
                        db.add(attempt_entry)
                await db.flush()
    except Exception as att_exc:
        logger.warning(
            "call_handoff_attempts_persistence_skipped_or_failed reason=%s handoff_id=%s",
            str(att_exc),
            str(handoff_rec.id),
        )

    if matched_call:
        matched_call.handoff_reason = payload.reason
        matched_call.transferred_to_phone = resolved_phone
        matched_call.handoff_at = dt.now(UTC)
        # Do NOT mark transferred_to_human=True until transfer completion is confirmed
        meta = dict(matched_call.metadata_ or {})
        meta["handoff_status"] = "initiated"
        meta["handoff_id"] = str(handoff_rec.id)
        matched_call.metadata_ = meta

    await db.commit()
    await db.refresh(handoff_rec)

    effective_staff_id_for_gateway = (
        str(resolved_counselor_id or resolved_staff_member_id)
        if (resolved_counselor_id or resolved_staff_member_id)
        else f"staff_{agent.id}"
    )

    return SuccessResponse(
        success=True,
        message="Eligible counselor resolved for handoff",
        data=HandoffStaffInternalData(
            eligible=True,
            handoff_id=str(handoff_rec.id),
            organization_id=str(org_uuid),
            agent_id=str(agent.id),
            staff_member_id=effective_staff_id_for_gateway,
            staff_name=resolved_staff_name or "Admissions Counselor",
            staff_role=resolved_staff_role,
            staff_department=payload.requested_department,
            destination_phone_number=resolved_phone,
            ordered_destinations=ordered_destinations,
            destination_details=routing_attempts,
            transfer_timeout_seconds=transfer_timeout,
            announcement_message=holding_msg,
            holding_announcement=holding_msg,
        ),
    )


@router.post(
    "/handoff-status",
    response_model=SuccessResponse[dict],
    status_code=status.HTTP_200_OK,
    dependencies=[Depends(verify_internal_service_key)],
)
async def report_handoff_status_internal(
    payload: HandoffStatusInternalRequest,
    db: AsyncSession = Depends(get_db),
) -> SuccessResponse[dict]:
    """
    Internal service endpoint receiving handoff lifecycle updates from Telephony Gateway:
    initiated -> ringing -> completed | busy | no_answer | failed | canceled.
    Only marks Call.transferred_to_human = True when status == 'completed'.
    """
    try:
        org_uuid = UUID(str(payload.organization_id))
    except (ValueError, TypeError):
        raise AppException(
            message="Invalid organization_id",
            status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
            error_code="INVALID_ORGANIZATION_ID",
        )

    handoff_rec: Optional[CallHandoff] = None
    if payload.handoff_id:
        try:
            h_uuid = UUID(str(payload.handoff_id))
            h_res = await db.execute(
                select(CallHandoff).where(
                    CallHandoff.id == h_uuid,
                    CallHandoff.organization_id == org_uuid,
                )
            )
            handoff_rec = h_res.scalars().first()
        except (ValueError, TypeError):
            pass

    # Update corresponding Call record
    matched_call: Optional[Call] = None
    if handoff_rec and handoff_rec.call_id:
        matched_call = await db.get(Call, handoff_rec.call_id)

    if not matched_call:
        try:
            call_uuid = UUID(str(payload.call_id))
            matched_call = await db.get(Call, call_uuid)
        except (ValueError, TypeError):
            pass

    if not matched_call:
        c_res = await db.execute(
            select(Call).where(
                Call.provider_call_id == payload.call_id,
                Call.organization_id == org_uuid,
            )
        )
        matched_call = c_res.scalars().first()

    if not handoff_rec and matched_call:
        h_res = await db.execute(
            select(CallHandoff)
            .where(
                CallHandoff.call_id == matched_call.id,
                CallHandoff.organization_id == org_uuid,
            )
            .order_by(CallHandoff.created_at.desc())
        )
        handoff_rec = h_res.scalars().first()

    if handoff_rec:
        handoff_rec.status = payload.status
        if payload.provider_transfer_sid:
            handoff_rec.provider_transfer_sid = payload.provider_transfer_sid
        if payload.duration_seconds is not None:
            handoff_rec.duration_seconds = payload.duration_seconds
        if payload.failure_reason:
            handoff_rec.failure_reason = payload.failure_reason
        h_meta = dict(handoff_rec.metadata_ or {})
        if payload.status in ("completed", "answered", "bridged"):
            h_meta["completed_at"] = dt.now(UTC).isoformat()
        handoff_rec.metadata_ = h_meta

        # Granular attempt update if dialed_number or attempt_priority provided
        if payload.dialed_number or payload.attempt_priority:
            try:
                nested_ctx = db.begin_nested() if hasattr(db, "begin_nested") else None
                if nested_ctx is not None and hasattr(nested_ctx, "__aenter__"):
                    async with nested_ctx:
                        att_stmt = select(CallHandoffAttempt).where(CallHandoffAttempt.handoff_id == handoff_rec.id)
                        if payload.dialed_number:
                            att_stmt = att_stmt.where(CallHandoffAttempt.destination_phone_number == payload.dialed_number)
                        elif payload.attempt_priority:
                            att_stmt = att_stmt.where(CallHandoffAttempt.priority == payload.attempt_priority)
                        att_res = await db.execute(att_stmt)
                        att = att_res.scalars().first()
                        if att:
                            att.status = payload.status
                            if payload.duration_seconds is not None:
                                att.duration_seconds = payload.duration_seconds
                            if payload.failure_reason:
                                att.failure_reason = payload.failure_reason
                            if payload.provider_transfer_sid:
                                att.provider_attempt_sid = payload.provider_transfer_sid
                            if payload.status in ("completed", "answered", "failed", "busy", "no_answer", "canceled", "bridged"):
                                att.ended_at = dt.now(UTC)
                        await db.flush()
                else:
                    att_stmt = select(CallHandoffAttempt).where(CallHandoffAttempt.handoff_id == handoff_rec.id)
                    if payload.dialed_number:
                        att_stmt = att_stmt.where(CallHandoffAttempt.destination_phone_number == payload.dialed_number)
                    elif payload.attempt_priority:
                        att_stmt = att_stmt.where(CallHandoffAttempt.priority == payload.attempt_priority)
                    att_res = await db.execute(att_stmt)
                    att = att_res.scalars().first()
                    if att:
                        att.status = payload.status
                        if payload.duration_seconds is not None:
                            att.duration_seconds = payload.duration_seconds
                        if payload.failure_reason:
                            att.failure_reason = payload.failure_reason
                        if payload.provider_transfer_sid:
                            att.provider_attempt_sid = payload.provider_transfer_sid
                        if payload.status in ("completed", "answered", "failed", "busy", "no_answer", "canceled", "bridged"):
                            att.ended_at = dt.now(UTC)
                    await db.flush()
            except Exception as att_upd_exc:
                logger.warning(
                    "call_handoff_attempt_status_update_skipped_or_failed reason=%s handoff_id=%s",
                    str(att_upd_exc),
                    str(handoff_rec.id),
                )

    # Update corresponding Call record
    if not matched_call:
        if handoff_rec and handoff_rec.call_id:
            matched_call = await db.get(Call, handoff_rec.call_id)
        if not matched_call:
            c_res = await db.execute(
                select(Call).where(
                    Call.provider_call_id == payload.call_id,
                    Call.organization_id == org_uuid,
                )
            )
            matched_call = c_res.scalars().first()

    if matched_call:
        meta = dict(matched_call.metadata_ or {})
        meta["handoff_status"] = payload.status
        if payload.failure_reason:
            meta["handoff_failure_reason"] = payload.failure_reason
        if payload.provider_transfer_sid:
            meta["provider_transfer_sid"] = payload.provider_transfer_sid
        matched_call.metadata_ = meta

        if payload.status in ("completed", "answered", "bridged") or (payload.dial_call_status and payload.dial_call_status.lower() in ("completed", "answered")):
            matched_call.transferred_to_human = True
            if handoff_rec and handoff_rec.destination_phone_number:
                matched_call.transferred_to_phone = handoff_rec.destination_phone_number
        elif payload.status in ("failed", "busy", "no_answer", "canceled"):
            matched_call.transferred_to_human = False

    await db.commit()
    return SuccessResponse(
        success=True,
        message=f"Handoff status '{payload.status}' recorded.",
        data={
            "handoff_id": str(handoff_rec.id) if handoff_rec else payload.handoff_id,
            "call_id": payload.call_id,
            "status": payload.status,
        },
    )
