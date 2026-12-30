"""
Edu-Voice-Ai - WhatsApp Provider Base Interface
Defines the abstract interface for WhatsApp Business API providers.
"""

from abc import ABC, abstractmethod
from dataclasses import dataclass
from typing import Any, Dict, List, Optional


@dataclass
class WhatsAppSendResult:
    success: bool
    provider_message_id: Optional[str] = None
    status: str = "queued"  # 'sent', 'queued', 'failed'
    failure_code: Optional[str] = None
    failure_reason: Optional[str] = None
    raw_response: Optional[Dict[str, Any]] = None


class WhatsAppProvider(ABC):
    """
    Abstract interface for WhatsApp service integration.
    Decouples core business logic from specific provider APIs (e.g. Meta Cloud API, Gupshup, Mock).
    """

    @abstractmethod
    async def send_template(
        self,
        recipient_phone_e164: str,
        template_key: str,
        parameters: Optional[Dict[str, Any]] = None,
        language_code: str = "en",
    ) -> WhatsAppSendResult:
        """Sends an approved WhatsApp template message."""
        pass

    @abstractmethod
    async def send_document(
        self,
        recipient_phone_e164: str,
        document_url: str,
        filename: Optional[str] = None,
        caption: Optional[str] = None,
    ) -> WhatsAppSendResult:
        """Sends a document/media attachment."""
        pass

    @abstractmethod
    async def send_text(
        self,
        recipient_phone_e164: str,
        message_body: str,
    ) -> WhatsAppSendResult:
        """Sends a freeform text message (allowed within 24h service window or test mode)."""
        pass

    @abstractmethod
    def verify_webhook_signature(
        self,
        payload_bytes: bytes,
        signature_header: Optional[str],
    ) -> bool:
        """Validates provider webhook signature (e.g. Meta X-Hub-Signature-256)."""
        pass

    @abstractmethod
    def parse_webhook_events(
        self,
        payload: Dict[str, Any],
    ) -> List[Dict[str, Any]]:
        """Parses raw webhook JSON payload into normalized delivery status event dicts."""
        pass
