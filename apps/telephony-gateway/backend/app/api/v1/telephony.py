"""Telephony API router for inbound webhooks and lifecycle callbacks."""

import asyncio
import hmac
import json
import logging
import time
import uuid
from datetime import datetime, timezone
from typing import Annotated, Any

from fastapi import (
    APIRouter,
    Depends,
    Header,
    HTTPException,
    Query,
    Request,
    Response,
    status,
)
from pydantic import BaseModel, ValidationError
from sqlalchemy.ext.asyncio import AsyncSession

try:
    from app.db.session import get_db  # type: ignore[import-untyped]
except ModuleNotFoundError:
    from backend.app.db.session import get_db

from backend.app.services.telephony import exotel_guard
from backend.app.services.telephony.clients.backend_post_call import (
    BackendPostCallClient,
)
from backend.app.services.telephony.config import (
    TelephonySettings,
    get_telephony_settings,
)
from backend.app.services.telephony.errors import GatewayError, GatewayErrorCode
from backend.app.services.telephony.lifecycle.session import CallSessionLifecycleManager
from backend.app.services.telephony.logging import (
    StructuredGatewayLogger,
    mask_identifier,
    mask_phone_number,
)
from backend.app.services.telephony.metrics import get_gateway_metrics
from backend.app.services.telephony.normalization import (
    extract_called_did,
    extract_caller_number,
    normalize_phone_number_e164,
)
from backend.app.services.telephony.realtime_session import (
    HandoffState,
    RealtimeVoiceSession,
)
from backend.app.services.telephony.routing.phone_assignment import (
    BackendPhoneAssignmentResolver,
    PhoneAssignmentRequest,
    PhoneAssignmentResolver,
)
from backend.app.services.telephony.routing.resolver import (
    PhoneAssignmentTenantCallRouter,
)
from backend.app.services.telephony.schemas import (
    CallDirection,
    CallStatusEventPayload,
    InboundCallPayload,
    TelephonyWebhookResponse,
)
from backend.app.services.telephony.service import TelephonyService
from backend.app.services.telephony.session_manager import (
    RealtimeSessionManager,
    get_realtime_session_manager,
)

logger = logging.getLogger("telephony.router")
slog = StructuredGatewayLogger("telephony.router")

router = APIRouter(prefix="/telephony", tags=["Telephony"])


class ExotelDynamicResolverResponse(BaseModel):
    """Dynamic WebSocket streaming URL returned to Exotel VoiceBot applet."""

    url: str


def _token_matches(token: str | None, expected: str) -> bool:
    return bool(
        token
        and expected
        and hmac.compare_digest(token.encode("utf-8"), expected.encode("utf-8"))
    )


def require_exotel_applet_token(
    request: Request,
    settings: Annotated[TelephonySettings, Depends(get_telephony_settings)],
    token: Annotated[str | None, Query(alias="token", max_length=256)] = None,
) -> None:
    """Protect the Exotel applet callbacks (resolve, handoff-decision, handoff-number).

    Exotel applets cannot add headers, so the URLs configured in the Exotel flow
    are token-free and protected by the caller's source IP instead:

    1. Per-source-IP rate limit (EXOTEL_CALLBACK_RATE_LIMIT_PER_MINUTE).
    2. A valid legacy ``?token=`` (EXOTEL_APPLET_TOKEN) is still accepted.
    3. With EXOTEL_ALLOWED_IPS set, only those addresses get in (403 otherwise).
    4. With no allowlist: a configured token is required (401) unless
       EXOTEL_ALLOW_UNAUTHENTICATED=true; with no token configured either, the
       endpoints stay open as before. Open requests are logged with their IP.
    """
    endpoint = request.url.path
    client_ip = exotel_guard.resolve_client_ip(request, settings.exotel_trusted_proxy_ips)
    exotel_guard.enforce_rate_limit(
        client_ip, settings.exotel_callback_rate_limit_per_minute, endpoint
    )

    expected = settings.exotel_applet_token.get_secret_value().strip()
    if _token_matches(token, expected):
        return

    allowed = exotel_guard.source_ip_allowed(client_ip, settings.exotel_allowed_ips)
    if allowed is True:
        return
    if allowed is False:
        logger.warning(
            "Rejected Exotel applet callback from non-allowlisted source_ip=%s endpoint=%s",
            client_ip,
            endpoint,
        )
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail="Forbidden")

    if expected and not settings.exotel_allow_unauthenticated:
        logger.warning(
            "Rejected Exotel applet callback: missing or invalid token source_ip=%s endpoint=%s",
            client_ip,
            endpoint,
        )
        raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail="Unauthorized")

    logger.warning(
        "Accepted UNPROTECTED Exotel applet callback source_ip=%s endpoint=%s "
        "(set EXOTEL_ALLOWED_IPS to lock this down)",
        client_ip,
        endpoint,
    )


def get_phone_assignment_resolver(
    settings: Annotated[TelephonySettings, Depends(get_telephony_settings)],
) -> PhoneAssignmentResolver:
    """Dependency provider for PhoneAssignmentResolver instance."""
    return BackendPhoneAssignmentResolver(settings=settings)


_shared_lifecycle_manager = CallSessionLifecycleManager()


def get_call_session_lifecycle_manager() -> CallSessionLifecycleManager:
    """Dependency provider for shared CallSessionLifecycleManager."""
    return _shared_lifecycle_manager


def get_telephony_service(
    settings: Annotated[TelephonySettings, Depends(get_telephony_settings)],
    resolver: Annotated[
        PhoneAssignmentResolver, Depends(get_phone_assignment_resolver)
    ],
    session_manager: Annotated[
        CallSessionLifecycleManager, Depends(get_call_session_lifecycle_manager)
    ] = _shared_lifecycle_manager,
) -> TelephonyService:
    """Dependency provider for TelephonyService instance with wired DID router."""
    router = PhoneAssignmentTenantCallRouter(resolver=resolver)
    return TelephonyService(
        settings=settings,
        router=router,
        session_manager=session_manager,
    )


@router.post(
    "/webhook",
    response_model=TelephonyWebhookResponse,
    status_code=status.HTTP_200_OK,
    summary="Inbound Call Webhook Intake",
    description="Intake endpoint for incoming calls from telephony provider.",
)
async def inbound_call_webhook(
    request: Request,
    service: Annotated[TelephonyService, Depends(get_telephony_service)],
    x_telephony_signature: Annotated[
        str | None, Header(alias="X-Telephony-Signature")
    ] = None,
    x_signature: Annotated[str | None, Header(alias="X-Signature")] = None,
    x_telephony_timestamp: Annotated[
        str | None, Header(alias="X-Telephony-Timestamp")
    ] = None,
    x_timestamp: Annotated[str | None, Header(alias="X-Timestamp")] = None,
) -> TelephonyWebhookResponse:
    """Intake, verify, validate, and process incoming telephony call webhook."""
    # Resolve signature and timestamp from supported header aliases
    signature = x_telephony_signature or x_signature
    timestamp = x_telephony_timestamp or x_timestamp

    # Read raw body bytes for cryptographic signature verification
    body_bytes = await request.body()

    # 1. Webhook Signature Verification
    is_valid, error_msg = service.verify_webhook_signature(
        payload_bytes=body_bytes,
        signature=signature,
        timestamp_header=timestamp,
    )

    if not is_valid:
        logger.warning("Rejected unauthorized webhook request: %s", error_msg)
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail=error_msg or "Unauthorized: Webhook signature verification failed",
        )

    # 2. Payload Validation via Pydantic model
    try:
        json_data = await request.json()
        payload = InboundCallPayload.model_validate(json_data)
    except (ValidationError, ValueError, json.JSONDecodeError) as exc:
        logger.warning("Invalid webhook payload received: %s", str(exc))
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
            detail=f"Invalid webhook payload: {exc}",
        ) from exc

    # Version 1 Release Gate: Outbound Calling Rejection
    if (
        payload.direction == CallDirection.OUTBOUND
        and not service.settings.enable_outbound_calls
    ):
        logger.warning("Rejected outbound call webhook in Version 1 (inbound-only)")
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Outbound calling is deferred to Version 2 and unavailable in Version 1.",
        )

    # 3. Process via Telephony Service Layer
    t_wh_start = time.perf_counter()
    response = await service.process_inbound_call(payload=payload)
    wh_ms = round((time.perf_counter() - t_wh_start) * 1000, 2)
    get_gateway_metrics().record_latency("exotel_webhook_processing_ms", wh_ms)
    return response


@router.post(
    "/events",
    response_model=TelephonyWebhookResponse,
    status_code=status.HTTP_200_OK,
    summary="Call Status Event Callback Intake",
    description="Receives asynchronous status callbacks (connected, disconnected, hangup reasons, recordings).",
)
@router.get(
    "/events",
    response_model=TelephonyWebhookResponse,
    status_code=status.HTTP_200_OK,
    summary="Call Status Event Callback Intake (GET)",
    description="GET variant for Exotel flows configured with HTTP GET method.",
)
async def call_status_event_webhook(
    request: Request,
    service: Annotated[TelephonyService, Depends(get_telephony_service)],
    db: Annotated[AsyncSession | None, Depends(get_db)] = None,
    x_telephony_signature: Annotated[
        str | None, Header(alias="X-Telephony-Signature")
    ] = None,
    x_signature: Annotated[str | None, Header(alias="X-Signature")] = None,
    x_telephony_timestamp: Annotated[
        str | None, Header(alias="X-Telephony-Timestamp")
    ] = None,
    x_timestamp: Annotated[str | None, Header(alias="X-Timestamp")] = None,
    token: Annotated[str | None, Query()] = None,
) -> TelephonyWebhookResponse:
    """Intake, verify, and process call status events from carrier and internal callers."""
    signature = x_telephony_signature or x_signature
    timestamp = x_telephony_timestamp or x_timestamp
    token_param = token or request.query_params.get("token")

    raw_params: dict[str, Any] = dict(request.query_params)
    body_bytes = b""

    # 1. Parse payload across form-data, JSON, or query parameters
    if request.method == "POST":
        content_type = request.headers.get("content-type", "")
        if (
            "application/x-www-form-urlencoded" in content_type
            or "multipart/form-data" in content_type
        ):
            try:
                form_data = await request.form()
                raw_params.update(dict(form_data))
                body_bytes = await request.body()
            except Exception as parse_err:  # noqa: BLE001
                logger.debug("Failed reading form body in status callback: %s", parse_err)
        elif "application/json" in content_type:
            body_bytes = await request.body()
            if body_bytes:
                try:
                    json_data = json.loads(body_bytes.decode("utf-8"))
                    if isinstance(json_data, dict):
                        raw_params.update(json_data)
                except Exception as json_err:
                    logger.warning("Invalid JSON in status callback: %s", json_err)
                    raise HTTPException(
                        status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
                        detail=f"Invalid JSON event payload: {json_err}",
                    ) from json_err
        else:
            body_bytes = await request.body()
            if body_bytes:
                try:
                    parsed = json.loads(body_bytes.decode("utf-8"))
                    if isinstance(parsed, dict):
                        raw_params.update(parsed)
                except Exception:  # noqa: BLE001
                    try:
                        form_data = await request.form()
                        raw_params.update(dict(form_data))
                    except Exception:  # noqa: BLE001, S110
                        pass

    # 2. Authentication & Verification
    if signature:
        is_valid, error_msg = service.verify_webhook_signature(
            payload_bytes=body_bytes,
            signature=signature,
            timestamp_header=timestamp,
        )
        if not is_valid:
            logger.warning("Rejected unauthorized event callback: %s", error_msg)
            raise HTTPException(
                status_code=status.HTTP_401_UNAUTHORIZED,
                detail=error_msg or "Unauthorized: Event signature verification failed",
            )
    elif token_param:
        expected_secret = service.settings.webhook_secret.get_secret_value()
        expected_internal_val = (
            service.settings.internal_service_key.get_secret_value()
            if service.settings.internal_service_key
            else None
        )
        import hmac

        is_valid = bool(
            hmac.compare_digest(token_param, expected_secret)
            or (
                expected_internal_val is not None
                and hmac.compare_digest(token_param, expected_internal_val)
            )
        )
        if not is_valid:
            logger.warning("Rejected event callback with invalid token parameter")
            raise HTTPException(
                status_code=status.HTTP_401_UNAUTHORIZED,
                detail="Unauthorized: Invalid callback token",
            )
    else:
        # Carrier status callbacks from Exotel cannot transmit custom HMAC headers.
        is_exotel_format = bool(
            raw_params.get("CallSid")
            or raw_params.get("call_sid")
            or raw_params.get("Status")
        )
        if not is_exotel_format and service.settings.signature_verification_enabled:
            logger.warning("Rejected unsigned non-carrier event callback")
            raise HTTPException(
                status_code=status.HTTP_401_UNAUTHORIZED,
                detail="Unauthorized: Missing webhook signature or authentication token",
            )
        # Token-free Exotel status callback: protect by source IP + rate limit.
        if is_exotel_format:
            cfg = service.settings
            client_ip = exotel_guard.resolve_client_ip(request, cfg.exotel_trusted_proxy_ips)
            exotel_guard.enforce_rate_limit(
                client_ip, cfg.exotel_callback_rate_limit_per_minute, request.url.path
            )
            if exotel_guard.source_ip_allowed(client_ip, cfg.exotel_allowed_ips) is False:
                logger.warning(
                    "Rejected unsigned Exotel status callback from non-allowlisted source_ip=%s",
                    client_ip,
                )
                raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail="Forbidden")
        if is_exotel_format and service.settings.signature_verification_enabled:
            slog.info(
                "exotel_status_callback_intake_compensating_control",
                call_sid=mask_identifier(
                    str(raw_params.get("CallSid") or raw_params.get("call_sid") or "")
                ),
                carrier="exotel",
                auth_mode="carrier_intake",
            )

    # 3. Model Validation via normalized Pydantic model
    try:
        payload = CallStatusEventPayload.model_validate(raw_params)
    except (ValidationError, ValueError) as exc:
        logger.warning("Invalid event payload received: %s", str(exc))
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
            detail=f"Invalid event payload: {exc}",
        ) from exc

    # 4. Process via Telephony Service Layer
    t_ev_start = time.perf_counter()
    response = await service.process_status_event(payload=payload, db=db)
    ev_ms = round((time.perf_counter() - t_ev_start) * 1000, 2)
    get_gateway_metrics().record_latency("exotel_event_processing_ms", ev_ms)
    return response


@router.get(
    "/exotel/resolve",
    response_model=ExotelDynamicResolverResponse,
    status_code=status.HTTP_200_OK,
    summary="Exotel Dynamic VoiceBot Stream Resolver",
    description="Resolves Exotel call metadata, maps tenant DID via the backend resolver, and returns dynamic WebSocket URL.",
)
@router.post(
    "/exotel/resolve",
    response_model=ExotelDynamicResolverResponse,
    status_code=status.HTTP_200_OK,
    summary="Exotel Dynamic VoiceBot Stream Resolver (POST)",
    description="POST variant of Exotel dynamic resolver for compatibility with webhook applets.",
)
async def exotel_dynamic_resolver(
    request: Request,
    _applet_auth: Annotated[None, Depends(require_exotel_applet_token)],
    settings: Annotated[TelephonySettings, Depends(get_telephony_settings)],
    resolver: Annotated[
        PhoneAssignmentResolver, Depends(get_phone_assignment_resolver)
    ],
    manager: Annotated[RealtimeSessionManager, Depends(get_realtime_session_manager)],
    call_sid: Annotated[str | None, Query(alias="CallSid")] = None,
    call_from: Annotated[str | None, Query(alias="CallFrom")] = None,
    call_to: Annotated[str | None, Query(alias="CallTo")] = None,
    direction: Annotated[str | None, Query(alias="Direction")] = None,
    created: Annotated[str | None, Query(alias="Created")] = None,
    dial_whom_number: Annotated[str | None, Query(alias="DialWhomNumber")] = None,
    from_param: Annotated[str | None, Query(alias="From")] = None,
    to_param: Annotated[str | None, Query(alias="To")] = None,
    current_time: Annotated[str | None, Query(alias="CurrentTime")] = None,
) -> ExotelDynamicResolverResponse:
    """Resolve dynamic Exotel VoiceBot call parameters into an active streaming session."""
    t_exotel_recv = time.perf_counter_ns()
    # Capture query parameters and optional POST body fields
    # The applet token authenticates the request; keep it out of call parameters.
    params: dict[str, Any] = {k: v for k, v in request.query_params.items() if k != "token"}
    if request.method == "POST":
        try:
            content_type = request.headers.get("content-type", "")
            if "application/json" in content_type:
                body_json = await request.json()
                if isinstance(body_json, dict):
                    params.update(body_json)
            elif (
                "application/x-www-form-urlencoded" in content_type
                or "multipart/form-data" in content_type
            ):
                form_data = await request.form()
                params.update(dict(form_data))
        except Exception as parse_err:  # noqa: BLE001
            logger.debug("Failed parsing POST body in exotel resolver: %s", parse_err)

    resolved_from = (
        call_from or from_param or extract_caller_number(params) or "anonymous"
    )
    resolved_to = (
        to_param
        or call_to
        or dial_whom_number
        or extract_called_did(params)
        or settings.exotel_exophone
        or ""
    )
    resolved_from_e164 = normalize_phone_number_e164(resolved_from)
    resolved_to_e164 = normalize_phone_number_e164(resolved_to) or resolved_to
    contact_id = (
        params.get("contact_id")
        or params.get("contactId")
        or params.get("contact_uuid")
        or params.get("ContactId")
    )
    resolved_direction = (
        direction or params.get("Direction") or params.get("direction") or "inbound"
    )

    # Version 1 Release Gate: Outbound Calling Rejection
    if (
        str(resolved_direction).strip().lower() == "outbound"
        and not settings.enable_outbound_calls
    ):
        slog.warning(
            "gateway_outbound_resolution_rejected",
            direction=resolved_direction,
            call_sid=mask_identifier(
                call_sid or params.get("CallSid") or params.get("call_sid") or ""
            ),
        )
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Outbound calling is deferred to Version 2 and unavailable in Version 1.",
        )

    resolved_call_sid = call_sid or params.get("CallSid") or params.get("call_sid")
    ws_scheme = settings.gateway_public_ws_scheme
    ws_host = settings.gateway_public_host

    # Exotel Voicebot dynamic URL requests often do not provide CallSid in the initial HTTP query.
    # The actual call metadata (callSid, from, to, streamSid, mediaFormat) arrives in the WebSocket 'start' event.
    if not resolved_call_sid:
        unique_suffix = uuid.uuid4().hex[:12]
        session_id = f"exotel_{unique_suffix}"
        dyn_provider_metadata: dict[str, Any] = {
            "direction": resolved_direction,
            "created": created or params.get("Created"),
            "current_time": current_time or params.get("CurrentTime"),
            "caller_number_e164": resolved_from_e164,
            "did_e164": resolved_to_e164,
            "contact_id": contact_id,
        }
        for k, v in params.items():
            if (
                k.lower() not in ("key", "token", "secret", "password", "authorization")
                and k not in dyn_provider_metadata
            ):
                dyn_provider_metadata[k] = str(v)

        await manager.create_session(
            session_id=session_id,
            call_sid=None,
            organization_id=None,
            agent_id=None,
            agent_config=None,
            provider="exotel",
            stream_sid=None,
            from_number=resolved_from if resolved_from != "anonymous" else None,
            to_number=resolved_to if resolved_to else None,
            call_direction=str(dyn_provider_metadata["direction"]),
            provider_metadata=dyn_provider_metadata,
            caller_number_e164=resolved_from_e164,
            did=resolved_to_e164,
            contact_id=contact_id,
        )
        ws_url = f"{ws_scheme}://{ws_host}/ws/telephony/stream/{session_id}"
        slog.info(
            "exotel_resolver_dynamic_session_created",
            session_id=mask_identifier(session_id),
            deferred_to_websocket_start=True,
        )
        return ExotelDynamicResolverResponse(url=ws_url)

    t_did_val_start = time.perf_counter_ns()
    # Validate destination DID format
    if not resolved_to or resolved_to.strip() in ("", "unknown"):
        slog.warning(
            "did_resolution_rejected",
            call_sid=mask_identifier(resolved_call_sid),
            destination_did="unknown",
            error_code="INVALID_DID_FORMAT",
            status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
            reason="Missing or empty destination phone number",
        )
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
            detail="INVALID_DID_FORMAT: Destination number is missing or invalid",
        )
    t_did_val_end = time.perf_counter_ns()

    # 1. Resolve destination DID via authoritative BackendPhoneAssignmentResolver
    slog.info(
        "did_resolution_started",
        destination_did=mask_phone_number(resolved_to),
        call_sid=mask_identifier(resolved_call_sid),
    )

    t_resolver_call_start = time.perf_counter_ns()
    try:
        resolution = await resolver.resolve_phone_assignment(
            PhoneAssignmentRequest(
                phone_number=resolved_to,
                caller_number=resolved_from_e164 or resolved_from,
                provider="exotel",
                call_sid=resolved_call_sid,
                did=resolved_to_e164 or resolved_to,
            )
        )
        t_resolver_call_end = time.perf_counter_ns()
    except GatewayError as ge:
        err_msg_lower = ge.message.lower()
        if "not found" in err_msg_lower or "did_not_found" in err_msg_lower:
            http_status = status.HTTP_404_NOT_FOUND
            error_code = "DID_NOT_FOUND"
            detail_msg = "Dialed number is not registered"
        elif "suspended" in err_msg_lower or "inactive" in err_msg_lower:
            if "organization" in err_msg_lower:
                error_code = "ORGANIZATION_INACTIVE"
                http_status = status.HTTP_403_FORBIDDEN
                detail_msg = "Institution account is inactive"
            elif "agent" in err_msg_lower:
                error_code = "AGENT_INACTIVE"
                http_status = status.HTTP_422_UNPROCESSABLE_ENTITY
                detail_msg = "Assigned agent is currently inactive"
            else:
                error_code = "DID_INACTIVE"
                http_status = status.HTTP_403_FORBIDDEN
                detail_msg = "Destination number is inactive"
        elif "format" in err_msg_lower:
            http_status = status.HTTP_422_UNPROCESSABLE_ENTITY
            error_code = "INVALID_DID_FORMAT"
            detail_msg = "Invalid destination number format"
        elif (
            "no active" in err_msg_lower
            or "not assigned" in err_msg_lower
            or "assignment" in err_msg_lower
        ):
            http_status = status.HTTP_422_UNPROCESSABLE_ENTITY
            error_code = "NO_ACTIVE_ASSIGNMENT"
            detail_msg = "No active agent assigned to destination number"
        elif (
            ge.code == GatewayErrorCode.AUTHENTICATION_FAILED
            or "unauthorized" in err_msg_lower
        ):
            http_status = status.HTTP_500_INTERNAL_SERVER_ERROR
            error_code = "UNAUTHORIZED_INTERNAL_SERVICE"
            detail_msg = "Telephony routing authentication failure"
        elif ge.code == GatewayErrorCode.TIMEOUT or "timed out" in err_msg_lower:
            http_status = status.HTTP_504_GATEWAY_TIMEOUT
            error_code = "TIMEOUT"
            detail_msg = "DID resolution timed out"
        elif (
            ge.code == GatewayErrorCode.SERVICE_UNAVAILABLE
            or "unavailable" in err_msg_lower
            or "unreachable" in err_msg_lower
        ):
            http_status = status.HTTP_503_SERVICE_UNAVAILABLE
            error_code = "DATABASE_UNAVAILABLE"
            detail_msg = "Routing database is temporarily unavailable"
        else:
            http_status = status.HTTP_502_BAD_GATEWAY
            error_code = "RESOLUTION_ERROR"
            detail_msg = "DID resolution failed"

        slog.warning(
            "did_resolution_rejected",
            call_sid=mask_identifier(resolved_call_sid),
            destination_did=mask_phone_number(resolved_to),
            error_code=error_code,
            status_code=http_status,
            reason=detail_msg,
        )
        raise HTTPException(
            status_code=http_status,
            detail=f"{error_code}: {detail_msg}",
        ) from ge
    except Exception as exc:
        slog.warning(
            "did_resolution_rejected",
            call_sid=mask_identifier(resolved_call_sid),
            destination_did=mask_phone_number(resolved_to),
            error_code="UNEXPECTED_RESOLVER_ERROR",
            status_code=status.HTTP_502_BAD_GATEWAY,
            reason=str(exc),
        )
        raise HTTPException(
            status_code=status.HTTP_502_BAD_GATEWAY,
            detail="RESOLUTION_ERROR: Unexpected resolver failure",
        ) from exc

    t_tenant_val_start = time.perf_counter_ns()
    # Enforce authoritative tenant and agent validation (Zero default/placeholder tenants allowed)
    if (
        not resolution
        or not resolution.organization_id
        or not resolution.agent_id
        or resolution.organization_id.strip() in ("", "pending_contract_org", "unknown")
        or resolution.agent_id.strip()
        in ("", "pending_contract_admission_agent", "unknown")
    ):
        slog.warning(
            "did_resolution_rejected",
            call_sid=mask_identifier(resolved_call_sid),
            destination_did=mask_phone_number(resolved_to),
            error_code="NO_ACTIVE_ASSIGNMENT",
            status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
            reason="Missing or invalid organization_id or agent_id in resolution",
        )
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
            detail="NO_ACTIVE_ASSIGNMENT: Incomplete or invalid tenant routing assignment",
        )

    if not resolution.is_active:
        slog.warning(
            "did_resolution_rejected",
            call_sid=mask_identifier(resolved_call_sid),
            destination_did=mask_phone_number(resolved_to),
            error_code="DID_INACTIVE",
            status_code=status.HTTP_403_FORBIDDEN,
            reason="DID assignment is inactive",
        )
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="DID_INACTIVE: Destination number is inactive",
        )

    if resolution.agent_config and not resolution.agent_config.is_active:
        slog.warning(
            "did_resolution_rejected",
            call_sid=mask_identifier(resolved_call_sid),
            destination_did=mask_phone_number(resolved_to),
            error_code="AGENT_INACTIVE",
            status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
            reason="Assigned agent is inactive",
        )
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
            detail="AGENT_INACTIVE: Assigned agent is currently inactive",
        )
    t_tenant_val_end = time.perf_counter_ns()

    org_id = resolution.organization_id.strip()
    agent_id = resolution.agent_id.strip()
    agent_config = resolution.agent_config

    slog.info(
        "did_resolution_success",
        destination_did=mask_phone_number(resolved_to),
        call_sid=mask_identifier(resolved_call_sid),
        organization_id=mask_identifier(org_id),
        agent_id=mask_identifier(agent_id),
    )

    # 2. Generate unique internal session_id
    unique_suffix = uuid.uuid4().hex[:12]
    session_id = f"exotel_{resolved_call_sid}_{unique_suffix}"

    # 3. Preserve session context and Exotel provider metadata
    provider_metadata: dict[str, Any] = {
        "call_sid": resolved_call_sid,
        "from": resolved_from,
        "to": resolved_to,
        "caller_number_e164": resolved_from_e164,
        "did_e164": resolved_to_e164,
        "contact_id": contact_id,
        "direction": resolved_direction,
        "created": created or params.get("Created"),
        "current_time": current_time or params.get("CurrentTime"),
        "dial_whom_number": dial_whom_number or params.get("DialWhomNumber"),
    }
    # Safely collect extra non-secret query params
    for k, v in params.items():
        if (
            k.lower() not in ("key", "token", "secret", "password", "authorization")
            and k not in provider_metadata
        ):
            provider_metadata[k] = str(v)

    # 4. Register session in RealtimeSessionManager with authoritative tenant assignment.
    # The backend call row is registered in the background: Exotel gives this applet only a
    # few seconds, and waiting on register-call here (2+ s when the backend is slow) made
    # Exotel skip the Voicebot and end the call. The stream start handler waits on this
    # task (same task name) before registering again, so the call is registered once.
    t_session_start = time.perf_counter_ns()
    session = await manager.create_session(
        session_id=session_id,
        call_sid=resolved_call_sid,
        organization_id=org_id,
        agent_id=agent_id,
        agent_config=agent_config,
        provider="exotel",
        stream_sid=None,
        from_number=resolved_from,
        to_number=resolved_to,
        call_direction=resolved_direction,
        provider_metadata=provider_metadata,
        caller_number_e164=resolved_from_e164,
        did=resolved_to_e164,
        contact_id=contact_id,
        call_id=resolved_call_sid,
        backend_call_id=None,
    )
    if resolved_call_sid and session is not None:
        _schedule_background_call_registration(
            session=session,
            settings=settings,
            call_sid=resolved_call_sid,
            organization_id=org_id,
            agent_id=agent_id,
            caller_number=resolved_from_e164 or resolved_from,
            receiver_number=resolved_to_e164 or resolved_to,
            direction=str(resolved_direction),
            metadata=provider_metadata,
        )
    t_session_created = time.perf_counter_ns()

    slog.info(
        "exotel_session_created",
        session_id=mask_identifier(session_id),
        call_sid=mask_identifier(resolved_call_sid),
        provider="exotel",
    )

    # 5. Build dynamic public WebSocket URL
    ws_scheme = settings.gateway_public_ws_scheme
    ws_host = settings.gateway_public_host
    ws_url = f"{ws_scheme}://{ws_host}/ws/telephony/stream/{session_id}"

    resolver_timing = (
        resolution.metadata.get("timing", {}) if resolution.metadata else {}
    )
    did_res_total = float(
        resolver_timing.get(
            "did_resolution_total_ms",
            round((t_resolver_call_end - t_resolver_call_start) / 1_000_000, 2),
        )
    )
    be_http_total = float(
        resolver_timing.get(
            "backend_http_total_ms",
            resolver_timing.get(
                "http_roundtrip_ms",
                round((t_resolver_call_end - t_resolver_call_start) / 1_000_000, 2),
            ),
        )
    )
    be_req_ms = float(resolver_timing.get("backend_request_ms", 0.0))
    be_resp_ms = float(resolver_timing.get("backend_response_ms", be_http_total))
    be_val_ms = float(
        resolver_timing.get(
            "backend_validation_ms", resolver_timing.get("parse_duration_ms", 0.0)
        )
    )
    session_setup_ms = round((t_session_created - t_session_start) / 1_000_000, 2)
    gw_request_ms = round((t_session_created - t_exotel_recv) / 1_000_000, 2)

    gw_metrics = get_gateway_metrics()
    gw_metrics.record_latency("gateway_request_ms", gw_request_ms)
    gw_metrics.record_latency("session_setup_ms", session_setup_ms)
    gw_metrics.record_latency("exotel_webhook_processing_ms", gw_request_ms)

    slog.info(
        "gateway_did_resolver_timing",
        call_id=mask_identifier(resolved_call_sid),
        call_sid=mask_identifier(resolved_call_sid),
        session_id=mask_identifier(session_id),
        organization_id=mask_identifier(org_id),
        agent_id=mask_identifier(agent_id),
        destination_did=mask_phone_number(resolved_to),
        component="did_resolver",
        status="success",
        latency_ms=did_res_total,
        did_resolution_total_ms=did_res_total,
        backend_request_ms=be_req_ms,
        backend_response_ms=be_resp_ms,
        backend_validation_ms=be_val_ms,
        backend_http_total_ms=be_http_total,
        backend_status_code=resolver_timing.get("backend_status_code", 200),
        backend_response_size=resolver_timing.get("backend_response_size", 0),
        backend_timeout=resolver_timing.get("backend_timeout", False),
        gateway_request_ms=gw_request_ms,
        session_setup_ms=session_setup_ms,
        exotel_webhook_processing_ms=gw_request_ms,
        step1_request_intake_ms=round((t_did_val_start - t_exotel_recv) / 1_000_000, 2),
        step2_did_normalization_validation_ms=round(
            (t_did_val_end - t_did_val_start) / 1_000_000, 2
        ),
        step3_backend_http_roundtrip_ms=be_http_total,
        step4_backend_response_parse_ms=be_val_ms,
        step5_tenant_agent_validation_ms=round(
            (t_tenant_val_end - t_tenant_val_start) / 1_000_000, 2
        ),
        step6_session_creation_ms=session_setup_ms,
        total_gateway_resolution_ms=gw_request_ms,
    )

    slog.info(
        "exotel_resolver_request",
        session_id=mask_identifier(session_id),
        call_sid=mask_identifier(resolved_call_sid),
        direction=resolved_direction,
        has_from=bool(resolved_from and resolved_from != "anonymous"),
        has_to=bool(resolved_to and resolved_to != "unknown"),
        status=200,
    )
    return ExotelDynamicResolverResponse(url=ws_url)


# Strong references for fire-and-forget applet tasks (asyncio keeps only weak ones).
_BACKGROUND_TASKS: set[asyncio.Task[Any]] = set()

async def _register_call_for_session(
    session: RealtimeVoiceSession,
    settings: TelephonySettings,
    **register_kwargs: Any,
) -> str | None:
    """Register the backend call row and attach its id to the live session."""
    post_client = BackendPostCallClient(settings=settings)
    try:
        backend_call_id = await post_client.register_call(**register_kwargs)
    except Exception as reg_err:  # noqa: BLE001
        slog.warning("exotel_resolver_call_registration_error", error=str(reg_err))
        return None
    finally:
        await post_client.close()
    if backend_call_id:
        session.backend_call_id = backend_call_id
        session.call_id = backend_call_id
        session.is_registered_in_backend = True
        slog.info(
            "exotel_resolver_call_registered",
            session_id=mask_identifier(session.session_id),
            backend_call_id=backend_call_id,
        )
    return backend_call_id


def _schedule_background_call_registration(
    session: RealtimeVoiceSession,
    settings: TelephonySettings,
    **register_kwargs: Any,
) -> asyncio.Task[Any]:
    """Start call registration without holding up the Exotel applet response."""
    task = asyncio.create_task(
        _register_call_for_session(session, settings, **register_kwargs),
        name=f"register_call_{session.session_id}",
    )
    session.pending_persistence_tasks.append(task)
    session.active_tasks.add(task)

    def _on_done(t: asyncio.Task[Any]) -> None:
        if t in session.pending_persistence_tasks:
            session.pending_persistence_tasks.remove(t)
        session.active_tasks.discard(t)

    task.add_done_callback(_on_done)
    return task


async def _close_unconnected_call(
    manager: RealtimeSessionManager,
    session: RealtimeVoiceSession,
    settings: TelephonySettings,
    call_sid: str,
) -> None:
    """Mark a call whose Voicebot stream never opened as failed and drop its session.

    Without this the backend row stays 'in_progress' forever, because the normal
    finalize step runs only when a stream ends.
    """
    pending = [
        t
        for t in list(session.pending_persistence_tasks)
        if t.get_name() == f"register_call_{session.session_id}" and not t.done()
    ]
    if pending:
        try:
            await asyncio.wait_for(asyncio.shield(pending[0]), timeout=15)
        except Exception:  # noqa: BLE001
            pass
    backend_call_id = session.backend_call_id
    if backend_call_id:
        post_client = BackendPostCallClient(settings=settings)
        try:
            await post_client.finalize_call(
                call_id=backend_call_id,
                status="failed",
                duration_seconds=0,
                disconnect_reason="voicebot_stream_not_connected",
                ended_at=datetime.now(timezone.utc),
                metadata={"closed_by": "handoff_decision_no_stream"},
            )
        except Exception as fin_err:  # noqa: BLE001
            slog.warning("exotel_unconnected_call_finalize_error", error=str(fin_err))
        finally:
            await post_client.close()
    await manager.remove_session(session.session_id)
    slog.warning(
        "exotel_call_closed_without_stream",
        call_sid=mask_identifier(call_sid),
        session_id=mask_identifier(session.session_id),
        backend_call_id=backend_call_id,
    )


# ==============================================================================
# Exotel Call Flow Handoff & Connect Applet Endpoints
# ==============================================================================


@router.get(
    "/exotel/handoff-decision",
    status_code=status.HTTP_200_OK,
    summary="Exotel Passthru Applet Human Handoff Decision",
    description="Queried by Exotel Passthru Applet after Voicebot stream ends. Returns 200 to advance to Connect Applet, or 302 to hangup.",
)
@router.post(
    "/exotel/handoff-decision",
    status_code=status.HTTP_200_OK,
    summary="Exotel Passthru Applet Human Handoff Decision (POST)",
)
async def exotel_handoff_decision(
    request: Request,
    _applet_auth: Annotated[None, Depends(require_exotel_applet_token)],
    manager: Annotated[RealtimeSessionManager, Depends(get_realtime_session_manager)],
    settings: Annotated[TelephonySettings, Depends(get_telephony_settings)],
) -> Response:
    """Evaluate whether the concluded Voicebot call requires human counselor escalation."""
    session: RealtimeVoiceSession | None = None
    # The applet token authenticates the request; keep it out of call parameters.
    params: dict[str, Any] = {k: v for k, v in request.query_params.items() if k != "token"}
    if request.method == "POST":
        try:
            content_type = request.headers.get("content-type", "")
            if "application/json" in content_type:
                body_json = await request.json()
                if isinstance(body_json, dict):
                    params.update(body_json)
            else:
                body_bytes = await request.body()
                if body_bytes:
                    import urllib.parse

                    body_str = body_bytes.decode("utf-8", errors="ignore")
                    parsed = urllib.parse.parse_qs(body_str)
                    for k, v in parsed.items():
                        if v:
                            params[k] = v[0]
        except Exception as parse_err:  # noqa: BLE001
            logger.debug(
                "Failed parsing POST body in exotel handoff decision: %s", parse_err
            )

    raw_rec = params.get("RecordingUrl") or params.get("recording_url")
    voicebot_rec_url = str(raw_rec).strip() if raw_rec else None

    resolved_call_sid = str(
        params.get("CallSid") or params.get("call_sid") or ""
    ).strip()
    slog.info(
        "exotel_handoff_decision_query",
        call_sid=mask_identifier(resolved_call_sid),
        method=request.method,
    )

    if resolved_call_sid:
        if voicebot_rec_url:
            manager.record_voicebot_recording(resolved_call_sid, voicebot_rec_url)
            slog.info(
                "exotel_passthru_voicebot_recording_captured",
                call_sid=mask_identifier(resolved_call_sid),
                has_recording=True,
            )

        # 1. Check cached handoff record
        record = manager.get_handoff_record(resolved_call_sid)
        if record:
            slog.info(
                "exotel_handoff_decision_approved",
                call_sid=mask_identifier(resolved_call_sid),
                target_number=mask_identifier(record.get("target_number")),
                reason=record.get("reason"),
            )
            return Response(
                status_code=status.HTTP_200_OK,
                content="HANDOFF_APPROVED",
                media_type="text/plain",
            )

        # 2. Check active session by call_sid
        session = await manager.get_session_by_call_sid(resolved_call_sid)
        if session and session.handoff_state in (
            HandoffState.IN_PROGRESS,
            HandoffState.COMPLETED,
        ):
            slog.info(
                "exotel_handoff_decision_approved_from_session",
                call_sid=mask_identifier(resolved_call_sid),
                target_number=mask_identifier(session.handoff_target_number),
            )
            return Response(
                status_code=status.HTTP_200_OK,
                content="HANDOFF_APPROVED",
                media_type="text/plain",
            )

    if (
        resolved_call_sid
        and session is not None
        and not session.stream_started_event.is_set()
    ):
        # Exotel moved past the Voicebot without ever opening our stream.
        _close_task = asyncio.create_task(
            _close_unconnected_call(manager, session, settings, resolved_call_sid),
            name=f"close_unconnected_{session.session_id}",
        )
        _BACKGROUND_TASKS.add(_close_task)
        _close_task.add_done_callback(_BACKGROUND_TASKS.discard)

    slog.info(
        "exotel_handoff_decision_declined",
        call_sid=mask_identifier(resolved_call_sid),
        decision="NO_HANDOFF",
    )
    # Return 302 Found redirecting Exotel Passthru Applet to the 'No Handoff / Hangup' branch
    return Response(
        status_code=status.HTTP_302_FOUND,

        content="NO_HANDOFF",
        media_type="text/plain",
    )


@router.get(
    "/exotel/handoff-number",
    status_code=status.HTTP_200_OK,
    summary="Exotel Connect Applet Dynamic Dial-Whom Number",
    description="Queried by Exotel Connect Applet. Returns authorized human phone number in plain text format.",
)
@router.post(
    "/exotel/handoff-number",
    status_code=status.HTTP_200_OK,
    summary="Exotel Connect Applet Dynamic Dial-Whom Number (POST)",
)
async def exotel_handoff_number(
    request: Request,
    _applet_auth: Annotated[None, Depends(require_exotel_applet_token)],
    manager: Annotated[RealtimeSessionManager, Depends(get_realtime_session_manager)],
) -> Response:
    """Return authoritative human destination phone number for Exotel Connect Applet."""
    # The applet token authenticates the request; keep it out of call parameters.
    params: dict[str, Any] = {k: v for k, v in request.query_params.items() if k != "token"}
    if request.method == "POST":
        try:
            content_type = request.headers.get("content-type", "")
            if "application/json" in content_type:
                body_json = await request.json()
                if isinstance(body_json, dict):
                    params.update(body_json)
            else:
                body_bytes = await request.body()
                if body_bytes:
                    import urllib.parse

                    body_str = body_bytes.decode("utf-8", errors="ignore")
                    parsed = urllib.parse.parse_qs(body_str)
                    for k, v in parsed.items():
                        if v:
                            params[k] = v[0]
        except Exception as parse_err:  # noqa: BLE001
            logger.debug(
                "Failed parsing POST body in exotel handoff number: %s", parse_err
            )

    raw_rec = params.get("RecordingUrl") or params.get("recording_url")
    voicebot_rec_url = str(raw_rec).strip() if raw_rec else None

    resolved_call_sid = str(
        params.get("CallSid") or params.get("call_sid") or ""
    ).strip()
    target_number: str | None = None

    if resolved_call_sid:
        if voicebot_rec_url:
            manager.record_voicebot_recording(resolved_call_sid, voicebot_rec_url)
        record = manager.get_handoff_record(resolved_call_sid)
        if record:
            target_number = record.get("target_number")
        if not target_number:
            session = await manager.get_session_by_call_sid(resolved_call_sid)
            if session and session.handoff_target_number:
                target_number = session.handoff_target_number

    if target_number:
        slog.info(
            "exotel_connect_applet_number_resolved",
            call_sid=mask_identifier(resolved_call_sid),
            target_number=mask_identifier(target_number),
        )
        return Response(
            status_code=status.HTTP_200_OK,
            content=target_number,
            media_type="text/plain",
        )

    slog.warning(
        "exotel_connect_applet_number_not_found",
        call_sid=mask_identifier(resolved_call_sid),
    )
    return Response(
        status_code=status.HTTP_404_NOT_FOUND,
        content="",
        media_type="text/plain",
    )
