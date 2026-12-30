"""
Processes Meta WhatsApp webhooks for coexistence numbers.

Handled change fields:
  messages                         customer messages (+ delivery statuses for what we sent)
  smb_message_echoes               messages the business typed in the WhatsApp Business app
  history                          past chats synced after onboarding (optional, if the business shared them)
  smb_app_state_sync               contacts synced from the app
  message_template_status_update   template approved / rejected

The webhook must answer Meta quickly, so this module only stores data and returns a list of
BotJob items. The router runs the chatbot for those jobs in the background with its own DB session.
"""

import logging
from dataclasses import dataclass
from datetime import datetime, timezone
from typing import Any, Dict, List, Optional
from uuid import UUID

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import settings
from app.db.models.whatsapp import (
    WhatsAppCampaign,
    WhatsAppCampaignRecipient,
    WhatsAppChatMessage,
    WhatsAppConversation,
    WhatsAppIntegration,
    WhatsAppTemplate,
)
from app.services.whatsapp import chatbot
from app.services.whatsapp.conversations import (
    add_opt_out,
    get_integration_by_phone_number_id,
    get_integration_by_waba_id,
    graph_client_for,
    is_connected,
    message_exists,
    record_message,
    remove_opt_out,
    send_text_in_conversation,
    to_e164,
    upsert_conversation,
)

logger = logging.getLogger("edu_voice_backend.whatsapp.inbound")

STATUS_RANK = {"received": 0, "queued": 1, "sent": 2, "delivered": 3, "read": 4, "replied": 5, "failed": 6}


@dataclass
class BotJob:
    organization_id: UUID
    conversation_id: UUID
    message_id: UUID
    text: str


def _ts(value: Any) -> datetime:
    try:
        return datetime.fromtimestamp(int(value), tz=timezone.utc)
    except (TypeError, ValueError):
        return datetime.now(timezone.utc)


def extract_content(m: Dict[str, Any]) -> tuple[str, Optional[str]]:
    """(message_type, readable body) for any WhatsApp message object."""
    t = m.get("type", "unsupported")
    if t == "text":
        return "text", (m.get("text") or {}).get("body")
    if t == "button":
        return "button", (m.get("button") or {}).get("text")
    if t == "interactive":
        inter = m.get("interactive") or {}
        reply = inter.get("button_reply") or inter.get("list_reply") or {}
        return "interactive", reply.get("title")
    if t in ("image", "video", "document", "audio", "sticker"):
        media = m.get(t) or {}
        return t, media.get("caption") or media.get("filename")
    if t == "location":
        loc = m.get("location") or {}
        return "location", loc.get("name") or loc.get("address") or f"{loc.get('latitude')},{loc.get('longitude')}"
    if t == "contacts":
        return "contacts", "Shared a contact"
    if t == "reaction":
        return "reaction", (m.get("reaction") or {}).get("emoji")
    return t, None


async def process_webhook_payload(db: AsyncSession, payload: Dict[str, Any]) -> List[BotJob]:
    jobs: List[BotJob] = []
    if payload.get("object") not in (None, "whatsapp_business_account"):
        return jobs
    for entry in payload.get("entry", []) or []:
        waba_id = str(entry.get("id") or "")
        for change in entry.get("changes", []) or []:
            field_name = change.get("field")
            value = change.get("value") or {}
            try:
                if field_name == "message_template_status_update":
                    await _template_status(db, waba_id, value)
                    continue
                phone_number_id = str((value.get("metadata") or {}).get("phone_number_id") or "")
                integration = await get_integration_by_phone_number_id(db, phone_number_id)
                if not integration:
                    logger.info("webhook for unknown phone_number_id=%s field=%s", phone_number_id, field_name)
                    continue
                if field_name == "messages":
                    jobs.extend(await _messages(db, integration, value))
                    await _statuses(db, value.get("statuses") or [])
                elif field_name == "smb_message_echoes":
                    await _echoes(db, integration, value)
                elif field_name == "history":
                    await _history(db, integration, value)
                elif field_name == "smb_app_state_sync":
                    await _contacts(db, integration, value)
            except Exception:
                logger.exception("failed processing webhook change field=%s", field_name)
    return jobs


async def _messages(db: AsyncSession, integration: WhatsAppIntegration, value: Dict[str, Any]) -> List[BotJob]:
    jobs: List[BotJob] = []
    names = {c.get("wa_id"): (c.get("profile") or {}).get("name") for c in value.get("contacts") or []}
    for m in value.get("messages") or []:
        wamid = m.get("id")
        if await message_exists(db, wamid):
            continue  # Meta retries webhooks; never process a message twice
        try:
            phone = to_e164(m.get("from", ""))
        except ValueError:
            continue
        conv = await upsert_conversation(db, integration.organization_id, phone, names.get(m.get("from")))
        mtype, body = extract_content(m)
        msg = await record_message(db, conv, direction="inbound", sender="customer", message_type=mtype, body=body,
                                   payload=m, provider_message_id=wamid, status="received", at=_ts(m.get("timestamp")))
        await _mark_campaign_reply(db, integration.organization_id, phone)

        text = body or ""
        if mtype in ("text", "button", "interactive") and chatbot.is_stop_request(text):
            await add_opt_out(db, integration.organization_id, phone)
            conv.metadata_ = {**(conv.metadata_ or {}), "opted_out": True}
            await send_text_in_conversation(db, integration, conv, chatbot.STOP_CONFIRM, sender="bot")
            continue
        if mtype in ("text", "button", "interactive") and chatbot.is_start_request(text):
            await remove_opt_out(db, integration.organization_id, phone)
            conv.metadata_ = {**(conv.metadata_ or {}), "opted_out": False}
            await send_text_in_conversation(db, integration, conv, chatbot.START_CONFIRM, sender="bot")
            continue

        bot_on = settings.WHATSAPP_CHATBOT_ENABLED and (integration.config_metadata or {}).get("chatbot_enabled", True)
        if bot_on and conv.bot_enabled and conv.status != "needs_human" and mtype in ("text", "button", "interactive") and text.strip():
            jobs.append(BotJob(integration.organization_id, conv.id, msg.id, text))
    return jobs


async def _statuses(db: AsyncSession, statuses: List[Dict[str, Any]]) -> None:
    for s in statuses:
        wamid, st = s.get("id"), s.get("status")
        if not wamid or not st:
            continue
        errors = s.get("errors") or []
        reason = (errors[0].get("title") or errors[0].get("message")) if errors else None
        msg = (await db.execute(select(WhatsAppChatMessage).where(WhatsAppChatMessage.provider_message_id == wamid))).scalar_one_or_none()
        if msg and STATUS_RANK.get(st, 0) >= STATUS_RANK.get(msg.status, 0):
            msg.status = st
            if reason:
                msg.failure_reason = str(reason)[:500]
        rec = (await db.execute(select(WhatsAppCampaignRecipient).where(WhatsAppCampaignRecipient.provider_message_id == wamid))).scalar_one_or_none()
        if rec and STATUS_RANK.get(st, 0) > STATUS_RANK.get(rec.status, 0) and rec.status != "replied":
            await _bump_campaign(db, rec.campaign_id, rec.status, st)
            rec.status = st
            if reason:
                rec.failure_reason = str(reason)[:500]


_COUNT_FIELD = {"sent": "sent_count", "delivered": "delivered_count", "read": "read_count", "replied": "replied_count", "failed": "failed_count"}


async def _bump_campaign(db: AsyncSession, campaign_id: UUID, old: str, new: str) -> None:
    """Counts are cumulative funnel numbers: delivered implies sent, read implies delivered."""
    camp = (await db.execute(select(WhatsAppCampaign).where(WhatsAppCampaign.id == campaign_id))).scalar_one_or_none()
    if not camp:
        return
    if new == "failed":
        camp.failed_count += 1
        if old in ("sent",):
            camp.sent_count = max(0, camp.sent_count - 1)
        return
    order = ["sent", "delivered", "read", "replied"]
    old_i = order.index(old) if old in order else -1
    new_i = order.index(new) if new in order else -1
    for i in range(old_i + 1, new_i + 1):
        f = _COUNT_FIELD[order[i]]
        setattr(camp, f, getattr(camp, f) + 1)


async def _mark_campaign_reply(db: AsyncSession, organization_id: UUID, phone: str) -> None:
    """A customer reply after a campaign message counts once as 'replied' for the latest campaign."""
    rec = (
        await db.execute(
            select(WhatsAppCampaignRecipient)
            .where(
                WhatsAppCampaignRecipient.organization_id == organization_id,
                WhatsAppCampaignRecipient.phone_e164 == phone,
                WhatsAppCampaignRecipient.status.in_(["sent", "delivered", "read"]),
            )
            .order_by(WhatsAppCampaignRecipient.sent_at.desc())
            .limit(1)
        )
    ).scalar_one_or_none()
    if rec:
        await _bump_campaign(db, rec.campaign_id, rec.status, "replied")
        rec.status = "replied"


async def _echoes(db: AsyncSession, integration: WhatsAppIntegration, value: Dict[str, Any]) -> None:
    """The business replied from the WhatsApp Business app: show it in the inbox and pause the bot
    for that chat so the bot and the person don't both answer."""
    for m in value.get("message_echoes") or []:
        wamid = m.get("id")
        if await message_exists(db, wamid):
            continue
        try:
            phone = to_e164(m.get("to", ""))
        except ValueError:
            continue
        conv = await upsert_conversation(db, integration.organization_id, phone)
        mtype, body = extract_content(m)
        await record_message(db, conv, direction="echo", sender="business_app", message_type=mtype, body=body,
                             payload=m, provider_message_id=wamid, status="sent", at=_ts(m.get("timestamp")))
        if (integration.config_metadata or {}).get("pause_bot_on_app_reply", True):
            conv.bot_enabled = False


async def _history(db: AsyncSession, integration: WhatsAppIntegration, value: Dict[str, Any]) -> None:
    business_digits = "".join(ch for ch in (integration.display_phone_number or "") if ch.isdigit())
    for item in value.get("history") or []:
        for thread in item.get("threads") or []:
            try:
                phone = to_e164(thread.get("id", ""))
            except ValueError:
                continue
            conv = await upsert_conversation(db, integration.organization_id, phone)
            for m in thread.get("messages") or []:
                wamid = m.get("id")
                if await message_exists(db, wamid):
                    continue
                from_business = bool(business_digits) and m.get("from", "").endswith(business_digits[-10:])
                mtype, body = extract_content(m)
                await record_message(db, conv, direction="echo" if from_business else "inbound",
                                     sender="business_app" if from_business else "customer",
                                     message_type=mtype, body=body, payload={**m, "history": True},
                                     provider_message_id=wamid, status="read" if from_business else "received",
                                     at=_ts(m.get("timestamp")))
            conv.unread_count = 0  # history is old: don't flood the inbox with unread badges


async def _contacts(db: AsyncSession, integration: WhatsAppIntegration, value: Dict[str, Any]) -> None:
    for item in value.get("state_sync") or []:
        contact = item.get("contact") or {}
        if item.get("type") != "contact" or not contact.get("phone_number"):
            continue
        if (item.get("action") or "add") == "remove":
            continue
        try:
            phone = to_e164(contact["phone_number"])
        except ValueError:
            continue
        conv = await upsert_conversation(db, integration.organization_id, phone, contact.get("full_name") or contact.get("first_name"))
        if contact.get("full_name"):
            conv.contact_name = contact["full_name"]


async def _template_status(db: AsyncSession, waba_id: str, value: Dict[str, Any]) -> None:
    integration = await get_integration_by_waba_id(db, waba_id)
    if not integration:
        return
    name, lang = value.get("message_template_name"), value.get("message_template_language")
    q = select(WhatsAppTemplate).where(WhatsAppTemplate.organization_id == integration.organization_id)
    if value.get("message_template_id"):
        q = q.where(WhatsAppTemplate.meta_template_id == str(value["message_template_id"]))
    else:
        q = q.where(WhatsAppTemplate.name == name, WhatsAppTemplate.language == lang)
    tmpl = (await db.execute(q)).scalars().first()
    if tmpl and value.get("event"):
        tmpl.status = str(value["event"]).upper()
        reason = value.get("reason")
        tmpl.rejected_reason = None if not reason or reason == "NONE" else str(reason)


async def run_bot_job(db: AsyncSession, job: BotJob, client=None) -> Optional[WhatsAppChatMessage]:
    """Generates and sends the chatbot reply for one inbound message."""
    conv = (await db.execute(select(WhatsAppConversation).where(WhatsAppConversation.id == job.conversation_id))).scalar_one_or_none()
    integration = (await db.execute(select(WhatsAppIntegration).where(WhatsAppIntegration.organization_id == job.organization_id))).scalar_one_or_none()
    if not conv or not is_connected(integration) or not conv.bot_enabled or conv.status == "needs_human":
        return None

    # Only answer the latest customer message: if newer ones arrived, their own job will answer.
    latest = (
        await db.execute(
            select(WhatsAppChatMessage)
            .where(WhatsAppChatMessage.conversation_id == conv.id, WhatsAppChatMessage.direction == "inbound")
            .order_by(WhatsAppChatMessage.created_at.desc())
            .limit(1)
        )
    ).scalar_one_or_none()
    if latest and latest.id != job.message_id:
        return None

    rows = (
        await db.execute(
            select(WhatsAppChatMessage)
            .where(WhatsAppChatMessage.conversation_id == conv.id, WhatsAppChatMessage.id != job.message_id)
            .order_by(WhatsAppChatMessage.created_at.desc())
            .limit(10)
        )
    ).scalars().all()
    history = [
        {"role": "user" if r.direction == "inbound" else "assistant", "content": r.body or ""}
        for r in reversed(rows) if r.body and r.status != "failed"
    ]
    reply = await chatbot.generate_reply(db, job.organization_id, job.text, history)
    client = client or graph_client_for(integration)
    try:
        await client.mark_read(integration.phone_number_id, latest.provider_message_id) if latest and latest.provider_message_id else None
    except Exception:
        pass
    sent = await send_text_in_conversation(db, integration, conv, reply.text, sender="bot", client=client,
                                           payload={"sources": reply.sources, "model": reply.model, "handoff": reply.handoff})
    if reply.handoff:
        conv.status = "needs_human"
        conv.bot_enabled = False
    return sent
