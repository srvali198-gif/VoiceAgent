"""Numbers (DID) directory: plan shown per number follows resolve-did's order (14 Dec 2026)."""

from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch
from uuid import uuid4

import pytest

from app.api.v1 import did_directory as dd
from app.core.exceptions import ConflictException, ForbiddenException, ValidationException
from app.db.models.agent import Agent, AgentConfig
from app.db.models.credits import CreditWallet
from app.db.models.knowledge import KnowledgeDocument
from app.db.models.organization import Organization, OrganizationMember
from app.db.models.phone import PhoneAssignment, PhoneNumber


def test_resolve_plan_order():
    assert dd.resolve_plan({"plan": "Premium"}, "standard") == {"plan": "premium", "plan_source": "agent"}
    assert dd.resolve_plan({}, "premium") == {"plan": "premium", "plan_source": "organization"}
    assert dd.resolve_plan(None, None) == {"plan": "standard", "plan_source": "default"}
    assert dd.resolve_plan({"plan": "gold"}, "silver") == {"plan": "standard", "plan_source": "default"}


def test_voice_labels():
    assert "Ritu" in dd.voice_label("standard")
    assert "ElevenLabs" in dd.voice_label("premium") and "Telugu" in dd.voice_label("premium")


def test_normalize_did():
    assert dd.normalize_did(" 040-4590 0075 ") == "04045900075"
    assert dd.normalize_did("+914045903057") == "+914045903057"
    with pytest.raises(ValidationException):
        dd.normalize_did("abc")


class FakeDB:
    """Answers select(<Model>) with the rows given for that model."""

    def __init__(self, rows):
        self.rows = rows
        self.added = []
        self.commit = AsyncMock()
        self.flush = AsyncMock()

    def add(self, obj):
        if getattr(obj, "id", None) is None:
            obj.id = uuid4()
        self.added.append(obj)

    async def execute(self, stmt):
        desc = stmt.column_descriptions[0]
        model = desc.get("entity")
        rows = list(self.rows.get(model, []))
        if desc.get("name") == "id" and model is KnowledgeDocument:
            rows = [r.id for r in rows]
        if desc.get("name") == "phone_number" and model is PhoneNumber:
            rows = [r.phone_number for r in rows]
        res = MagicMock()
        res.scalars.return_value.all.return_value = rows
        res.scalars.return_value.first.return_value = rows[0] if rows else None
        res.scalar_one_or_none.return_value = rows[0] if rows else None
        return res


def _world():
    user = SimpleNamespace(id=str(uuid4()))
    tp, sh = uuid4(), uuid4()
    orgs = [SimpleNamespace(id=tp, name="TechPark", is_active=True), SimpleNamespace(id=sh, name="Sunrise Hospital", is_active=True)]
    members = [SimpleNamespace(organization_id=tp, role="owner"), SimpleNamespace(organization_id=sh, role="owner")]
    ria = SimpleNamespace(id=uuid4(), organization_id=tp, name="Ria - TechPark", is_active=True)
    sana = SimpleNamespace(id=uuid4(), organization_id=sh, name="Sana - Sunrise Hospital", is_active=True)
    cfgs = [SimpleNamespace(agent_id=ria.id, organization_id=tp, custom_settings={}),
            SimpleNamespace(agent_id=sana.id, organization_id=sh, custom_settings={"plan": "premium"})]
    p1 = SimpleNamespace(id=uuid4(), organization_id=tp, phone_number="04045900075", status="active")
    p2 = SimpleNamespace(id=uuid4(), organization_id=sh, phone_number="04045903057", status="active")
    asg = [SimpleNamespace(phone_number_id=p1.id, agent_id=ria.id, is_active=True, organization_id=tp),
           SimpleNamespace(phone_number_id=p2.id, agent_id=sana.id, is_active=True, organization_id=sh)]
    wallets = [SimpleNamespace(organization_id=tp, plan="standard"), SimpleNamespace(organization_id=sh, plan="premium")]
    rows = {
        OrganizationMember: members, Organization: orgs, CreditWallet: wallets, Agent: [ria, sana],
        AgentConfig: cfgs, KnowledgeDocument: [], PhoneNumber: [p1, p2], PhoneAssignment: asg,
    }
    return user, rows, (tp, sh, ria, sana, p1, p2)


@pytest.mark.asyncio
async def test_directory_maps_each_did_to_org_plan_agent_voice():
    user, rows, (tp, sh, ria, sana, p1, p2) = _world()
    db = FakeDB(rows)
    with patch.object(dd, "set_db_tenant_context", AsyncMock()):
        resp = await dd.get_did_directory(current_user=user, db=db)
    by_num = {r.number: r for r in resp.data.numbers}
    assert by_num["04045900075"].organization_name == "TechPark"
    assert by_num["04045900075"].plan == "standard" and by_num["04045900075"].plan_source == "organization"
    assert by_num["04045900075"].agent_name == "Ria - TechPark"
    assert "Ritu" in by_num["04045900075"].voice
    assert by_num["04045903057"].organization_name == "Sunrise Hospital"
    assert by_num["04045903057"].plan == "premium" and by_num["04045903057"].plan_source == "agent"
    assert "ElevenLabs" in by_num["04045903057"].voice
    assert [o.name for o in resp.data.organizations] == ["TechPark", "Sunrise Hospital"]


@pytest.mark.asyncio
async def test_upsert_rejects_non_admin_and_bad_plan():
    user, rows, (tp, sh, ria, sana, p1, p2) = _world()
    rows[OrganizationMember] = [SimpleNamespace(organization_id=tp, role="viewer")]
    db = FakeDB(rows)
    with patch.object(dd, "set_db_tenant_context", AsyncMock()):
        with pytest.raises(ValidationException):
            await dd.upsert_did(dd.DIDUpsert(number="04045900075", organization_id=tp, plan="gold", agent_id=ria.id), user, db)
        with pytest.raises(ForbiddenException):
            await dd.upsert_did(dd.DIDUpsert(number="04045900075", organization_id=tp, plan="standard", agent_id=ria.id), user, db)


@pytest.mark.asyncio
async def test_upsert_new_number_conflict():
    user, rows, (tp, sh, ria, sana, p1, p2) = _world()
    db = FakeDB(rows)
    with patch.object(dd, "set_db_tenant_context", AsyncMock()), patch.object(dd, "is_platform_admin", return_value=True):
        with pytest.raises(ConflictException):
            await dd.upsert_did(dd.DIDUpsert(number="04045900075", organization_id=tp, plan="standard", agent_id=ria.id), user, db)


@pytest.mark.asyncio
async def test_upsert_edit_pins_plan_on_agent():
    user, rows, (tp, sh, ria, sana, p1, p2) = _world()
    rows[PhoneNumber] = [p1]
    rows[AgentConfig] = [rows[AgentConfig][0]]
    rows[Agent] = [ria]
    rows[PhoneAssignment] = [rows[PhoneAssignment][0]]
    db = FakeDB(rows)
    with patch.object(dd, "set_db_tenant_context", AsyncMock()), patch.object(dd, "flag_modified", MagicMock()):
        await dd.upsert_did(dd.DIDUpsert(phone_id=p1.id, number="04045900075", organization_id=tp, plan="standard", agent_id=ria.id), user, db)
    assert rows[AgentConfig][0].custom_settings["plan"] == "standard"
    db.commit.assert_awaited()


@pytest.mark.asyncio
async def test_upsert_cannot_move_number_between_orgs():
    user, rows, (tp, sh, ria, sana, p1, p2) = _world()
    rows[PhoneNumber] = [p1]
    rows[Agent] = [sana]
    rows[AgentConfig] = [rows[AgentConfig][1]]
    db = FakeDB(rows)
    with patch.object(dd, "set_db_tenant_context", AsyncMock()):
        with pytest.raises(ValidationException):
            await dd.upsert_did(dd.DIDUpsert(phone_id=p1.id, number="04045900075", organization_id=sh, plan="premium", agent_id=sana.id), user, db)


@pytest.mark.asyncio
async def test_customer_cannot_type_a_new_number():
    """Only platform admins may add an arbitrary number; customers pick from the Callwise pool."""
    user, rows, (tp, sh, ria, sana, p1, p2) = _world()
    rows[PhoneNumber] = []
    db = FakeDB(rows)
    with patch.object(dd, "set_db_tenant_context", AsyncMock()), patch.object(dd, "is_platform_admin", return_value=False):
        with pytest.raises(ForbiddenException):
            await dd.upsert_did(dd.DIDUpsert(number="04045909999", organization_id=tp, plan="standard", agent_id=ria.id), user, db)
    assert db.added == []


def test_pool_parsing_and_keys(monkeypatch):
    monkeypatch.setenv("DID_POOL", " 04045900001:standard, +914045900002:Premium, bad:standard, 04045900003:gold, 04045900004 ")
    pool = dd.pool_numbers()
    assert pool == {
        "4045900001": {"number": "04045900001", "plan": "standard"},
        "4045900002": {"number": "+914045900002", "plan": "premium"},
        "4045900004": {"number": "04045900004", "plan": "standard"},
    }
    assert dd.did_key("+914045901932") == dd.did_key("04045901932") == "4045901932"


@pytest.mark.asyncio
async def test_available_hides_numbers_already_used(monkeypatch):
    monkeypatch.setenv("DID_POOL", "04045900075:standard,04045900001:premium")
    user, rows, _ = _world()
    rows[PhoneNumber] = [SimpleNamespace(phone_number="+914045900075")]
    out = await dd._available(FakeDB(rows))
    assert [(a.number, a.plan) for a in out] == [("04045900001", "premium")]


@pytest.mark.asyncio
async def test_claim_rules(monkeypatch):
    monkeypatch.setenv("DID_POOL", "04045900001:premium,04045900075:standard")
    user, rows, (tp, sh, ria, sana, p1, p2) = _world()
    rows[Agent] = [ria]
    rows[AgentConfig] = [SimpleNamespace(agent_id=ria.id, organization_id=tp, custom_settings={"knowledge_document_ids": ["d1"]})]
    with patch.object(dd, "set_db_tenant_context", AsyncMock()), patch.object(dd, "flag_modified", MagicMock()):
        # not in the pool (e.g. someone else's live number)
        with pytest.raises(ValidationException):
            await dd.claim_did(dd.DIDClaim(organization_id=tp, number="04045901932", agent_id=ria.id), user, FakeDB({**rows, PhoneNumber: []}))
        # in the pool but already used by a workspace
        with pytest.raises(ConflictException):
            await dd.claim_did(dd.DIDClaim(organization_id=tp, number="04045900075", agent_id=ria.id), user, FakeDB({**rows, PhoneNumber: [p1]}))
        # free pool number: created for this org, plan from the pool, documents kept
        db = FakeDB({**rows, PhoneNumber: []})
        await dd.claim_did(dd.DIDClaim(organization_id=tp, number="040 4590 0001", agent_id=ria.id), user, db)
    phone = next(o for o in db.added if isinstance(o, PhoneNumber))
    assert phone.phone_number == "04045900001" and phone.organization_id == tp
    asg = next(o for o in db.added if isinstance(o, PhoneAssignment))
    assert asg.agent_id == ria.id and asg.is_active
    assert rows[AgentConfig][0].custom_settings == {"knowledge_document_ids": ["d1"], "plan": "premium"}
    db.commit.assert_awaited()


@pytest.mark.asyncio
async def test_claim_needs_owner_or_admin(monkeypatch):
    monkeypatch.setenv("DID_POOL", "04045900001:standard")
    user, rows, (tp, sh, ria, sana, p1, p2) = _world()
    rows[OrganizationMember] = [SimpleNamespace(organization_id=tp, role="viewer")]
    with patch.object(dd, "set_db_tenant_context", AsyncMock()):
        with pytest.raises(ForbiddenException):
            await dd.claim_did(dd.DIDClaim(organization_id=tp, number="04045900001", agent_id=ria.id), user, FakeDB(rows))
