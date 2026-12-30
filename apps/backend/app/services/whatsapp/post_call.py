"""
Post-call sharing through the organization's own connected WhatsApp number.

A phone call does not open WhatsApp's 24-hour window, so post-call shares use approved templates.
Each organization maps topics to a template in integration.config_metadata["post_call_shares"]:

  {
    "location": {"template_name": "campus_location", "language": "en",
                 "header": {"type": "location", "latitude": 17.44, "longitude": 78.38, "name": "Main campus", "address": "..."}},
    "brochure": {"template_name": "brochure_share", "language": "en",
                 "header": {"type": "document", "url": "https://.../brochure.pdf", "filename": "Brochure.pdf"},
                 "body_params": ["{name}"]}
  }

body_params may use {name} (the customer name, or "there"). If the customer already wrote to the
business in the last 24 hours, a location or document is sent as a normal message instead.
"""

import logging
from dataclasses import dataclass
from typing import Any, Dict, Optional

from sqlalchemy.ext.asyncio import AsyncSession

from app.db.models.whatsapp import WhatsAppIntegration
from app.services.whatsapp.conversations import (
    graph_client_for,
    is_connected,
    record_message,
    upsert_conversation,
    within_service_window,
)
from app.services.whatsapp.graph import GraphAPIError

logger = logging.getLogger("edu_voice_backend.whatsapp.post_call")

TOPIC_ALIASES = {
    "directions": "location", "address": "location", "campus_location": "location", "map": "location",
    "prospectus": "brochure", "catalog": "brochure", "pdf": "brochure",
    "fee": "fees", "course": "courses",
}


@dataclass
class ShareResult:
    success: bool
    template_name: str
    provider_message_id: Optional[str] = None
    error: Optional[str] = None


def resolve_share_config(integration: WhatsAppIntegration, topic: str) -> Optional[Dict[str, Any]]:
    shares = (integration.config_metadata or {}).get("post_call_shares") or {}
    t = (topic or "").strip().lower()
    return shares.get(t) or shares.get(TOPIC_ALIASES.get(t, "")) or None


async def send_post_call_share(
    db: AsyncSession,
    integration: Optional[WhatsAppIntegration],
    phone_e164: str,
    topic: str,
    contact_name: Optional[str] = None,
    client=None,
) -> Optional[ShareResult]:
    """Returns None when the org has no coexistence connection or no share configured for the topic
    (the caller then uses the legacy path)."""
    if not is_connected(integration):
        return None
    cfg = resolve_share_config(integration, topic)
    if not cfg or not cfg.get("template_name"):
        return None

    client = client or graph_client_for(integration)
    conv = await upsert_conversation(db, integration.organization_id, phone_e164, contact_name)
    header = cfg.get("header") or {}
    name = contact_name or conv.contact_name or "there"
    params = [str(p).replace("{name}", name) for p in (cfg.get("body_params") or [])]
    try:
        if within_service_window(conv) and header.get("type") == "location":
            wamid = await client.send_location(integration.phone_number_id, phone_e164, header["latitude"], header["longitude"],
                                               header.get("name", ""), header.get("address", ""))
            mtype, body = "location", header.get("name") or "Location"
        elif within_service_window(conv) and header.get("type") == "document" and header.get("url"):
            wamid = await client.send_document(integration.phone_number_id, phone_e164, header["url"], header.get("filename"), cfg.get("caption"))
            mtype, body = "document", header.get("filename") or "Document"
        else:
            wamid = await client.send_template(integration.phone_number_id, phone_e164, cfg["template_name"],
                                               cfg.get("language", "en"), params, header)
            mtype, body = "template", f"Template: {cfg['template_name']}"
        await record_message(db, conv, direction="outbound", sender="bot", message_type=mtype, body=body,
                             payload={"post_call_topic": topic, "template": cfg["template_name"]},
                             provider_message_id=wamid or None, status="sent")
        return ShareResult(True, cfg["template_name"], wamid)
    except GraphAPIError as exc:
        logger.warning("post-call share failed org=%s topic=%s: %s", integration.organization_id, topic, exc)
        await record_message(db, conv, direction="outbound", sender="bot", message_type="template",
                             body=f"Template: {cfg['template_name']}", payload={"post_call_topic": topic},
                             status="failed", failure_reason=str(exc)[:500])
        return ShareResult(False, cfg["template_name"], error=str(exc)[:500])
