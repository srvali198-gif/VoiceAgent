"""The agent offers WhatsApp only when it can really send, and says "sent" only when it was."""
import asyncio
from types import SimpleNamespace

import pytest

from app.conversation.manager import ConversationManager
from app.whatsapp.availability import ready_topics, whatsapp_directive
from app.whatsapp.models import WhatsAppIntentResult, WhatsAppIntentType, WhatsAppTopic
from app.whatsapp.state_machine import WhatsAppConsentTracker


class Client:
    def __init__(self, success=True, delay=0): self.calls, self.success, self.delay = [], success, delay
    async def submit_intent(self, **kw):
        self.calls.append((kw["topic"].value, kw["intent_type"].value))
        await asyncio.sleep(self.delay)
        return WhatsAppIntentResult(success=self.success, sent=self.success, status="x", topic=kw["topic"].value, intent_type=kw["intent_type"].value, message="")


def sess(wa=None, last=""):
    return SimpleNamespace(speech_config={"custom_settings": {"whatsapp": wa}} if wa is not None else {}, whatsapp_tracker=WhatsAppConsentTracker(),
                           preferred_language="en-IN", language="en-IN", last_response_text=last, organization_id="o", call_id="c", agent_id="a", session_id="s")


ON = {"ready": True, "topics": ["fees", "made_up"]}
def turn(m, s, text, lang="en-IN"): return asyncio.run(m.handle_whatsapp_turn(s, text, detected_language=lang))
def mgr(c): 
    m = ConversationManager.__new__(ConversationManager); m.whatsapp_client = c; return m


@pytest.mark.parametrize("wa", [None, {}, {"ready": False, "topics": ["fees"]}, {"ready": "yes", "topics": ["fees"]}, {"ready": True}, {"ready": True, "topics": []}])
def test_not_ready_never_offers_or_promises(wa):
    c, s = Client(), sess(wa); m = mgr(c)
    assert ready_topics(s) == set()
    assert "NOT AVAILABLE" in whatsapp_directive(s)
    assert not m.should_offer_whatsapp_for_topic(s, WhatsAppTopic.FEES)
    assert turn(m, s, "send the fee details on whatsapp") == (None, None, None)
    asyncio.run(m._dispatch_intent_safe(s, WhatsAppTopic.FEES, WhatsAppIntentType.POST_CALL_POLICY_ELIGIBLE))
    assert c.calls == []


def test_ready_offer_yes_is_sent_then_confirmed():
    c, s = Client(), sess(ON); m = mgr(c)
    assert m.should_offer_whatsapp_for_topic(s, WhatsAppTopic.FEES) and not m.should_offer_whatsapp_for_topic(s, WhatsAppTopic.HOSTEL)
    m.format_whatsapp_offer(s, WhatsAppTopic.FEES)
    assert turn(m, s, "yes please")[0] == "Done, I've sent the fee details to your WhatsApp."
    assert c.calls == [("fees", "EXPLICIT_REQUEST")]


def test_failure_is_said_honestly():
    for lang, word in (("en-IN", "couldn't"), ("te-IN", "పంపలేకపోయాను"), ("hi-IN", "नहीं")):
        s = sess(ON)
        assert word in turn(mgr(Client(success=False)), s, "send fee details on whatsapp", lang)[0]


def test_slow_answer_does_not_claim_sent(monkeypatch):
    real = asyncio.wait_for
    monkeypatch.setattr(asyncio, "wait_for", lambda t, timeout: real(t, 0.05))
    ack = turn(mgr(Client(delay=0.3)), sess(ON), "send fee details on whatsapp")[0]
    assert "requested" in ack and "sent the" not in ack


def test_yes_to_the_agents_own_offer_really_sends():
    c = Client(); s = sess(ON, last="Shall I send the fee details on WhatsApp?")
    assert "sent" in turn(mgr(c), s, "yes")[0] and c.calls
    c = Client(); s = sess(ON, last="Shall I send the hostel details on WhatsApp?")
    assert turn(mgr(c), s, "yes") == (None, None, None) and not c.calls


def test_no_and_other_topics_send_nothing():
    c = Client(); s = sess(ON, last="Shall I send the fee details on WhatsApp?")
    assert turn(mgr(c), s, "no thanks")[0] and not c.calls
    assert turn(mgr(c), sess(ON), "send hostel details on whatsapp") == (None, None, None) and not c.calls


@pytest.mark.parametrize("status,ok,sent", [("completed", True, True), ("failed", False, False), ("pending", True, False)])
def test_backend_answer_decides(status, ok, sent):
    import httpx
    from app.whatsapp.client import BackendWhatsAppClient
    seen = []
    def h(req): seen.append(str(req.url)); return httpx.Response(201, json={"data": {"id": "1", "status": status}})
    from app.core.config import Settings
    url = Settings.model_fields["whatsapp_endpoint_template"].default
    c = BackendWhatsAppClient(endpoint_template=url, service_key="k", timeout_seconds=2, max_retries=0); c.transport = httpx.MockTransport(h)
    r = asyncio.run(c.submit_intent(organization_id="o", call_id="c", topic=WhatsAppTopic.FEES, intent_type=WhatsAppIntentType.EXPLICIT_REQUEST))
    assert r.success is ok and r.sent is sent and seen == ["http://127.0.0.1:8001/api/v1/organizations/o/calls/c/whatsapp-intents"]


def test_yes_to_an_offer_without_a_topic():
    c = Client(); s = sess(ON, last="Shall I send the details on WhatsApp?")
    assert "fee" in turn(mgr(c), s, "yes")[0] and c.calls == [("fees", "EXPLICIT_REQUEST")]
    c = Client(); s = sess({"ready": True, "topics": ["fees", "hostel"]}, last="Shall I send the details on WhatsApp?")
    assert turn(mgr(c), s, "yes")[0] is None and not c.calls
