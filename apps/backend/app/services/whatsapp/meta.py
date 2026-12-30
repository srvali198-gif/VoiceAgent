"""
Edu-Voice-Ai - Meta Cloud WhatsApp Business API Provider
Integrates directly with Meta's official WhatsApp Business Cloud API.
"""

import hashlib
import hmac
import json
import logging
from typing import Any, Dict, List, Optional
import httpx

from app.services.whatsapp.base import WhatsAppProvider, WhatsAppSendResult
from app.services.whatsapp.normalizer import normalize_to_e164

logger = logging.getLogger("edu_voice_backend.whatsapp.meta")


class MetaCloudWhatsAppProvider(WhatsAppProvider):
    """
    Adapter for Meta Cloud API (WhatsApp Business Platform).
    Docs: https://developers.facebook.com/docs/whatsapp/cloud-api
    """

    def __init__(
        self,
        access_token: str,
        phone_number_id: str,
        api_base_url: str = "https://graph.facebook.com/v21.0",
        app_secret: str = "",
    ):
        self.access_token = access_token
        self.phone_number_id = phone_number_id
        self.api_base_url = api_base_url.rstrip("/")
        self.app_secret = app_secret

    async def send_template(
        self,
        recipient_phone_e164: str,
        template_key: str,
        parameters: Optional[Dict[str, Any]] = None,
        language_code: str = "en",
    ) -> WhatsAppSendResult:
        normalized_phone = normalize_to_e164(recipient_phone_e164)
        clean_recipient = normalized_phone.lstrip("+")

        if not self.access_token or not self.phone_number_id:
            logger.warning("Meta WhatsApp credentials not set; simulating send.")
            return WhatsAppSendResult(
                success=True,
                provider_message_id=f"wamid.simulated_{clean_recipient}",
                status="sent",
                raw_response={"simulated": True},
            )

        url = f"{self.api_base_url}/{self.phone_number_id}/messages"
        headers = {
            "Authorization": f"Bearer {self.access_token}",
            "Content-Type": "application/json",
        }

        # Build template components if parameters are provided
        components = []
        if parameters:
            body_params = [
                {"type": "text", "text": str(v)}
                for k, v in parameters.items()
            ]
            if body_params:
                components.append({"type": "body", "parameters": body_params})

        payload = {
            "messaging_product": "whatsapp",
            "recipient_type": "individual",
            "to": clean_recipient,
            "type": "template",
            "template": {
                "name": template_key,
                "language": {"code": language_code},
                "components": components if components else [],
            },
        }

        try:
            async with httpx.AsyncClient(timeout=15.0) as client:
                resp = await client.post(url, headers=headers, json=payload)
                data = resp.json()

                if resp.status_code in (200, 201):
                    messages = data.get("messages", [])
                    msg_id = messages[0].get("id") if messages else None
                    return WhatsAppSendResult(
                        success=True,
                        provider_message_id=msg_id,
                        status="sent",
                        raw_response=data,
                    )
                else:
                    error_obj = data.get("error", {})
                    err_code = str(error_obj.get("code", resp.status_code))
                    err_msg = error_obj.get("message", "Meta API Error")
                    logger.error(f"Meta WhatsApp send_template failed: {err_code} - {err_msg}")
                    return WhatsAppSendResult(
                        success=False,
                        status="failed",
                        failure_code=err_code,
                        failure_reason=err_msg,
                        raw_response=data,
                    )
        except Exception as e:
            logger.exception(f"Unexpected error in Meta WhatsApp send_template: {e}")
            return WhatsAppSendResult(
                success=False,
                status="failed",
                failure_code="HTTP_CLIENT_ERROR",
                failure_reason=str(e),
            )

    async def send_text(
        self,
        recipient_phone_e164: str,
        message_body: str,
    ) -> WhatsAppSendResult:
        normalized_phone = normalize_to_e164(recipient_phone_e164)
        clean_recipient = normalized_phone.lstrip("+")

        if not self.access_token or not self.phone_number_id:
            logger.warning("Meta WhatsApp credentials not set; simulating send.")
            return WhatsAppSendResult(
                success=True,
                provider_message_id=f"wamid.simulated_{clean_recipient}",
                status="sent",
                raw_response={"simulated": True},
            )

        url = f"{self.api_base_url}/{self.phone_number_id}/messages"
        headers = {
            "Authorization": f"Bearer {self.access_token}",
            "Content-Type": "application/json",
        }

        payload = {
            "messaging_product": "whatsapp",
            "recipient_type": "individual",
            "to": clean_recipient,
            "type": "text",
            "text": {"preview_url": False, "body": message_body},
        }

        try:
            async with httpx.AsyncClient(timeout=15.0) as client:
                resp = await client.post(url, headers=headers, json=payload)
                data = resp.json()

                if resp.status_code in (200, 201):
                    messages = data.get("messages", [])
                    msg_id = messages[0].get("id") if messages else None
                    return WhatsAppSendResult(
                        success=True,
                        provider_message_id=msg_id,
                        status="sent",
                        raw_response=data,
                    )
                else:
                    error_obj = data.get("error", {})
                    err_code = str(error_obj.get("code", resp.status_code))
                    err_msg = error_obj.get("message", "Meta API Error")
                    logger.error(f"Meta WhatsApp send_text failed: {err_code} - {err_msg}")
                    return WhatsAppSendResult(
                        success=False,
                        status="failed",
                        failure_code=err_code,
                        failure_reason=err_msg,
                        raw_response=data,
                    )
        except Exception as e:
            logger.exception(f"Unexpected error in Meta WhatsApp send_text: {e}")
            return WhatsAppSendResult(
                success=False,
                status="failed",
                failure_code="HTTP_CLIENT_ERROR",
                failure_reason=str(e),
            )


    async def send_document(
        self,
        recipient_phone_e164: str,
        document_url: str,
        filename: Optional[str] = None,
        caption: Optional[str] = None,
    ) -> WhatsAppSendResult:
        normalized_phone = normalize_to_e164(recipient_phone_e164)
        clean_recipient = normalized_phone.lstrip("+")

        if not self.access_token or not self.phone_number_id:
            logger.warning("Meta WhatsApp credentials not set; simulating send_document.")
            return WhatsAppSendResult(
                success=True,
                provider_message_id=f"wamid.simulated_doc_{clean_recipient}",
                status="sent",
                raw_response={"simulated": True},
            )

        url = f"{self.api_base_url}/{self.phone_number_id}/messages"
        headers = {
            "Authorization": f"Bearer {self.access_token}",
            "Content-Type": "application/json",
        }
        doc_obj: Dict[str, Any] = {"link": document_url}
        if filename:
            doc_obj["filename"] = filename
        if caption:
            doc_obj["caption"] = caption

        payload = {
            "messaging_product": "whatsapp",
            "recipient_type": "individual",
            "to": clean_recipient,
            "type": "document",
            "document": doc_obj,
        }

        try:
            async with httpx.AsyncClient(timeout=15.0) as client:
                resp = await client.post(url, headers=headers, json=payload)
                data = resp.json()
                if resp.status_code in (200, 201):
                    messages = data.get("messages", [])
                    msg_id = messages[0].get("id") if messages else None
                    return WhatsAppSendResult(
                        success=True,
                        provider_message_id=msg_id,
                        status="sent",
                        raw_response=data,
                    )
                else:
                    error_obj = data.get("error", {})
                    err_code = str(error_obj.get("code", resp.status_code))
                    err_msg = error_obj.get("message", "Meta API Error")
                    return WhatsAppSendResult(
                        success=False,
                        status="failed",
                        failure_code=err_code,
                        failure_reason=err_msg,
                        raw_response=data,
                    )
        except Exception as e:
            return WhatsAppSendResult(
                success=False,
                status="failed",
                failure_code="HTTP_CLIENT_ERROR",
                failure_reason=str(e),
            )

    def verify_webhook_signature(
        self,
        payload_bytes: bytes,
        signature_header: Optional[str],
    ) -> bool:
        """
        Verifies X-Hub-Signature-256 header from Meta:
        sha256=<hmac_sha256_of_body_using_app_secret>
        """
        if not self.app_secret:
            # If no secret configured, allow or verify via verify_token
            return True

        if not signature_header or not signature_header.startswith("sha256="):
            return False

        expected_sig = signature_header.split("sha256=")[1]
        calculated_sig = hmac.new(
            self.app_secret.encode("utf-8"),
            payload_bytes,
            hashlib.sha256,
        ).hexdigest()

        return hmac.compare_digest(expected_sig, calculated_sig)

    def parse_webhook_events(
        self,
        payload: Dict[str, Any],
    ) -> List[Dict[str, Any]]:
        """
        Extracts delivery status updates and inbound messages from Meta Cloud webhook JSON.
        """
        events = []
        for entry in payload.get("entry", []):
            for change in entry.get("changes", []):
                value = change.get("value", {})
                statuses = value.get("statuses", [])
                for s in statuses:
                    events.append({
                        "provider_event_id": s.get("id"),
                        "provider_message_id": s.get("id"),
                        "status": s.get("status"),  # 'sent', 'delivered', 'read', 'failed'
                        "timestamp": s.get("timestamp"),
                        "recipient_id": s.get("recipient_id"),
                        "errors": s.get("errors", []),
                    })
                messages = value.get("messages", [])
                for m in messages:
                    events.append({
                        "provider_event_id": m.get("id"),
                        "provider_message_id": m.get("id"),
                        "status": "inbound_message",
                        "sender_phone": m.get("from"),
                        "timestamp": m.get("timestamp"),
                        "text": m.get("text", {}).get("body") if m.get("type") == "text" else None,
                        "raw_message": m,
                    })
        return events
