"""
Edu-Voice-Ai — Database Integrity & Constraint Test Suite
Validates composite call identity uniqueness, multi-tenant isolation, composite foreign-key
deletion constraints (RESTRICT), and atomic call persistence against PostgreSQL.
"""

import uuid
from datetime import datetime, timezone
import pytest
import pytest_asyncio
from sqlalchemy import select, delete
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession, create_async_engine, async_sessionmaker

from app.db.models.organization import Organization
from app.db.models.agent import Agent
from app.db.models.phone import PhoneNumber
from app.db.models.call import Call, CallTranscript, CallSummary

TEST_PG_URL = "postgresql+asyncpg://postgres@127.0.0.1:5433/postgres"

# Safety assertion: verify local database endpoint only
assert "127.0.0.1:5433" in TEST_PG_URL or "localhost:5433" in TEST_PG_URL, (
    "SECURITY GUARD: Database integrity tests must only execute against local isolated PostgreSQL on port 5433"
)


@pytest_asyncio.fixture
async def db_session():
    """Provides an isolated async database session for PostgreSQL integrity tests."""
    engine = create_async_engine(TEST_PG_URL, echo=False)
    session_factory = async_sessionmaker(bind=engine, class_=AsyncSession, expire_on_commit=False)
    async with session_factory() as session:
        yield session
    await engine.dispose()


@pytest_asyncio.fixture
async def setup_orgs(db_session: AsyncSession):
    """Creates two distinct organizations for multi-tenancy testing."""
    org_a = Organization(
        id=uuid.uuid4(),
        name="Apex Engineering College",
        slug=f"apex-{uuid.uuid4().hex[:8]}",
        institution_type="college",
    )
    org_b = Organization(
        id=uuid.uuid4(),
        name="Zenith Business School",
        slug=f"zenith-{uuid.uuid4().hex[:8]}",
        institution_type="college",
    )
    db_session.add_all([org_a, org_b])
    await db_session.commit()
    return org_a, org_b


@pytest_asyncio.fixture
async def setup_agent_and_phone(db_session: AsyncSession, setup_orgs):
    """Creates an agent and phone number associated with org_a."""
    org_a, _ = setup_orgs
    org_a_id = org_a.id
    agent = Agent(
        id=uuid.uuid4(),
        organization_id=org_a_id,
        name="Admissions Counselor AI",
        agent_type="admission_ai",
        is_active=True,
    )
    phone = PhoneNumber(
        id=uuid.uuid4(),
        organization_id=org_a_id,
        phone_number=f"+9198{uuid.uuid4().int % 100000000:08d}",
        provider="exotel",
        status="active",
    )
    db_session.add_all([agent, phone])
    await db_session.commit()
    return agent, phone


@pytest.mark.asyncio
async def test_call_identity_uniqueness_same_org(db_session: AsyncSession, setup_orgs, setup_agent_and_phone):
    """
    Test Case 1: Call Identity Uniqueness
    Inserting two calls with the same (organization_id, provider_call_id) must raise IntegrityError.
    """
    org_a, _ = setup_orgs
    org_a_id = org_a.id
    agent, phone = setup_agent_and_phone
    provider_sid = f"call_sid_{uuid.uuid4().hex[:12]}"

    call_1 = Call(
        id=uuid.uuid4(),
        organization_id=org_a_id,
        agent_id=agent.id,
        phone_number_id=phone.id,
        provider_call_id=provider_sid,
        caller_number="+919876543210",
        receiver_number=phone.phone_number,
        direction="inbound",
        status="in_progress",
        started_at=datetime.now(timezone.utc),
    )
    db_session.add(call_1)
    await db_session.commit()

    # Attempt to insert second call with identical (organization_id, provider_call_id)
    call_2 = Call(
        id=uuid.uuid4(),
        organization_id=org_a_id,
        agent_id=agent.id,
        phone_number_id=phone.id,
        provider_call_id=provider_sid,
        caller_number="+919876543210",
        receiver_number=phone.phone_number,
        direction="inbound",
        status="initiated",
        started_at=datetime.now(timezone.utc),
    )
    db_session.add(call_2)

    with pytest.raises(IntegrityError) as exc_info:
        await db_session.commit()

    await db_session.rollback()
    assert "uq_calls_org_provider_call_id" in str(exc_info.value) or "unique constraint" in str(exc_info.value).lower()


@pytest.mark.asyncio
async def test_multi_tenant_isolation_same_provider_call_id(db_session: AsyncSession, setup_orgs):
    """
    Test Case 2: Multi-Tenant Isolation
    Inserting two calls with DIFFERENT organization_id and the SAME provider_call_id must succeed.
    """
    org_a, org_b = setup_orgs
    org_a_id = org_a.id
    org_b_id = org_b.id
    shared_provider_sid = f"shared_sid_{uuid.uuid4().hex[:12]}"

    call_org_a = Call(
        id=uuid.uuid4(),
        organization_id=org_a_id,
        provider_call_id=shared_provider_sid,
        caller_number="+919876543210",
        receiver_number="+918040001111",
        direction="inbound",
        status="in_progress",
    )
    call_org_b = Call(
        id=uuid.uuid4(),
        organization_id=org_b_id,
        provider_call_id=shared_provider_sid,
        caller_number="+919876543210",
        receiver_number="+918040002222",
        direction="inbound",
        status="in_progress",
    )

    db_session.add_all([call_org_a, call_org_b])
    await db_session.commit()

    # Verify both exist independently
    stmt = select(Call).where(Call.provider_call_id == shared_provider_sid)
    result = await db_session.execute(stmt)
    calls = result.scalars().all()
    assert len(calls) == 2
    assert {c.organization_id for c in calls} == {org_a_id, org_b_id}


@pytest.mark.asyncio
async def test_null_provider_call_id_multiple_calls_allowed(db_session: AsyncSession, setup_orgs):
    """
    Test Case 3: NULL provider_call_id Values
    Multiple calls with NULL provider_call_id for the same organization must succeed without conflict.
    """
    org_a, _ = setup_orgs
    org_a_id = org_a.id

    call_null_1 = Call(
        id=uuid.uuid4(),
        organization_id=org_a_id,
        provider_call_id=None,
        caller_number="+919111111111",
        receiver_number="+918040001111",
        direction="inbound",
        status="initiated",
    )
    call_null_2 = Call(
        id=uuid.uuid4(),
        organization_id=org_a_id,
        provider_call_id=None,
        caller_number="+919222222222",
        receiver_number="+918040001111",
        direction="inbound",
        status="initiated",
    )

    db_session.add_all([call_null_1, call_null_2])
    await db_session.commit()

    stmt = select(Call).where(Call.organization_id == org_a.id, Call.provider_call_id.is_(None))
    result = await db_session.execute(stmt)
    null_calls = result.scalars().all()
    assert len(null_calls) >= 2


@pytest.mark.asyncio
async def test_composite_foreign_key_restrict_behavior(db_session: AsyncSession, setup_orgs):
    """
    Test Case 4: Composite Foreign Key Deletion Behavior (RESTRICT)
    Deleting an agent or phone number with associated calls must fail cleanly with IntegrityError
    under ON DELETE RESTRICT, preserving institutional call records and audit trails.
    """
    org_a, _ = setup_orgs
    org_a_id = org_a.id

    # Create dedicated agent and phone for this test
    agent = Agent(
        id=uuid.uuid4(),
        organization_id=org_a_id,
        name="Counselor To Delete",
        agent_type="admission_ai",
        is_active=True,
    )
    phone = PhoneNumber(
        id=uuid.uuid4(),
        organization_id=org_a_id,
        phone_number=f"+9199{uuid.uuid4().int % 100000000:08d}",
        provider="exotel",
        status="active",
    )
    db_session.add_all([agent, phone])
    await db_session.commit()

    agent_id = agent.id
    phone_id = phone.id

    # Create call referencing agent and phone
    call = Call(
        id=uuid.uuid4(),
        organization_id=org_a_id,
        agent_id=agent_id,
        phone_number_id=phone_id,
        provider_call_id=f"fk_test_sid_{uuid.uuid4().hex[:8]}",
        caller_number="+919876543210",
        receiver_number=phone.phone_number,
        direction="inbound",
        status="completed",
    )
    db_session.add(call)
    await db_session.commit()

    # Attempt to delete agent that has call history: must be RESTRICTED
    agent_to_delete = await db_session.get(Agent, agent_id)
    await db_session.delete(agent_to_delete)
    with pytest.raises(IntegrityError) as exc_info:
        await db_session.commit()
    await db_session.rollback()
    assert "fk_calls_agent_org" in str(exc_info.value) or "foreign key constraint" in str(exc_info.value).lower()

    # Attempt to delete phone number that has call history: must be RESTRICTED
    phone_in_db = await db_session.get(PhoneNumber, phone_id)
    await db_session.delete(phone_in_db)
    with pytest.raises(IntegrityError) as exc_info:
        await db_session.commit()
    await db_session.rollback()
    assert "fk_calls_phone_org" in str(exc_info.value) or "foreign key constraint" in str(exc_info.value).lower()

    # An agent WITHOUT calls can be deleted cleanly
    orphan_agent_id = uuid.uuid4()
    orphan_agent = Agent(
        id=orphan_agent_id,
        organization_id=org_a_id,
        name="Empty Counselor",
        agent_type="admission_ai",
    )
    db_session.add(orphan_agent)
    await db_session.commit()

    orphan_to_delete = await db_session.get(Agent, orphan_agent_id)
    await db_session.delete(orphan_to_delete)
    await db_session.commit()

    deleted_check = await db_session.get(Agent, orphan_agent_id)
    assert deleted_check is None


@pytest.mark.asyncio
async def test_atomic_call_lifecycle_persistence(db_session: AsyncSession, setup_orgs, setup_agent_and_phone):
    """
    Test Case 5: Atomic Call Persistence
    Tests call start -> call end lifecycle with atomic updates and zero orphan records.
    """
    org_a, _ = setup_orgs
    org_a_id = org_a.id
    agent, phone = setup_agent_and_phone
    provider_sid = f"lifecycle_sid_{uuid.uuid4().hex[:12]}"

    # Phase 1: Call Start (initiated / in_progress)
    call_id = uuid.uuid4()
    started_at = datetime.now(timezone.utc)
    new_call = Call(
        id=call_id,
        organization_id=org_a_id,
        agent_id=agent.id,
        phone_number_id=phone.id,
        provider_call_id=provider_sid,
        caller_number="+919888877777",
        receiver_number=phone.phone_number,
        direction="inbound",
        status="in_progress",
        started_at=started_at,
    )
    db_session.add(new_call)
    await db_session.commit()

    # Verify initial state
    call_in_db = await db_session.get(Call, call_id)
    assert call_in_db is not None
    assert call_in_db.status == "in_progress"

    # Phase 2: Call End (Atomic Update with transcripts and summary)
    ended_at = datetime.now(timezone.utc)
    call_in_db.status = "completed"
    call_in_db.ended_at = ended_at
    call_in_db.duration_seconds = 45

    t1 = CallTranscript(
        id=uuid.uuid4(),
        call_id=call_id,
        organization_id=org_a_id,
        speaker="agent",
        message="Hello! Welcome to Apex Admissions. How can I assist?",
        turn_index=0,
    )
    t2 = CallTranscript(
        id=uuid.uuid4(),
        call_id=call_id,
        organization_id=org_a_id,
        speaker="caller",
        message="Hi, I would like to enquire about B.Tech Computer Science admissions.",
        turn_index=1,
    )
    summary = CallSummary(
        id=uuid.uuid4(),
        call_id=call_id,
        organization_id=org_a_id,
        summary="Caller enquired about B.Tech CS admission criteria.",
        sentiment="positive",
        intent="admission_enquiry",
        key_topics=["btech", "cs", "admissions"],
        action_items=["send_brochure"],
        caller_satisfaction_score=5,
    )

    db_session.add_all([t1, t2, summary])
    await db_session.commit()

    # Verify everything persisted atomically
    stmt = select(Call).where(Call.id == call_id)
    res = await db_session.execute(stmt)
    final_call = res.scalar_one()

    assert final_call.status == "completed"
    assert final_call.duration_seconds == 45

    # Check child transcripts
    t_stmt = select(CallTranscript).where(CallTranscript.call_id == call_id).order_by(CallTranscript.turn_index)
    t_res = await db_session.execute(t_stmt)
    transcripts = t_res.scalars().all()
    assert len(transcripts) == 2
    assert transcripts[0].speaker == "agent"
    assert transcripts[1].speaker == "caller"

    # Check child summary
    s_stmt = select(CallSummary).where(CallSummary.call_id == call_id)
    s_res = await db_session.execute(s_stmt)
    call_summary = s_res.scalar_one()
    assert call_summary.sentiment == "positive"
    assert "btech" in call_summary.key_topics


@pytest.mark.asyncio
async def test_post_call_duplicate_ingestion_idempotency(db_session: AsyncSession, setup_orgs, setup_agent_and_phone):
    """
    Test Case 6: Post-Call Duplicate Ingestion Idempotency
    Verifies that re-submitting post-call data for the same provider_call_id updates the
    existing record without creating duplicate rows.
    """
    org_a, _ = setup_orgs
    org_a_id = org_a.id
    agent, phone = setup_agent_and_phone
    provider_sid = f"idempotent_sid_{uuid.uuid4().hex[:12]}"

    # Initial ingestion
    call = Call(
        id=uuid.uuid4(),
        organization_id=org_a_id,
        agent_id=agent.id,
        phone_number_id=phone.id,
        provider_call_id=provider_sid,
        caller_number="+919555544444",
        receiver_number=phone.phone_number,
        direction="inbound",
        status="completed",
        duration_seconds=30,
    )
    db_session.add(call)
    await db_session.commit()

    # Simulated duplicate delivery: lookup existing by (organization_id, provider_call_id)
    lookup_stmt = select(Call).where(
        Call.organization_id == org_a.id,
        Call.provider_call_id == provider_sid,
    )
    result = await db_session.execute(lookup_stmt)
    existing_call = result.scalar_one_or_none()

    assert existing_call is not None, "Existing call must be found"
    # Idempotent update: update fields instead of inserting duplicate row
    existing_call.duration_seconds = 35
    existing_call.status = "completed"
    await db_session.commit()

    # Assert exactly 1 row exists with this provider_call_id
    count_stmt = select(Call).where(
        Call.organization_id == org_a.id,
        Call.provider_call_id == provider_sid,
    )
    count_res = await db_session.execute(count_stmt)
    all_matching = count_res.scalars().all()
    assert len(all_matching) == 1
    assert all_matching[0].duration_seconds == 35


@pytest.mark.asyncio
async def test_transaction_rollback_prevents_partial_state(db_session: AsyncSession, setup_orgs):
    """
    Test Case 7: Transaction Rollback
    Verifies that a failure during post-call persistence rolls back completely without partial state.
    """
    org_a, _ = setup_orgs
    org_a_id = org_a.id
    provider_sid = f"rollback_sid_{uuid.uuid4().hex[:12]}"

    call_id = uuid.uuid4()
    call = Call(
        id=call_id,
        organization_id=org_a_id,
        provider_call_id=provider_sid,
        caller_number="+919333322222",
        receiver_number="+918040001111",
        direction="inbound",
        status="in_progress",
    )
    db_session.add(call)
    await db_session.commit()

    # Attempt an atomic update + child insert with a deliberate integrity violation
    # (duplicate turn_index violates uq_call_transcript_turn)
    try:
        call_to_update = await db_session.get(Call, call_id)
        call_to_update.status = "completed"
        t1 = CallTranscript(
            id=uuid.uuid4(),
            call_id=call_id,
            organization_id=org_a_id,
            speaker="agent",
            message="Turn 0 message",
            turn_index=0,
        )
        t2_dup = CallTranscript(
            id=uuid.uuid4(),
            call_id=call_id,
            organization_id=org_a_id,
            speaker="caller",
            message="Conflicting turn 0 message",
            turn_index=0,  # Duplicate turn_index causes IntegrityError
        )
        db_session.add_all([t1, t2_dup])
        await db_session.commit()
    except IntegrityError:
        await db_session.rollback()

    # Verify rollback: status should remain 'in_progress' and NO transcripts exist
    status_stmt = select(Call.status).where(Call.id == call_id)
    status_res = await db_session.execute(status_stmt)
    assert status_res.scalar_one() == "in_progress"

    t_stmt = select(CallTranscript).where(CallTranscript.call_id == call_id)
    t_res = await db_session.execute(t_stmt)
    assert len(t_res.scalars().all()) == 0
