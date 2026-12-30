"""WhatsApp automation integration package for Voice Engine."""
from app.whatsapp.models import (
    WhatsAppTopic,
    ConsentState,
    WhatsAppIntentType,
    TopicInterest,
    WhatsAppIntentRequest,
    WhatsAppIntentResult,
)
from app.whatsapp.detector import (
    WhatsAppTopicDetector,
    WhatsAppConsentDetector,
)
from app.whatsapp.state_machine import (
    WhatsAppConsentTracker,
    TOPIC_DISPLAY_NAMES,
)
from app.whatsapp.client import (
    BackendWhatsAppClient,
)

__all__ = [
    "WhatsAppTopic",
    "ConsentState",
    "WhatsAppIntentType",
    "TopicInterest",
    "WhatsAppIntentRequest",
    "WhatsAppIntentResult",
    "WhatsAppTopicDetector",
    "WhatsAppConsentDetector",
    "WhatsAppConsentTracker",
    "TOPIC_DISPLAY_NAMES",
    "BackendWhatsAppClient",
]
