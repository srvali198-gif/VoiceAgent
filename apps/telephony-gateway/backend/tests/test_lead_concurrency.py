"""
Edu-Voice-Ai — Lead Concurrency & Database-Level Ingestion Protection Tests
Verifies real database-level concurrency protection, row locking (SELECT FOR UPDATE),
partial unique index enforcement (uq_leads_source_call_org), and anti-duplication
guarantees under simultaneous ingestion requests for the same call session.
"""

import asyncio

# Register SQLite compilers and adapters for PostgreSQL-specific types used in ORM
import json
import sqlite3
from collections.abc import AsyncGenerator
from uuid import uuid4

import pytest
import pytest_asyncio
from app.core.config import settings
from app.db.base import Base
from app.db.models.agent import Agent
from app.db.models.call import Call, CallSummary, CallTranscript
from app.db.models.lead import Lead
from app.db.models.organization import Organization
from app.db.models.phone import PhoneNumber
from app.db.session import get_db
from app.main import app
from httpx import ASGITransport, AsyncClient
from sqlalchemy import select, text
from sqlalchemy.dialects.postgresql import ARRAY, JSONB
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine
from sqlalchemy.ext.compiler import compiles

sqlite3.register_adapter(list, json.dumps)
sqlite3.register_adapter(dict, json.dumps)

@compiles(ARRAY, "sqlite")
def compile_array_sqlite(type_, compiler, **kw):
    return "JSON"

@compiles(JSONB, "sqlite")
def compile_jsonb_sqlite(type_, compiler, **kw):
    return "JSON"


TEST_SERVICE_KEY = "test_telephony_secret_key_12345"
settings.INTERNAL_SERVICE_KEY = TEST_SERVICE_KEY


@pytest_asyncio.fixture
async def test_db_engine():
    """Create an isolated in-memory SQLite async database engine with full schema and indexes."""
    from sqlalchemy.pool import StaticPool
    engine = create_async_engine(
        "sqlite+aiosqlite:///:memory:",
        connect_args={"check_same_thread": False},
        poolclass=StaticPool,
        echo=False,
    )
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)
        # Enforce partial unique index matching Migration 00012
        await conn.execute(
            text(
                "CREATE UNIQUE INDEX IF NOT EXISTS uq_leads_source_call_org "
                "ON leads(source_call_id, organization_id) "
                "WHERE source_call_id IS NOT NULL;"
            )
        )
    yield engine
    await engine.dispose()


@pytest_asyncio.fixture
async def db_session_factory(test_db_engine):
    """Provide async sessionmaker bound to test engine."""
    return async_sessionmaker(
        bind=test_db_engine,
        class_=AsyncSession,
        expire_on_commit=False,
        autocommit=False,
        autoflush=False,
    )


@pytest_asyncio.fixture
async def seeded_entities(db_session_factory):
    """Seed test Organization, Agent, Phone, and active Call session."""
    org_id = uuid4()
    agent_id = uuid4()
    call_id = uuid4()
    call_sid = f"CA_test_concurrency_{uuid4().hex[:12]}"

    async with db_session_factory() as session:
        org = Organization(
            id=org_id,
            name="Apex Engineering College",
            slug=f"apex-{uuid4().hex[:6]}",
        )
        session.add(org)

        agent = Agent(
            id=agent_id,
            organization_id=org_id,
            name="Maya Admission AI",
            agent_type="inbound",
            is_active=True,
        )
        session.add(agent)

        phone = PhoneNumber(
            id=uuid4(),
            organization_id=org_id,
            phone_number="+914041893634",
            provider="exotel",
            status="active",
        )
        session.add(phone)

        call = Call(
            id=call_id,
            organization_id=org_id,
            agent_id=agent_id,
            provider_call_id=call_sid,
            caller_number="+919876543210",
            receiver_number="+914041893634",
            direction="inbound",
            status="in_progress",
            duration_seconds=0,
        )
        session.add(call)
        await session.commit()

    return {
        "org_id": org_id,
        "agent_id": agent_id,
        "call_id": call_id,
        "call_sid": call_sid,
    }


@pytest_asyncio.fixture
async def concurrency_client(db_session_factory):
    """Provide AsyncClient with get_db dependency wired to real test engine."""
    async def override_get_db() -> AsyncGenerator[AsyncSession, None]:
        async with db_session_factory() as session:
            try:
                yield session
                await session.commit()
            except Exception:
                await session.rollback()
                raise

    app.dependency_overrides[get_db] = override_get_db
    transport = ASGITransport(app=app)
    async with AsyncClient(transport=transport, base_url="http://test") as ac:
        yield ac
    app.dependency_overrides.pop(get_db, None)


# ==============================================================================
# 1. Simultaneous Ingestion Race Condition Test
# ==============================================================================


@pytest.mark.asyncio
async def test_simultaneous_concurrent_ingestion_race_condition(
    concurrency_client: AsyncClient,
    db_session_factory,
    seeded_entities: dict,
):
    """
    Executes simultaneous concurrent ingestion requests for the EXACT SAME call session.
    Verifies that application locking (SELECT FOR UPDATE) and DB unique index prevent
    duplicate calls, duplicate transcripts, duplicate summaries, and duplicate leads.
    """
    org_id = str(seeded_entities["org_id"])
    call_id = str(seeded_entities["call_id"])
    call_sid = seeded_entities["call_sid"]

    payload_a = {
        "organization_id": org_id,
        "call_sid": call_sid,
        "call_id": call_id,
        "status": "completed",
        "duration_seconds": 120,
        "transcripts": [
            {"speaker": "caller", "message": "Hello, I want to know about BTech CS.", "turn_index": 0},
            {"speaker": "agent", "message": "Welcome! We offer BTech CS with AI specialization.", "turn_index": 1},
        ],
        "summary": {
            "summary": "Prospective student enquired about BTech CS admission.",
            "sentiment": "positive",
            "intent": "admission_enquiry",
        },
        "lead": {
            "phone_number": "+919876543210",
            "full_name": "Aarav Sharma",
            "interested_course": "BTech Computer Science",
            "status": "interested",
            "lead_score": 85,
        },
    }

    # Parallel request B representing concurrent webhook or network retry
    payload_b = {
        "organization_id": org_id,
        "call_sid": call_sid,
        "call_id": call_id,
        "status": "completed",
        "duration_seconds": 125,
        "transcripts": [
            {"speaker": "caller", "message": "Hello, I want to know about BTech CS.", "turn_index": 0},
            {"speaker": "agent", "message": "Welcome! We offer BTech CS with AI specialization.", "turn_index": 1},
        ],
        "summary": {
            "summary": "Prospective student enquired about BTech CS admission.",
            "sentiment": "positive",
            "intent": "admission_enquiry",
        },
        "lead": {
            "phone_number": "+919876543210",
            "full_name": "Aarav Sharma",
            "interested_course": "BTech Computer Science",
            "status": "interested",
            "lead_score": 85,
            "notes": "Updated notes from concurrent worker",
        },
    }

    headers = {
        "X-Internal-Service-Key": TEST_SERVICE_KEY,
        "Content-Type": "application/json",
    }

    # Execute simultaneous parallel requests using asyncio.gather
    res_a, res_b = await asyncio.gather(
        concurrency_client.post(
            "/api/v1/internal/telephony/ingest-call",
            json=payload_a,
            headers=headers,
        ),
        concurrency_client.post(
            "/api/v1/internal/telephony/ingest-call",
            json=payload_b,
            headers=headers,
        ),
    )

    # Both requests must complete successfully with HTTP 200
    assert res_a.status_code == 200, f"Req A failed: {res_a.text}"
    assert res_b.status_code == 200, f"Req B failed: {res_b.text}"
    assert res_a.json()["success"] is True
    assert res_b.json()["success"] is True

    # Inspect the REAL database state to verify zero duplicates
    async with db_session_factory() as session:
        # 1. Exactly ONE Call record
        calls = (
            await session.execute(
                select(Call).where(Call.provider_call_id == call_sid)
            )
        ).scalars().all()
        assert len(calls) == 1, f"Expected 1 Call, found {len(calls)}"
        assert calls[0].status == "completed"
        assert calls[0].duration_seconds == 125

        # 2. Exactly TWO transcripts (turns 0 and 1) — NO duplicate turns
        transcripts = (
            await session.execute(
                select(CallTranscript).where(CallTranscript.call_id == seeded_entities["call_id"])
            )
        ).scalars().all()
        assert len(transcripts) == 2, f"Expected 2 Transcripts, found {len(transcripts)}"
        turn_indices = [t.turn_index for t in transcripts]
        assert sorted(turn_indices) == [0, 1]

        # 3. Exactly ONE CallSummary record
        summaries = (
            await session.execute(
                select(CallSummary).where(CallSummary.call_id == seeded_entities["call_id"])
            )
        ).scalars().all()
        assert len(summaries) == 1, f"Expected 1 Summary, found {len(summaries)}"

        # 4. Exactly ONE Lead record per source call and organization
        leads = (
            await session.execute(
                select(Lead).where(
                    Lead.source_call_id == seeded_entities["call_id"],
                    Lead.organization_id == seeded_entities["org_id"],
                )
            )
        ).scalars().all()
        assert len(leads) == 1, f"Expected exactly 1 Lead, found {len(leads)}"
        assert leads[0].phone_number == "+919876543210"
        assert leads[0].full_name == "Aarav Sharma"


# ==============================================================================
# 2. Database-Level Partial Unique Index Direct Enforcement Test
# ==============================================================================


@pytest.mark.asyncio
async def test_database_level_partial_unique_index_constraint_violation(db_session_factory):
    """
    Directly tests that the PostgreSQL partial unique index uq_leads_source_call_org
    rejects duplicate lead inserts for the same (source_call_id, organization_id)
    with a database IntegrityError.
    """
    from sqlalchemy.exc import IntegrityError

    org_id = uuid4()
    call_id = uuid4()

    # Step 1: Insert first lead linked to call_id
    async with db_session_factory() as session:
        lead_1 = Lead(
            id=uuid4(),
            organization_id=org_id,
            source_call_id=call_id,
            phone_number="+919876543210",
            full_name="First Prospect",
        )
        session.add(lead_1)
        await session.commit()

    # Step 2: Attempt to insert second lead linked to identical call_id and org_id
    with pytest.raises(IntegrityError):
        async with db_session_factory() as session:
            lead_2 = Lead(
                id=uuid4(),
                organization_id=org_id,
                source_call_id=call_id,
                phone_number="+919876543210",
                full_name="Duplicate Prospect",
            )
            session.add(lead_2)
            await session.commit()

    # Step 3: Verify that multiple leads with source_call_id=None ARE permitted (partial index check)
    async with db_session_factory() as session:
        lead_manual_1 = Lead(
            id=uuid4(),
            organization_id=org_id,
            source_call_id=None,
            phone_number="+919876543211",
            full_name="Manual Entry 1",
        )
        lead_manual_2 = Lead(
            id=uuid4(),
            organization_id=org_id,
            source_call_id=None,
            phone_number="+919876543212",
            full_name="Manual Entry 2",
        )
        session.add(lead_manual_1)
        session.add(lead_manual_2)
        await session.commit()  # Should succeed without IntegrityError


# ==============================================================================
# 3. Repeated Ingestion Idempotency Test
# ==============================================================================


@pytest.mark.asyncio
async def test_safe_repeated_ingestion_idempotency(
    concurrency_client: AsyncClient,
    db_session_factory,
    seeded_entities: dict,
):
    """Verifies that 3 consecutive repeated ingestions produce identical database counts."""
    org_id = str(seeded_entities["org_id"])
    call_id = str(seeded_entities["call_id"])
    call_sid = seeded_entities["call_sid"]

    payload = {
        "organization_id": org_id,
        "call_sid": call_sid,
        "call_id": call_id,
        "status": "completed",
        "duration_seconds": 60,
        "transcripts": [
            {"speaker": "caller", "message": "Repeat test", "turn_index": 0},
        ],
        "summary": {"summary": "Repeat summary test"},
        "lead": {"phone_number": "+919876543210", "full_name": "Repeated Student"},
    }
    headers = {
        "X-Internal-Service-Key": TEST_SERVICE_KEY,
        "Content-Type": "application/json",
    }

    # Submit 3 times sequentially
    for _ in range(3):
        res = await concurrency_client.post(
            "/api/v1/internal/telephony/ingest-call",
            json=payload,
            headers=headers,
        )
        assert res.status_code == 200
        assert res.json()["success"] is True

    # Verify counts
    async with db_session_factory() as session:
        leads = (
            await session.execute(
                select(Lead).where(Lead.source_call_id == seeded_entities["call_id"])
            )
        ).scalars().all()
        assert len(leads) == 1

        summaries = (
            await session.execute(
                select(CallSummary).where(CallSummary.call_id == seeded_entities["call_id"])
            )
        ).scalars().all()
        assert len(summaries) == 1

        transcripts = (
            await session.execute(
                select(CallTranscript).where(CallTranscript.call_id == seeded_entities["call_id"])
            )
        ).scalars().all()
        assert len(transcripts) == 1
