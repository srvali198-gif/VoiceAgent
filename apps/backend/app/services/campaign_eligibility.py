"""
Edu-Voice-Ai — Campaign Eligibility & Policy Engine
Evaluates compliance, suppression, calling windows, caller ID, agent readiness,
and kill switch before authorizing dispatches.
"""

from datetime import datetime, time
from zoneinfo import ZoneInfo
import re
from typing import Dict, Tuple
from uuid import UUID
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession
from app.core.config import settings
from app.db.models.campaign import SuppressionRecord
from app.db.models.phone import PhoneNumber
from app.db.models.agent import Agent


def normalize_indian_phone(phone_raw: str) -> str:
    """Normalizes Indian phone numbers into standard E.164 (+91XXXXXXXXXX) format."""
    if not phone_raw or not isinstance(phone_raw, str):
        return ""
    cleaned = re.sub(r"[^\d+]", "", phone_raw.strip())
    if cleaned.startswith("+91") and len(cleaned) == 13:
        return cleaned
    if cleaned.startswith("91") and len(cleaned) == 12:
        return f"+{cleaned}"
    if cleaned.startswith("0") and len(cleaned) == 11:
        return f"+91{cleaned[1:]}"
    if len(cleaned) == 10:
        return f"+91{cleaned}"
    return ""


TRAI_EARLIEST = time(9, 0)
TRAI_LATEST = time(21, 0)


def clamp_to_trai_window(start_t: time, end_t: time) -> Tuple[time, time]:
    """Keep any calling window inside TRAI's 9 AM - 9 PM limit for commercial calls."""
    return max(start_t, TRAI_EARLIEST), min(end_t, TRAI_LATEST)


async def check_recipient_eligibility(
    session: AsyncSession,
    organization_id: UUID,
    phone_number: str,
    window_start_str: str = "09:00:00",
    window_end_str: str = "19:00:00",
    caller_id: str = "",
    purpose: str = "promotional",
    dlt_template_id: str | None = None,
) -> Tuple[bool, str]:
    """
    Validates single recipient eligibility.
    Returns (is_eligible, failure_reason).
    """

    # 0. Unconditional V1 Release Gate: Outbound is prohibited in V1 (1.x.x)
    if settings.VERSION.startswith("1."):
        return False, "OUTBOUND_CALLS_DISABLED_IN_V1"

    # 1. Feature Flag & Kill Switch Check (V2+)
    outbound_enabled = settings.ENABLE_OUTBOUND_CAMPAIGNS or getattr(settings, "TELEPHONY_ENABLE_OUTBOUND_CALLS", False)
    kill_switch = settings.OUTBOUND_KILL_SWITCH or getattr(settings, "TELEPHONY_OUTBOUND_KILL_SWITCH", False)

    if not outbound_enabled:
        return False, "OUTBOUND_DISABLED_BY_FEATURE_FLAG"
    if kill_switch:
        return False, "GLOBAL_KILL_SWITCH_ACTIVE"

    # 2. E.164 Phone Normalization
    normalized = normalize_indian_phone(phone_number)
    if not normalized:
        return False, "INVALID_DID_FORMAT"

    # 3. Suppression / DNC Check
    supp_res = await session.execute(
        select(SuppressionRecord).where(
            SuppressionRecord.organization_id == organization_id,
            SuppressionRecord.phone_number == normalized,
        )
    )
    if supp_res.scalar_one_or_none():
        return False, "RECIPIENT_SUPPRESSED_OPT_OUT"

    # 4. Calling Window Check (India time). TRAI: promotional calls only between 9 AM and 9 PM,
    #    so no organization setting can widen the window beyond that.
    now_time = datetime.now(ZoneInfo("Asia/Kolkata")).time()
    try:
        start_t, end_t = clamp_to_trai_window(time.fromisoformat(window_start_str), time.fromisoformat(window_end_str))
        if not (start_t <= now_time <= end_t):
            return False, f"OUTSIDE_CALLING_WINDOW_{window_start_str}_TO_{window_end_str}"
    except ValueError:
        pass  # If invalid window format, proceed with default

    # 5. Telecom/privacy compliance gate: DLT, number series, consent, NCPR scrub, hours,
    #    suppression, AI disclosure, legal sign-off. All must pass (fails closed).
    from app.services.outbound_compliance import enforce
    gate = await enforce(
        session, organization_id, normalized, caller_id, purpose, dlt_template_id,
        path="campaign_eligibility", window_start=window_start_str, window_end=window_end_str,
    )
    if not gate.allowed:
        return False, gate.reason

    return True, "ELIGIBLE"


async def check_campaign_readiness(
    session: AsyncSession,
    organization_id: UUID,
    agent_id: UUID,
    caller_id: str,
) -> Tuple[bool, str]:
    """
    Validates campaign configuration readiness (agent active & caller ID authorized).
    """

    # 1. Check Agent Active
    agent_res = await session.execute(
        select(Agent).where(
            Agent.id == agent_id,
            Agent.organization_id == organization_id,
            Agent.is_active == True,
        )
    )
    if not agent_res.scalar_one_or_none():
        return False, "AGENT_INACTIVE_OR_NOT_FOUND"

    # 2. Check Caller ID Authorization
    phone_res = await session.execute(
        select(PhoneNumber).where(
            PhoneNumber.organization_id == organization_id,
            PhoneNumber.phone_number == caller_id,
            PhoneNumber.status == "active",
        )
    )
    if not phone_res.scalar_one_or_none():
        return False, "UNAUTHORIZED_OR_INACTIVE_CALLER_ID"

    return True, "CAMPAIGN_READY"
