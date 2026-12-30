"""
Edu-Voice-Ai - Mock WhatsApp Provider
Provides an in-memory implementation for automated tests, development, and offline operation.
"""

from typing import Any, Dict, List, Optional
import uuid
from app.services.whatsapp.base import WhatsAppProvider, WhatsAppSendResult
from app.services.whatsapp.normalizer import normalize_to_e164


class MockWhatsAppProvider(WhatsAppProvider):
    """
    Mock WhatsApp provider that simulates Meta Cloud API responses without external network calls.
    Records sent messages in memory for assertions in automated tests.
    """

    def __init__(self, force_failure: bool = False, failure_code: str = "SIMULATED_FAILURE"):
        self.force_failure = force_failure
        self.failure_code = failure_code
        self.sent_messages: List[Dict[str, Any]] = []

    async def send_template(
        self,
        recipient_phone_e164: str,
        template_key: str,
        parameters: Optional[Dict[str, Any]] = None,
        language_code: str = "en",
    ) -> WhatsAppSendResult:
        normalized_phone = normalize_to_e164(recipient_phone_e164)

        if self.force_failure:
            return WhatsAppSendResult(
                success=False,
                status="failed",
                failure_code=self.failure_code,
                failure_reason="Simulated provider failure in test mode.",
            )

        provider_id = f"wamid.mock_{uuid.uuid4().hex}"
        record = {
            "provider_message_id": provider_id,
            "recipient_phone": normalized_phone,
            "template_key": template_key,
            "parameters": parameters or {},
            "language_code": language_code,
            "type": "template",
        }
        self.sent_messages.append(record)

        return WhatsAppSendResult(
            success=True,
            provider_message_id=provider_id,
            status="sent",
            raw_response={"messaging_product": "whatsapp", "messages": [{"id": provider_id}]},
        )

    async def send_text(
        self,
        recipient_phone_e164: str,
        message_body: str,
    ) -> WhatsAppSendResult:
        normalized_phone = normalize_to_e164(recipient_phone_e164)

        if self.force_failure:
            return WhatsAppSendResult(
                success=False,
                status="failed",
                failure_code=self.failure_code,
                failure_reason="Simulated provider failure in test mode.",
            )

        provider_id = f"wamid.mock_{uuid.uuid4().hex}"
        record = {
            "provider_message_id": provider_id,
            "recipient_phone": normalized_phone,
            "message_body": message_body,
            "type": "text",
        }
        self.sent_messages.append(record)

        return WhatsAppSendResult(
            success=True,
            provider_message_id=provider_id,
            status="sent",
            raw_response={"messaging_product": "whatsapp", "messages": [{"id": provider_id}]},
        )


    async def send_document(
        self,
        recipient_phone_e164: str,
        document_url: str,
        filename: Optional[str] = None,
        caption: Optional[str] = None,
    ) -> WhatsAppSendResult:
        normalized_phone = normalize_to_e164(recipient_phone_e164)
        if self.force_failure:
            return WhatsAppSendResult(
                success=False,
                status="failed",
                failure_code=self.failure_code,
                failure_reason="Simulated provider failure in test mode.",
            )
        provider_id = f"wamid.mock_doc_{uuid.uuid4().hex}"
        record = {
            "provider_message_id": provider_id,
            "recipient_phone": normalized_phone,
            "document_url": document_url,
            "filename": filename,
            "caption": caption,
            "type": "document",
        }
        self.sent_messages.append(record)
        return WhatsAppSendResult(
            success=True,
            provider_message_id=provider_id,
            status="sent",
            raw_response={"messaging_product": "whatsapp", "messages": [{"id": provider_id}]},
        )

    def verify_webhook_signature(
        self,
        payload_bytes: bytes,
        signature_header: Optional[str],
    ) -> bool:
        # Mock provider allows all verification, or checks for mock signature
        if signature_header == "invalid_sig":
            return False
        return True

    def parse_webhook_events(
        self,
        payload: Dict[str, Any],
    ) -> List[Dict[str, Any]]:
        """
        Parses standard Meta Cloud API webhook structure:
        entry -> changes -> value -> statuses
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
        return events
