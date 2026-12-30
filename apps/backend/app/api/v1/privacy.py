"""Data-principal rights and compliance records (DPDP): consent log, erasure, retention, audit.

All writes that delete data go through the database functions from migration 00018 and
run as a DRY RUN unless the request says confirm=true. Only owners/admins can erase.
"""
from typing import Any, Dict, List, Optional
from uuid import UUID

from fastapi import APIRouter, Depends, Query, status
from pydantic import BaseModel, Field
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.exceptions import AppException, NotFoundException
from app.db.session import get_db
from app.dependencies.auth import require_org_member_or_service_key
from app.dependencies.rbac import require_org_admin
from app.schemas.common import SuccessResponse
from app.services.outbound_compliance import normalize_destination

router = APIRouter(prefix="/organizations/{organization_id}/privacy", tags=["Privacy & Compliance"])


def _rows(result) -> List[Dict[str, Any]]:
    return [dict(r._mapping) for r in result]


def _mask(row: Dict[str, Any]) -> Dict[str, Any]:
    """Never return a full phone number from these endpoints."""
    out = {k: (str(v) if isinstance(v, UUID) else v) for k, v in row.items()}
    if out.get("phone_e164"):
        out["phone_e164"] = "******" + str(out["phone_e164"])[-4:]
    return out


@router.get("/calls/{call_ref}/consent", response_model=SuccessResponse[Optional[Dict[str, Any]]])
async def get_call_consent(
    organization_id: UUID,
    call_ref: str,
    db: AsyncSession = Depends(get_db),
    auth=Depends(require_org_member_or_service_key),
):
    """Notice, AI disclosure, recording and data consent, and opt-out for one call."""
    res = await db.execute(
        text("""SELECT * FROM public.call_consents
                 WHERE organization_id = :org AND (call_ref = :ref OR call_id::text = :ref) LIMIT 1"""),
        {"org": organization_id, "ref": call_ref},
    )
    row = res.first()
    return SuccessResponse(data=_mask(dict(row._mapping)) if row else None)


class ErasureCreate(BaseModel):
    phone_number: str = Field(..., min_length=10, max_length=20)
    source: str = Field("dashboard", pattern="^(dashboard|email|grievance|other)$")
    notes: Optional[str] = Field(None, max_length=500)


@router.get("/erasure-requests", response_model=SuccessResponse[List[Dict[str, Any]]])
async def list_erasure_requests(
    organization_id: UUID,
    db: AsyncSession = Depends(get_db),
    membership=Depends(require_org_admin),
):
    await db.execute(text("SELECT public.compliance_resolve_pending_erasures()"))
    res = await db.execute(
        text("""SELECT id, phone_e164, phone_last4, call_ref, source, status, requested_at, due_by,
                       completed_at, result, notes
                  FROM public.data_erasure_requests WHERE organization_id = :org
                 ORDER BY requested_at DESC LIMIT 200"""),
        {"org": organization_id},
    )
    await db.commit()
    return SuccessResponse(data=[_mask(r) for r in _rows(res)])


@router.post("/erasure-requests", response_model=SuccessResponse[Dict[str, Any]], status_code=status.HTTP_201_CREATED)
async def create_erasure_request(
    organization_id: UUID,
    payload: ErasureCreate,
    db: AsyncSession = Depends(get_db),
    membership=Depends(require_org_admin),
):
    """Record an erasure request received outside a call (email, grievance, dashboard).

    The number is also added to the do-not-contact list straight away.
    """
    phone = normalize_destination(payload.phone_number)
    if len(phone) < 12:
        raise AppException("Invalid phone number.", status_code=422, error_code="INVALID_PHONE")
    res = await db.execute(
        text("""INSERT INTO public.data_erasure_requests
                    (organization_id, phone_e164, phone_hash, phone_last4, source, status, due_by, notes)
                VALUES (:org, :phone, public.compliance_phone_hash(:phone), right(:phone, 4), :source,
                        'received', NOW() + INTERVAL '30 days', :notes)
                RETURNING id, status, requested_at, due_by"""),
        {"org": organization_id, "phone": phone, "source": payload.source, "notes": payload.notes},
    )
    row = dict(res.first()._mapping)
    await db.execute(
        text("""INSERT INTO public.suppression_records (organization_id, phone_number, source, reason, scope, phone_hash)
                VALUES (:org, :phone, 'erasure_request', 'Erasure requested', 'all', public.compliance_phone_hash(:phone))
                ON CONFLICT (organization_id, phone_number) DO UPDATE SET scope = 'all'"""),
        {"org": organization_id, "phone": phone},
    )
    await db.execute(
        text("""INSERT INTO public.compliance_events (organization_id, event_type, source, actor_user_id, phone_hash, phone_last4, details)
                VALUES (:org, 'suppression_added', 'admin', :actor, public.compliance_phone_hash(:phone), right(:phone, 4),
                        jsonb_build_object('reason', 'erasure_request', 'request_id', CAST(:rid AS text)))"""),
        {"org": organization_id, "actor": getattr(membership, "user_id", None), "phone": phone, "rid": str(row["id"])},
    )
    await db.commit()
    return SuccessResponse(data={k: str(v) if isinstance(v, UUID) else v for k, v in row.items()},
                           message="Erasure request recorded and number added to the do-not-contact list.")


@router.post("/erasure-requests/{request_id}/execute", response_model=SuccessResponse[Dict[str, Any]])
async def execute_erasure_request(
    organization_id: UUID,
    request_id: UUID,
    confirm: bool = Query(False, description="false = dry run (counts only); true = delete"),
    db: AsyncSession = Depends(get_db),
    membership=Depends(require_org_admin),
):
    """Delete/anonymise one person's data. Without confirm=true nothing is changed.

    The audio file held by the telephony provider (Exotel) is not deleted here.
    """
    owner = (await db.execute(
        text("SELECT 1 FROM public.data_erasure_requests WHERE id = :rid AND organization_id = :org"),
        {"rid": request_id, "org": organization_id},
    )).first()
    if not owner:
        raise NotFoundException("Erasure request not found.")
    try:
        result = (await db.execute(
            text("SELECT public.compliance_erase_request(:rid, :dry, :actor)"),
            {"rid": request_id, "dry": not confirm, "actor": getattr(membership, "user_id", None)},
        )).scalar()
    except Exception as e:
        await db.rollback()
        raise AppException(f"Erasure could not run: {type(e).__name__}", status_code=409, error_code="ERASURE_NOT_RUNNABLE")
    await db.commit()
    return SuccessResponse(
        data=result or {},
        message=("Erasure completed. Delete the call audio at the telephony provider too." if confirm
                 else "Dry run: nothing was deleted. Call again with confirm=true to delete."),
    )


@router.get("/retention-policies", response_model=SuccessResponse[List[Dict[str, Any]]])
async def list_retention_policies(
    organization_id: UUID,
    db: AsyncSession = Depends(get_db),
    auth=Depends(require_org_member_or_service_key),
):
    res = await db.execute(
        text("""SELECT DISTINCT ON (data_category) data_category, retention_days, purpose, legal_basis,
                       auto_delete_enabled, needs_legal_review, (organization_id IS NOT NULL) AS org_specific
                  FROM public.data_retention_policies
                 WHERE organization_id = :org OR organization_id IS NULL
                 ORDER BY data_category, (organization_id IS NULL)"""),
        {"org": organization_id},
    )
    return SuccessResponse(data=_rows(res))


@router.get("/data-inventory", response_model=SuccessResponse[List[Dict[str, Any]]])
async def list_data_inventory(
    organization_id: UUID,
    db: AsyncSession = Depends(get_db),
    auth=Depends(require_org_member_or_service_key),
):
    """Every personal-data field we store, why, and under which retention rule."""
    res = await db.execute(text("SELECT * FROM public.personal_data_inventory ORDER BY table_name, column_name"))
    return SuccessResponse(data=_rows(res))


@router.get("/audit-events", response_model=SuccessResponse[List[Dict[str, Any]]])
async def list_audit_events(
    organization_id: UUID,
    event_type: Optional[str] = Query(None, max_length=40),
    limit: int = Query(100, ge=1, le=500),
    db: AsyncSession = Depends(get_db),
    membership=Depends(require_org_admin),
):
    """Compliance audit trail (notices, consents, opt-outs, erasures, outbound gate blocks)."""
    res = await db.execute(
        text("""SELECT id, call_ref, event_type, source, notice_version, language, phone_last4, details, occurred_at
                  FROM public.compliance_events
                 WHERE organization_id = :org AND (CAST(:etype AS text) IS NULL OR event_type = :etype)
                 ORDER BY occurred_at DESC LIMIT :lim"""),
        {"org": organization_id, "etype": event_type, "lim": limit},
    )
    return SuccessResponse(data=[_mask(r) for r in _rows(res)])
