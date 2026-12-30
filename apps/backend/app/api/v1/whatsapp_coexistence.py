"""
WhatsApp coexistence API: connect a WhatsApp Business app number (Embedded Signup), shared inbox
with the RAG chatbot, templates, campaigns and opt-outs.

All routes are tenant scoped: /organizations/{organization_id}/whatsapp/...
"""

import logging
import re
from datetime import datetime
from typing import Any, Dict, List, Optional
from uuid import UUID

from fastapi import APIRouter, BackgroundTasks, Depends, Query
from pydantic import BaseModel, Field
from sqlalchemy import or_, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import settings
from app.core.exceptions import AppException, NotFoundException, ValidationException
from app.db.models.whatsapp import (
    WhatsAppCampaign,
    WhatsAppCampaignRecipient,
    WhatsAppChatMessage,
    WhatsAppConversation,
    WhatsAppIntegration,
    WhatsAppOptOut,
    WhatsAppTemplate,
)
from app.db.session import get_db
from app.dependencies.auth import require_org_member_or_service_key, require_org_staff_or_service_key
from app.dependencies.rbac import require_org_admin
from app.schemas.common import SuccessResponse
from app.services.whatsapp import campaigns as campaign_service
from app.services.whatsapp.conversations import (
    add_opt_out,
    get_integration,
    graph_client_for,
    is_connected,
    record_message,
    remove_opt_out,
    send_text_in_conversation,
    to_e164,
    utcnow,
    within_service_window,
)
from app.services.whatsapp.crypto import TokenEncryptionError, encrypt_token, redact_metadata
from app.services.whatsapp.graph import GraphAPIError, WhatsAppGraphClient

logger = logging.getLogger("edu_voice_backend.whatsapp.coexistence")
router = APIRouter(tags=["WhatsApp Coexistence"])

PREFIX = "/organizations/{organization_id}/whatsapp"


def _user_id(auth: Any) -> Optional[UUID]:
    return getattr(auth, "user_id", None)


def _bad_request(message: str, code: str = "WHATSAPP_ERROR") -> AppException:
    return AppException(message=message, status_code=400, error_code=code)


def _iso(dt: Optional[datetime]) -> Optional[str]:
    return dt.isoformat() if dt else None


async def _require_connected(db: AsyncSession, organization_id: UUID) -> WhatsAppIntegration:
    integration = await get_integration(db, organization_id)
    if not is_connected(integration):
        raise _bad_request("Connect your WhatsApp Business number first.", "WHATSAPP_NOT_CONNECTED")
    return integration


def integration_view(i: Optional[WhatsAppIntegration]) -> Dict[str, Any]:
    if not i:
        return {"connected": False, "status": "disconnected"}
    meta = redact_metadata(i.config_metadata)
    return {
        "connected": is_connected(i),
        "status": i.status,
        "enabled": i.enabled,
        "mode": meta.get("mode", "cloud_api"),
        "business_account_id": i.business_account_id,
        "phone_number_id": i.phone_number_id,
        "display_phone_number": i.display_phone_number,
        "verified_name": meta.get("verified_name"),
        "quality_rating": meta.get("quality_rating"),
        "platform_type": meta.get("platform_type"),
        "connected_at": meta.get("connected_at"),
        "history_sync_requested": meta.get("history_sync_requested", False),
        "settings": {
            "chatbot_enabled": meta.get("chatbot_enabled", True),
            "pause_bot_on_app_reply": meta.get("pause_bot_on_app_reply", True),
            "allow_inferred_followup": i.allow_inferred_followup,
            "post_call_shares": meta.get("post_call_shares", {}),
        },
    }


# ==============================================================================
# 1. Onboarding (Embedded Signup with coexistence)
# ==============================================================================

@router.get(PREFIX + "/onboarding/config")
async def onboarding_config(organization_id: UUID, db: AsyncSession = Depends(get_db), auth=Depends(require_org_member_or_service_key)):
    """Public values the browser needs to open Meta's Embedded Signup popup."""
    integration = await get_integration(db, organization_id)
    return SuccessResponse(data={
        "app_id": settings.META_APP_ID,
        "config_id": settings.META_EMBEDDED_SIGNUP_CONFIG_ID,
        "graph_version": settings.WHATSAPP_GRAPH_VERSION,
        "configured": bool(settings.META_APP_ID and settings.META_EMBEDDED_SIGNUP_CONFIG_ID and settings.WHATSAPP_APP_SECRET
                           and settings.WHATSAPP_TOKEN_ENCRYPTION_KEY),
        "integration": integration_view(integration),
    })


class OnboardingComplete(BaseModel):
    code: str = Field(..., min_length=10, max_length=2048)
    waba_id: str = Field(..., pattern=r"^\d{5,25}$")
    phone_number_id: str = Field(..., pattern=r"^\d{5,25}$")
    share_history: bool = True  # business chose to share chat history in the signup flow


@router.post(PREFIX + "/onboarding/complete")
async def onboarding_complete(
    organization_id: UUID,
    body: OnboardingComplete,
    db: AsyncSession = Depends(get_db),
    membership=Depends(require_org_admin),
):
    """Called by the browser right after Embedded Signup finishes (the code expires in ~30 seconds)."""
    if not settings.WHATSAPP_TOKEN_ENCRYPTION_KEY:
        raise _bad_request("Server is missing WHATSAPP_TOKEN_ENCRYPTION_KEY.", "WHATSAPP_NOT_CONFIGURED")

    other = (
        await db.execute(
            select(WhatsAppIntegration).where(
                WhatsAppIntegration.phone_number_id == body.phone_number_id,
                WhatsAppIntegration.organization_id != organization_id,
            )
        )
    ).scalars().first()
    if other:
        raise _bad_request("This WhatsApp number is already connected to another organization.", "WHATSAPP_NUMBER_IN_USE")

    try:
        token = await WhatsAppGraphClient.exchange_code_for_token(body.code)
        client = WhatsAppGraphClient(token)
        await client.subscribe_app(body.waba_id)
        phone = await client.get_phone_number(body.phone_number_id)
    except GraphAPIError as exc:
        logger.warning("onboarding failed org=%s: %s (%s)", organization_id, exc, exc.code)
        raise _bad_request(f"Meta rejected the connection: {exc}", "WHATSAPP_ONBOARDING_FAILED")

    sync_results: Dict[str, str] = {}
    # Coexistence: contacts and (optionally) 6 months of chat history must be requested within 24 h.
    for sync_type in ["smb_app_state_sync"] + (["history"] if body.share_history else []):
        try:
            await client.sync_smb_app_data(body.phone_number_id, sync_type)
            sync_results[sync_type] = "requested"
        except GraphAPIError as exc:
            sync_results[sync_type] = f"failed: {exc}"[:200]

    try:
        token_enc = encrypt_token(token)
    except TokenEncryptionError as exc:
        raise _bad_request(str(exc), "WHATSAPP_NOT_CONFIGURED")

    integration = await get_integration(db, organization_id)
    if not integration:
        integration = WhatsAppIntegration(organization_id=organization_id, config_metadata={})
        db.add(integration)
    old_meta = dict(integration.config_metadata or {})
    old_meta.pop("access_token", None)
    integration.provider = "meta"
    integration.business_account_id = body.waba_id
    integration.phone_number_id = body.phone_number_id
    integration.display_phone_number = phone.get("display_phone_number")
    integration.status = "connected"
    integration.enabled = True
    integration.webhook_verified = True
    integration.config_metadata = {
        **old_meta,
        "access_token_enc": token_enc,
        "mode": "coexistence",
        "verified_name": phone.get("verified_name"),
        "quality_rating": phone.get("quality_rating"),
        "platform_type": phone.get("platform_type"),
        "throughput": (phone.get("throughput") or {}).get("level"),
        "connected_at": utcnow().isoformat(),
        "connected_by": str(getattr(membership, "user_id", "")),
        "history_sync_requested": sync_results.get("history") == "requested",
        "sync_results": sync_results,
    }
    await db.commit()
    await db.refresh(integration)
    return SuccessResponse(data=integration_view(integration), message="WhatsApp connected.")


@router.post(PREFIX + "/disconnect")
async def disconnect(organization_id: UUID, db: AsyncSession = Depends(get_db), membership=Depends(require_org_admin)):
    """Stops Callwise using the number. The business keeps using the WhatsApp Business app as before.
    (To fully remove access the business can also disconnect in the app: Settings > Account > Business Platform.)"""
    integration = await get_integration(db, organization_id)
    if not integration:
        raise NotFoundException("No WhatsApp integration for this organization.")
    meta = dict(integration.config_metadata or {})
    meta.pop("access_token_enc", None)
    meta.pop("access_token", None)
    meta["disconnected_at"] = utcnow().isoformat()
    integration.config_metadata = meta
    integration.status = "disconnected"
    integration.enabled = False
    await db.commit()
    return SuccessResponse(data=integration_view(integration), message="WhatsApp disconnected.")


class SettingsUpdate(BaseModel):
    chatbot_enabled: Optional[bool] = None
    pause_bot_on_app_reply: Optional[bool] = None
    allow_inferred_followup: Optional[bool] = None
    post_call_shares: Optional[Dict[str, Dict[str, Any]]] = None


@router.get(PREFIX + "/settings")
async def get_settings(organization_id: UUID, db: AsyncSession = Depends(get_db), auth=Depends(require_org_member_or_service_key)):
    return SuccessResponse(data=integration_view(await get_integration(db, organization_id)))


@router.patch(PREFIX + "/settings")
async def update_settings(organization_id: UUID, body: SettingsUpdate, db: AsyncSession = Depends(get_db), membership=Depends(require_org_admin)):
    integration = await get_integration(db, organization_id)
    if not integration:
        raise NotFoundException("Connect WhatsApp first.")
    meta = dict(integration.config_metadata or {})
    for key in ("chatbot_enabled", "pause_bot_on_app_reply"):
        val = getattr(body, key)
        if val is not None:
            meta[key] = val
    if body.post_call_shares is not None:
        for topic, cfg in body.post_call_shares.items():
            if not re.fullmatch(r"[a-z0-9_]{2,40}", topic) or not cfg.get("template_name"):
                raise ValidationException(f"Invalid post-call share for '{topic}': needs a template_name.")
        meta["post_call_shares"] = body.post_call_shares
    if body.allow_inferred_followup is not None:
        integration.allow_inferred_followup = body.allow_inferred_followup
    integration.config_metadata = meta
    await db.commit()
    return SuccessResponse(data=integration_view(integration), message="Settings saved.")


# ==============================================================================
# 2. Inbox
# ==============================================================================

def conversation_view(c: WhatsAppConversation, now: Optional[datetime] = None) -> Dict[str, Any]:
    return {
        "id": str(c.id),
        "contact_phone": c.contact_phone_e164,
        "contact_name": c.contact_name or c.contact_phone_e164,
        "lead_id": str(c.lead_id) if c.lead_id else None,
        "status": c.status,
        "bot_enabled": c.bot_enabled,
        "unread_count": c.unread_count or 0,
        "last_message_at": _iso(c.last_message_at),
        "last_message_preview": c.last_message_preview,
        "last_inbound_at": _iso(c.last_inbound_at),
        "window_open": within_service_window(c, now),
        "opted_out": bool((c.metadata_ or {}).get("opted_out")),
    }


def message_view(m: WhatsAppChatMessage) -> Dict[str, Any]:
    return {
        "id": str(m.id),
        "direction": m.direction,
        "sender": m.sender,
        "message_type": m.message_type,
        "body": m.body,
        "status": m.status,
        "failure_reason": m.failure_reason,
        "created_at": _iso(m.created_at),
        "sources": (m.payload or {}).get("sources") if m.sender == "bot" else None,
    }


@router.get(PREFIX + "/conversations")
async def list_conversations(
    organization_id: UUID,
    status: Optional[str] = Query(None, pattern="^(active|needs_human|resolved)$"),
    q: Optional[str] = Query(None, max_length=100),
    limit: int = Query(50, ge=1, le=200),
    db: AsyncSession = Depends(get_db),
    auth=Depends(require_org_member_or_service_key),
):
    stmt = select(WhatsAppConversation).where(WhatsAppConversation.organization_id == organization_id)
    if status:
        stmt = stmt.where(WhatsAppConversation.status == status)
    if q:
        like = f"%{q}%"
        stmt = stmt.where(or_(WhatsAppConversation.contact_name.ilike(like), WhatsAppConversation.contact_phone_e164.ilike(like)))
    rows = (await db.execute(stmt.order_by(WhatsAppConversation.last_message_at.desc()).limit(limit))).scalars().all()
    now = utcnow()
    return SuccessResponse(data=[conversation_view(c, now) for c in rows], message="Conversations retrieved.")


async def _get_conv(db: AsyncSession, organization_id: UUID, conversation_id: UUID) -> WhatsAppConversation:
    conv = (
        await db.execute(
            select(WhatsAppConversation).where(WhatsAppConversation.id == conversation_id, WhatsAppConversation.organization_id == organization_id)
        )
    ).scalar_one_or_none()
    if not conv:
        raise NotFoundException("Conversation not found.")
    return conv


@router.get(PREFIX + "/conversations/{conversation_id}/messages")
async def conversation_messages(
    organization_id: UUID,
    conversation_id: UUID,
    limit: int = Query(100, ge=1, le=500),
    db: AsyncSession = Depends(get_db),
    auth=Depends(require_org_member_or_service_key),
):
    conv = await _get_conv(db, organization_id, conversation_id)
    rows = (
        await db.execute(
            select(WhatsAppChatMessage)
            .where(WhatsAppChatMessage.conversation_id == conv.id)
            .order_by(WhatsAppChatMessage.created_at.desc())
            .limit(limit)
        )
    ).scalars().all()
    if conv.unread_count:
        conv.unread_count = 0
        await db.commit()
    return SuccessResponse(data={"conversation": conversation_view(conv), "messages": [message_view(m) for m in reversed(rows)]})


class ReplyBody(BaseModel):
    text: str = Field(..., min_length=1, max_length=4096)
    pause_bot: bool = True


@router.post(PREFIX + "/conversations/{conversation_id}/reply")
async def staff_reply(
    organization_id: UUID,
    conversation_id: UUID,
    body: ReplyBody,
    db: AsyncSession = Depends(get_db),
    auth=Depends(require_org_staff_or_service_key),
):
    integration = await _require_connected(db, organization_id)
    conv = await _get_conv(db, organization_id, conversation_id)
    if not within_service_window(conv):
        raise _bad_request("The 24-hour reply window is closed. Send an approved template instead.", "WHATSAPP_WINDOW_CLOSED")
    msg = await send_text_in_conversation(db, integration, conv, body.text, sender="staff", created_by_user_id=_user_id(auth))
    if body.pause_bot:
        conv.bot_enabled = False
    if conv.status == "needs_human":
        conv.status = "active"
    await db.commit()
    if msg.status == "failed":
        raise _bad_request(msg.failure_reason or "Send failed", "WHATSAPP_SEND_FAILED")
    return SuccessResponse(data=message_view(msg), message="Sent.")


class TemplateSendBody(BaseModel):
    template_name: str = Field(..., pattern=r"^[a-z0-9_]{1,512}$")
    language: str = Field("en", max_length=15)
    body_params: List[str] = Field(default_factory=list, max_length=20)
    header: Optional[Dict[str, Any]] = None


@router.post(PREFIX + "/conversations/{conversation_id}/template")
async def send_template_in_conversation(
    organization_id: UUID,
    conversation_id: UUID,
    body: TemplateSendBody,
    db: AsyncSession = Depends(get_db),
    auth=Depends(require_org_staff_or_service_key),
):
    integration = await _require_connected(db, organization_id)
    conv = await _get_conv(db, organization_id, conversation_id)
    tmpl = await _approved_template(db, organization_id, body.template_name, body.language)
    try:
        wamid = await graph_client_for(integration).send_template(integration.phone_number_id, conv.contact_phone_e164,
                                                                  tmpl.name, tmpl.language, body.body_params, body.header)
        msg = await record_message(db, conv, direction="outbound", sender="staff", message_type="template",
                                   body=f"Template: {tmpl.name}", payload={"params": body.body_params},
                                   provider_message_id=wamid or None, status="sent", created_by_user_id=_user_id(auth))
    except GraphAPIError as exc:
        raise _bad_request(f"Send failed: {exc}", "WHATSAPP_SEND_FAILED")
    await db.commit()
    return SuccessResponse(data=message_view(msg), message="Template sent.")


class ConversationUpdate(BaseModel):
    bot_enabled: Optional[bool] = None
    status: Optional[str] = Field(None, pattern="^(active|needs_human|resolved)$")


@router.patch(PREFIX + "/conversations/{conversation_id}")
async def update_conversation(
    organization_id: UUID,
    conversation_id: UUID,
    body: ConversationUpdate,
    db: AsyncSession = Depends(get_db),
    auth=Depends(require_org_staff_or_service_key),
):
    conv = await _get_conv(db, organization_id, conversation_id)
    if body.bot_enabled is not None:
        conv.bot_enabled = body.bot_enabled
        if body.bot_enabled and conv.status == "needs_human":
            conv.status = "active"
    if body.status is not None:
        conv.status = body.status
    await db.commit()
    return SuccessResponse(data=conversation_view(conv), message="Conversation updated.")


# ==============================================================================
# 3. Templates
# ==============================================================================

async def _approved_template(db: AsyncSession, organization_id: UUID, name: str, language: str) -> WhatsAppTemplate:
    tmpl = (
        await db.execute(
            select(WhatsAppTemplate).where(
                WhatsAppTemplate.organization_id == organization_id,
                WhatsAppTemplate.name == name,
                WhatsAppTemplate.language == language,
            )
        )
    ).scalars().first()
    if not tmpl or tmpl.status != "APPROVED":
        raise _bad_request(f"Template '{name}' ({language}) is not approved.", "WHATSAPP_TEMPLATE_NOT_APPROVED")
    return tmpl


@router.post(PREFIX + "/templates/sync")
async def sync_templates(organization_id: UUID, db: AsyncSession = Depends(get_db), membership=Depends(require_org_admin)):
    """Pulls every template from the business's WhatsApp account and stores its current status."""
    integration = await _require_connected(db, organization_id)
    try:
        remote = await graph_client_for(integration).list_templates(integration.business_account_id)
    except GraphAPIError as exc:
        raise _bad_request(f"Could not load templates from Meta: {exc}", "WHATSAPP_TEMPLATE_SYNC_FAILED")
    existing = {
        (t.name, t.language): t
        for t in (await db.execute(select(WhatsAppTemplate).where(WhatsAppTemplate.organization_id == organization_id))).scalars().all()
    }
    for r in remote:
        key = (r.get("name"), r.get("language"))
        t = existing.get(key)
        if not t:
            t = WhatsAppTemplate(organization_id=organization_id, name=key[0], language=key[1])
            db.add(t)
        t.category = r.get("category") or t.category or "MARKETING"
        t.status = (r.get("status") or "PENDING").upper()
        t.components = r.get("components") or []
        t.meta_template_id = str(r.get("id")) if r.get("id") else t.meta_template_id
        reason = r.get("rejected_reason")
        t.rejected_reason = None if not reason or reason == "NONE" else reason
    await db.commit()
    return SuccessResponse(data={"synced": len(remote)}, message=f"Synced {len(remote)} templates.")


class TemplateCreate(BaseModel):
    name: str = Field(..., pattern=r"^[a-z0-9_]{1,512}$")
    category: str = Field("MARKETING", pattern="^(MARKETING|UTILITY)$")
    language: str = Field("en", max_length=15)
    body_text: str = Field(..., min_length=1, max_length=1024)
    body_examples: List[str] = Field(default_factory=list, max_length=20)
    header_type: Optional[str] = Field(None, pattern="^(TEXT|IMAGE|DOCUMENT|VIDEO|LOCATION)$")
    header_text: Optional[str] = Field(None, max_length=60)
    header_example_url: Optional[str] = None  # Meta requires a sample media handle/url for media headers
    footer_text: Optional[str] = Field(None, max_length=60)
    quick_replies: List[str] = Field(default_factory=list, max_length=3)
    include_stop_button: bool = True


def build_template_components(body: TemplateCreate) -> List[Dict[str, Any]]:
    comps: List[Dict[str, Any]] = []
    if body.header_type == "TEXT" and body.header_text:
        comps.append({"type": "HEADER", "format": "TEXT", "text": body.header_text})
    elif body.header_type in ("IMAGE", "DOCUMENT", "VIDEO"):
        h: Dict[str, Any] = {"type": "HEADER", "format": body.header_type}
        if body.header_example_url:
            h["example"] = {"header_handle": [body.header_example_url]}
        comps.append(h)
    elif body.header_type == "LOCATION":
        comps.append({"type": "HEADER", "format": "LOCATION"})
    n_vars = len(set(re.findall(r"\{\{(\d+)\}\}", body.body_text)))
    if n_vars and len(body.body_examples) < n_vars:
        raise ValidationException(f"Give an example value for each of the {n_vars} variables in the body.")
    b: Dict[str, Any] = {"type": "BODY", "text": body.body_text}
    if n_vars:
        b["example"] = {"body_text": [body.body_examples[:n_vars]]}
    comps.append(b)
    if body.footer_text:
        comps.append({"type": "FOOTER", "text": body.footer_text})
    buttons = [{"type": "QUICK_REPLY", "text": t[:25]} for t in body.quick_replies]
    if body.category == "MARKETING" and body.include_stop_button and not any(x["text"].lower() == "stop" for x in buttons):
        buttons.append({"type": "QUICK_REPLY", "text": "Stop"})
    if buttons:
        comps.append({"type": "BUTTONS", "buttons": buttons[:10]})
    return comps


@router.post(PREFIX + "/templates")
async def create_template(organization_id: UUID, body: TemplateCreate, db: AsyncSession = Depends(get_db), membership=Depends(require_org_admin)):
    """Submits a new template to Meta for review (usually approved within minutes to 24 h)."""
    integration = await _require_connected(db, organization_id)
    components = build_template_components(body)
    try:
        res = await graph_client_for(integration).create_template(integration.business_account_id, body.name, body.category, body.language, components)
    except GraphAPIError as exc:
        raise _bad_request(f"Meta rejected the template: {exc}", "WHATSAPP_TEMPLATE_CREATE_FAILED")
    t = (
        await db.execute(
            select(WhatsAppTemplate).where(WhatsAppTemplate.organization_id == organization_id,
                                           WhatsAppTemplate.name == body.name, WhatsAppTemplate.language == body.language)
        )
    ).scalars().first()
    if not t:
        t = WhatsAppTemplate(organization_id=organization_id, name=body.name, language=body.language)
        db.add(t)
    t.category = res.get("category") or body.category
    t.status = (res.get("status") or "PENDING").upper()
    t.components = components
    t.meta_template_id = str(res.get("id")) if res.get("id") else None
    await db.commit()
    return SuccessResponse(data={"id": str(t.id), "name": t.name, "status": t.status}, message="Template submitted to Meta for review.")


# ==============================================================================
# 4. Campaigns
# ==============================================================================

class CampaignCreate(BaseModel):
    name: str = Field(..., min_length=1, max_length=120)
    template_name: str = Field(..., pattern=r"^[a-z0-9_]{1,512}$")
    template_language: str = Field("en", max_length=15)
    variable_mapping: Dict[str, str] = Field(default_factory=dict)
    header: Dict[str, Any] = Field(default_factory=dict)
    audience: Dict[str, Any] = Field(default_factory=lambda: {"source": "leads"})
    consent_confirmed: bool = False


def campaign_view(c: WhatsAppCampaign) -> Dict[str, Any]:
    return {
        "id": str(c.id), "name": c.name, "template_name": c.template_name, "template_language": c.template_language,
        "status": c.status, "consent_confirmed": c.consent_confirmed, "audience": c.audience,
        "variable_mapping": c.variable_mapping, "header": c.header,
        "total_recipients": c.total_recipients, "sent_count": c.sent_count, "delivered_count": c.delivered_count,
        "read_count": c.read_count, "replied_count": c.replied_count, "failed_count": c.failed_count,
        "skipped_count": c.skipped_count, "created_at": _iso(c.created_at), "started_at": _iso(c.started_at),
        "completed_at": _iso(c.completed_at),
    }


async def _get_campaign(db: AsyncSession, organization_id: UUID, campaign_id: UUID) -> WhatsAppCampaign:
    c = (
        await db.execute(select(WhatsAppCampaign).where(WhatsAppCampaign.id == campaign_id, WhatsAppCampaign.organization_id == organization_id))
    ).scalar_one_or_none()
    if not c:
        raise NotFoundException("Campaign not found.")
    return c


@router.post(PREFIX + "/campaigns/preview-audience")
async def preview_audience(organization_id: UUID, audience: Dict[str, Any], db: AsyncSession = Depends(get_db), membership=Depends(require_org_admin)):
    try:
        contacts = await campaign_service.collect_audience(db, organization_id, audience)
    except campaign_service.CampaignError as exc:
        raise ValidationException(str(exc))
    opted = set((await db.execute(select(WhatsAppOptOut.phone_e164).where(WhatsAppOptOut.organization_id == organization_id))).scalars().all())
    phones, invalid, dupes, out = set(), 0, 0, 0
    for c in contacts:
        try:
            p = to_e164(str(c.get("phone")))
        except ValueError:
            invalid += 1
            continue
        if p in phones:
            dupes += 1
            continue
        phones.add(p)
        out += p in opted
    return SuccessResponse(data={"matched": len(contacts), "sendable": len(phones) - out, "opted_out": out, "invalid": invalid,
                                 "duplicates": dupes, "cap": settings.WHATSAPP_CAMPAIGN_MAX_RECIPIENTS})


@router.post(PREFIX + "/campaigns")
async def create_campaign(organization_id: UUID, body: CampaignCreate, db: AsyncSession = Depends(get_db), membership=Depends(require_org_admin)):
    c = WhatsAppCampaign(
        organization_id=organization_id, name=body.name, template_name=body.template_name,
        template_language=body.template_language, variable_mapping=body.variable_mapping, header=body.header,
        audience=body.audience, consent_confirmed=body.consent_confirmed, status="draft",
        created_by_user_id=getattr(membership, "user_id", None),
    )
    db.add(c)
    await db.flush()
    try:
        await campaign_service.build_recipients(db, c)
    except campaign_service.CampaignError as exc:
        raise ValidationException(str(exc))
    await db.commit()
    return SuccessResponse(data=campaign_view(c), message="Campaign created as draft.")


@router.get(PREFIX + "/campaigns")
async def list_campaigns(organization_id: UUID, db: AsyncSession = Depends(get_db), auth=Depends(require_org_member_or_service_key)):
    rows = (
        await db.execute(select(WhatsAppCampaign).where(WhatsAppCampaign.organization_id == organization_id).order_by(WhatsAppCampaign.created_at.desc()).limit(100))
    ).scalars().all()
    return SuccessResponse(data=[campaign_view(c) for c in rows])


@router.get(PREFIX + "/campaigns/{campaign_id}")
async def campaign_detail(organization_id: UUID, campaign_id: UUID, db: AsyncSession = Depends(get_db), auth=Depends(require_org_member_or_service_key)):
    c = await _get_campaign(db, organization_id, campaign_id)
    recs = (
        await db.execute(select(WhatsAppCampaignRecipient).where(WhatsAppCampaignRecipient.campaign_id == c.id)
                         .order_by(WhatsAppCampaignRecipient.updated_at.desc()).limit(200))
    ).scalars().all()
    return SuccessResponse(data={
        **campaign_view(c),
        "status_breakdown": await campaign_service.refresh_counts(db, c),
        "recipients": [{"phone": r.phone_e164, "name": r.name, "status": r.status, "skip_reason": r.skip_reason,
                        "failure_reason": r.failure_reason, "sent_at": _iso(r.sent_at)} for r in recs],
    })


async def _run_campaign_background(campaign_id: UUID) -> None:
    from app.db.session import AsyncSessionLocal
    try:
        async with AsyncSessionLocal() as session:
            await campaign_service.run_campaign(session, campaign_id)
    except Exception:
        logger.exception("campaign %s crashed; it can be resumed with Start", campaign_id)


@router.post(PREFIX + "/campaigns/{campaign_id}/start")
async def start_campaign(organization_id: UUID, campaign_id: UUID, background_tasks: BackgroundTasks,
                         db: AsyncSession = Depends(get_db), membership=Depends(require_org_admin)):
    c = await _get_campaign(db, organization_id, campaign_id)
    try:
        await campaign_service.validate_can_start(db, c)
    except campaign_service.CampaignError as exc:
        raise _bad_request(str(exc), "WHATSAPP_CAMPAIGN_BLOCKED")
    c.status = "running"
    c.started_at = c.started_at or utcnow()
    await db.commit()
    background_tasks.add_task(_run_campaign_background, c.id)
    return SuccessResponse(data=campaign_view(c), message="Campaign started.")


@router.post(PREFIX + "/campaigns/{campaign_id}/pause")
async def pause_campaign(organization_id: UUID, campaign_id: UUID, db: AsyncSession = Depends(get_db), membership=Depends(require_org_admin)):
    c = await _get_campaign(db, organization_id, campaign_id)
    if c.status == "running":
        c.status = "paused"
        await db.commit()
    return SuccessResponse(data=campaign_view(c), message="Campaign paused.")


@router.post(PREFIX + "/campaigns/{campaign_id}/cancel")
async def cancel_campaign(organization_id: UUID, campaign_id: UUID, db: AsyncSession = Depends(get_db), membership=Depends(require_org_admin)):
    c = await _get_campaign(db, organization_id, campaign_id)
    if c.status not in ("completed", "cancelled"):
        c.status = "cancelled"
        c.completed_at = utcnow()
        await db.commit()
    return SuccessResponse(data=campaign_view(c), message="Campaign cancelled.")


# ==============================================================================
# 5. Opt-outs
# ==============================================================================

class OptOutBody(BaseModel):
    phone: str = Field(..., min_length=6, max_length=20)


@router.get(PREFIX + "/opt-outs")
async def list_opt_outs(organization_id: UUID, db: AsyncSession = Depends(get_db), auth=Depends(require_org_member_or_service_key)):
    rows = (
        await db.execute(select(WhatsAppOptOut).where(WhatsAppOptOut.organization_id == organization_id).order_by(WhatsAppOptOut.created_at.desc()).limit(1000))
    ).scalars().all()
    return SuccessResponse(data=[{"phone": r.phone_e164, "reason": r.reason, "created_at": _iso(r.created_at)} for r in rows])


@router.post(PREFIX + "/opt-outs")
async def add_opt_out_route(organization_id: UUID, body: OptOutBody, db: AsyncSession = Depends(get_db), auth=Depends(require_org_staff_or_service_key)):
    try:
        phone = to_e164(body.phone)
    except ValueError:
        raise ValidationException("Invalid phone number.")
    await add_opt_out(db, organization_id, phone, reason="staff")
    await db.commit()
    return SuccessResponse(data={"phone": phone}, message="Number opted out.")


@router.delete(PREFIX + "/opt-outs/{phone}")
async def remove_opt_out_route(organization_id: UUID, phone: str, db: AsyncSession = Depends(get_db), membership=Depends(require_org_admin)):
    try:
        p = to_e164(phone)
    except ValueError:
        raise ValidationException("Invalid phone number.")
    await remove_opt_out(db, organization_id, p)
    await db.commit()
    return SuccessResponse(data={"phone": p}, message="Opt-out removed.")
