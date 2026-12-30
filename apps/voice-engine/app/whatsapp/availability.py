"""Can this call really send on WhatsApp? The backend says so when the call starts (custom_settings.whatsapp).

Anything missing or unclear means no: the agent then never offers WhatsApp and says so honestly if asked."""
from typing import Any, Set

from app.whatsapp.models import WhatsAppTopic

NOT_READY_DIRECTIVE = (
    "\n\nWHATSAPP IS NOT AVAILABLE ON THIS CALL (this overrides every instruction, example and lesson above):\n"
    "You cannot send anything on WhatsApp. Never offer, suggest or promise to send details, photos, files, links or a location "
    "on WhatsApp, and never say something was or will be sent there, by you or by the team. "
    "When your instructions tell you to offer WhatsApp details as a choice, offer only the other choices. "
    "If the caller asks for something on WhatsApp, say in one short sentence that you cannot send it on WhatsApp right now, "
    "then offer to explain it now on the call or to arrange a call back. "
    "You may still answer questions about WhatsApp as a feature of a product you describe."
)


def ready_topics(session: Any) -> Set[str]:
    """Topics that have a connected number and an approved message, e.g. {"fees"}. Empty = do not offer."""
    cfg = getattr(session, "speech_config", None)
    custom = cfg.get("custom_settings") if isinstance(cfg, dict) else None
    wa = custom.get("whatsapp") if isinstance(custom, dict) else None
    if not isinstance(wa, dict) or wa.get("ready") is not True or not isinstance(wa.get("topics"), list):
        return set()
    known = {t.value for t in WhatsAppTopic}
    return {t for t in wa["topics"] if isinstance(t, str) and t in known}


def whatsapp_directive(session: Any) -> str:
    topics = sorted(ready_topics(session))
    if not topics:
        return NOT_READY_DIRECTIVE
    return (
        "\n\nWHATSAPP ON THIS CALL (this overrides every instruction above):\n"
        f"You can offer to send details on WhatsApp only about: {', '.join(t.replace('_', ' ') for t in topics)}. Nothing else can be sent. "
        "Ask first, as one clear question that names the topic. Never say it was sent: the system sends it after the caller "
        "agrees and tells them the result."
    )
