"""Input validation at the HTTP boundary: lead fields, list filters, Exotel status webhook auth."""

from uuid import uuid4

import pytest
from pydantic import ValidationError

from app.core.config import settings
from app.db.session import get_db
from app.main import app
from app.schemas.lead import LeadCreate, LeadUpdate


class _NoDatabase:
    """Stands in for the DB session: these requests must be rejected before any query."""

    async def execute(self, *args, **kwargs):
        raise AssertionError("request reached the database")


@pytest.fixture
def no_db():
    async def override():
        yield _NoDatabase()

    app.dependency_overrides[get_db] = override
    yield
    app.dependency_overrides.pop(get_db, None)


# --- lead schemas ---------------------------------------------------------------

def test_lead_create_accepts_normal_values():
    lead = LeadCreate(phone_number="+919876543210", full_name="Ravi Kumar", interested_course="B.Tech CSE")
    assert lead.full_name == "Ravi Kumar"


@pytest.mark.parametrize("field, value", [
    ("full_name", "x" * 201),
    ("email", "a" * 250 + "@x.in"),
    ("interested_course", "c" * 201),
    ("notes", "n" * 5001),
    ("source_call_sid", "s" * 129),
    ("extracted_data", {f"k{i}": i for i in range(101)}),
])
def test_lead_create_rejects_oversized_fields(field, value):
    with pytest.raises(ValidationError):
        LeadCreate(phone_number="+919876543210", **{field: value})


@pytest.mark.parametrize("payload", [
    {"phone_number": "123"},
    {"phone_number": "+919876543210", "status": "hacked"},
    {"phone_number": "+919876543210", "lead_score": 1000},
    {"phone_number": "+919876543210", "full_name": {"$ne": None}},
])
def test_lead_create_rejects_wrong_shapes(payload):
    with pytest.raises(ValidationError):
        LeadCreate(**payload)


def test_lead_update_rejects_oversized_notes():
    with pytest.raises(ValidationError):
        LeadUpdate(notes="n" * 5001)


# --- list filters -----------------------------------------------------------------

@pytest.mark.asyncio
async def test_leads_search_query_is_length_limited(client, no_db):
    resp = await client.get(
        f"/api/v1/organizations/{uuid4()}/leads",
        params={"search": "x" * 201},
        headers={"X-Internal-Service-Key": settings.INTERNAL_SERVICE_KEY},
    )
    assert resp.status_code == 422


# --- Exotel status webhook ------------------------------------------------------

@pytest.fixture
def webhook_secret(monkeypatch):
    secret = "test-" + "exotel-webhook-" + "secret-0123"
    monkeypatch.setattr(settings, "EXOTEL_WEBHOOK_SECRET", secret)
    return secret


@pytest.mark.asyncio
async def test_status_webhook_requires_token_when_secret_configured(client, webhook_secret, no_db):
    resp = await client.post(
        f"/api/v1/organizations/{uuid4()}/callbacks/exotel-status-webhook",
        data={"CallSid": "CA123", "Status": "completed"},
    )
    assert resp.status_code == 401
    assert webhook_secret not in resp.text


@pytest.mark.asyncio
async def test_status_webhook_rejects_wrong_token(client, webhook_secret, no_db):
    resp = await client.post(
        f"/api/v1/organizations/{uuid4()}/callbacks/exotel-status-webhook",
        params={"token": "wrong"},
        data={"CallSid": "CA123", "Status": "completed"},
    )
    assert resp.status_code == 401

