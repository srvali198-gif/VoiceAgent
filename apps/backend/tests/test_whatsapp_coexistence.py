"""
WhatsApp coexistence: onboarding, inbound webhook + chatbot, opt-out, post-call share, templates, campaigns.

Runs on an in-memory SQLite database (JSONB compiled as JSON). Meta Graph and the LLM are faked:
no network calls are made.
"""

import hashlib
import hmac
import json
from datetime import datetime, timedelta, timezone
from typing import Any, Dict, List
from uuid import uuid4

import httpx
import pytest
import pytest_asyncio
from cryptography.fernet import Fernet
from sqlalchemy import select
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine
from sqlalchemy.ext.compiler import compiles

from app.core.config import settings
from app.db.base import Base
from app.db.models.lead import Lead
from app.db.models.organization import Organization
from app.db.models.whatsapp import (
    WhatsAppCampaign,
    WhatsAppCampaignRecipient,
    WhatsAppChatMessage,
    WhatsAppConversation,
    WhatsAppEvent,
    WhatsAppIntegration,
    WhatsAppOptOut,
    WhatsAppTemplate,
)
from app.services.whatsapp import campaigns as campaign_service
from app.services.whatsapp import chatbot, inbound
from app.services.whatsapp import conversations as conv_service
from app.services.whatsapp.crypto import decrypt_token, encrypt_token, get_integration_token, redact_metadata
from app.services.whatsapp.graph import GraphAPIError, WhatsAppGraphClient, build_header_component


@compiles(JSONB, "sqlite")
def _jsonb_sqlite(type_, compiler, **kw):
    return "JSON"


TABLES = [Organization.__table__, Lead.__table__] + [
    m.__table__ for m in (WhatsAppIntegration, WhatsAppEvent, WhatsAppTemplate, WhatsAppConversation, WhatsAppChatMessage,
                          WhatsAppCampaign, WhatsAppCampaignRecipient, WhatsAppOptOut)
]
PHONE_ID = "1111222233334444"
WABA_ID = "5555666677778888"
CUSTOMER = "919876543210"


class FakeGraph:
    """Records every send; can be told to fail with a Graph error code."""

    def __init__(self, fail_code: str | None = None):
        self.calls: List[Dict[str, Any]] = []
        self.fail_code = fail_code
        self.n = 0

    def _ok(self, kind: str, **kw) -> str:
        self.calls.append({"kind": kind, **kw})
        if self.fail_code:
            raise GraphAPIError("limit", code=self.fail_code)
        self.n += 1
        return f"wamid.out{self.n}"

    async def send_text(self, pid, to, text, **kw):
        return self._ok("text", to=to, text=text)

    async def send_template(self, pid, to, name, language, body_params=None, header=None):
        return self._ok("template", to=to, name=name, language=language, params=body_params, header=header)

    async def send_location(self, pid, to, lat, lng, name="", address=""):
        return self._ok("location", to=to, lat=lat, lng=lng)

    async def send_document(self, pid, to, url, filename=None, caption=None):
        return self._ok("document", to=to, url=url)

    async def mark_read(self, pid, mid):
        return None


@pytest.fixture(autouse=True)
def _settings(monkeypatch):
    monkeypatch.setattr(settings, "WHATSAPP_TOKEN_ENCRYPTION_KEY", Fernet.generate_key().decode())
    monkeypatch.setattr(settings, "WHATSAPP_CHATBOT_ENABLED", True)
    monkeypatch.setattr(settings, "WHATSAPP_APP_SECRET", "")


@pytest_asyncio.fixture
async def db():
    engine = create_async_engine("sqlite+aiosqlite:///:memory:")
    async with engine.begin() as conn:
        await conn.run_sync(lambda c: Base.metadata.create_all(c, tables=TABLES))
    Session = async_sessionmaker(engine, expire_on_commit=False)
    async with Session() as session:
        yield session
    await engine.dispose()


@pytest_asyncio.fixture
async def org(db):
    o = Organization(id=uuid4(), name="Test College", slug=f"t-{uuid4().hex[:6]}", address={})
    db.add(o)
    await db.commit()
    return o


@pytest_asyncio.fixture
async def integration(db, org):
    i = WhatsAppIntegration(
        organization_id=org.id, provider="meta", business_account_id=WABA_ID, phone_number_id=PHONE_ID,
        display_phone_number="+91 90000 00000", status="connected", enabled=True,
        config_metadata={"access_token_enc": encrypt_token("EAAB-test-token"), "mode": "coexistence"},
    )
    db.add(i)
    await db.commit()
    return i


@pytest.fixture
def fake_graph(monkeypatch):
    g = FakeGraph()
    for mod in (conv_service, inbound, campaign_service):
        monkeypatch.setattr(mod, "graph_client_for", lambda integration, **kw: g)
    from app.services.whatsapp import post_call
    monkeypatch.setattr(post_call, "graph_client_for", lambda integration, **kw: g)
    return g


@pytest.fixture
def fake_llm(monkeypatch):
    seen: Dict[str, Any] = {}

    async def persona(db, org_id):
        return {"org_name": "Test College", "agent_name": "Maya", "system_prompt": "You are Maya.", "handoff_enabled": True}

    async def knowledge(db, org_id, query, top_k=5):
        class C:
            document_title = "Fees 2026"
            content = "B.Tech CSE fee is Rs 1,20,000 per year."
        return [C()]

    async def llm(messages):
        seen["messages"] = messages
        return "B.Tech CSE fee is *Rs 1,20,000* per year.", "sarvam-105b-conversations"

    monkeypatch.setattr(chatbot, "load_agent_persona", persona)
    monkeypatch.setattr(chatbot, "retrieve_knowledge", knowledge)
    monkeypatch.setattr(chatbot, "call_llm", llm)
    return seen


def text_webhook(text: str, wamid: str = "wamid.in1", sender: str = CUSTOMER, ts: int | None = None) -> Dict[str, Any]:
    return {
        "object": "whatsapp_business_account",
        "entry": [{"id": WABA_ID, "changes": [{"field": "messages", "value": {
            "messaging_product": "whatsapp",
            "metadata": {"display_phone_number": "919000000000", "phone_number_id": PHONE_ID},
            "contacts": [{"profile": {"name": "Ravi"}, "wa_id": sender}],
            "messages": [{"from": sender, "id": wamid, "timestamp": str(ts or int(datetime.now(timezone.utc).timestamp())),
                          "type": "text", "text": {"body": text}}],
        }}]}],
    }


# ---------------------------------------------------------------------------- crypto / graph helpers

def test_token_encryption_round_trip_and_redaction():
    enc = encrypt_token("EAAB-secret")
    assert enc != "EAAB-secret" and decrypt_token(enc) == "EAAB-secret"
    assert get_integration_token({"access_token_enc": enc}) == "EAAB-secret"
    assert get_integration_token({"access_token": "legacy"}) == "legacy"
    assert redact_metadata({"access_token_enc": enc, "mode": "x"}) == {"access_token_enc": "***", "mode": "x"}


def test_graph_client_requires_token():
    with pytest.raises(GraphAPIError):
        WhatsAppGraphClient("")


async def test_graph_send_template_payload_with_location_header():
    captured = {}

    def handler(request: httpx.Request):
        captured["url"] = str(request.url)
        captured["auth"] = request.headers["authorization"]
        captured["body"] = json.loads(request.content)
        return httpx.Response(200, json={"messages": [{"id": "wamid.X"}]})

    client = WhatsAppGraphClient("tok", transport=httpx.MockTransport(handler))
    wamid = await client.send_template(PHONE_ID, "+919876543210", "campus_location", "en", ["Ravi"],
                                       {"type": "location", "latitude": 17.4, "longitude": 78.3, "name": "Campus"})
    assert wamid == "wamid.X"
    assert captured["url"].endswith(f"/{PHONE_ID}/messages") and captured["auth"] == "Bearer tok"
    body = captured["body"]
    assert body["to"] == "919876543210" and body["type"] == "template"
    comps = body["template"]["components"]
    assert comps[0]["parameters"][0]["location"]["latitude"] == 17.4
    assert comps[1] == {"type": "body", "parameters": [{"type": "text", "text": "Ravi"}]}


async def test_graph_error_is_raised_not_simulated():
    client = WhatsAppGraphClient("tok", transport=httpx.MockTransport(
        lambda r: httpx.Response(400, json={"error": {"message": "Template does not exist", "code": 132001}})))
    with pytest.raises(GraphAPIError) as e:
        await client.send_text(PHONE_ID, "+919876543210", "hi")
    assert e.value.code == "132001"


def test_header_component_document():
    h = build_header_component({"type": "document", "url": "https://x/b.pdf", "filename": "Brochure.pdf"})
    assert h == {"type": "header", "parameters": [{"type": "document", "document": {"link": "https://x/b.pdf", "filename": "Brochure.pdf"}}]}
    assert build_header_component({}) is None


# ---------------------------------------------------------------------------- inbound + chatbot

async def test_inbound_message_creates_conversation_and_bot_job(db, integration, fake_graph):
    jobs = await inbound.process_webhook_payload(db, text_webhook("What is the CSE fee?"))
    await db.commit()
    conv = (await db.execute(select(WhatsAppConversation))).scalar_one()
    assert conv.contact_phone_e164 == "+919876543210" and conv.contact_name == "Ravi"
    assert conv.unread_count == 1 and conv.last_inbound_at is not None
    assert len(jobs) == 1 and jobs[0].text == "What is the CSE fee?"
    # Meta retries: the same wamid must not be stored or answered twice
    assert await inbound.process_webhook_payload(db, text_webhook("What is the CSE fee?")) == []
    assert len((await db.execute(select(WhatsAppChatMessage))).scalars().all()) == 1


async def test_unknown_phone_number_id_is_ignored(db, integration):
    payload = text_webhook("hi")
    payload["entry"][0]["changes"][0]["value"]["metadata"]["phone_number_id"] = "999"
    assert await inbound.process_webhook_payload(db, payload) == []
    assert (await db.execute(select(WhatsAppConversation))).first() is None


async def test_bot_reply_uses_knowledge_and_is_sent(db, integration, fake_graph, fake_llm):
    jobs = await inbound.process_webhook_payload(db, text_webhook("What is the CSE fee?"))
    await db.commit()
    sent = await inbound.run_bot_job(db, jobs[0])
    await db.commit()
    assert sent.status == "sent" and sent.sender == "bot" and sent.provider_message_id == "wamid.out1"
    assert fake_graph.calls[-1]["kind"] == "text" and "1,20,000" in fake_graph.calls[-1]["text"]
    system = fake_llm["messages"][0]["content"]
    assert "B.Tech CSE fee is Rs 1,20,000" in system and "WhatsApp" in system and "You are Maya." in system
    assert sent.payload["sources"] == ["Fees 2026"]


async def test_handoff_request_pauses_bot(db, integration, fake_graph, fake_llm):
    jobs = await inbound.process_webhook_payload(db, text_webhook("I want to talk to a counsellor"))
    await db.commit()
    sent = await inbound.run_bot_job(db, jobs[0])
    conv = (await db.execute(select(WhatsAppConversation))).scalar_one()
    assert "counsellor" in sent.body and conv.status == "needs_human" and conv.bot_enabled is False
    assert "messages" not in fake_llm  # no LLM call for a handoff
    # later messages in that chat are not answered by the bot
    assert await inbound.process_webhook_payload(db, text_webhook("hello?", wamid="wamid.in2")) == []


async def test_only_latest_message_gets_a_bot_reply(db, integration, fake_graph, fake_llm):
    jobs1 = await inbound.process_webhook_payload(db, text_webhook("fees?", wamid="wamid.a"))
    jobs2 = await inbound.process_webhook_payload(db, text_webhook("and hostel?", wamid="wamid.b",
                                                                   ts=int(datetime.now(timezone.utc).timestamp()) + 5))
    await db.commit()
    assert await inbound.run_bot_job(db, jobs1[0]) is None
    assert (await inbound.run_bot_job(db, jobs2[0])).status == "sent"


async def test_stop_opts_out_and_confirms(db, integration, fake_graph):
    jobs = await inbound.process_webhook_payload(db, text_webhook("STOP"))
    await db.commit()
    assert jobs == []
    assert (await db.execute(select(WhatsAppOptOut))).scalar_one().phone_e164 == "+919876543210"
    assert "unsubscribed" in fake_graph.calls[-1]["text"]
    await inbound.process_webhook_payload(db, text_webhook("start", wamid="wamid.in2"))
    await db.commit()
    assert (await db.execute(select(WhatsAppOptOut))).first() is None


async def test_business_app_echo_is_stored_and_pauses_bot(db, integration):
    await inbound.process_webhook_payload(db, text_webhook("hi"))
    echo = {"object": "whatsapp_business_account", "entry": [{"id": WABA_ID, "changes": [{"field": "smb_message_echoes", "value": {
        "metadata": {"phone_number_id": PHONE_ID},
        "message_echoes": [{"from": "919000000000", "to": CUSTOMER, "id": "wamid.echo1", "timestamp": "1760000000",
                            "type": "text", "text": {"body": "Hi Ravi, this is the office"}}]}}]}]}
    await inbound.process_webhook_payload(db, echo)
    await db.commit()
    conv = (await db.execute(select(WhatsAppConversation))).scalar_one()
    msgs = (await db.execute(select(WhatsAppChatMessage).order_by(WhatsAppChatMessage.created_at))).scalars().all()
    assert {m.direction for m in msgs} == {"inbound", "echo"} and conv.bot_enabled is False


async def test_window_closed_free_text_is_refused(db, integration, fake_graph):
    conv = await conv_service.upsert_conversation(db, integration.organization_id, "+919876543210")
    conv.last_inbound_at = datetime.now(timezone.utc) - timedelta(hours=25)
    msg = await conv_service.send_text_in_conversation(db, integration, conv, "hello", sender="staff")
    assert msg.status == "failed" and "24-hour" in msg.failure_reason and fake_graph.calls == []


async def test_template_status_webhook_updates_template(db, integration):
    db.add(WhatsAppTemplate(organization_id=integration.organization_id, name="fee_info", language="en", status="PENDING",
                            components=[], meta_template_id="777"))
    await db.commit()
    await inbound.process_webhook_payload(db, {"object": "whatsapp_business_account", "entry": [{"id": WABA_ID, "changes": [{
        "field": "message_template_status_update",
        "value": {"event": "APPROVED", "message_template_id": 777, "message_template_name": "fee_info",
                  "message_template_language": "en", "reason": "NONE"}}]}]})
    t = (await db.execute(select(WhatsAppTemplate))).scalar_one()
    assert t.status == "APPROVED" and t.rejected_reason is None


# ---------------------------------------------------------------------------- post-call share

async def test_post_call_location_share_uses_org_template(db, integration, fake_graph):
    from app.services.whatsapp.post_call import send_post_call_share
    integration.config_metadata = {**integration.config_metadata, "post_call_shares": {
        "location": {"template_name": "campus_location", "language": "en",
                     "header": {"type": "location", "latitude": 17.44, "longitude": 78.38, "name": "Main campus"}}}}
    res = await send_post_call_share(db, integration, "+919876543210", "directions")
    assert res.success and res.template_name == "campus_location"
    call = fake_graph.calls[-1]
    assert call["kind"] == "template" and call["header"]["latitude"] == 17.44
    assert await send_post_call_share(db, integration, "+919876543210", "hostel") is None  # not configured -> legacy path


# ---------------------------------------------------------------------------- campaigns

async def _approved(db, org_id, name="admission_offer"):
    db.add(WhatsAppTemplate(organization_id=org_id, name=name, language="en", status="APPROVED", components=[]))
    await db.commit()


async def test_campaign_recipients_skip_optouts_duplicates_invalid(db, integration):
    org_id = integration.organization_id
    db.add(WhatsAppOptOut(organization_id=org_id, phone_e164="+919000000001"))
    camp = WhatsAppCampaign(organization_id=org_id, name="Admissions", template_name="admission_offer", template_language="en",
                            variable_mapping={"1": "{name}"}, header={}, consent_confirmed=True, status="draft",
                            audience={"source": "csv", "contacts": [
                                {"phone": "9000000001", "name": "Opted"}, {"phone": "9000000002", "name": "A"},
                                {"phone": "+91 90000 00002", "name": "Dup"}, {"phone": "12", "name": "Bad"}]})
    db.add(camp)
    await db.flush()
    counts = await campaign_service.build_recipients(db, camp)
    await db.commit()
    assert counts == {"total": 3, "pending": 1, "skipped": 2}
    reasons = {r.skip_reason for r in (await db.execute(select(WhatsAppCampaignRecipient))).scalars().all()}
    assert reasons == {None, "opted_out", "invalid_number"}


async def test_campaign_requires_consent_and_approved_template(db, integration):
    camp = WhatsAppCampaign(organization_id=integration.organization_id, name="x", template_name="admission_offer",
                            template_language="en", consent_confirmed=False, status="draft", audience={}, variable_mapping={}, header={})
    db.add(camp)
    await db.commit()
    with pytest.raises(campaign_service.CampaignError, match="opted in"):
        await campaign_service.validate_can_start(db, camp)
    camp.consent_confirmed = True
    with pytest.raises(campaign_service.CampaignError, match="not approved"):
        await campaign_service.validate_can_start(db, camp)
    await _approved(db, integration.organization_id)
    await campaign_service.validate_can_start(db, camp)


async def test_campaign_run_sends_and_tracks_funnel(db, integration, fake_graph):
    org_id = integration.organization_id
    await _approved(db, org_id)
    db.add(Lead(organization_id=org_id, full_name="Ravi", phone_number="9876543210", interested_course="CSE", extracted_data={}))
    db.add(Lead(organization_id=org_id, full_name="Sita", phone_number="9876500000", interested_course="ECE", extracted_data={}))
    await db.commit()
    camp = WhatsAppCampaign(organization_id=org_id, name="Admissions", template_name="admission_offer", template_language="en",
                            variable_mapping={"1": "{name}", "2": "{course}"}, header={}, consent_confirmed=True,
                            status="draft", audience={"source": "leads"})
    db.add(camp)
    await db.flush()
    await campaign_service.build_recipients(db, camp)
    camp.status = "running"
    await db.commit()

    async def no_sleep(_):
        return None

    result = await campaign_service.run_campaign(db, camp.id, sleep=no_sleep)
    await db.refresh(camp)
    assert result == {"sent": 2, "failed": 0} and camp.status == "completed" and camp.sent_count == 2
    params = sorted(tuple(c["params"]) for c in fake_graph.calls)
    assert params == [("Ravi", "CSE"), ("Sita", "ECE")]

    # delivery + read + reply webhooks move the funnel
    rec = (await db.execute(select(WhatsAppCampaignRecipient).where(WhatsAppCampaignRecipient.phone_e164 == "+919876543210"))).scalar_one()
    status_payload = {"object": "whatsapp_business_account", "entry": [{"id": WABA_ID, "changes": [{"field": "messages", "value": {
        "metadata": {"phone_number_id": PHONE_ID},
        "statuses": [{"id": rec.provider_message_id, "status": "delivered"}, {"id": rec.provider_message_id, "status": "read"}]}}]}]}
    await inbound.process_webhook_payload(db, status_payload)
    await inbound.process_webhook_payload(db, text_webhook("Interested!", wamid="wamid.reply"))
    await db.commit()
    await db.refresh(camp)
    assert (camp.delivered_count, camp.read_count, camp.replied_count) == (1, 1, 1)


async def test_campaign_pauses_on_rate_limit(db, integration, monkeypatch):
    g = FakeGraph(fail_code="131048")
    monkeypatch.setattr(campaign_service, "graph_client_for", lambda i, **kw: g)
    org_id = integration.organization_id
    await _approved(db, org_id)
    camp = WhatsAppCampaign(organization_id=org_id, name="x", template_name="admission_offer", template_language="en",
                            variable_mapping={}, header={}, consent_confirmed=True, status="draft",
                            audience={"source": "csv", "contacts": [{"phone": "9000000002"}, {"phone": "9000000003"}]})
    db.add(camp)
    await db.flush()
    await campaign_service.build_recipients(db, camp)
    camp.status = "running"
    await db.commit()

    async def no_sleep(_):
        return None

    await campaign_service.run_campaign(db, camp.id, sleep=no_sleep)
    await db.refresh(camp)
    assert camp.status == "paused" and camp.failed_count == 1 and len(g.calls) == 1


def test_render_params():
    assert campaign_service.render_params({"2": "{course}", "1": "{name}"}, {"name": None, "course": "CSE"}) == ["there", "CSE"]


# ---------------------------------------------------------------------------- API

def _override(db, membership_user=None):
    from app.db.session import get_db
    from app.dependencies.auth import require_org_member_or_service_key, require_org_staff_or_service_key
    from app.dependencies.rbac import require_org_admin
    from app.main import app

    class M:
        user_id = membership_user or uuid4()
        role = "owner"

    async def _db():
        yield db

    app.dependency_overrides[get_db] = _db
    for dep in (require_org_admin, require_org_member_or_service_key, require_org_staff_or_service_key):
        app.dependency_overrides[dep] = lambda: M()
    return app


async def test_onboarding_complete_stores_encrypted_token(db, org, monkeypatch):
    app = _override(db)
    calls = []

    async def exchange(code, **kw):
        calls.append(("exchange", code))
        return "EAAB-business-token"

    async def subscribe(self, waba):
        calls.append(("subscribe", waba))
        return {"success": True}

    async def phone(self, pid):
        return {"display_phone_number": "+91 90000 00000", "verified_name": "Test College", "quality_rating": "GREEN",
                "platform_type": "CLOUD_API"}

    async def sync(self, pid, sync_type):
        calls.append(("sync", sync_type))
        return {"request_id": "r"}

    monkeypatch.setattr(WhatsAppGraphClient, "exchange_code_for_token", staticmethod(exchange))
    monkeypatch.setattr(WhatsAppGraphClient, "subscribe_app", subscribe)
    monkeypatch.setattr(WhatsAppGraphClient, "get_phone_number", phone)
    monkeypatch.setattr(WhatsAppGraphClient, "sync_smb_app_data", sync)
    try:
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://t") as c:
            r = await c.post(f"/api/v1/organizations/{org.id}/whatsapp/onboarding/complete",
                             json={"code": "AQD-code-123456", "waba_id": WABA_ID, "phone_number_id": PHONE_ID})
            assert r.status_code == 200, r.text
            data = r.json()["data"]
            assert data["connected"] and data["mode"] == "coexistence" and data["verified_name"] == "Test College"
            assert "EAAB" not in r.text
            r2 = await c.get(f"/api/v1/organizations/{org.id}/integrations/whatsapp")
            assert "EAAB" not in r2.text and "access_token_enc" not in r2.text
        integ = (await db.execute(select(WhatsAppIntegration))).scalar_one()
        assert get_integration_token(integ.config_metadata) == "EAAB-business-token"
        assert "access_token" not in integ.config_metadata
        assert ("sync", "history") in calls and ("subscribe", WABA_ID) in calls
    finally:
        app.dependency_overrides.clear()


async def test_webhook_endpoint_rejects_bad_signature(db, integration, monkeypatch):
    app = _override(db)
    monkeypatch.setattr(settings, "WHATSAPP_APP_SECRET", "app-secret")
    body = json.dumps(text_webhook("hi", wamid="wamid.sig")).encode()
    good = "sha256=" + hmac.new(b"app-secret", body, hashlib.sha256).hexdigest()
    try:
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://t") as c:
            bad = await c.post("/api/v1/internal/whatsapp/webhook", content=body, headers={"Content-Type": "application/json"})
            assert bad.status_code == 403
            monkeypatch.setattr(settings, "WHATSAPP_CHATBOT_ENABLED", False)
            ok = await c.post("/api/v1/internal/whatsapp/webhook", content=body,
                              headers={"Content-Type": "application/json", "X-Hub-Signature-256": good})
            assert ok.status_code == 200, ok.text
        assert (await db.execute(select(WhatsAppConversation))).scalar_one().contact_phone_e164 == "+919876543210"
    finally:
        app.dependency_overrides.clear()


async def test_inbox_reply_and_bot_toggle_api(db, integration, fake_graph):
    app = _override(db)
    await inbound.process_webhook_payload(db, text_webhook("hello"))
    await db.commit()
    conv = (await db.execute(select(WhatsAppConversation))).scalar_one()
    base = f"/api/v1/organizations/{integration.organization_id}/whatsapp"
    try:
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://t") as c:
            lst = (await c.get(f"{base}/conversations")).json()["data"]
            assert lst[0]["window_open"] is True and lst[0]["unread_count"] == 1
            msgs = (await c.get(f"{base}/conversations/{conv.id}/messages")).json()["data"]
            assert msgs["messages"][0]["body"] == "hello"
            r = await c.post(f"{base}/conversations/{conv.id}/reply", json={"text": "Hi, counsellor here"})
            assert r.status_code == 200, r.text
            assert fake_graph.calls[-1]["text"] == "Hi, counsellor here"
            r = await c.patch(f"{base}/conversations/{conv.id}", json={"bot_enabled": True})
            assert r.json()["data"]["bot_enabled"] is True
    finally:
        app.dependency_overrides.clear()


def test_template_builder_adds_stop_and_checks_examples():
    from app.api.v1.whatsapp_coexistence import TemplateCreate, build_template_components
    comps = build_template_components(TemplateCreate(name="offer", body_text="Hi {{1}}, admissions open for {{2}}",
                                                     body_examples=["Ravi", "B.Tech"], header_type="DOCUMENT"))
    assert comps[1]["example"] == {"body_text": [["Ravi", "B.Tech"]]}
    assert comps[-1]["buttons"][-1] == {"type": "QUICK_REPLY", "text": "Stop"}
    from app.core.exceptions import ValidationException
    with pytest.raises(ValidationException):
        build_template_components(TemplateCreate(name="offer", body_text="Hi {{1}}"))
