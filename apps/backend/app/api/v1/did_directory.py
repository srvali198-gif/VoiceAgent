"""
Numbers (DID) directory: every phone number across the organizations the signed-in user
belongs to, with the organization, plan, agent, voice and status that a call on that
number will get. Plus a simple add / edit form backend.

The plan shown is resolved exactly like resolve-did does it (agent custom_settings.plan,
then credit_wallets.plan, then standard), so the page shows what a call really gets.
Setting a plan in the form pins it on the agent (custom_settings.plan), which is the
first step of that same order; the order itself is unchanged.

Numbers Callwise provides ("Get a number"): the numbers we own on our Exotel accounts are listed in
the DID_POOL setting as "<number>:<plan>" pairs, comma separated (plan = the Exotel account the number
is on, standard or premium). A workspace owner/admin can take one that no workspace uses yet and give
it to one of their agents. Typing any other number is only allowed for platform admins
(PLATFORM_ADMIN_EMAILS), so a customer can't claim a number we don't own.

Outbound calling is not touched here.
"""

import os
import re
from typing import Any, Dict, List, Optional
from uuid import UUID

from fastapi import APIRouter, Depends, status
from pydantic import BaseModel, Field
from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm.attributes import flag_modified

from app.core.exceptions import ConflictException, ForbiddenException, NotFoundException, ValidationException
from app.core.security import AuthenticatedUser
from app.db.models.agent import Agent, AgentConfig
from app.db.models.credits import CreditWallet
from app.db.models.knowledge import KnowledgeDocument
from app.db.models.organization import Organization, OrganizationMember
from app.db.models.phone import PhoneAssignment, PhoneNumber
from app.db.session import get_db, set_db_tenant_context
from app.dependencies.auth import get_current_user
from app.schemas.common import SuccessResponse
from app.services.credits import is_platform_admin

router = APIRouter(prefix="/did-directory", tags=["Numbers (DID)"])

PLANS = ("standard", "premium")
ADMIN_ROLES = ("owner", "admin")

# What each plan sounds like. The voice engine's TTS routing table decides the real voice;
# these labels only describe it on the page and can be overridden per deployment.
DEFAULT_VOICE_LABELS = {
    "standard": "Sarvam · Ritu (bulbul:v3) · English, Hindi, Telugu",
    "premium": "ElevenLabs · English, Hindi  |  Sarvam · Telugu",
}


def voice_label(plan: str) -> str:
    env = os.getenv(f"DID_VOICE_LABEL_{plan.upper()}")
    return (env or DEFAULT_VOICE_LABELS.get(plan) or DEFAULT_VOICE_LABELS["standard"]).strip()


def resolve_plan(custom_settings: Optional[Dict[str, Any]], wallet_plan: Optional[str]) -> Dict[str, str]:
    """Same order as resolve-did: agent pin, then organization wallet, then standard."""
    pinned = str((custom_settings or {}).get("plan") or "").strip().lower()
    if pinned in PLANS:
        return {"plan": pinned, "plan_source": "agent"}
    wallet = str(wallet_plan or "").strip().lower()
    if wallet in PLANS:
        return {"plan": wallet, "plan_source": "organization"}
    return {"plan": "standard", "plan_source": "default"}


def normalize_did(raw: str) -> str:
    """Keep the number as dialled (e.g. 04045903057); strip spaces, dashes and brackets."""
    cleaned = re.sub(r"[\s\-()]", "", raw or "")
    if not re.fullmatch(r"\+?\d{8,15}", cleaned):
        raise ValidationException("Enter the number with digits only, for example 04045903057 or +914045903057.")
    return cleaned


def did_key(raw: str) -> str:
    """The national 10-digit form, so 04045901932, +914045901932 and 914045901932 compare equal."""
    digits = re.sub(r"\D", "", raw or "")
    return digits[-10:] if len(digits) >= 10 else digits


def did_variants(raw: str) -> List[str]:
    key = did_key(raw)
    return sorted({raw, key, "0" + key, "91" + key, "+91" + key})


def pool_numbers() -> Dict[str, Dict[str, str]]:
    """DID_POOL="04045900001:standard,04045900002:premium" -> {key: {number, plan}}. Bad entries are skipped."""
    out: Dict[str, Dict[str, str]] = {}
    for item in (os.getenv("DID_POOL") or "").split(","):
        item = item.strip()
        if not item:
            continue
        number, _, plan = item.partition(":")
        number = re.sub(r"[\s\-()]", "", number)
        plan = (plan or "standard").strip().lower()
        if not re.fullmatch(r"\+?\d{8,15}", number) or plan not in PLANS:
            continue
        out[did_key(number)] = {"number": number, "plan": plan}
    return out


class DIDRow(BaseModel):
    phone_id: UUID
    number: str
    organization_id: UUID
    organization_name: str
    plan: str
    plan_source: str
    agent_id: Optional[UUID] = None
    agent_name: Optional[str] = None
    voice: str
    status: str
    assignment_active: bool = False
    knowledge_document_ids: List[str] = Field(default_factory=list)
    can_edit: bool = False


class OptionAgent(BaseModel):
    id: UUID
    name: str
    is_active: bool


class OptionKnowledge(BaseModel):
    id: UUID
    title: str
    status: str


class OrgOption(BaseModel):
    id: UUID
    name: str
    role: str
    plan: str
    agents: List[OptionAgent]
    knowledge: List[OptionKnowledge]


class AvailableNumber(BaseModel):
    number: str
    plan: str
    voice: str


class DIDDirectory(BaseModel):
    numbers: List[DIDRow]
    organizations: List[OrgOption]
    voice_labels: Dict[str, str]
    available: List[AvailableNumber] = Field(default_factory=list)
    can_add_any_number: bool = False


class DIDClaim(BaseModel):
    organization_id: UUID
    number: str
    agent_id: UUID


class DIDUpsert(BaseModel):
    phone_id: Optional[UUID] = None
    number: str
    organization_id: UUID
    plan: str
    agent_id: UUID
    knowledge_document_ids: List[UUID] = Field(default_factory=list)


async def _memberships(db: AsyncSession, user: AuthenticatedUser) -> Dict[UUID, OrganizationMember]:
    user_uuid = UUID(user.id)
    await set_db_tenant_context(db, user_uuid, "authenticated")
    rows = (await db.execute(select(OrganizationMember).where(OrganizationMember.user_id == user_uuid))).scalars().all()
    return {m.organization_id: m for m in rows}


async def _build_directory(db: AsyncSession, members: Dict[UUID, OrganizationMember]) -> DIDDirectory:
    org_ids = list(members.keys())
    if not org_ids:
        return DIDDirectory(numbers=[], organizations=[], voice_labels={p: voice_label(p) for p in PLANS})

    orgs = (await db.execute(
        select(Organization).where(Organization.id.in_(org_ids), Organization.is_active == True)  # noqa: E712
        .order_by(Organization.created_at.asc())
    )).scalars().all()
    wallets = {w.organization_id: w.plan for w in (await db.execute(
        select(CreditWallet).where(CreditWallet.organization_id.in_(org_ids))
    )).scalars().all()}
    agents = (await db.execute(
        select(Agent).where(Agent.organization_id.in_(org_ids)).order_by(Agent.created_at.asc())
    )).scalars().all()
    configs = {c.agent_id: c for c in (await db.execute(
        select(AgentConfig).where(AgentConfig.organization_id.in_(org_ids))
    )).scalars().all()}
    docs = (await db.execute(
        select(KnowledgeDocument).where(KnowledgeDocument.organization_id.in_(org_ids))
        .order_by(KnowledgeDocument.created_at.asc())
    )).scalars().all()
    phones = (await db.execute(
        select(PhoneNumber).where(PhoneNumber.organization_id.in_(org_ids)).order_by(PhoneNumber.created_at.asc())
    )).scalars().all()
    assignments = {a.phone_number_id: a for a in (await db.execute(
        select(PhoneAssignment).where(PhoneAssignment.organization_id.in_(org_ids))
    )).scalars().all()}

    org_by_id = {o.id: o for o in orgs}
    agent_by_id = {a.id: a for a in agents}

    numbers: List[DIDRow] = []
    for p in phones:
        org = org_by_id.get(p.organization_id)
        if not org or p.status == "released":
            continue
        a = assignments.get(p.id)
        agent = agent_by_id.get(a.agent_id) if a else None
        cfg = configs.get(agent.id) if agent else None
        custom = (cfg.custom_settings if cfg else None) or {}
        resolved = resolve_plan(custom, wallets.get(org.id))
        numbers.append(DIDRow(
            phone_id=p.id,
            number=p.phone_number,
            organization_id=org.id,
            organization_name=org.name,
            plan=resolved["plan"],
            plan_source=resolved["plan_source"],
            agent_id=agent.id if agent else None,
            agent_name=agent.name if agent else None,
            voice=voice_label(resolved["plan"]),
            status=p.status if (a and a.is_active) else ("unassigned" if p.status == "active" else p.status),
            assignment_active=bool(a and a.is_active),
            knowledge_document_ids=[str(x) for x in (custom.get("knowledge_document_ids") or [])],
            can_edit=members[org.id].role in ADMIN_ROLES,
        ))

    options = [
        OrgOption(
            id=o.id,
            name=o.name,
            role=members[o.id].role,
            plan=resolve_plan({}, wallets.get(o.id))["plan"],
            agents=[OptionAgent(id=a.id, name=a.name, is_active=a.is_active) for a in agents if a.organization_id == o.id and not ((getattr(configs.get(a.id),"custom_settings",None) or {}).get("removed_at"))],
            knowledge=[OptionKnowledge(id=d.id, title=d.title, status=d.status) for d in docs if d.organization_id == o.id],
        )
        for o in orgs
    ]
    return DIDDirectory(numbers=numbers, organizations=options, voice_labels={p: voice_label(p) for p in PLANS})


async def _available(db: AsyncSession) -> List[AvailableNumber]:
    pool = pool_numbers()
    if not pool:
        return []
    variants = [v for entry in pool.values() for v in did_variants(entry["number"])]
    taken = {did_key(n) for n in (await db.execute(
        select(PhoneNumber.phone_number).where(PhoneNumber.phone_number.in_(variants))
    )).scalars().all()}
    return [
        AvailableNumber(number=e["number"], plan=e["plan"], voice=voice_label(e["plan"]))
        for k, e in sorted(pool.items()) if k not in taken
    ]


async def _directory_for(db: AsyncSession, members: Dict[UUID, OrganizationMember], user: AuthenticatedUser) -> DIDDirectory:
    data = await _build_directory(db, members)
    data.available = await _available(db)
    data.can_add_any_number = is_platform_admin(getattr(user, "email", None))
    return data


async def _agent_and_config(db: AsyncSession, organization_id: UUID, agent_id: UUID):
    agent = (await db.execute(select(Agent).where(
        Agent.id == agent_id, Agent.organization_id == organization_id
    ).with_for_update())).scalar_one_or_none()
    if not agent:
        raise ValidationException("Choose an agent from the selected organization.")
    cfg = (await db.execute(select(AgentConfig).where(AgentConfig.agent_id == agent.id))).scalar_one_or_none()
    if not cfg or (cfg.custom_settings or {}).get("removed_at"):
        raise ValidationException("That agent has no configuration yet. Finish the agent setup first.")
    return agent, cfg


def _assign_and_pin(db: AsyncSession, phone: PhoneNumber, assignment, agent: Agent, cfg: AgentConfig, organization_id: UUID, plan: str, knowledge_ids: List[UUID]) -> None:
    if assignment:
        assignment.agent_id = agent.id
        assignment.is_active = True
    else:
        db.add(PhoneAssignment(organization_id=organization_id, phone_number_id=phone.id, agent_id=agent.id, is_active=True))
    custom = dict(cfg.custom_settings or {})
    custom["plan"] = plan
    custom["knowledge_document_ids"] = [str(x) for x in knowledge_ids]
    cfg.custom_settings = custom
    flag_modified(cfg, "custom_settings")


@router.get("", response_model=SuccessResponse[DIDDirectory], status_code=status.HTTP_200_OK)
async def get_did_directory(
    current_user: AuthenticatedUser = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
) -> SuccessResponse[DIDDirectory]:
    """All numbers in every organization the user belongs to, with plan, agent and voice."""
    members = await _memberships(db, current_user)
    data = await _directory_for(db, members, current_user)
    return SuccessResponse(success=True, data=data, message="Numbers retrieved.")


@router.put("", response_model=SuccessResponse[DIDDirectory], status_code=status.HTTP_200_OK)
async def upsert_did(
    payload: DIDUpsert,
    current_user: AuthenticatedUser = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
) -> SuccessResponse[DIDDirectory]:
    """Add a number, or edit one: agent, plan and knowledge base. Owner/admin only."""
    plan = payload.plan.strip().lower()
    if plan not in PLANS:
        raise ValidationException("Plan must be Standard or Premium.")
    number = normalize_did(payload.number)

    members = await _memberships(db, current_user)
    member = members.get(payload.organization_id)
    if not member or member.role not in ADMIN_ROLES:
        raise ForbiddenException(message="Only an owner or admin of that organization can add or edit its numbers.")

    if not payload.phone_id and not is_platform_admin(getattr(current_user, "email", None)):
        raise ForbiddenException(message="Pick one of the numbers Callwise provides with Get a number.")

    agent, cfg = await _agent_and_config(db, payload.organization_id, payload.agent_id)

    if payload.knowledge_document_ids:
        found = set((await db.execute(select(KnowledgeDocument.id).where(
            KnowledgeDocument.id.in_(payload.knowledge_document_ids),
            KnowledgeDocument.organization_id == payload.organization_id,
        ))).scalars().all())
        if found != set(payload.knowledge_document_ids):
            raise ValidationException("Choose knowledge-base documents from the selected organization.")

    if payload.phone_id:
        phone = (await db.execute(select(PhoneNumber).where(PhoneNumber.id == payload.phone_id))).scalar_one_or_none()
        if not phone or phone.organization_id not in members:
            raise NotFoundException("Number")
        if phone.organization_id != payload.organization_id:
            raise ValidationException(
                "A number can't be moved to another organization here, because its call history stays with the "
                "old one. Add it to the new organization after it is released from the old one."
            )
        if phone.phone_number != number:
            raise ValidationException("The number itself can't be edited. Add a new number instead.")
    else:
        clash = (await db.execute(select(PhoneNumber).where(PhoneNumber.phone_number.in_(did_variants(number))))).scalars().first()
        if clash:
            raise ConflictException(f"{number} is already registered.")
        phone = PhoneNumber(organization_id=payload.organization_id, phone_number=number, provider="exotel", status="active")
        db.add(phone)
        await db.flush()

    assignment = (await db.execute(
        select(PhoneAssignment).where(PhoneAssignment.phone_number_id == phone.id)
    )).scalar_one_or_none()
    _assign_and_pin(db, phone, assignment, agent, cfg, payload.organization_id, plan, payload.knowledge_document_ids)

    await db.commit()
    data = await _directory_for(db, members, current_user)
    return SuccessResponse(success=True, data=data, message=f"{number} saved.")


@router.post("/claim", response_model=SuccessResponse[DIDDirectory], status_code=status.HTTP_200_OK)
async def claim_did(
    payload: DIDClaim,
    current_user: AuthenticatedUser = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
) -> SuccessResponse[DIDDirectory]:
    """Take one of the numbers Callwise provides (DID_POOL) that no workspace uses yet, for one agent."""
    members = await _memberships(db, current_user)
    member = members.get(payload.organization_id)
    if not member or member.role not in ADMIN_ROLES:
        raise ForbiddenException(message="Only an owner or admin of that organization can take a number.")

    entry = pool_numbers().get(did_key(payload.number))
    if not entry:
        raise ValidationException("That number isn't one Callwise provides. Pick one from the list.")
    agent, cfg = await _agent_and_config(db, payload.organization_id, payload.agent_id)

    taken = (await db.execute(
        select(PhoneNumber).where(PhoneNumber.phone_number.in_(did_variants(entry["number"])))
    )).scalars().first()
    if taken:
        raise ConflictException("Someone just took that number. Please pick another one.")

    phone = PhoneNumber(organization_id=payload.organization_id, phone_number=entry["number"], provider="exotel", status="active")
    db.add(phone)
    try:
        await db.flush()
    except IntegrityError:
        await db.rollback()
        raise ConflictException("Someone just took that number. Please pick another one.")
    # The plan follows the Exotel account the number is on, so it isn't the customer's choice here.
    keep_docs = list((cfg.custom_settings or {}).get("knowledge_document_ids") or [])
    _assign_and_pin(db, phone, None, agent, cfg, payload.organization_id, entry["plan"], keep_docs)

    await db.commit()
    data = await _directory_for(db, members, current_user)
    return SuccessResponse(success=True, data=data, message=f"{entry['number']} is now answered by {agent.name}.")
