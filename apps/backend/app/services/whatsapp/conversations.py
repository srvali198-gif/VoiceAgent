"""
Conversation storage and sending through an organization's own connected WhatsApp number.
Shared by the inbound webhook, the chatbot, staff replies, post-call sharing and campaigns.
"""

import logging
from datetime import datetime, timedelta, timezone
from typing import Any, Dict, Optional
from uuid import UUID

from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from app.db.models.whatsapp import (
    WhatsAppChatMessage,
    WhatsAppConversation,
    WhatsAppIntegration,
    WhatsAppOptOut,
)
from app.services.whatsapp.crypto import get_integration_token
from app.services.whatsapp.graph import GraphAPIError, WhatsAppGraphClient
from app.services.whatsapp.normalizer import normalize_to_e164

logger = logging.getLogger("edu_voice_backend.whatsapp.conversations")

SERVICE_WINDOW = timedelta(hours=24)


def utcnow() -> datetime:
    return datetime.now(timezone.utc)


def to_e164(raw: str) -> str:
    """Meta sends numbers without '+'. Normalise to +E.164; fall back to '+digits'."""
    raw = (raw or "").strip()
    digits = "".join(ch for ch in raw if ch.isdigit())
    if not digits:
        raise ValueError("empty phone")
    if raw.startswith("+"):
        return normalize_to_e164(f"+{digits}")
    if digits.startswith("0") and len(digits) == 11:   # 09876543210 -> Indian mobile with trunk 0
        digits = digits[1:]
    if len(digits) == 10:                               # local Indian number -> +91
        return normalize_to_e164(digits)
    return normalize_to_e164(f"+{digits}")              # already has a country code (e.g. 919876543210)


def is_connected(integration: Optional[WhatsAppIntegration]) -> bool:
    return bool(
        integration
        and integration.enabled
        and integration.status == "connected"
        and integration.phone_number_id
        and get_integration_token(integration.config_metadata)
    )


def graph_client_for(integration: WhatsAppIntegration, **kwargs) -> WhatsAppGraphClient:
    return WhatsAppGraphClient(get_integration_token(integration.config_metadata), **kwargs)


async def get_integration(db: AsyncSession, organization_id: UUID) -> Optional[WhatsAppIntegration]:
    return (
        await db.execute(select(WhatsAppIntegration).where(WhatsAppIntegration.organization_id == organization_id))
    ).scalar_one_or_none()


async def get_integration_by_phone_number_id(db: AsyncSession, phone_number_id: str) -> Optional[WhatsAppIntegration]:
    if not phone_number_id:
        return None
    return (
        await db.execute(select(WhatsAppIntegration).where(WhatsAppIntegration.phone_number_id == str(phone_number_id)))
    ).scalars().first()


async def get_integration_by_waba_id(db: AsyncSession, waba_id: str) -> Optional[WhatsAppIntegration]:
    if not waba_id:
        return None
    return (
        await db.execute(select(WhatsAppIntegration).where(WhatsAppIntegration.business_account_id == str(waba_id)))
    ).scalars().first()


async def find_lead_id(db: AsyncSession, organization_id: UUID, phone_e164: str) -> Optional[UUID]:
    from app.db.models.lead import Lead

    digits = phone_e164.lstrip("+")
    candidates = {phone_e164, digits, digits[-10:], f"+{digits}"}
    row = (
        await db.execute(
            select(Lead.id)
            .where(Lead.organization_id == organization_id, Lead.phone_number.in_(list(candidates)))
            .order_by(Lead.created_at.desc())
            .limit(1)
        )
    ).first()
    return row[0] if row else None


async def upsert_conversation(
    db: AsyncSession,
    organization_id: UUID,
    phone_e164: str,
    contact_name: Optional[str] = None,
) -> WhatsAppConversation:
    conv = (
        await db.execute(
            select(WhatsAppConversation).where(
                WhatsAppConversation.organization_id == organization_id,
                WhatsAppConversation.contact_phone_e164 == phone_e164,
            )
        )
    ).scalar_one_or_none()
    if conv:
        if contact_name and not conv.contact_name:
            conv.contact_name = contact_name
        return conv
    conv = WhatsAppConversation(
        organization_id=organization_id,
        contact_phone_e164=phone_e164,
        contact_name=contact_name,
        lead_id=await find_lead_id(db, organization_id, phone_e164),
        status="active",
        bot_enabled=True,
        unread_count=0,
        metadata_={},
        last_message_at=utcnow(),
    )
    db.add(conv)
    await db.flush()
    return conv


async def message_exists(db: AsyncSession, provider_message_id: Optional[str]) -> bool:
    if not provider_message_id:
        return False
    return (
        await db.execute(select(WhatsAppChatMessage.id).where(WhatsAppChatMessage.provider_message_id == provider_message_id))
    ).first() is not None


def preview_of(message_type: str, body: Optional[str]) -> str:
    if body:
        return body[:120]
    return {"document": "📄 Document", "image": "🖼 Image", "location": "📍 Location", "audio": "🎤 Voice note",
            "video": "🎬 Video", "template": "Template message", "sticker": "Sticker"}.get(message_type, message_type)


async def record_message(
    db: AsyncSession,
    conv: WhatsAppConversation,
    *,
    direction: str,
    sender: str,
    message_type: str = "text",
    body: Optional[str] = None,
    payload: Optional[Dict[str, Any]] = None,
    provider_message_id: Optional[str] = None,
    status: str = "received",
    failure_reason: Optional[str] = None,
    created_by_user_id: Optional[UUID] = None,
    at: Optional[datetime] = None,
) -> WhatsAppChatMessage:
    at = at or utcnow()
    msg = WhatsAppChatMessage(
        organization_id=conv.organization_id,
        conversation_id=conv.id,
        direction=direction,
        sender=sender,
        message_type=message_type,
        body=body,
        payload=payload or {},
        provider_message_id=provider_message_id,
        status=status,
        failure_reason=failure_reason,
        created_by_user_id=created_by_user_id,
        created_at=at,
    )
    db.add(msg)
    if conv.last_message_at is None or at >= _aware(conv.last_message_at):
        conv.last_message_at = at
        conv.last_message_preview = preview_of(message_type, body)
    if direction == "inbound":
        conv.last_inbound_at = at if not conv.last_inbound_at else max(_aware(conv.last_inbound_at), at)
        conv.unread_count = (conv.unread_count or 0) + 1
        if conv.status == "resolved":
            conv.status = "active"
    await db.flush()
    return msg


def _aware(dt: datetime) -> datetime:
    return dt if dt.tzinfo else dt.replace(tzinfo=timezone.utc)


def within_service_window(conv: WhatsAppConversation, now: Optional[datetime] = None) -> bool:
    if not conv.last_inbound_at:
        return False
    return (now or utcnow()) - _aware(conv.last_inbound_at) < SERVICE_WINDOW


async def is_opted_out(db: AsyncSession, organization_id: UUID, phone_e164: str) -> bool:
    return (
        await db.execute(
            select(WhatsAppOptOut.id).where(WhatsAppOptOut.organization_id == organization_id, WhatsAppOptOut.phone_e164 == phone_e164)
        )
    ).first() is not None


async def add_opt_out(db: AsyncSession, organization_id: UUID, phone_e164: str, reason: str = "customer_stop") -> None:
    if await is_opted_out(db, organization_id, phone_e164):
        return
    try:
        async with db.begin_nested():
            db.add(WhatsAppOptOut(organization_id=organization_id, phone_e164=phone_e164, reason=reason))
    except IntegrityError:
        pass


async def remove_opt_out(db: AsyncSession, organization_id: UUID, phone_e164: str) -> None:
    rows = (
        await db.execute(
            select(WhatsAppOptOut).where(WhatsAppOptOut.organization_id == organization_id, WhatsAppOptOut.phone_e164 == phone_e164)
        )
    ).scalars().all()
    for r in rows:
        await db.delete(r)


async def send_text_in_conversation(
    db: AsyncSession,
    integration: WhatsAppIntegration,
    conv: WhatsAppConversation,
    text: str,
    *,
    sender: str,
    created_by_user_id: Optional[UUID] = None,
    payload: Optional[Dict[str, Any]] = None,
    client: Optional[WhatsAppGraphClient] = None,
) -> WhatsAppChatMessage:
    """Free-form text: only allowed inside the 24 h customer service window."""
    if not within_service_window(conv):
        return await record_message(db, conv, direction="outbound", sender=sender, body=text, status="failed",
                                    failure_reason="Outside the 24-hour window: send an approved template instead.",
                                    created_by_user_id=created_by_user_id, payload=payload)
    try:
        client = client or graph_client_for(integration)
        wamid = await client.send_text(integration.phone_number_id, conv.contact_phone_e164, text)
        return await record_message(db, conv, direction="outbound", sender=sender, body=text, status="sent",
                                    provider_message_id=wamid or None, created_by_user_id=created_by_user_id, payload=payload)
    except GraphAPIError as exc:
        logger.warning("send_text failed org=%s: %s", conv.organization_id, exc)
        return await record_message(db, conv, direction="outbound", sender=sender, body=text, status="failed",
                                    failure_reason=str(exc)[:500], created_by_user_id=created_by_user_id, payload=payload)
