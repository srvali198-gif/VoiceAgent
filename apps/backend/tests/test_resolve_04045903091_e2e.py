"""
Callwise V1 — Backend E2E Test for Inbound ExoPhone 04045903091 Resolution
Verifies authoritative resolution against database with canonical tenant mapping.
"""

import os

os.environ["DATABASE_URL"] = "postgresql+asyncpg://postgres:postgres@localhost:5433/postgres"

import pytest
import pytest_asyncio
from sqlalchemy import text
from app.core.config import settings
from app.db import session as db_session
from httpx import AsyncClient
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine
from sqlalchemy.pool import NullPool

# Re-initialize engine with NullPool to prevent event-loop cross-contamination in pytest-asyncio
db_session.engine = create_async_engine(
    "postgresql+asyncpg://postgres:postgres@localhost:5433/postgres",
    poolclass=NullPool,
)
db_session.async_session_factory = async_sessionmaker(
    bind=db_session.engine,
    class_=AsyncSession,
    expire_on_commit=False,
    autocommit=False,
    autoflush=False,
)
db_session._engine_autocommit = db_session.engine.execution_options(isolation_level="AUTOCOMMIT")
db_session._async_session_factory_readonly = async_sessionmaker(
    bind=db_session._engine_autocommit,
    class_=AsyncSession,
    expire_on_commit=False,
    autocommit=False,
    autoflush=False,
)

TEST_SERVICE_KEY = "test_telephony_secret_key_12345"
settings.INTERNAL_SERVICE_KEY = TEST_SERVICE_KEY

TARGET_ORG_ID = "8e316e4c-1c91-41d9-b784-219985273878"
TARGET_AGENT_ID = "f7568a47-56d7-4ba4-86b1-1d4cec9eb80e"
CANONICAL_DID = "+914045903091"
TRUNK_DID = "04045903091"
RAW_10_DID = "4045903091"


TARGET_PHONE_ID = "5a1d0000-0000-4000-8000-000000003091"


@pytest.fixture(autouse=True)
def _service_key_for_this_module(monkeypatch):
    # Other test modules also assign settings.INTERNAL_SERVICE_KEY at import time.
    monkeypatch.setattr(settings, "INTERNAL_SERVICE_KEY", TEST_SERVICE_KEY)


@pytest_asyncio.fixture(autouse=True)
async def _provisioned_did():
    """Provision the ExoPhone, its organization, agent and config in the local test DB.

    The tests used to expect this data to exist already; now each test creates it
    and removes it again, so they run against an empty schema.
    """
    async with db_session.engine.begin() as conn:
        await _remove_seed(conn)
        await conn.execute(
            text(
                "INSERT INTO public.organizations (id, name, slug, institution_type, is_active) "
                "VALUES (:org, 'XYZ College (test)', 'xyz-college-did-test', 'college', true)"
            ),
            {"org": TARGET_ORG_ID},
        )
        await conn.execute(
            text(
                "INSERT INTO public.agents (id, organization_id, name, agent_type, is_active) "
                "VALUES (:agent, :org, 'Maya — Admission Counselor', 'admission_ai', true)"
            ),
            {"agent": TARGET_AGENT_ID, "org": TARGET_ORG_ID},
        )
        await conn.execute(
            text(
                "INSERT INTO public.agent_configs (agent_id, organization_id, voice_id) "
                "VALUES (:agent, :org, 'svc-6a5bea56')"
            ),
            {"agent": TARGET_AGENT_ID, "org": TARGET_ORG_ID},
        )
        await conn.execute(
            text(
                "INSERT INTO public.phone_numbers (id, organization_id, phone_number, provider, status) "
                "VALUES (:phone, :org, :did, 'exotel', 'active')"
            ),
            {"phone": TARGET_PHONE_ID, "org": TARGET_ORG_ID, "did": CANONICAL_DID},
        )
        await conn.execute(
            text(
                "INSERT INTO public.phone_assignments (organization_id, phone_number_id, agent_id, is_active) "
                "VALUES (:org, :phone, :agent, true)"
            ),
            {"org": TARGET_ORG_ID, "phone": TARGET_PHONE_ID, "agent": TARGET_AGENT_ID},
        )
    yield
    async with db_session.engine.begin() as conn:
        await _remove_seed(conn)


async def _remove_seed(conn) -> None:
    # Deleting the organization cascades to its agent, config, number and assignment.
    await conn.execute(text("DELETE FROM public.organizations WHERE id = :org"), {"org": TARGET_ORG_ID})


@pytest.fixture
def telephony_headers() -> dict:
    return {
        "X-Internal-Service-Key": TEST_SERVICE_KEY,
        "Content-Type": "application/json",
    }


@pytest.mark.asyncio
async def test_backend_resolves_04045903091_trunk_format(client: AsyncClient, telephony_headers: dict):
    """Verify POST /api/v1/internal/telephony/resolve-did with 04045903091 returns HTTP 200."""
    response = await client.post(
        "/api/v1/internal/telephony/resolve-did",
        json={"phone_number": TRUNK_DID},
        headers=telephony_headers,
    )
    assert response.status_code == 200
    res_data = response.json()
    assert res_data["success"] is True
    data = res_data["data"]
    assert data["found"] is True
    assert data["phone_number"] == CANONICAL_DID
    assert str(data["organization_id"]) == TARGET_ORG_ID
    assert str(data["agent_id"]) == TARGET_AGENT_ID
    assert data["agent_name"] == "Maya — Admission Counselor"
    assert data["is_active"] is True
    assert data["speech_config"]["voice_id"] == "svc-6a5bea56"


@pytest.mark.asyncio
async def test_backend_resolves_e164_format(client: AsyncClient, telephony_headers: dict):
    """Verify POST /api/v1/internal/telephony/resolve-did with +914045903091 returns HTTP 200."""
    response = await client.post(
        "/api/v1/internal/telephony/resolve-did",
        json={"phone_number": CANONICAL_DID},
        headers=telephony_headers,
    )
    assert response.status_code == 200
    res_data = response.json()
    assert res_data["success"] is True
    data = res_data["data"]
    assert data["found"] is True
    assert data["phone_number"] == CANONICAL_DID
    assert str(data["organization_id"]) == TARGET_ORG_ID
    assert str(data["agent_id"]) == TARGET_AGENT_ID


@pytest.mark.asyncio
async def test_backend_resolves_10digit_format(client: AsyncClient, telephony_headers: dict):
    """Verify POST /api/v1/internal/telephony/resolve-did with 4045903091 returns HTTP 200."""
    response = await client.post(
        "/api/v1/internal/telephony/resolve-did",
        json={"phone_number": RAW_10_DID},
        headers=telephony_headers,
    )
    assert response.status_code == 200
    res_data = response.json()
    assert res_data["success"] is True
    data = res_data["data"]
    assert data["found"] is True
    assert data["phone_number"] == CANONICAL_DID
    assert str(data["organization_id"]) == TARGET_ORG_ID
    assert str(data["agent_id"]) == TARGET_AGENT_ID


@pytest.mark.asyncio
async def test_backend_unregistered_did_returns_404(client: AsyncClient, telephony_headers: dict):
    """Verify unprovisioned DID returns HTTP 404 DID_NOT_FOUND."""
    response = await client.post(
        "/api/v1/internal/telephony/resolve-did",
        json={"phone_number": "+919999000000"},
        headers=telephony_headers,
    )
    assert response.status_code == 404
    data = response.json()
    assert data["success"] is False
    assert data["error"]["code"] == "DID_NOT_FOUND"
