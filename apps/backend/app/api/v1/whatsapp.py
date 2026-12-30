"""
Edu-Voice-Ai - WhatsApp Automation API Router
Implements organization integration, call-time delivery intents, message queuing, and provider webhooks.
Specification: docs/whatsapp/00_WHATSAPP_AUTOMATION_MASTER_BLUEPRINT.md
"""

from datetime import datetime, timezone
import hashlib
from typing import Any, Dict, List, Optional
from uuid import UUID, uuid4
from fastapi import APIRouter, BackgroundTasks, Depends, Query, Path, Body, Header, Request, Response, status
from sqlalchemy import select, func, or_
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import settings
from app.core.exceptions import NotFoundException, AppException, ValidationException, ForbiddenException, ConflictException
from app.db.models.call import Call
from app.db.models.whatsapp import WhatsAppIntegration, WhatsAppDeliveryIntent, WhatsAppMessage, WhatsAppEvent
from app.db.session import get_db
from app.dependencies.auth import require_org_member_or_service_key, require_org_staff_or_service_key
from app.dependencies.rbac import require_org_admin
from app.schemas.common import SuccessResponse, PaginatedResponse, PaginatedMeta
from app.schemas.whatsapp import (
    WhatsAppConnectRequest,
    WhatsAppUpdateRequest,
    WhatsAppIntegrationResponse,
    WhatsAppIntentCreate,
    WhatsAppIntentResponse,
    WhatsAppMessageCreate,
    WhatsAppMessageResponse,
)
from app.services.whatsapp.normalizer import normalize_to_e164
from app.services.whatsapp.factory import get_whatsapp_provider

router = APIRouter(tags=["WhatsApp Automation"])
webhook_router = APIRouter(prefix="/internal/whatsapp", tags=["WhatsApp Internal Webhooks"])


def get_call_lookup_stmt(organization_id: UUID, call_identifier: str):
    """Matches call by either its internal UUID or external provider Call SID (Exotel)."""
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


# Canonical Topic to WhatsApp Template Mapping
# Maps both the Voice Engine's 10 topics and legacy/audit topics to approved templates.
CANONICAL_TOPIC_TEMPLATES: Dict[str, str] = {
    # Voice Engine topics
    "fees": "admission_fee_details",
    "fee": "admission_fee_details",
    "courses": "course_catalog_details",
    "course": "course_catalog_details",
    "eligibility": "eligibility_criteria_details",
    "admission_dates": "admission_dates_timeline",
    "application_process": "application_process_guide",
    "hostel": "hostel_facility_details",
    "scholarship": "scholarship_financial_aid",
    "placement": "placement_statistics_details",
    "documents_required": "documents_checklist",
    "contact_counsellor": "counsellor_contact_card",
    # Legacy / audit topics
    "brochure": "institution_brochure_download",
    "admission": "admission_process_timeline",
    "location": "campus_location_directions",
    "general": "admission_inquiry_followup",
}


def resolve_template_key(topic: str, preferred_template: Optional[str] = None) -> str:
    """Resolves canonical template key for a given topic or uses preferred override."""
    if preferred_template:
        return preferred_template
    cleaned = topic.strip().lower()
    if cleaned in CANONICAL_TOPIC_TEMPLATES:
        return CANONICAL_TOPIC_TEMPLATES[cleaned]
    for key, tmpl in CANONICAL_TOPIC_TEMPLATES.items():
        if key in cleaned:
            return tmpl
    return "admission_inquiry_followup"


# ==============================================================================
# 1. Organization WhatsApp Integration Endpoints
# ==============================================================================

@router.get(
    "/organizations/{organization_id}/integrations/whatsapp",
    response_model=SuccessResponse[WhatsAppIntegrationResponse],
)
async def get_whatsapp_integration(
    organization_id: UUID,
    db: AsyncSession = Depends(get_db),
    auth=Depends(require_org_member_or_service_key),
) -> SuccessResponse[WhatsAppIntegrationResponse]:
    """Get WhatsApp integration status and public configuration for an organization."""
    stmt = select(WhatsAppIntegration).where(WhatsAppIntegration.organization_id == organization_id)
    result = await db.execute(stmt)
    integration = result.scalar_one_or_none()

    if not integration:
        # Return default unconfigured integration record
        return SuccessResponse(
            success=True,
            data=WhatsAppIntegrationResponse(
                id=organization_id,  # Virtual ID
                organization_id=organization_id,
                provider="meta",
                business_account_id=None,
                phone_number_id=None,
                display_phone_number=None,
                status="disconnected",
                enabled=False,
                allow_inferred_followup=False,
                webhook_verified=False,
                config_metadata={},
                created_at=datetime.now(timezone.utc),
                updated_at=datetime.now(timezone.utc),
            ),
            message="No active WhatsApp integration found for this organization.",
        )

    # Sanitize config_metadata so access tokens or app secrets are never exposed
    safe_metadata = dict(integration.config_metadata)
    for secret_key in ("access_token", "access_token_enc", "app_secret"):
        safe_metadata.pop(secret_key, None)

    return SuccessResponse(
        success=True,
        data=WhatsAppIntegrationResponse(
            id=integration.id,
            organization_id=integration.organization_id,
            provider=integration.provider,
            business_account_id=integration.business_account_id,
            phone_number_id=integration.phone_number_id,
            display_phone_number=integration.display_phone_number,
            status=integration.status,
            enabled=integration.enabled,
            allow_inferred_followup=integration.allow_inferred_followup,
            webhook_verified=integration.webhook_verified,
            config_metadata=safe_metadata,
            created_at=integration.created_at,
            updated_at=integration.updated_at,
        ),
        message="WhatsApp integration retrieved successfully.",
    )


@router.post(
    "/organizations/{organization_id}/integrations/whatsapp/connect",
    response_model=SuccessResponse[WhatsAppIntegrationResponse],
    status_code=status.HTTP_200_OK,
)
async def connect_whatsapp_integration(
    organization_id: UUID,
    payload: WhatsAppConnectRequest,
    db: AsyncSession = Depends(get_db),
    auth=Depends(require_org_staff_or_service_key),
) -> SuccessResponse[WhatsAppIntegrationResponse]:
    """Connects or updates organization WhatsApp Business integration (Staff/Admin only)."""
    stmt = select(WhatsAppIntegration).where(WhatsAppIntegration.organization_id == organization_id)
    result = await db.execute(stmt)
    integration = result.scalar_one_or_none()

    meta = dict(payload.config_metadata)
    if payload.access_token:
        # Securely store access_token in server-side metadata
        meta["access_token"] = payload.access_token

    if not integration:
        now = datetime.now(timezone.utc)
        integration = WhatsAppIntegration(
            id=uuid4(),
            organization_id=organization_id,
            provider=payload.provider,
            business_account_id=payload.business_account_id,
            phone_number_id=payload.phone_number_id,
            display_phone_number=payload.display_phone_number,
            status="connected",
            enabled=payload.enabled,
            allow_inferred_followup=payload.allow_inferred_followup,
            webhook_verified=False,
            config_metadata=meta,
            created_at=now,
            updated_at=now,
        )
        db.add(integration)
    else:
        integration.provider = payload.provider
        if payload.business_account_id:
            integration.business_account_id = payload.business_account_id
        if payload.phone_number_id:
            integration.phone_number_id = payload.phone_number_id
        if payload.display_phone_number:
            integration.display_phone_number = payload.display_phone_number
        integration.enabled = payload.enabled
        integration.allow_inferred_followup = payload.allow_inferred_followup
        integration.status = "connected"
        integration.config_metadata = meta

    await db.commit()
    await db.refresh(integration)

    safe_metadata = dict(integration.config_metadata)
    for secret_key in ("access_token", "access_token_enc", "app_secret"):
        safe_metadata.pop(secret_key, None)

    return SuccessResponse(
        success=True,
        data=WhatsAppIntegrationResponse(
            id=integration.id,
            organization_id=integration.organization_id,
            provider=integration.provider,
            business_account_id=integration.business_account_id,
            phone_number_id=integration.phone_number_id,
            display_phone_number=integration.display_phone_number,
            status=integration.status,
            enabled=integration.enabled,
            allow_inferred_followup=integration.allow_inferred_followup,
            webhook_verified=integration.webhook_verified,
            config_metadata=safe_metadata,
            created_at=integration.created_at,
            updated_at=integration.updated_at,
        ),
        message="WhatsApp integration connected successfully.",
    )


@router.patch(
    "/organizations/{organization_id}/integrations/whatsapp",
    response_model=SuccessResponse[WhatsAppIntegrationResponse],
)
async def update_whatsapp_integration(
    organization_id: UUID,
    payload: WhatsAppUpdateRequest,
    db: AsyncSession = Depends(get_db),
    auth=Depends(require_org_staff_or_service_key),
) -> SuccessResponse[WhatsAppIntegrationResponse]:
    """Updates WhatsApp integration settings (e.g. toggle enabled state or allow inferred followup)."""
    stmt = select(WhatsAppIntegration).where(WhatsAppIntegration.organization_id == organization_id)
    result = await db.execute(stmt)
    integration = result.scalar_one_or_none()

    if not integration:
        raise NotFoundException("WhatsAppIntegration", str(organization_id))

    if payload.enabled is not None:
        integration.enabled = payload.enabled
    if payload.allow_inferred_followup is not None:
        integration.allow_inferred_followup = payload.allow_inferred_followup
    if payload.display_phone_number is not None:
        integration.display_phone_number = payload.display_phone_number
    if payload.config_metadata is not None:
        merged = dict(integration.config_metadata)
        merged.update(payload.config_metadata)
        integration.config_metadata = merged

    await db.commit()
    await db.refresh(integration)

    safe_metadata = dict(integration.config_metadata)
    for secret_key in ("access_token", "access_token_enc", "app_secret"):
        safe_metadata.pop(secret_key, None)

    return SuccessResponse(
        success=True,
        data=WhatsAppIntegrationResponse(
            id=integration.id,
            organization_id=integration.organization_id,
            provider=integration.provider,
            business_account_id=integration.business_account_id,
            phone_number_id=integration.phone_number_id,
            display_phone_number=integration.display_phone_number,
            status=integration.status,
            enabled=integration.enabled,
            allow_inferred_followup=integration.allow_inferred_followup,
            webhook_verified=integration.webhook_verified,
            config_metadata=safe_metadata,
            created_at=integration.created_at,
            updated_at=integration.updated_at,
        ),
        message="WhatsApp integration updated successfully.",
    )


# ==============================================================================
# 2. Call-Time WhatsApp Delivery Intent Endpoint
# ==============================================================================

@router.post(
    "/organizations/{organization_id}/calls/{call_id}/whatsapp-intents",
    response_model=SuccessResponse[WhatsAppIntentResponse],
    status_code=status.HTTP_201_CREATED,
)
async def create_whatsapp_intent(
    organization_id: UUID,
    call_id: str = Path(..., description="Call UUID or Exotel Call SID"),
    payload: WhatsAppIntentCreate = Body(...),
    response: Response = None,
    db: AsyncSession = Depends(get_db),
    auth=Depends(require_org_staff_or_service_key),
) -> SuccessResponse[WhatsAppIntentResponse]:
    """
    Records an explicit request or eligible follow-up intent from a voice call.
    Automatically reuses caller's trusted inbound number from the call record.
    Idempotent: Prevents duplicate delivery intents for the same call and topic.
    """
    # 1. Resolve Call
    stmt = get_call_lookup_stmt(organization_id, call_id)
    result = await db.execute(stmt)
    call = result.scalar_one_or_none()

    if not call:
        raise NotFoundException(f"Call with ID/SID '{call_id}' not found in this organization.")

    # 2. Extract & Normalize Recipient Phone Number
    raw_recipient = payload.recipient_phone or payload.recipient_phone_e164 or call.caller_number
    if not raw_recipient or raw_recipient == "unknown":
        raise ValidationException("Cannot determine recipient phone number: Inbound caller number is unavailable.")

    try:
        normalized_recipient = normalize_to_e164(raw_recipient)
    except ValueError as e:
        raise ValidationException(f"Invalid recipient phone number format: {e}")

    # 3. Normalize Consent Type
    consent_type = payload.intent_type or "EXPLICIT_REQUEST"
    if payload.consent:
        if payload.consent.lower() in ("explicit", "yes", "true"):
            consent_type = "EXPLICIT_REQUEST"
        elif payload.consent.lower() in ("inferred", "interest"):
            consent_type = "POST_CALL_POLICY_ELIGIBLE"

    topic = payload.topic.strip().lower()

    # 4. Enforce Idempotency / Deduplication
    idempotency_key = (
        payload.idempotency_key
        or f"{organization_id}:{call.id}:{topic}:{consent_type}"
    )

    existing_stmt = select(WhatsAppDeliveryIntent).where(
        WhatsAppDeliveryIntent.organization_id == organization_id,
        WhatsAppDeliveryIntent.call_id == call.id,
        WhatsAppDeliveryIntent.topic == topic,
        WhatsAppDeliveryIntent.consent_type == consent_type,
    )
    existing_intent = (await db.execute(existing_stmt)).scalar_one_or_none()

    if existing_intent:
        if response:
            response.status_code = status.HTTP_200_OK
        return SuccessResponse(
            success=True,
            data=WhatsAppIntentResponse.model_validate(existing_intent),
            message="Existing WhatsApp delivery intent returned (idempotent).",
        )

    # 5. Create Delivery Intent
    now = datetime.now(timezone.utc)
    intent = WhatsAppDeliveryIntent(
        id=uuid4(),
        organization_id=organization_id,
        call_id=call.id,
        session_id=payload.session_id or payload.source_session_id or call.provider_call_id,
        agent_id=payload.agent_id or call.agent_id,
        contact_id=payload.contact_id,
        recipient_phone_e164=normalized_recipient,
        topic=topic,
        consent_type=consent_type,
        source=payload.source or "voice_call",
        status="pending",
        content_reference=payload.content_reference or {},
        idempotency_key=idempotency_key,
        created_at=now,
    )
    db.add(intent)
    await db.flush()

    # 6. Automatic Message Queuing if Explicitly Consented
    int_stmt = select(WhatsAppIntegration).where(WhatsAppIntegration.organization_id == organization_id)
    integration = (await db.execute(int_stmt)).scalar_one_or_none()

    should_send = False
    if consent_type == "EXPLICIT_REQUEST":
        should_send = True
    elif consent_type == "POST_CALL_POLICY_ELIGIBLE":
        # Check institution policy
        if integration and integration.enabled and integration.allow_inferred_followup:
            should_send = True

    if should_send:
        # Check if message already exists with this idempotency key
        msg_idempotency = f"{organization_id}:{call.id}:{topic}:intent_{intent.id}"
        msg_stmt = select(WhatsAppMessage).where(WhatsAppMessage.idempotency_key == msg_idempotency)
        existing_msg = (await db.execute(msg_stmt)).scalar_one_or_none()

        if not existing_msg:
            # Coexistence: send through the organization's own number with its configured template
            # (location / brochure header etc.). Falls back to the legacy provider path otherwise.
            from app.services.whatsapp.base import WhatsAppSendResult
            from app.services.whatsapp.post_call import send_post_call_share
            share = await send_post_call_share(db, integration, normalized_recipient, topic)
            if share is not None:
                template_name = share.template_name
                send_res = WhatsAppSendResult(
                    success=share.success,
                    provider_message_id=share.provider_message_id,
                    status="sent" if share.success else "failed",
                    failure_code=None if share.success else "GRAPH_ERROR",
                    failure_reason=share.error,
                )
            else:
                provider = get_whatsapp_provider(integration)
                template_name = resolve_template_key(topic, payload.template_key)
                send_res = await provider.send_template(
                    recipient_phone_e164=normalized_recipient,
                    template_key=template_name,
                    parameters={"topic": topic, "institution": "Admissions Office"},
                )

            msg = WhatsAppMessage(
                id=uuid4(),
                organization_id=organization_id,
                intent_id=intent.id,
                call_id=call.id,
                recipient_phone_e164=normalized_recipient,
                topic=topic,
                template_key=template_name,
                message_body=f"Information regarding {topic} sent via WhatsApp.",
                provider_message_id=send_res.provider_message_id,
                status=send_res.status,
                failure_code=send_res.failure_code,
                failure_reason=send_res.failure_reason,
                delivery_reason=consent_type.lower(),
                idempotency_key=msg_idempotency,
                sent_at=now if send_res.success else None,
                created_at=now,
                updated_at=now,
            )
            db.add(msg)
            intent.status = "completed" if send_res.success else "failed"

    await db.commit()
    await db.refresh(intent)

    return SuccessResponse(
        success=True,
        data=WhatsAppIntentResponse.model_validate(intent),
        message="WhatsApp delivery intent recorded and processed successfully.",
    )


# ==============================================================================
# 3. WhatsApp Messages Queuing and History Endpoints
# ==============================================================================

@router.post(
    "/organizations/{organization_id}/whatsapp/messages",
    response_model=SuccessResponse[WhatsAppMessageResponse],
    status_code=status.HTTP_201_CREATED,
)
async def create_whatsapp_message(
    organization_id: UUID,
    payload: WhatsAppMessageCreate,
    response: Response = None,
    db: AsyncSession = Depends(get_db),
    auth=Depends(require_org_staff_or_service_key),
) -> SuccessResponse[WhatsAppMessageResponse]:
    """Manually queue or send an approved WhatsApp follow-up message (Staff only)."""
    # 1. Resolve Recipient Phone
    raw_recipient = payload.recipient_phone
    if not raw_recipient and payload.call_id:
        call = await db.get(Call, payload.call_id)
        if call and call.organization_id == organization_id:
            raw_recipient = call.caller_number

    if not raw_recipient or raw_recipient == "unknown":
        raise ValidationException("Recipient phone number must be provided or derived from a valid call.")

    normalized_recipient = normalize_to_e164(raw_recipient)
    topic = payload.topic.strip().lower()

    # 2. Enforce Idempotency
    idempotency_key = (
        payload.idempotency_key
        or f"{organization_id}:{payload.call_id or 'direct'}:{topic}:{payload.delivery_reason}"
    )

    existing_stmt = select(WhatsAppMessage).where(WhatsAppMessage.idempotency_key == idempotency_key)
    existing_msg = (await db.execute(existing_stmt)).scalar_one_or_none()

    if existing_msg and existing_msg.organization_id != organization_id:
        # Client-supplied idempotency keys are global; never return another tenant's message.
        raise ConflictException("This idempotency_key is already in use. Use a different key.")

    if existing_msg:
        if response:
            response.status_code = status.HTTP_200_OK
        return SuccessResponse(
            success=True,
            data=WhatsAppMessageResponse.model_validate(existing_msg),
            message="Existing WhatsApp message returned (idempotent duplicate prevention).",
        )

    # 3. Check Organization Integration
    int_stmt = select(WhatsAppIntegration).where(WhatsAppIntegration.organization_id == organization_id)
    integration = (await db.execute(int_stmt)).scalar_one_or_none()

    provider = get_whatsapp_provider(integration)
    template_key = resolve_template_key(topic, payload.template_key)

    # 4. Dispatch Message via Provider
    if payload.message_body:
        send_res = await provider.send_text(
            recipient_phone_e164=normalized_recipient,
            message_body=payload.message_body,
        )
    else:
        send_res = await provider.send_template(
            recipient_phone_e164=normalized_recipient,
            template_key=template_key,
            parameters={"topic": topic},
        )

    now = datetime.now(timezone.utc)
    message = WhatsAppMessage(
        id=uuid4(),
        organization_id=organization_id,
        call_id=payload.call_id,
        lead_id=payload.lead_id,
        recipient_phone_e164=normalized_recipient,
        topic=topic,
        template_key=template_key,
        message_body=payload.message_body or f"Template: {template_key}",
        provider_message_id=send_res.provider_message_id,
        status=send_res.status,
        failure_code=send_res.failure_code,
        failure_reason=send_res.failure_reason,
        delivery_reason=payload.delivery_reason,
        idempotency_key=idempotency_key,
        sent_at=now if send_res.success else None,
        created_at=now,
        updated_at=now,
    )
    db.add(message)
    await db.commit()
    await db.refresh(message)

    return SuccessResponse(
        success=True,
        data=WhatsAppMessageResponse.model_validate(message),
        message="WhatsApp message queued and sent successfully.",
    )


@router.get(
    "/organizations/{organization_id}/whatsapp/messages",
    response_model=PaginatedResponse[WhatsAppMessageResponse],
)
async def list_whatsapp_messages(
    organization_id: UUID,
    page: int = Query(1, ge=1),
    page_size: int = Query(20, ge=1, le=100),
    status_filter: Optional[str] = Query(None, alias="status"),
    topic_filter: Optional[str] = Query(None, alias="topic", max_length=100),
    call_id: Optional[UUID] = Query(None),
    recipient_phone: Optional[str] = Query(None, max_length=20),
    db: AsyncSession = Depends(get_db),
    auth=Depends(require_org_member_or_service_key),
) -> PaginatedResponse[WhatsAppMessageResponse]:
    """List WhatsApp message delivery history with tenant isolation and filtering."""
    stmt = select(WhatsAppMessage).where(WhatsAppMessage.organization_id == organization_id)
    count_stmt = select(func.count(WhatsAppMessage.id)).where(WhatsAppMessage.organization_id == organization_id)

    if status_filter:
        stmt = stmt.where(WhatsAppMessage.status == status_filter)
        count_stmt = count_stmt.where(WhatsAppMessage.status == status_filter)
    if topic_filter:
        stmt = stmt.where(WhatsAppMessage.topic.ilike(f"%{topic_filter}%"))
        count_stmt = count_stmt.where(WhatsAppMessage.topic.ilike(f"%{topic_filter}%"))
    if call_id:
        stmt = stmt.where(WhatsAppMessage.call_id == call_id)
        count_stmt = count_stmt.where(WhatsAppMessage.call_id == call_id)
    if recipient_phone:
        stmt = stmt.where(WhatsAppMessage.recipient_phone_e164.ilike(f"%{recipient_phone}%"))
        count_stmt = count_stmt.where(WhatsAppMessage.recipient_phone_e164.ilike(f"%{recipient_phone}%"))

    total = (await db.execute(count_stmt)).scalar_one()

    offset = (page - 1) * page_size
    stmt = stmt.order_by(WhatsAppMessage.created_at.desc()).offset(offset).limit(page_size)
    result = await db.execute(stmt)
    records = result.scalars().all()

    items = [WhatsAppMessageResponse.model_validate(m) for m in records]

    return PaginatedResponse(
        success=True,
        data=items,
        meta=PaginatedMeta(
            total=total,
            page=page,
            page_size=page_size,
            total_pages=(total + page_size - 1) // page_size if page_size else 1,
        ),
    )


@router.get(
    "/organizations/{organization_id}/whatsapp/messages/{message_id}",
    response_model=SuccessResponse[WhatsAppMessageResponse],
)
async def get_whatsapp_message(
    organization_id: UUID,
    message_id: UUID,
    db: AsyncSession = Depends(get_db),
    auth=Depends(require_org_member_or_service_key),
) -> SuccessResponse[WhatsAppMessageResponse]:
    """Get single WhatsApp message delivery details and timestamp timeline."""
    stmt = select(WhatsAppMessage).where(
        WhatsAppMessage.id == message_id,
        WhatsAppMessage.organization_id == organization_id,
    )
    result = await db.execute(stmt)
    message = result.scalar_one_or_none()

    if not message:
        raise NotFoundException("WhatsAppMessage", str(message_id))

    return SuccessResponse(
        success=True,
        data=WhatsAppMessageResponse.model_validate(message),
        message="WhatsApp message retrieved successfully.",
    )


# ==============================================================================
# 4. Internal Provider Webhook Endpoints
# ==============================================================================

@webhook_router.get("/webhook")
async def verify_whatsapp_webhook(
    hub_mode: Optional[str] = Query(None, alias="hub.mode"),
    hub_challenge: Optional[str] = Query(None, alias="hub.challenge"),
    hub_verify_token: Optional[str] = Query(None, alias="hub.verify_token"),
):
    """
    Handles Meta WhatsApp Cloud API Webhook verification challenge.
    GET /api/v1/internal/whatsapp/webhook?hub.mode=subscribe&hub.challenge=...&hub.verify_token=...
    """
    if hub_mode == "subscribe" and hub_verify_token == settings.WHATSAPP_WEBHOOK_VERIFY_TOKEN:
        return Response(content=hub_challenge or "", media_type="text/plain", status_code=200)

    raise ForbiddenException(message="Webhook verification token mismatch.")


@webhook_router.post("/webhook")
async def process_whatsapp_webhook(
    request: Request,
    background_tasks: BackgroundTasks,
    db: AsyncSession = Depends(get_db),
    x_hub_signature_256: Optional[str] = Header(None, alias="X-Hub-Signature-256"),
):
    """
    Receives and processes provider delivery callbacks (sent, delivered, read, failed).
    Enforces payload SHA256 deduplication and idempotent status correlation.
    """
    raw_body = await request.body()
    payload_hash = hashlib.sha256(raw_body).hexdigest()

    # 1. Idempotency Check: Don't re-process duplicate webhook payloads
    existing_event = (
        await db.execute(select(WhatsAppEvent).where(WhatsAppEvent.payload_hash == payload_hash))
    ).scalar_one_or_none()

    if existing_event:
        return {"status": "already_processed", "event_id": str(existing_event.id)}

    try:
        payload = await request.json()
    except Exception:
        raise ValidationException("Invalid JSON payload.")

    # When the Meta app secret is configured every webhook must carry a valid signature.
    if settings.WHATSAPP_APP_SECRET:
        from app.services.whatsapp.meta import MetaCloudWhatsAppProvider
        verifier = MetaCloudWhatsAppProvider(access_token="", phone_number_id="", app_secret=settings.WHATSAPP_APP_SECRET)
        if not verifier.verify_webhook_signature(raw_body, x_hub_signature_256):
            raise ForbiddenException(message="Invalid X-Hub-Signature-256 header.")
    try:
        provider = get_whatsapp_provider()
    except Exception:
        from app.services.whatsapp.mock import MockWhatsAppProvider
        provider = MockWhatsAppProvider()

    events = provider.parse_webhook_events(payload)

    _STATUS_RANK = {"queued": 1, "accepted": 2, "sent": 3, "delivered": 4, "read": 5, "failed": 6}

    processed_count = 0
    for evt in events:
        provider_msg_id = evt.get("provider_message_id")
        evt_status = evt.get("status")

        if not provider_msg_id or not evt_status:
            continue

        # Find matching WhatsAppMessage
        msg_stmt = select(WhatsAppMessage).where(WhatsAppMessage.provider_message_id == provider_msg_id)
        message = (await db.execute(msg_stmt)).scalar_one_or_none()

        now = datetime.now(timezone.utc)
        if message:
            cur_rank = _STATUS_RANK.get(message.status, 0)
            new_rank = _STATUS_RANK.get(evt_status, 0)
            # Monotonic status progression: only update if new rank >= current rank (or terminal failure)
            if new_rank >= cur_rank:
                message.status = evt_status
                if evt_status == "sent" and not message.sent_at:
                    message.sent_at = now
                elif evt_status == "delivered":
                    message.delivered_at = now
                elif evt_status == "read":
                    message.read_at = now
                elif evt_status == "failed":
                    errors = evt.get("errors", [])
                    if errors:
                        message.failure_code = str(errors[0].get("code", "UNKNOWN"))
                        message.failure_reason = str(errors[0].get("title") or errors[0].get("message", "Delivery failed"))

        # Record WhatsAppEvent audit record
        event_record = WhatsAppEvent(
            id=uuid4(),
            organization_id=message.organization_id if message else None,
            provider="meta",
            provider_event_id=evt.get("provider_event_id"),
            message_id=message.id if message else None,
            event_type=evt_status,
            payload_hash=f"{payload_hash}_{evt.get('provider_event_id') or processed_count}",
            raw_payload=evt,
            received_at=now,
        )
        db.add(event_record)
        processed_count += 1

    # Coexistence: inbound chats, app echoes, history, contacts, template status, chat delivery status.
    from app.services.whatsapp.inbound import process_webhook_payload
    bot_jobs = await process_webhook_payload(db, payload)

    await db.commit()

    for job in bot_jobs:
        background_tasks.add_task(_run_bot_job_background, job)

    return {
        "status": "processed",
        "events_processed": processed_count,
        "bot_replies_scheduled": len(bot_jobs),
        "payload_hash": payload_hash,
    }


async def _run_bot_job_background(job) -> None:
    """Runs after the webhook has answered Meta, with its own DB session."""
    import logging
    from app.db.session import AsyncSessionLocal
    from app.services.whatsapp.inbound import run_bot_job
    try:
        async with AsyncSessionLocal() as session:
            await run_bot_job(session, job)
            await session.commit()
    except Exception:
        logging.getLogger("edu_voice_backend.whatsapp").exception("WhatsApp bot reply failed")


# ==============================================================================
# 5. WhatsApp V2 Templates and Conversations Endpoints
# ==============================================================================

from app.db.models.whatsapp import WhatsAppConversation, WhatsAppTemplate


# Conversations list moved to app/api/v1/whatsapp_coexistence.py (inbox with bot state).


@router.get(
    "/organizations/{organization_id}/whatsapp/templates",
    response_model=SuccessResponse[List[dict]],
)
async def list_whatsapp_templates(
    organization_id: UUID,
    db: AsyncSession = Depends(get_db),
    auth=Depends(require_org_member_or_service_key),
):
    """List approved WhatsApp templates for organization."""
    stmt = (
        select(WhatsAppTemplate)
        .where(WhatsAppTemplate.organization_id == organization_id)
        .order_by(WhatsAppTemplate.name.asc())
    )
    res = await db.execute(stmt)
    templates = res.scalars().all()
    # Only real templates synced from (or submitted to) Meta are returned; never placeholders.
    data = [
        {
            "id": str(t.id),
            "name": t.name,
            "category": t.category,
            "status": t.status,
            "language": t.language,
            "components": t.components,
            "rejected_reason": t.rejected_reason,
        }
        for t in templates
    ]
    return SuccessResponse(success=True, data=data, message="Templates retrieved.")
