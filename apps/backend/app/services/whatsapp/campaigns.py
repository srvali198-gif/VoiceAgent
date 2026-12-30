"""
WhatsApp bulk / lead-gen campaigns.

Rules enforced here (WhatsApp Business policy):
  * only APPROVED templates can be sent to people who did not message in the last 24 h;
  * staff must confirm that every recipient opted in (consent_confirmed);
  * numbers that replied STOP are skipped forever (whatsapp_opt_outs);
  * duplicates and invalid numbers are skipped;
  * sending is throttled (WHATSAPP_CAMPAIGN_RATE_PER_SECOND) and resumable: a paused or interrupted
    campaign continues from the remaining 'pending' recipients.
"""

import asyncio
import logging
import re
from typing import Any, Dict, List, Optional, Tuple
from uuid import UUID

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import settings
from app.db.models.whatsapp import (
    WhatsAppCampaign,
    WhatsAppCampaignRecipient,
    WhatsAppConversation,
    WhatsAppOptOut,
    WhatsAppTemplate,
)
from app.services.whatsapp.conversations import (
    get_integration,
    graph_client_for,
    is_connected,
    record_message,
    to_e164,
    upsert_conversation,
    utcnow,
)
from app.services.whatsapp.graph import GraphAPIError

logger = logging.getLogger("edu_voice_backend.whatsapp.campaigns")

_PLACEHOLDER = re.compile(r"\{(\w+)\}")


class CampaignError(ValueError):
    pass


def render_params(variable_mapping: Dict[str, Any], contact: Dict[str, Any]) -> List[str]:
    """variable_mapping {"1": "{name}", "2": "B.Tech {course}"} -> ordered body params for {{1}}, {{2}}..."""
    out: List[str] = []
    for key in sorted(variable_mapping or {}, key=lambda k: int(k) if str(k).isdigit() else 999):
        tmpl = str(variable_mapping[key])
        out.append(_PLACEHOLDER.sub(lambda m: str(contact.get(m.group(1)) or ("there" if m.group(1) == "name" else "")), tmpl).strip() or "-")
    return out


async def collect_audience(db: AsyncSession, organization_id: UUID, audience: Dict[str, Any]) -> List[Dict[str, Any]]:
    """Returns raw contacts [{phone, name, course, lead_id, ...}] from the audience definition."""
    source = (audience or {}).get("source", "leads")
    contacts: List[Dict[str, Any]] = []
    if source == "leads":
        from app.db.models.lead import Lead
        q = select(Lead).where(Lead.organization_id == organization_id)
        if audience.get("lead_ids"):
            q = q.where(Lead.id.in_([UUID(str(x)) for x in audience["lead_ids"]]))
        if audience.get("statuses"):
            q = q.where(Lead.status.in_(audience["statuses"]))
        if audience.get("interest_levels"):
            q = q.where(Lead.interest_level.in_(audience["interest_levels"]))
        if audience.get("course_contains"):
            q = q.where(Lead.interested_course.ilike(f"%{audience['course_contains']}%"))
        for lead in (await db.execute(q.limit(settings.WHATSAPP_CAMPAIGN_MAX_RECIPIENTS * 2))).scalars().all():
            contacts.append({"phone": lead.phone_number, "name": lead.full_name, "course": lead.interested_course,
                             "lead_id": str(lead.id)})
    elif source == "conversations":
        q = select(WhatsAppConversation).where(WhatsAppConversation.organization_id == organization_id)
        for c in (await db.execute(q.limit(settings.WHATSAPP_CAMPAIGN_MAX_RECIPIENTS * 2))).scalars().all():
            contacts.append({"phone": c.contact_phone_e164, "name": c.contact_name,
                             "lead_id": str(c.lead_id) if c.lead_id else None})
    elif source == "csv":
        for row in audience.get("contacts") or []:
            if isinstance(row, dict) and row.get("phone"):
                contacts.append({k: v for k, v in row.items() if isinstance(k, str)})
    else:
        raise CampaignError(f"Unknown audience source '{source}'")
    return contacts


async def build_recipients(db: AsyncSession, campaign: WhatsAppCampaign) -> Dict[str, int]:
    """Creates recipient rows for a draft campaign. Returns counts."""
    contacts = await collect_audience(db, campaign.organization_id, campaign.audience or {})
    opted_out = set(
        (await db.execute(select(WhatsAppOptOut.phone_e164).where(WhatsAppOptOut.organization_id == campaign.organization_id))).scalars().all()
    )
    seen: set = set()
    counts = {"total": 0, "pending": 0, "skipped": 0}
    for c in contacts:
        if counts["total"] >= settings.WHATSAPP_CAMPAIGN_MAX_RECIPIENTS:
            break
        status, skip, phone = "pending", None, None
        try:
            phone = to_e164(str(c.get("phone")))
            if not (11 <= len(phone) <= 16):
                raise ValueError
        except ValueError:
            status, skip, phone = "skipped", "invalid_number", f"invalid:{c.get('phone')}"[:40]
        if phone in seen:
            continue  # duplicate: keep the first one only
        seen.add(phone)
        if status == "pending" and phone in opted_out:
            status, skip = "skipped", "opted_out"
        lead_id = c.get("lead_id")
        db.add(WhatsAppCampaignRecipient(
            organization_id=campaign.organization_id, campaign_id=campaign.id, phone_e164=phone,
            name=c.get("name"), lead_id=UUID(lead_id) if lead_id else None,
            variables={k: v for k, v in c.items() if k not in ("phone", "lead_id") and v is not None},
            status=status, skip_reason=skip,
        ))
        counts["total"] += 1
        counts["pending" if status == "pending" else "skipped"] += 1
    campaign.total_recipients = counts["total"]
    campaign.skipped_count = counts["skipped"]
    await db.flush()
    return counts


async def validate_can_start(db: AsyncSession, campaign: WhatsAppCampaign) -> None:
    if campaign.status in ("completed", "cancelled"):
        raise CampaignError(f"Campaign is {campaign.status}")
    if not campaign.consent_confirmed:
        raise CampaignError("Confirm that every recipient opted in to receive WhatsApp messages before starting.")
    integration = await get_integration(db, campaign.organization_id)
    if not is_connected(integration):
        raise CampaignError("Connect your WhatsApp Business number first.")
    tmpl = (
        await db.execute(
            select(WhatsAppTemplate).where(
                WhatsAppTemplate.organization_id == campaign.organization_id,
                WhatsAppTemplate.name == campaign.template_name,
                WhatsAppTemplate.language == campaign.template_language,
            )
        )
    ).scalars().first()
    if not tmpl or tmpl.status != "APPROVED":
        raise CampaignError(f"Template '{campaign.template_name}' ({campaign.template_language}) is not approved by Meta yet.")


async def run_campaign(db: AsyncSession, campaign_id: UUID, client=None, sleep=asyncio.sleep) -> Dict[str, int]:
    """Sends to pending recipients until done, paused or cancelled. Commits as it goes so progress is visible."""
    campaign = (await db.execute(select(WhatsAppCampaign).where(WhatsAppCampaign.id == campaign_id))).scalar_one_or_none()
    if not campaign:
        return {"sent": 0, "failed": 0}
    integration = await get_integration(db, campaign.organization_id)
    if not is_connected(integration):
        campaign.status = "paused"
        await db.commit()
        return {"sent": 0, "failed": 0}
    client = client or graph_client_for(integration)
    delay = 1.0 / max(0.2, float(settings.WHATSAPP_CAMPAIGN_RATE_PER_SECOND))
    sent = failed = 0
    while True:
        await db.refresh(campaign)
        if campaign.status != "running":
            break
        batch = (
            await db.execute(
                select(WhatsAppCampaignRecipient)
                .where(WhatsAppCampaignRecipient.campaign_id == campaign.id, WhatsAppCampaignRecipient.status == "pending")
                .limit(25)
            )
        ).scalars().all()
        if not batch:
            campaign.status = "completed"
            campaign.completed_at = utcnow()
            await db.commit()
            break
        for rec in batch:
            contact = {"name": rec.name, **(rec.variables or {})}
            params = render_params(campaign.variable_mapping or {}, contact)
            conv = await upsert_conversation(db, campaign.organization_id, rec.phone_e164, rec.name)
            try:
                wamid = await client.send_template(integration.phone_number_id, rec.phone_e164, campaign.template_name,
                                                   campaign.template_language, params, campaign.header or None)
                rec.status, rec.provider_message_id, rec.sent_at = "sent", wamid or None, utcnow()
                campaign.sent_count += 1
                sent += 1
                await record_message(db, conv, direction="outbound", sender="campaign", message_type="template",
                                     body=f"Campaign: {campaign.name}", payload={"campaign_id": str(campaign.id), "params": params},
                                     provider_message_id=wamid or None, status="sent")
            except GraphAPIError as exc:
                rec.status, rec.failure_reason = "failed", str(exc)[:500]
                campaign.failed_count += 1
                failed += 1
                # 131048/131056 spam-rate / pair-rate limits, 130429 throughput, 80007 WABA rate limit: pause instead of burning the list
                if exc.code in ("131048", "130429", "80007", "131056", "368"):
                    campaign.status = "paused"
                    await db.commit()
                    logger.warning("campaign %s paused on rate/quality limit %s", campaign.id, exc.code)
                    return {"sent": sent, "failed": failed}
            await db.commit()
            await sleep(delay)
    return {"sent": sent, "failed": failed}


async def refresh_counts(db: AsyncSession, campaign: WhatsAppCampaign) -> Dict[str, int]:
    rows = (
        await db.execute(
            select(WhatsAppCampaignRecipient.status, func.count())
            .where(WhatsAppCampaignRecipient.campaign_id == campaign.id)
            .group_by(WhatsAppCampaignRecipient.status)
        )
    ).all()
    return {status: n for status, n in rows}
