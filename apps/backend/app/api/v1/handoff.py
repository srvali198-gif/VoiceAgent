"""
Callwise — Customer-Facing Human Counselor Handoff Endpoints
Strict Callwise branding only. Direct Counselor & Counselor Group configuration.
"""

from typing import List, Optional
from uuid import UUID, uuid4
from datetime import datetime, timezone
from fastapi import APIRouter, Depends, Query, Path, status
from sqlalchemy import select, text
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import selectinload

from app.core.exceptions import (
    AppException,
    NotFoundException,
    ValidationException,
    ForbiddenException,
)
from app.db.session import get_db
from app.db.models.organization import Organization, OrganizationMember
from app.db.models.phone import PhoneNumber
from app.db.models.agent import Agent, AgentConfig
from app.db.models.call import Call, CallHandoff
from app.db.models.handoff import (
    OrganizationHandoffConfig,
    HandoffCounselor,
    HandoffCounselorGroup,
    HandoffGroupMember,
)
from app.dependencies.tenant import get_tenant_membership
from app.dependencies.rbac import require_org_admin, require_org_staff
from app.schemas.common import SuccessResponse
from app.schemas.handoff import (
    HandoffConfigResponse,
    DirectCounselorRequest,
    DirectCounselorResponse,
    CounselorGroupRequest,
    CounselorGroupResponse,
    CounselorMemberResponse,
    HandoffValidationRequest,
    HandoffValidationResponse,
    HandoffValidationItem,
    HandoffActivationRequest,
    HandoffHistoryItem,
    HandoffHistoryDetailResponse,
)
from app.api.v1.internal.telephony import normalize_did

router = APIRouter(prefix="/organizations/{organization_id}/handoff", tags=["Human Counselor Handoff"])


async def _get_or_create_config(
    db: AsyncSession, organization_id: UUID
) -> OrganizationHandoffConfig:
    stmt = (
        select(OrganizationHandoffConfig)
        .options(
            selectinload(OrganizationHandoffConfig.direct_counselor),
            selectinload(OrganizationHandoffConfig.counselor_group).selectinload(
                HandoffCounselorGroup.members
            ).selectinload(HandoffGroupMember.counselor),
        )
        .where(OrganizationHandoffConfig.organization_id == organization_id)
    )
    res = await db.execute(stmt)
    config = res.scalars().first()
    if not config:
        config = OrganizationHandoffConfig(
            organization_id=organization_id,
            active_method="direct_counselor",
            enabled=False,
            publication_status="draft",
            config_version=1,
            ring_timeout_seconds=25,
            fallback_action="ai_announcement",
            fallback_message="All our admission counselors are currently assisting other callers. Please leave your details or we will arrange a callback.",
        )
        db.add(config)
        await db.commit()
        # Re-query with options
        res = await db.execute(stmt)
        config = res.scalars().first()
    return config


async def _get_org_dids(db: AsyncSession, organization_id: UUID) -> set[str]:
    dids_res = await db.execute(
        select(PhoneNumber.phone_number).where(
            PhoneNumber.organization_id == organization_id
        )
    )
    dids = set()
    for (num,) in dids_res.all():
        if num:
            try:
                dids.add(normalize_did(num))
            except Exception:
                dids.add(num.strip())
    return dids


@router.get("/config", response_model=SuccessResponse[HandoffConfigResponse], status_code=status.HTTP_200_OK)
async def get_handoff_config(
    organization_id: UUID = Path(..., description="Target Organization UUID"),
    membership: OrganizationMember = Depends(require_org_staff),
    db: AsyncSession = Depends(get_db),
) -> SuccessResponse[HandoffConfigResponse]:
    """Retrieve the human counselor handoff configuration for the organization."""
    config = await _get_or_create_config(db, organization_id)

    # Load all counselors belonging to this org
    c_res = await db.execute(
        select(HandoffCounselor)
        .where(HandoffCounselor.organization_id == organization_id, HandoffCounselor.active == True)
        .order_by(HandoffCounselor.name.asc())
    )
    all_counselors = c_res.scalars().all()

    direct_resp: Optional[DirectCounselorResponse] = None
    if config.direct_counselor:
        direct_resp = DirectCounselorResponse(
            id=config.direct_counselor.id,
            name=config.direct_counselor.name,
            phone_number=config.direct_counselor.phone_number,
            department=config.direct_counselor.department,
            verification_status=config.direct_counselor.verification_status,
            active=config.direct_counselor.active,
        )

    group_resp: Optional[CounselorGroupResponse] = None
    if config.counselor_group:
        members_resp = []
        for gm in config.counselor_group.members:
            if gm.counselor:
                members_resp.append(
                    CounselorMemberResponse(
                        id=gm.id,
                        counselor_id=gm.counselor_id,
                        name=gm.counselor.name,
                        phone_number=gm.counselor.phone_number,
                        department=gm.counselor.department,
                        priority_order=gm.priority_order,
                        active=gm.active,
                        verification_status=gm.counselor.verification_status,
                    )
                )
        members_resp.sort(key=lambda m: m.priority_order)
        group_resp = CounselorGroupResponse(
            id=config.counselor_group.id,
            name=config.counselor_group.name,
            department=config.counselor_group.department,
            active=config.counselor_group.active,
            members=members_resp,
        )

    all_c_resp = [
        DirectCounselorResponse(
            id=c.id,
            name=c.name,
            phone_number=c.phone_number,
            department=c.department,
            verification_status=c.verification_status,
            active=c.active,
        )
        for c in all_counselors
    ]

    return SuccessResponse(
        success=True,
        message="Handoff configuration retrieved successfully.",
        data=HandoffConfigResponse(
            organization_id=organization_id,
            active_method=config.active_method,
            enabled=config.enabled,
            publication_status=config.publication_status,
            config_version=config.config_version,
            ring_timeout_seconds=config.ring_timeout_seconds,
            fallback_action=config.fallback_action,
            fallback_message=config.fallback_message,
            direct_counselor=direct_resp,
            counselor_group=group_resp,
            all_counselors=all_c_resp,
        ),
    )


@router.put("/direct", response_model=SuccessResponse[HandoffConfigResponse], status_code=status.HTTP_200_OK)
async def update_direct_counselor(
    payload: DirectCounselorRequest,
    organization_id: UUID = Path(..., description="Target Organization UUID"),
    membership: OrganizationMember = Depends(require_org_admin),
    db: AsyncSession = Depends(get_db),
) -> SuccessResponse[HandoffConfigResponse]:
    """Save the Direct Counselor configuration (strictly one designated counselor)."""
    # 1. Validate phone number format
    try:
        norm_phone = normalize_did(payload.phone_number)
    except Exception:
        raise ValidationException("Counselor phone number must be a valid 10-digit Indian number or E.164 (+91XXXXXXXXXX).")

    # 2. Check DID loopback
    org_dids = await _get_org_dids(db, organization_id)
    if norm_phone in org_dids:
        raise ValidationException("Counselor phone number cannot be the organization's inbound DID.")

    config = await _get_or_create_config(db, organization_id)

    # 3. Create or update counselor record
    counselor = None
    if config.direct_counselor_id:
        counselor = await db.get(HandoffCounselor, config.direct_counselor_id)
        if counselor is not None and counselor.organization_id != organization_id:
            counselor = None
    if not counselor:
        # Check if counselor with same phone exists in org
        c_res = await db.execute(
            select(HandoffCounselor).where(
                HandoffCounselor.organization_id == organization_id,
                HandoffCounselor.phone_number == norm_phone,
            )
        )
        counselor = c_res.scalars().first()

    if counselor:
        counselor.name = payload.name.strip()
        counselor.phone_number = norm_phone
        counselor.department = payload.department or "Admissions"
        counselor.active = True
        counselor.verification_status = "verified"
    else:
        counselor = HandoffCounselor(
            organization_id=organization_id,
            name=payload.name.strip(),
            phone_number=norm_phone,
            department=payload.department or "Admissions",
            active=True,
            verification_status="verified",
        )
        db.add(counselor)
        await db.flush()

    config.direct_counselor_id = counselor.id
    config.ring_timeout_seconds = payload.ring_timeout_seconds
    config.fallback_action = payload.fallback_action
    if payload.fallback_message:
        config.fallback_message = payload.fallback_message.strip()
    if payload.enabled is not None:
        config.enabled = payload.enabled
    config.publication_status = "draft"  # Marks draft until validated/activated

    await db.commit()
    return await get_handoff_config(organization_id, membership, db)


@router.put("/group", response_model=SuccessResponse[HandoffConfigResponse], status_code=status.HTTP_200_OK)
async def update_counselor_group(
    payload: CounselorGroupRequest,
    organization_id: UUID = Path(..., description="Target Organization UUID"),
    membership: OrganizationMember = Depends(require_org_admin),
    db: AsyncSession = Depends(get_db),
) -> SuccessResponse[HandoffConfigResponse]:
    """Save the Counselor Group configuration and sequential routing order."""
    org_dids = await _get_org_dids(db, organization_id)
    config = await _get_or_create_config(db, organization_id)

    # 1. Validate priority orders and uniqueness
    seen_priorities = set()
    seen_phones = set()
    cleaned_members = []

    for m in payload.members:
        try:
            norm = normalize_did(m.phone_number)
        except Exception:
            raise ValidationException(f"Invalid phone number '{m.phone_number}' for counselor '{m.name}'.")
        if norm in org_dids:
            raise ValidationException(f"Counselor '{m.name}' phone cannot equal inbound DID.")
        if m.priority_order in seen_priorities:
            raise ValidationException(f"Duplicate priority position '{m.priority_order}' detected.")
        if norm in seen_phones:
            raise ValidationException(f"Duplicate phone number '{norm}' in counselor group.")
        seen_priorities.add(m.priority_order)
        seen_phones.add(norm)
        cleaned_members.append((m, norm))

    # 2. Get or create group
    group = None
    if config.counselor_group_id:
        group = await db.get(HandoffCounselorGroup, config.counselor_group_id)
        if group is not None and group.organization_id != organization_id:
            group = None
    if not group:
        # Check by name in org
        g_res = await db.execute(
            select(HandoffCounselorGroup).where(
                HandoffCounselorGroup.organization_id == organization_id,
                HandoffCounselorGroup.name == payload.name.strip(),
            )
        )
        group = g_res.scalars().first()

    if group:
        group.name = payload.name.strip()
        group.department = payload.department or "Admissions"
        group.active = True
    else:
        group = HandoffCounselorGroup(
            organization_id=organization_id,
            name=payload.name.strip(),
            department=payload.department or "Admissions",
            active=True,
        )
        db.add(group)
        await db.flush()

    config.counselor_group_id = group.id

    # 3. Remove existing group members to rebuild priority cleanly
    await db.execute(
        text("DELETE FROM handoff_group_members WHERE group_id = :gid").params(gid=group.id)
    )

    # 4. Add members
    for m, norm in cleaned_members:
        counselor = None
        if m.counselor_id:
            counselor = await db.get(HandoffCounselor, m.counselor_id)
            if counselor is not None and counselor.organization_id != organization_id:
                # A counselor id from another organisation must never be edited or linked here.
                counselor = None
        if not counselor:
            c_res = await db.execute(
                select(HandoffCounselor).where(
                    HandoffCounselor.organization_id == organization_id,
                    HandoffCounselor.phone_number == norm,
                )
            )
            counselor = c_res.scalars().first()

        if counselor:
            counselor.name = m.name.strip()
            counselor.phone_number = norm
            counselor.department = m.department or payload.department or "Admissions"
            counselor.active = True
        else:
            counselor = HandoffCounselor(
                organization_id=organization_id,
                name=m.name.strip(),
                phone_number=norm,
                department=m.department or payload.department or "Admissions",
                active=True,
                verification_status="verified",
            )
            db.add(counselor)
            await db.flush()

        gm = HandoffGroupMember(
            organization_id=organization_id,
            group_id=group.id,
            counselor_id=counselor.id,
            priority_order=m.priority_order,
            active=m.active,
        )
        db.add(gm)

    config.ring_timeout_seconds = payload.ring_timeout_seconds
    config.fallback_action = payload.fallback_action
    if payload.fallback_message:
        config.fallback_message = payload.fallback_message.strip()
    if payload.enabled is not None:
        config.enabled = payload.enabled
    config.publication_status = "draft"

    await db.commit()
    return await get_handoff_config(organization_id, membership, db)


@router.post("/validate", response_model=SuccessResponse[HandoffValidationResponse], status_code=status.HTTP_200_OK)
async def validate_handoff_config(
    payload: HandoffValidationRequest,
    organization_id: UUID = Path(..., description="Target Organization UUID"),
    membership: OrganizationMember = Depends(require_org_admin),
    db: AsyncSession = Depends(get_db),
) -> SuccessResponse[HandoffValidationResponse]:
    """Validate the selected handoff method and destination readiness."""
    config = await _get_or_create_config(db, organization_id)
    org_dids = await _get_org_dids(db, organization_id)

    issues: List[HandoffValidationItem] = []
    resolved_count = 0

    if payload.method == "direct_counselor":
        if not config.direct_counselor_id or not config.direct_counselor:
            issues.append(
                HandoffValidationItem(
                    field="direct_counselor",
                    message="No Direct Counselor has been configured. Exactly one counselor is required.",
                    severity="error",
                )
            )
        else:
            c = config.direct_counselor
            if not c.active:
                issues.append(
                    HandoffValidationItem(
                        field="direct_counselor",
                        message=f"Counselor '{c.name}' is marked inactive.",
                        severity="error",
                    )
                )
            try:
                norm = normalize_did(c.phone_number)
                if norm in org_dids:
                    issues.append(
                        HandoffValidationItem(
                            field="phone_number",
                            message=f"Counselor '{c.name}' phone matches the inbound DID ({norm}).",
                            severity="error",
                        )
                    )
                else:
                    resolved_count = 1
            except Exception:
                issues.append(
                    HandoffValidationItem(
                        field="phone_number",
                        message=f"Counselor '{c.name}' phone '{c.phone_number}' is not valid E.164.",
                        severity="error",
                    )
                )

    elif payload.method == "counselor_group":
        if not config.counselor_group_id or not config.counselor_group:
            issues.append(
                HandoffValidationItem(
                    field="counselor_group",
                    message="No Counselor Group has been configured. At least one member is required.",
                    severity="error",
                )
            )
        else:
            group = config.counselor_group
            active_members = [m for m in group.members if m.active and m.counselor and m.counselor.active]
            if len(active_members) == 0:
                issues.append(
                    HandoffValidationItem(
                        field="members",
                        message="Counselor Group must have at least one active, verified member before activation.",
                        severity="error",
                    )
                )
            for m in active_members:
                try:
                    norm = normalize_did(m.counselor.phone_number)
                    if norm in org_dids:
                        issues.append(
                            HandoffValidationItem(
                                field="phone_number",
                                message=f"Group member '{m.counselor.name}' has a phone matching the inbound DID.",
                                severity="error",
                            )
                        )
                    else:
                        resolved_count += 1
                except Exception:
                    issues.append(
                        HandoffValidationItem(
                            field="phone_number",
                            message=f"Group member '{m.counselor.name}' has invalid phone '{m.counselor.phone_number}'.",
                            severity="error",
                        )
                    )

    is_valid = len([i for i in issues if i.severity == "error"]) == 0
    if is_valid:
        config.publication_status = "validated"
        await db.commit()

    return SuccessResponse(
        success=True,
        message="Validation completed." if is_valid else "Validation issues found.",
        data=HandoffValidationResponse(
            is_valid=is_valid,
            method=payload.method,
            issues=issues,
            resolved_destination_count=resolved_count,
        ),
    )


@router.post("/activate", response_model=SuccessResponse[HandoffConfigResponse], status_code=status.HTTP_200_OK)
async def activate_handoff_config(
    payload: HandoffActivationRequest,
    organization_id: UUID = Path(..., description="Target Organization UUID"),
    membership: OrganizationMember = Depends(require_org_admin),
    db: AsyncSession = Depends(get_db),
) -> SuccessResponse[HandoffConfigResponse]:
    """Activate the validated handoff method for incoming calls."""
    # 1. Run validation
    val_resp = await validate_handoff_config(
        HandoffValidationRequest(method=payload.method), organization_id, membership, db
    )
    if not val_resp.data.is_valid:
        err_msgs = "; ".join([i.message for i in val_resp.data.issues if i.severity == "error"])
        raise ValidationException(f"Cannot activate invalid handoff configuration: {err_msgs}")

    config = await _get_or_create_config(db, organization_id)
    config.active_method = payload.method
    config.enabled = True
    config.publication_status = "published"
    config.config_version += 1

    # Synchronize AgentConfig human_handoff_enabled for Maya
    a_res = await db.execute(
        select(Agent).where(Agent.organization_id == organization_id, Agent.is_active == True)
    )
    agents = a_res.scalars().all()
    for ag in agents:
        cfg_res = await db.execute(select(AgentConfig).where(AgentConfig.agent_id == ag.id))
        ag_cfg = cfg_res.scalars().first()
        if ag_cfg:
            ag_cfg.human_handoff_enabled = True
            if payload.method == "direct_counselor" and config.direct_counselor:
                ag_cfg.human_handoff_number = config.direct_counselor.phone_number
            else:
                ag_cfg.human_handoff_number = None

    await db.commit()
    return await get_handoff_config(organization_id, membership, db)


@router.post("/disable", response_model=SuccessResponse[HandoffConfigResponse], status_code=status.HTTP_200_OK)
async def disable_handoff_config(
    organization_id: UUID = Path(..., description="Target Organization UUID"),
    membership: OrganizationMember = Depends(require_org_admin),
    db: AsyncSession = Depends(get_db),
) -> SuccessResponse[HandoffConfigResponse]:
    """Disable human handoff without deleting saved configurations."""
    config = await _get_or_create_config(db, organization_id)
    config.enabled = False
    config.publication_status = "draft"
    config.config_version += 1

    # Synchronize AgentConfig human_handoff_enabled
    a_res = await db.execute(
        select(Agent).where(Agent.organization_id == organization_id, Agent.is_active == True)
    )
    for ag in a_res.scalars().all():
        cfg_res = await db.execute(select(AgentConfig).where(AgentConfig.agent_id == ag.id))
        ag_cfg = cfg_res.scalars().first()
        if ag_cfg:
            ag_cfg.human_handoff_enabled = False

    await db.commit()
    return await get_handoff_config(organization_id, membership, db)


@router.get("/history", response_model=SuccessResponse[List[HandoffHistoryItem]], status_code=status.HTTP_200_OK)
async def get_handoff_history(
    organization_id: UUID = Path(..., description="Target Organization UUID"),
    limit: int = Query(default=50, ge=1, le=100),
    offset: int = Query(default=0, ge=0),
    membership: OrganizationMember = Depends(require_org_staff),
    db: AsyncSession = Depends(get_db),
) -> SuccessResponse[List[HandoffHistoryItem]]:
    """Retrieve the human counselor handoff history for the organization."""
    stmt = (
        select(CallHandoff)
        .where(CallHandoff.organization_id == organization_id)
        .order_by(CallHandoff.created_at.desc())
        .offset(offset)
        .limit(limit)
    )
    res = await db.execute(stmt)
    records = res.scalars().all()

    items = []
    for r in records:
        meta = r.metadata_ or {}
        items.append(
            HandoffHistoryItem(
                id=r.id,
                call_id=r.call_id,
                swaram_call_id=str(r.call_id) if r.call_id else meta.get("provider_call_id"),
                handoff_method=meta.get("handoff_method") or "Direct Counselor",
                counselor_name=meta.get("staff_name") or r.requested_role,
                group_name=meta.get("group_name"),
                destination_phone_number=r.destination_phone_number,
                status=r.status,
                duration_seconds=r.duration_seconds,
                failure_reason=r.failure_reason,
                routing_attempts_count=len(meta.get("routing_attempts", [])) or 1,
                answered_counselor_name=meta.get("answered_counselor") or meta.get("staff_name"),
                created_at=r.created_at,
                completed_at=datetime.fromisoformat(meta["completed_at"]) if "completed_at" in meta else None,
            )
        )

    return SuccessResponse(
        success=True,
        message="Handoff history retrieved successfully.",
        data=items,
    )


@router.get("/history/{handoff_id}", response_model=SuccessResponse[HandoffHistoryDetailResponse], status_code=status.HTTP_200_OK)
async def get_handoff_detail(
    handoff_id: UUID = Path(..., description="Handoff Attempt UUID"),
    organization_id: UUID = Path(..., description="Target Organization UUID"),
    membership: OrganizationMember = Depends(require_org_staff),
    db: AsyncSession = Depends(get_db),
) -> SuccessResponse[HandoffHistoryDetailResponse]:
    """Retrieve detailed execution trace of a specific handoff attempt."""
    stmt = select(CallHandoff).where(
        CallHandoff.id == handoff_id,
        CallHandoff.organization_id == organization_id,
    )
    res = await db.execute(stmt)
    r = res.scalars().first()
    if not r:
        raise NotFoundException("Handoff attempt not found.")

    meta = r.metadata_ or {}
    return SuccessResponse(
        success=True,
        message="Handoff attempt details retrieved successfully.",
        data=HandoffHistoryDetailResponse(
            id=r.id,
            call_id=r.call_id,
            swaram_call_id=str(r.call_id) if r.call_id else meta.get("provider_call_id"),
            handoff_method=meta.get("handoff_method") or "Direct Counselor",
            counselor_name=meta.get("staff_name") or r.requested_role,
            group_name=meta.get("group_name"),
            destination_phone_number=r.destination_phone_number,
            status=r.status,
            duration_seconds=r.duration_seconds,
            failure_reason=r.failure_reason,
            routing_attempts=meta.get("routing_attempts", []),
            answered_counselor_name=meta.get("answered_counselor") or meta.get("staff_name"),
            requested_at=meta.get("requested_at"),
            answered_at=meta.get("answered_at"),
            bridged_at=meta.get("bridged_at"),
            completed_at=meta.get("completed_at"),
            created_at=r.created_at,
        ),
    )
