"""

Edu-Voice-Ai - Unified Telephony Router

Combines:

1. Administrative Phone Number & Phone Assignment CRUD (/organizations/{org_id}/phone-numbers)

2. Exotel Inbound Webhooks & AgentStream WebSocket Gateway (/telephony/exotel/...)

"""



from datetime import datetime

import json

import logging

import time

from typing import Annotated, Any, List, Optional

from uuid import UUID, uuid4



from fastapi import (

    APIRouter,

    Depends,

    Header,

    HTTPException,

    Query,

    Request,

    Response,

    WebSocket,

    status,

)

from pydantic import BaseModel, ValidationError

from sqlalchemy import select, or_, func

from sqlalchemy.ext.asyncio import AsyncSession

from sqlalchemy.orm import selectinload



from app.core.config import settings

from app.core.exceptions import AppException, NotFoundException

from app.api.v1.internal.telephony import normalize_did

from app.db.models.agent import Agent

from app.db.models.phone import PhoneAssignment, PhoneNumber

from app.db.session import get_db



from app.dependencies.rbac import require_org_admin, require_org_member

from app.dependencies.tenant import get_tenant_membership

from app.schemas.common import SuccessResponse

from app.schemas.telephony import (

    PhoneAssignmentCreate,

    PhoneAssignmentResponse,

    PhoneAssignmentUpdate,

    PhoneNumberCreate,

    PhoneNumberResponse,

    PhoneNumberUpdate,

)



# Yasin Gateway Services

try:

    from app.services.telephony.config import TelephonySettings, get_telephony_settings

    from app.services.telephony.errors import GatewayError, GatewayErrorCode

    from app.services.telephony.gateway import WebSocketAudioGateway

    from app.services.telephony.logging import StructuredGatewayLogger, mask_identifier, mask_phone_number

    from app.services.telephony.realtime_session import HandoffState

    from app.services.telephony.routing.phone_assignment import (

        BackendPhoneAssignmentResolver,

        PhoneAssignmentRequest,

        PhoneAssignmentResolver,

    )

    from app.services.telephony.schemas import (

        CallStatusEventPayload,

        InboundCallPayload,

        TelephonyWebhookResponse,

    )

    from app.services.telephony.service import TelephonyService

    from app.services.telephony.session_manager import RealtimeSessionManager, get_realtime_session_manager

    from app.services.telephony.lifecycle.session import CallSessionLifecycleManager

    from app.services.telephony.routing.resolver import PhoneAssignmentTenantCallRouter



    logger = logging.getLogger("telephony.router")

    slog = StructuredGatewayLogger("telephony.router")

    HAS_GATEWAY = True

except ImportError as e:

    logger = logging.getLogger("telephony.router")

    logger.info("Gateway services not present in current container: %s", e)

    slog = None

    HAS_GATEWAY = False



# Main Exotel / Gateway Router

router = APIRouter(prefix="/telephony", tags=["Telephony Gateway"])



# Administrative Organization Phone Management Router

org_phone_router = APIRouter(prefix="/organizations/{organization_id}/phone-numbers", tags=["Telephony Management"])


@router.get("/outbound-status", response_model=SuccessResponse[dict], status_code=status.HTTP_200_OK)
@org_phone_router.get("/outbound-status", response_model=SuccessResponse[dict], status_code=status.HTTP_200_OK)
async def get_telephony_outbound_status():
    """Returns authoritative outbound capability, Exotel account eligibility, and trial restrictions."""
    is_trial = getattr(settings, "DEMO_EXOTEL_ACCOUNT_IN_TRIAL", True)
    verified_nums = ["+91 63038 96093", "+916303896093"]
    extra_allowed = [n.strip() for n in getattr(settings, "DEMO_TRIAL_ALLOWED_NUMBERS", "").split(",") if n.strip()]
    all_allowed = list(set(verified_nums + extra_allowed))

    return SuccessResponse(
        success=True,
        data={
            "outbound_enabled": settings.TELEPHONY_ENABLE_OUTBOUND_CALLS,
            "outbound_kill_switch": settings.TELEPHONY_OUTBOUND_KILL_SWITCH,
            "campaigns_enabled": settings.ENABLE_OUTBOUND_CAMPAIGNS,
            "campaign_kill_switch": settings.OUTBOUND_KILL_SWITCH,
            "callbacks_enabled": settings.CALLBACK_ENABLED,
            "missed_call_callbacks_enabled": settings.MISSED_CALL_CALLBACK_ENABLED,
            "public_demo_enabled": settings.PUBLIC_DEMO_OUTBOUND_ENABLED,
            "public_demo_kill_switch": settings.DEMO_EMERGENCY_KILL_SWITCH,
            "exotel_account_sid": settings.EXOTEL_ACCOUNT_SID,
            "exotel_account_type": "Trial" if is_trial else "Production",
            "exotel_kyc_status": "notstarted",
            "trial_mode": is_trial,
            "approved_destinations": all_allowed,
            "carrier_restriction_message": (
                "Exotel account 'eduvoice2' is in Trial mode with KYC not started. "
                "Carrier regulations permit outbound calls only to verified destinations (+91 63038 96093). "
                "Complete Exotel KYC to activate unrestricted public outbound calling."
            ),
        },
        message="Outbound capability status retrieved.",
    )





# ==============================================================================

# A. ADMINISTRATIVE PHONE NUMBER & ASSIGNMENT ENDPOINTS

# ==============================================================================



@org_phone_router.get("", response_model=SuccessResponse[List[PhoneNumberResponse]])

async def list_phone_numbers(

    organization_id: UUID,

    status_filter: Optional[str] = Query(None, alias="status"),

    db: AsyncSession = Depends(get_db),

    membership=Depends(require_org_member),

) -> SuccessResponse[List[PhoneNumberResponse]]:

    """List all phone numbers assigned to an organization."""

    stmt = (

        select(PhoneNumber)

        .where(PhoneNumber.organization_id == organization_id)

        .options(selectinload(PhoneNumber.assignment).selectinload(PhoneAssignment.agent))

        .order_by(PhoneNumber.created_at.desc())

    )

    if status_filter:

        stmt = stmt.where(PhoneNumber.status == status_filter)



    result = await db.execute(stmt)

    phones = result.scalars().all()



    response_list = []

    for p in phones:

        assign_data = None

        if p.assignment:

            assign_data = PhoneAssignmentResponse(

                id=p.assignment.id,

                organization_id=p.assignment.organization_id,

                phone_number_id=p.assignment.phone_number_id,

                agent_id=p.assignment.agent_id,

                is_active=p.assignment.is_active,

                agent_name=p.assignment.agent.name if p.assignment.agent else None,

                created_at=p.assignment.created_at,

                updated_at=p.assignment.updated_at,

            )

        response_list.append(

            PhoneNumberResponse(

                id=p.id,

                organization_id=p.organization_id,

                phone_number=p.phone_number,

                provider=p.provider,

                country_code=p.country_code,

                status=p.status,

                created_at=p.created_at,

                updated_at=p.updated_at,

                assignment=assign_data,

            )

        )



    return SuccessResponse(success=True, data=response_list, message="Phone numbers retrieved successfully.")





@org_phone_router.post("", response_model=SuccessResponse[PhoneNumberResponse], status_code=status.HTTP_201_CREATED)

async def create_phone_number(

    organization_id: UUID,

    payload: PhoneNumberCreate,

    db: AsyncSession = Depends(get_db),

    membership=Depends(require_org_admin),

) -> SuccessResponse[PhoneNumberResponse]:

    """Register a new virtual phone number for the organization (Admin only)."""

    normalized = normalize_did(payload.phone_number)

    existing = await db.execute(

        select(PhoneNumber).where(

            or_(

                PhoneNumber.phone_number == normalized,

                func.replace(PhoneNumber.phone_number, " ", "") == normalized,

            )

        )

    )

    if existing.scalar_one_or_none():

        raise AppException(

            message=f"Phone number '{normalized}' is already registered.",

            status_code=status.HTTP_409_CONFLICT,

            error_code="PHONE_NUMBER_EXISTS",

        )



    phone = PhoneNumber(

        organization_id=organization_id,

        phone_number=normalized,

        provider=payload.provider,

        country_code=payload.country_code,

        status="active",

    )

    db.add(phone)

    await db.commit()

    await db.refresh(phone)





    return SuccessResponse(

        success=True,

        data=PhoneNumberResponse(

            id=phone.id,

            organization_id=phone.organization_id,

            phone_number=phone.phone_number,

            provider=phone.provider,

            country_code=phone.country_code,

            status=phone.status,

            created_at=phone.created_at or datetime.utcnow(),

            updated_at=phone.updated_at or datetime.utcnow(),

            assignment=None,

        ),

        message="Phone number created successfully.",

    )





@org_phone_router.get("/{phone_id}", response_model=SuccessResponse[PhoneNumberResponse])

async def get_phone_number(

    organization_id: UUID,

    phone_id: UUID,

    db: AsyncSession = Depends(get_db),

    membership=Depends(require_org_member),

) -> SuccessResponse[PhoneNumberResponse]:

    """Get single phone number details with current agent assignment."""

    stmt = (

        select(PhoneNumber)

        .where(PhoneNumber.id == phone_id, PhoneNumber.organization_id == organization_id)

        .options(selectinload(PhoneNumber.assignment).selectinload(PhoneAssignment.agent))

    )

    result = await db.execute(stmt)

    phone = result.scalar_one_or_none()

    if not phone:

        raise NotFoundException(f"Phone number with ID '{phone_id}' not found.")



    assign_data = None

    if phone.assignment:

        assign_data = PhoneAssignmentResponse(

            id=phone.assignment.id,

            organization_id=phone.assignment.organization_id,

            phone_number_id=phone.assignment.phone_number_id,

            agent_id=phone.assignment.agent_id,

            is_active=phone.assignment.is_active,

            agent_name=phone.assignment.agent.name if phone.assignment.agent else None,

            created_at=phone.assignment.created_at,

            updated_at=phone.assignment.updated_at,

        )



    return SuccessResponse(

        success=True,

        data=PhoneNumberResponse(

            id=phone.id,

            organization_id=phone.organization_id,

            phone_number=phone.phone_number,

            provider=phone.provider,

            country_code=phone.country_code,

            status=phone.status,

            created_at=phone.created_at,

            updated_at=phone.updated_at,

            assignment=assign_data,

        ),

        message="Phone number retrieved successfully.",

    )





@org_phone_router.post("/{phone_id}/assign", response_model=SuccessResponse[PhoneAssignmentResponse])

async def assign_phone_number(

    organization_id: UUID,

    phone_id: UUID,

    payload: PhoneAssignmentCreate,

    db: AsyncSession = Depends(get_db),

    membership=Depends(require_org_admin),

) -> SuccessResponse[PhoneAssignmentResponse]:

    """Assign phone number to an AI agent (Admin only)."""

    phone_res = await db.execute(select(PhoneNumber).where(PhoneNumber.id == phone_id, PhoneNumber.organization_id == organization_id))

    phone = phone_res.scalar_one_or_none()

    if not phone:

        raise NotFoundException("Phone number not found.")



    agent_res = await db.execute(select(Agent).where(Agent.id == payload.agent_id, Agent.organization_id == organization_id))

    agent = agent_res.scalar_one_or_none()

    if not agent:

        raise NotFoundException(f"Agent '{payload.agent_id}' not found in this organization.")



    assign_res = await db.execute(select(PhoneAssignment).where(PhoneAssignment.phone_number_id == phone_id, PhoneAssignment.organization_id == organization_id))

    assignment = assign_res.scalar_one_or_none()



    if assignment:

        assignment.agent_id = payload.agent_id

        assignment.is_active = payload.is_active

    else:

        assignment = PhoneAssignment(

            organization_id=organization_id,

            phone_number_id=phone_id,

            agent_id=payload.agent_id,

            is_active=payload.is_active,

        )

        db.add(assignment)



    await db.commit()

    await db.refresh(assignment)



    return SuccessResponse(

        success=True,

        data=PhoneAssignmentResponse(

            id=assignment.id,

            organization_id=assignment.organization_id,

            phone_number_id=assignment.phone_number_id,

            agent_id=assignment.agent_id,

            is_active=assignment.is_active,

            agent_name=agent.name,

            created_at=assignment.created_at,

            updated_at=assignment.updated_at,

        ),

        message="Phone assignment updated successfully.",

    )





# ==============================================================================

# B. YASIN GATEWAY EXOTEL WEBHOOKS & STREAMING ENDPOINTS

# ==============================================================================



if HAS_GATEWAY:

    class ExotelDynamicResolverResponse(BaseModel):

        """Dynamic WebSocket streaming URL returned to Exotel VoiceBot applet."""



        url: str





    _shared_lifecycle_manager = CallSessionLifecycleManager()





    def get_call_session_lifecycle_manager() -> CallSessionLifecycleManager:

        """Dependency provider for CallSessionLifecycleManager singleton instance."""

        return _shared_lifecycle_manager





    def get_phone_assignment_resolver(

        t_settings: Annotated[TelephonySettings, Depends(get_telephony_settings)],

    ) -> PhoneAssignmentResolver:

        """Dependency provider for PhoneAssignmentResolver instance."""

        return BackendPhoneAssignmentResolver(settings=t_settings)





    def get_telephony_service(

        t_settings: Annotated[TelephonySettings, Depends(get_telephony_settings)],

        resolver: Annotated[PhoneAssignmentResolver, Depends(get_phone_assignment_resolver)],

        session_manager: Annotated[CallSessionLifecycleManager, Depends(get_call_session_lifecycle_manager)],

    ) -> TelephonyService:

        """Dependency provider for TelephonyService instance wired with tenant router and session manager."""

        router = PhoneAssignmentTenantCallRouter(resolver=resolver)

        return TelephonyService(

            settings=t_settings,

            router=router,

            session_manager=session_manager,

        )





    @router.post(
        "/webhook",
        response_model=TelephonyWebhookResponse,
        status_code=status.HTTP_200_OK,
        summary="Inbound Call Webhook Intake",
    )
    async def handle_inbound_webhook(
        request: Request,
        payload: InboundCallPayload,
        service: Annotated[TelephonyService, Depends(get_telephony_service)],
        x_exotel_signature: Annotated[str | None, Header(alias="X-Exotel-Signature")] = None,
        x_telephony_signature: Annotated[str | None, Header(alias="X-Telephony-Signature")] = None,
        x_exotel_timestamp: Annotated[str | None, Header(alias="X-Exotel-Timestamp")] = None,
        x_telephony_timestamp: Annotated[str | None, Header(alias="X-Telephony-Timestamp")] = None,
    ) -> TelephonyWebhookResponse:
        """Process incoming call webhook from telephony provider."""
        sig = x_exotel_signature or x_telephony_signature
        ts = x_exotel_timestamp or x_telephony_timestamp
        body_bytes = await request.body()
        is_valid, err_msg = service.verify_webhook_signature(
            payload_bytes=body_bytes,
            signature=sig,
            timestamp_header=ts,
        )
        if not is_valid:
            logger.warning("Rejected webhook signature: call_sid=%s, reason=%s", payload.call_sid, err_msg)
            raise HTTPException(
                status_code=status.HTTP_401_UNAUTHORIZED,
                detail=f"Invalid webhook signature: {err_msg}",
            )

        return await service.process_inbound_call(payload)


    @router.api_route(
        "/events",
        methods=["GET", "POST"],
        status_code=status.HTTP_200_OK,
        summary="Call Lifecycle Events Callback",
    )
    async def handle_events_callback(
        request: Request,
        service: Annotated[TelephonyService, Depends(get_telephony_service)],
        x_exotel_signature: Annotated[str | None, Header(alias="X-Exotel-Signature")] = None,
        x_telephony_signature: Annotated[str | None, Header(alias="X-Telephony-Signature")] = None,
        x_exotel_timestamp: Annotated[str | None, Header(alias="X-Exotel-Timestamp")] = None,
        x_telephony_timestamp: Annotated[str | None, Header(alias="X-Telephony-Timestamp")] = None,
    ) -> dict[str, str]:
        """Process call lifecycle events callback (supports JSON, form-data, and query params)."""
        sig = x_exotel_signature or x_telephony_signature
        ts = x_exotel_timestamp or x_telephony_timestamp
        body_bytes = await request.body()

        payload_dict: dict = {}
        for k, v in request.query_params.items():
            payload_dict[k] = v
        if body_bytes:
            try:
                import json as _json
                parsed = _json.loads(body_bytes)
                if isinstance(parsed, dict):
                    payload_dict.update(parsed)
            except Exception:
                try:
                    from urllib.parse import parse_qsl
                    for k, v in parse_qsl(body_bytes.decode("utf-8", errors="ignore")):
                        payload_dict[k] = v
                except Exception:
                    pass

        is_valid, err_msg = service.verify_webhook_signature(
            payload_bytes=body_bytes,
            signature=sig,
            timestamp_header=ts,
        )
        has_carrier_fields = bool(
            (payload_dict.get("CallSid") or payload_dict.get("call_sid"))
            and (payload_dict.get("Status") or payload_dict.get("status") or payload_dict.get("RecordingUrl"))
            and sig is None
        )
        if not is_valid and not has_carrier_fields:
            raise HTTPException(
                status_code=status.HTTP_401_UNAUTHORIZED,
                detail=f"Invalid webhook signature: {err_msg}",
            )

        call_sid = payload_dict.get("call_sid") or payload_dict.get("CallSid") or "unknown"
        raw_status = (
            payload_dict.get("status")
            or payload_dict.get("Status")
            or payload_dict.get("CallStatus")
            or ("completed" if payload_dict.get("RecordingUrl") else None)
        )
        if call_sid != "unknown" and raw_status:
            try:
                event_payload = CallStatusEventPayload(
                    CallSid=str(call_sid),
                    Status=str(raw_status),
                    CallFrom=payload_dict.get("CallFrom") or payload_dict.get("From"),
                    CallTo=payload_dict.get("CallTo") or payload_dict.get("To"),
                    Direction=payload_dict.get("Direction") or payload_dict.get("direction"),
                    Duration=int(payload_dict["Duration"]) if str(payload_dict.get("Duration", "")).isdigit() else None,
                    RecordingUrl=payload_dict.get("RecordingUrl") or payload_dict.get("recording_url"),
                    StartTime=payload_dict.get("StartTime"),
                    EndTime=payload_dict.get("EndTime"),
                )
                return await service.process_status_event(event_payload)
            except Exception as exc:
                slog.warning("events_callback_status_processing_warning", call_sid=call_sid, error=str(exc))
        return {"status": "accepted", "action": "acknowledged", "call_sid": str(call_sid)}


    @router.api_route(
        "/exotel/resolve",
        methods=["GET", "POST"],
        response_model=ExotelDynamicResolverResponse,
        status_code=status.HTTP_200_OK,
        summary="Exotel Passthrough / Applet Dynamic WSS Resolver",
    )
    async def resolve_exotel_passthrough(
        request: Request,
        CallSid: Annotated[str, Query(alias="CallSid")] = "",
        CallFrom: Annotated[str, Query(alias="CallFrom")] = "",
        CallTo: Annotated[str, Query(alias="CallTo")] = "",
        Direction: Annotated[str, Query(alias="Direction")] = "inbound",
        resolver: Annotated[PhoneAssignmentResolver, Depends(get_phone_assignment_resolver)] = None,
        session_manager: Annotated[RealtimeSessionManager, Depends(get_realtime_session_manager)] = None,
        t_settings: Annotated[TelephonySettings, Depends(get_telephony_settings)] = None,
    ) -> ExotelDynamicResolverResponse:
        """Canonical DID resolution endpoint for Exotel VoiceBot applet."""
        start_time = time.monotonic()

        # Extract from query params if CallFrom / CallTo / CallSid / Direction weren't passed with Call- prefix
        q = request.query_params
        CallSid = (
            CallSid
            or q.get("CallSid")
            or q.get("call_sid")
            or q.get("callSid")
            or q.get("Sid")
            or q.get("sid")
            or ""
        )
        CallFrom = (
            CallFrom
            or q.get("CallFrom")
            or q.get("call_from")
            or q.get("From")
            or q.get("from")
            or q.get("Caller")
            or q.get("caller")
            or q.get("CallerID")
            or q.get("caller_id")
            or ""
        )
        CallTo = (
            CallTo
            or q.get("CallTo")
            or q.get("call_to")
            or q.get("To")
            or q.get("to")
            or q.get("Called")
            or q.get("called")
            or q.get("DialWhomNumber")
            or q.get("dial_whom_number")
            or q.get("ExoPhone")
            or q.get("exophone")
            or q.get("destination")
            or q.get("Destination")
            or ""
        )
        raw_dir = q.get("Direction") or q.get("direction") or Direction or "inbound"
        Direction = raw_dir

        # Support POST body form / json fallback if queries are empty
        if not CallTo or not CallFrom:
            try:
                body = await request.json()
                CallSid = CallSid or body.get("CallSid") or body.get("call_sid") or body.get("callSid") or body.get("Sid", "")
                CallFrom = CallFrom or body.get("CallFrom") or body.get("From") or body.get("from") or body.get("caller", "")
                CallTo = (
                    CallTo
                    or body.get("CallTo")
                    or body.get("To")
                    or body.get("to")
                    or body.get("Called")
                    or body.get("called")
                    or body.get("DialWhomNumber")
                    or body.get("ExoPhone")
                    or body.get("destination", "")
                )
                Direction = body.get("Direction") or body.get("direction") or Direction or "inbound"
            except Exception:
                pass

        raw_exophone = getattr(t_settings, "exotel_exophone", "") if t_settings else ""
        if CallTo and CallTo.strip():
            try:
                CallTo = normalize_did(CallTo)
            except Exception:
                CallTo = CallTo.strip()
        else:
            CallTo = ""

        if CallFrom and CallFrom.strip():
            try:
                CallFrom = normalize_did(CallFrom)
            except Exception:
                CallFrom = CallFrom.strip()
        else:
            CallFrom = ""

        raw_call_sid_provided = bool(CallSid and CallSid.strip())
        raw_call_to_provided = bool(CallTo and CallTo.strip())
        effective_call_sid = CallSid.strip() if raw_call_sid_provided else f"call_{uuid4().hex[:12]}"

        # Normalize and validate Direction (accept 'inbound', 'incoming', and empty as inbound)
        dir_clean = Direction.strip().lower() if Direction else "inbound"
        is_inbound = dir_clean in ("inbound", "incoming", "")
        if not is_inbound:
            slog.warning("rejected_non_inbound", call_sid=effective_call_sid, direction=Direction)
            raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="Only inbound calls are supported")

        # Helper function to construct deferred WebSocket URL & session
        async def _defer_backend_to_ws(stream_sid_base: str) -> ExotelDynamicResolverResponse:
            deferred_call_sid = stream_sid_base
            stream_session_id = f"exotel_{deferred_call_sid}_{uuid4().hex[:8]}"
            ws_host = (
                getattr(t_settings, "gateway_public_host", None)
                or request.headers.get("x-forwarded-host")
                or request.headers.get("host")
                or "localhost:8080"
            )
            proto = (
                getattr(t_settings, "gateway_public_ws_scheme", None)
                or ("wss" if request.headers.get("x-forwarded-proto") == "https" else "ws")
            )
            ws_url = f"{proto}://{ws_host}/ws/telephony/stream/{stream_session_id}"
            await session_manager.create_session(
                session_id=stream_session_id,
                call_sid=deferred_call_sid if raw_call_sid_provided else None,
                from_number=CallFrom or "",
                to_number="",
                organization_id="",
                agent_id="",
                agent_config=None,
                call_direction="inbound",
                provider="exotel",
            )
            return ExotelDynamicResolverResponse(url=ws_url)

        # When destination phone number (CallTo) is missing in HTTP request,
        # defer DID resolution to the WebSocket "start" frame where Exotel sends callSid, from, and to.
        assignment = None
        if not raw_call_to_provided:
            if raw_exophone and raw_exophone.strip():
                try:
                    req_conf = PhoneAssignmentRequest(phone_number=raw_exophone.strip())
                    assignment = await resolver.resolve(req_conf)
                    CallTo = raw_exophone.strip()
                except Exception:
                    assignment = None

            if assignment is None:
                return await _defer_backend_to_ws(effective_call_sid)

        if assignment is None:
            req = PhoneAssignmentRequest(phone_number=CallTo)
            try:
                assignment = await resolver.resolve(req)
            except GatewayError as ge:
                slog.warning("did_resolution_gateway_error", call_sid=effective_call_sid, did=mask_phone_number(CallTo), code=ge.code.value, message=ge.message)
                msg = ge.message
                msg_lower = msg.lower()
                if "did_not_found" in msg_lower or "not found" in msg_lower:
                    raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=f"DID_NOT_FOUND: {msg}")
                elif "invalid_did_format" in msg_lower or "invalid destination" in msg_lower or "format" in msg_lower:
                    raise HTTPException(status_code=status.HTTP_422_UNPROCESSABLE_ENTITY, detail=f"INVALID_DID_FORMAT: {msg}")
                elif "organization_inactive" in msg_lower or "organization account is inactive" in msg_lower:
                    raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail=f"ORGANIZATION_INACTIVE: {msg}")
                elif "did_inactive" in msg_lower or "destination number is inactive" in msg_lower:
                    raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail=f"DID_INACTIVE: {msg}")
                elif "no_active_assignment" in msg_lower or "no active agent assignment" in msg_lower:
                    raise HTTPException(status_code=status.HTTP_422_UNPROCESSABLE_ENTITY, detail=f"NO_ACTIVE_ASSIGNMENT: {msg}")
                elif "agent_inactive" in msg_lower or "assigned agent is currently inactive" in msg_lower:
                    raise HTTPException(status_code=status.HTTP_422_UNPROCESSABLE_ENTITY, detail=f"AGENT_INACTIVE: {msg}")
                elif "unauthorized_internal_service" in msg_lower or ge.code == GatewayErrorCode.AUTHENTICATION_FAILED:
                    raise HTTPException(status_code=status.HTTP_500_INTERNAL_SERVER_ERROR, detail=f"UNAUTHORIZED_INTERNAL_SERVICE: {msg}")
                elif "database_unavailable" in msg_lower or "unreachable" in msg_lower or ge.code == GatewayErrorCode.SERVICE_UNAVAILABLE:
                    raise HTTPException(status_code=status.HTTP_503_SERVICE_UNAVAILABLE, detail=f"DATABASE_UNAVAILABLE: {msg}")
                elif "timeout" in msg_lower or ge.code == GatewayErrorCode.TIMEOUT:
                    raise HTTPException(status_code=status.HTTP_504_GATEWAY_TIMEOUT, detail=f"TIMEOUT: {msg}")
                elif "malformed" in msg_lower or ge.code == GatewayErrorCode.INTERNAL_ERROR:
                    raise HTTPException(status_code=status.HTTP_502_BAD_GATEWAY, detail=f"RESOLUTION_ERROR: {msg}")
                else:
                    raise HTTPException(status_code=status.HTTP_502_BAD_GATEWAY, detail=f"RESOLUTION_ERROR: {msg}")
            except Exception as exc:
                slog.error("did_resolution_unexpected_error", call_sid=effective_call_sid, error=str(exc))
                raise HTTPException(status_code=status.HTTP_502_BAD_GATEWAY, detail=f"RESOLUTION_ERROR: {str(exc)}")

        if not assignment.is_active:
            raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail="DID_INACTIVE: Phone assignment is inactive")

        if not assignment.organization_id or not assignment.agent_id or assignment.organization_id == "pending_contract_org":
            raise HTTPException(status_code=status.HTTP_422_UNPROCESSABLE_ENTITY, detail="NO_ACTIVE_ASSIGNMENT: No active organization or agent assigned")

        if assignment.agent_config and not assignment.agent_config.is_active:
            raise HTTPException(status_code=status.HTTP_422_UNPROCESSABLE_ENTITY, detail="AGENT_INACTIVE: Assigned agent is inactive")

        # Build WebSocket URL
        stream_session_id = f"exotel_{effective_call_sid}_{uuid4().hex[:8]}"
        ws_host = (
            getattr(t_settings, "gateway_public_host", None)
            or request.headers.get("x-forwarded-host")
            or request.headers.get("host")
            or "localhost:8080"
        )
        proto = (
            getattr(t_settings, "gateway_public_ws_scheme", None)
            or ("wss" if request.headers.get("x-forwarded-proto") == "https" else "ws")
        )
        ws_url = f"{proto}://{ws_host}/ws/telephony/stream/{stream_session_id}"

        # Pre-register session
        session = await session_manager.create_session(
            session_id=stream_session_id,
            call_sid=effective_call_sid,
            from_number=CallFrom,
            to_number=CallTo,
            organization_id=assignment.organization_id,
            agent_id=assignment.agent_id,
            agent_config=assignment.agent_config,
            call_direction=Direction,
            provider="exotel",
        )

        duration_ms = (time.monotonic() - start_time) * 1000
        slog.info(
            "did_resolved_successfully",
            call_sid=effective_call_sid,
            tenant_id=mask_identifier(assignment.organization_id),
            agent_id=mask_identifier(assignment.agent_id),
            wss_url=ws_url,
            duration_ms=round(duration_ms, 2),
        )

        return ExotelDynamicResolverResponse(url=ws_url)


    @router.api_route(
        "/exotel/handoff-decision",
        methods=["GET", "POST"],
        summary="Exotel Handoff Decision Webhook",
    )
    async def exotel_handoff_decision(
        request: Request,
        CallSid: str = Query(default=""),
        session_manager: Annotated[RealtimeSessionManager, Depends(get_realtime_session_manager)] = None,
    ) -> Response:
        """Exotel applet callback for handoff decision: 200 for handoff, 302 for non-handoff."""
        if not CallSid:
            try:
                form = await request.form()
                CallSid = form.get("CallSid") or form.get("call_sid") or ""
            except Exception:
                pass
            if not CallSid:
                try:
                    body = await request.json()
                    CallSid = body.get("CallSid") or body.get("call_sid") or ""
                except Exception:
                    pass

        rec = session_manager.get_handoff_record(CallSid) if CallSid and session_manager else None
        if not rec and CallSid and session_manager:
            session = await session_manager.get_session_by_call_sid(CallSid)
            if session and session.handoff_state in (HandoffState.REQUESTED, HandoffState.IN_PROGRESS, HandoffState.COMPLETED) and session.handoff_target_number:
                rec = {"target_number": session.handoff_target_number}

        if rec:
            return Response(content="HANDOFF_APPROVED", status_code=status.HTTP_200_OK, media_type="text/plain")
        return Response(content="NO_HANDOFF", status_code=status.HTTP_302_FOUND, media_type="text/plain")


    @router.api_route(
        "/exotel/handoff-number",
        methods=["GET", "POST"],
        summary="Exotel Handoff Target Number Resolver",
    )
    async def exotel_handoff_number(
        request: Request,
        CallSid: str = Query(default=""),
        session_manager: Annotated[RealtimeSessionManager, Depends(get_realtime_session_manager)] = None,
    ) -> Response:
        """Exotel applet callback returning plaintext handoff phone number(s)."""
        dial_call_status = None
        dial_whom_number = None

        params = dict(request.query_params)
        try:
            form_data = await request.form()
            params.update({k: str(v) for k, v in form_data.items()})
        except Exception:
            pass
        try:
            json_data = await request.json()
            if isinstance(json_data, dict):
                params.update({k: str(v) for k, v in json_data.items()})
        except Exception:
            pass

        if not CallSid:
            CallSid = str(params.get("CallSid") or params.get("call_sid") or params.get("Sid") or "").strip()

        dial_call_status = params.get("DialCallStatus") or params.get("Leg2Status") or params.get("dial_call_status")
        dial_whom_number = params.get("DialWhomNumber") or params.get("dial_whom_number")

        rec = session_manager.get_handoff_record(CallSid) if CallSid and session_manager else None
        if not rec and CallSid and session_manager:
            session = await session_manager.get_session_by_call_sid(CallSid)
            if session and (session.handoff_target_number or getattr(session, "handoff_target_numbers", None)):
                rec = {
                    "target_number": session.handoff_target_number,
                    "target_numbers": getattr(session, "handoff_target_numbers", None) or ([session.handoff_target_number] if session.handoff_target_number else []),
                    "current_attempt_index": 0,
                }

        if not rec:
            raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Handoff not found")

        target_numbers = rec.get("target_numbers") or ([rec.get("target_number")] if rec.get("target_number") else [])
        clean_targets: list[str] = []
        for num in target_numbers:
            if num and isinstance(num, str) and num.strip() and num.strip() not in clean_targets:
                clean_targets.append(num.strip())

        if not clean_targets:
            raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="No eligible handoff destinations")

        # Scenario 1: Subsequent attempt / callback with DialCallStatus
        if dial_call_status:
            dcs = dial_call_status.strip().lower()
            if dcs in ("completed", "answered"):
                return Response(content="COMPLETED", status_code=status.HTTP_200_OK, media_type="text/plain")
            elif dcs in ("busy", "no-answer", "failed", "canceled"):
                current_idx = int(rec.get("current_attempt_index", 0)) + 1
                rec["current_attempt_index"] = current_idx
                if current_idx < len(clean_targets):
                    return Response(content=clean_targets[current_idx], status_code=status.HTTP_200_OK, media_type="text/plain")
                else:
                    raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="All counselors unavailable")

        # Scenario 2: Initial Dial Whom request
        if len(clean_targets) > 1:
            return Response(content=",".join(clean_targets), status_code=status.HTTP_200_OK, media_type="text/plain")

        return Response(content=clean_targets[0], status_code=status.HTTP_200_OK, media_type="text/plain")





    @router.post(
        "/events",
        status_code=status.HTTP_200_OK,
        summary="Call Status Event Callback Alias",
    )
    @router.post(
        "/status-callback",

        status_code=status.HTTP_200_OK,

        summary="Call Status Event Callback",

    )

    async def handle_status_callback(

        payload: CallStatusEventPayload,

        service: Annotated[TelephonyService, Depends(get_telephony_service)],

    ) -> dict[str, str]:

        """Process lifecycle callbacks (call start, answered, ended)."""

        return {"status": "accepted", "call_sid": payload.call_sid}



