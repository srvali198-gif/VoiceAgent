"""
Outbound notifications for Callwise itself (not the college's own WhatsApp number):
  * email through any SMTP account (Gmail app password, Resend, Zoho, SES SMTP...)
  * WhatsApp through Callwise's own Cloud API number with an approved template

Both return (ok, detail) and never raise, so a failed alert can't break billing.
"""

import asyncio
import logging
import smtplib
import ssl
from email.message import EmailMessage
from typing import List, Tuple

from app.core.config import settings

logger = logging.getLogger("edu_voice_backend.notify")


def email_configured() -> bool:
    return bool(settings.SMTP_HOST and settings.SMTP_FROM)


def whatsapp_configured() -> bool:
    return bool(settings.ALERT_WHATSAPP_PHONE_NUMBER_ID and settings.ALERT_WHATSAPP_ACCESS_TOKEN and settings.ALERT_WHATSAPP_TEMPLATE)


def _send_email_sync(to: str, subject: str, text: str) -> None:
    msg = EmailMessage()
    msg["From"] = settings.SMTP_FROM
    msg["To"] = to
    msg["Subject"] = subject
    msg.set_content(text)
    if settings.SMTP_USE_SSL:
        with smtplib.SMTP_SSL(settings.SMTP_HOST, settings.SMTP_PORT, context=ssl.create_default_context(), timeout=20) as s:
            if settings.SMTP_USERNAME:
                s.login(settings.SMTP_USERNAME, settings.SMTP_PASSWORD)
            s.send_message(msg)
    else:
        with smtplib.SMTP(settings.SMTP_HOST, settings.SMTP_PORT, timeout=20) as s:
            s.starttls(context=ssl.create_default_context())
            if settings.SMTP_USERNAME:
                s.login(settings.SMTP_USERNAME, settings.SMTP_PASSWORD)
            s.send_message(msg)


async def send_email(to: str, subject: str, text: str) -> Tuple[bool, str]:
    if not email_configured():
        return False, "Email is not set up on the server"
    if not to or "@" not in to:
        return False, "No email address"
    try:
        await asyncio.to_thread(_send_email_sync, to, subject, text)
        return True, "sent"
    except Exception as exc:  # network, auth, bad address
        logger.warning("email to %s failed: %s", to, exc)
        return False, str(exc)[:200]


async def send_whatsapp_template(to_phone: str, params: List[str]) -> Tuple[bool, str]:
    if not whatsapp_configured():
        return False, "WhatsApp alerts are not set up on the server"
    if not to_phone:
        return False, "No WhatsApp number"
    try:
        from app.services.whatsapp.conversations import to_e164
        from app.services.whatsapp.graph import WhatsAppGraphClient

        client = WhatsAppGraphClient(settings.ALERT_WHATSAPP_ACCESS_TOKEN)
        await client.send_template(
            settings.ALERT_WHATSAPP_PHONE_NUMBER_ID, to_e164(to_phone),
            settings.ALERT_WHATSAPP_TEMPLATE, settings.ALERT_WHATSAPP_TEMPLATE_LANG, params,
        )
        return True, "sent"
    except Exception as exc:  # GraphAPIError, bad number
        logger.warning("whatsapp alert to %s failed: %s", to_phone[-4:], exc)
        return False, str(exc)[:200]
