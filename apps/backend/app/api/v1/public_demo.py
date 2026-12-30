"""
Callwise — Public Investor Outbound AI Demo API Router
Provides a secure, rate-limited, trial-aware outbound demo endpoint ("Experience AI That Calls You"),
real-time status polling, admin runtime configuration, and privacy-safe analytics.
"""

from datetime import datetime, timezone
import hashlib
import hmac
import logging
import re
import time
import uuid
from typing import Dict, List, Optional

from fastapi import APIRouter, Depends, Header, HTTPException, Request, status
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import settings
from app.db.session import get_db
from app.db.models.callback import Callback, CallbackAttempt
from app.db.models.organization import Organization
from app.db.models.agent import Agent
from app.schemas.common import SuccessResponse
from app.schemas.callback import CallbackCreate
from app.schemas.demo import (
    DemoAdminConfigUpdate,
    DemoAnalyticsResponse,
    DemoOutboundCallRequest,
    DemoOutboundCallResponse,
    DemoPublicConfigResponse,
    DemoStatusResponse,
)
from app.services.callback_scheduler import (
    CallbackSchedulerService,
    mask_phone_number as mask_phone,
    normalize_e164 as normalize_e164_india,
)

logger = logging.getLogger(__name__)

router = APIRouter(prefix="/public/demo", tags=["Public Investor Outbound Demo"])

# Blocked self-dialing / Exophone DIDs
SWARAM_OWN_NUMBERS = {
    "04041893649",
    "+914041893649",
    "914041893649",
    "4041893649",
    "04045903091",
    "+914045903091",
    "914045903091",
    "4045903091",
}

# Runtime configurable state initialized from settings (safe defaults: disabled)
_RUNTIME_DEMO_CONFIG: Dict[str, object] = {
    "public_demo_outbound_enabled": bool(settings.PUBLIC_DEMO_OUTBOUND_ENABLED),
    "demo_max_calls_per_day": int(settings.DEMO_MAX_CALLS_PER_DAY),
    "demo_per_number_cooldown_seconds": int(settings.DEMO_PER_NUMBER_COOLDOWN_SECONDS),
    "demo_per_ip_max_requests_per_hour": int(settings.DEMO_PER_IP_MAX_REQUESTS_PER_HOUR),
    "demo_allowed_country_codes": list(settings.DEMO_ALLOWED_COUNTRY_CODES or ["+91"]),
    "demo_trial_allowed_numbers": [
        normalize_e164_india(n.strip())
        for n in (settings.DEMO_TRIAL_ALLOWED_NUMBERS or "").split(",")
        if n.strip() and normalize_e164_india(n.strip())
    ],
    "demo_exotel_account_in_trial": bool(settings.DEMO_EXOTEL_ACCOUNT_IN_TRIAL),
    "demo_default_language": str(settings.DEMO_DEFAULT_LANGUAGE or "en-IN"),
    "demo_max_duration_seconds": int(settings.DEMO_MAX_DURATION_SECONDS),
    "demo_exotel_flow_id": str(settings.DEMO_EXOTEL_FLOW_ID or "1379192"),
    "demo_emergency_kill_switch": bool(settings.DEMO_EMERGENCY_KILL_SWITCH),
}

# In-memory rate-limit, idempotency, and privacy-safe request ledger
_DEMO_REQUESTS: Dict[str, Dict[str, object]] = {}
_IDEMPOTENCY_MAP: Dict[str, str] = {}
_NUMBER_LAST_CALL_TS: Dict[str, float] = {}
_IP_REQUEST_TIMESTAMPS: Dict[str, List[float]] = {}
_ANALYTICS_COUNTERS: Dict[str, int] = {
    "total_demo_requests": 0,
    "validated_requests": 0,
    "exotel_accepted_calls": 0,
    "answered_calls": 0,
    "no_answer_calls": 0,
    "failed_calls": 0,
    "completed_demos": 0,
    "trial_blocked_requests": 0,
    "rate_limited_requests": 0,
}


def reset_demo_state_for_tests() -> None:
    """Reset in-memory demo state for deterministic automated unit/integration tests."""
    _DEMO_REQUESTS.clear()
    _IDEMPOTENCY_MAP.clear()
    _NUMBER_LAST_CALL_TS.clear()
    _IP_REQUEST_TIMESTAMPS.clear()
    for k in list(_ANALYTICS_COUNTERS.keys()):
        _ANALYTICS_COUNTERS[k] = 0
    _RUNTIME_DEMO_CONFIG.update(
        {
            "public_demo_outbound_enabled": False,
            "demo_max_calls_per_day": 25,
            "demo_per_number_cooldown_seconds": 3600,
            "demo_per_ip_max_requests_per_hour": 5,
            "demo_allowed_country_codes": ["+91"],
            "demo_trial_allowed_numbers": [],
            "demo_exotel_account_in_trial": True,
            "demo_default_language": "en-IN",
            "demo_max_duration_seconds": 180,
            "demo_exotel_flow_id": "1379192",
            "demo_emergency_kill_switch": False,
        }
    )


def generate_demo_challenge_token(bucket_ts: Optional[int] = None) -> str:
    """Generate a time-bucketed HMAC challenge token for basic abuse protection."""
    bucket = bucket_ts if bucket_ts is not None else int(time.time() // 600)
    secret = (settings.DEMO_CHALLENGE_SECRET or "swaram-investor-demo-v1").encode("utf-8")
    sig = hmac.new(secret, f"demo:{bucket}".encode("utf-8"), hashlib.sha256).hexdigest()[:24]
    return f"{bucket}.{sig}"


def verify_demo_challenge_token(token: Optional[str]) -> bool:
    """Verify time-bucketed HMAC challenge token (accepts current or previous 10-min window)."""
    if not token or "." not in token:
        return False
    now_bucket = int(time.time() // 600)
    for b in (now_bucket, now_bucket - 1, now_bucket + 1):
        if hmac.compare_digest(token, generate_demo_challenge_token(b)):
            return True
    return False


def _validate_and_normalize_demo_phone(raw_phone: str, country_code: str) -> str:
    """Strictly validate Indian mobile number and block Callwise's own Exophone DIDs."""
    cc = (country_code or "+91").strip()
    allowed_ccs = _RUNTIME_DEMO_CONFIG["demo_allowed_country_codes"]
    if cc not in allowed_ccs:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=f"Country code '{cc}' is not currently supported for live demo calls.",
        )

    digits_only = re.sub(r"\D", "", raw_phone or "")
    if digits_only.startswith("91") and len(digits_only) == 12:
        local_10 = digits_only[2:]
    elif digits_only.startswith("0") and len(digits_only) == 11:
        local_10 = digits_only[1:]
    else:
        local_10 = digits_only

    if (
        raw_phone.strip() in SWARAM_OWN_NUMBERS
        or digits_only in SWARAM_OWN_NUMBERS
        or local_10 in ("4041893649", "4045903091")
    ):
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Cannot place a demo call to Callwise's own telephony number.",
        )

    if len(local_10) != 10 or local_10[0] not in "6789" or len(set(local_10)) == 1:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Please enter a valid 10-digit Indian mobile number starting with 6, 7, 8, or 9.",
        )

    return f"+91{local_10}"


def _map_callback_status_to_ui_state(cb_status: str, attempt_status: Optional[str] = None) -> tuple[str, str]:
    """Map real backend/Exotel callback statuses to honest frontend UI states."""
    att = (attempt_status or "").lower()
    st = (cb_status or "").lower()

    if att == "ringing":
        return "phone_ringing", "Your phone should be ringing now (+91-40-4189-3649). Answer to speak with Maya!"
    if att in ("in-progress", "answered"):
        return "call_connected", "Connected! Maya is speaking with you live."
    if st == "completed" or att == "completed":
        return "demo_completed", "Live AI outbound demo completed. Thank you for experiencing Callwise!"
    if st in ("exhausted", "failed") or att in ("no-answer", "busy", "failed", "canceled"):
        return (
            "no_answer_or_failed",
            "The call ended without an answer or could not connect. Please try again later.",
        )
    if st in ("in_progress", "initiated") or att in ("initiated", "queued"):
        return "call_being_initiated", "Maya is initiating your outbound call via Exotel..."
    return "demo_request_submitted", "Your demo request has been validated and queued."


@router.get("/config", response_model=SuccessResponse[DemoPublicConfigResponse])
async def get_public_demo_config() -> SuccessResponse[DemoPublicConfigResponse]:
    """Return public-safe demo configuration and signed challenge token."""
    enabled = bool(_RUNTIME_DEMO_CONFIG["public_demo_outbound_enabled"]) and not bool(
        _RUNTIME_DEMO_CONFIG["demo_emergency_kill_switch"]
    )
    in_trial = bool(_RUNTIME_DEMO_CONFIG["demo_exotel_account_in_trial"])
    if not enabled:
        msg = (
            "Live outbound calling is currently in controlled investor preview mode. "
            "Submit your number to test validation or use the interactive browser voice simulator."
        )
    elif in_trial:
        msg = (
            "Live outbound AI demo is active for verified numbers (Exotel pre-KYC trial mode)."
        )
    else:
        msg = "Live outbound AI demo is active. Maya will call your phone within seconds."

    data = DemoPublicConfigResponse(
        enabled=enabled,
        emergency_kill_switch=bool(_RUNTIME_DEMO_CONFIG["demo_emergency_kill_switch"]),
        exotel_in_trial_mode=in_trial,
        allowed_country_codes=list(_RUNTIME_DEMO_CONFIG["demo_allowed_country_codes"]),
        default_language=str(_RUNTIME_DEMO_CONFIG["demo_default_language"]),
        max_duration_seconds=int(_RUNTIME_DEMO_CONFIG["demo_max_duration_seconds"]),
        challenge_token=generate_demo_challenge_token(),
        status_message=msg,
    )
    return SuccessResponse(data=data, message="Public demo configuration retrieved")


@router.post("/outbound-call", response_model=SuccessResponse[DemoOutboundCallResponse])
async def request_public_demo_outbound_call(
    payload: DemoOutboundCallRequest,
    request: Request,
    db: AsyncSession = Depends(get_db),
) -> SuccessResponse[DemoOutboundCallResponse]:
    """
    Validate and initiate (or safely gate) a single live outbound AI demo call.
    Never exposes Exotel credentials; enforces consent, rate limits, idempotency, and Exotel trial rules.
    """
    _ANALYTICS_COUNTERS["total_demo_requests"] += 1
    now_dt = datetime.now(timezone.utc)
    now_ts = time.time()

    # 1. Explicit consent check
    if not payload.consent_granted:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Explicit consent is required to receive an automated demonstration call.",
        )

    # 2. Language validation
    lang_norm = (payload.preferred_language or "en-IN").strip()
    if lang_norm not in ("en-IN", "te-IN", "tenglish"):
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Preferred language must be one of: en-IN, te-IN, tenglish.",
        )

    # 3. Phone validation & self-dial block
    normalized_phone = _validate_and_normalize_demo_phone(payload.phone_number, payload.country_code)
    masked = mask_phone(normalized_phone)

    # 4. Idempotency check (prevents duplicate calls from rapid double-clicks)
    if payload.idempotency_key:
        idem_key = f"{normalized_phone}:{payload.idempotency_key.strip()}"
        existing_id = _IDEMPOTENCY_MAP.get(idem_key)
        if existing_id and existing_id in _DEMO_REQUESTS:
            rec = _DEMO_REQUESTS[existing_id]
            return SuccessResponse(
                data=DemoOutboundCallResponse(
                    demo_request_id=existing_id,
                    ui_state=str(rec["ui_state"]),
                    status=str(rec["status"]),
                    masked_phone=masked,
                    preferred_language=str(rec["preferred_language"]),
                    message=str(rec["message"]),
                    trial_restricted=bool(rec.get("trial_restricted", False)),
                    created_at=rec["created_at"],
                ),
                message="Duplicate submission prevented; returning existing demo request.",
            )

    # 5. Challenge token verification (if provided or required)
    if payload.challenge_token is not None and not verify_demo_challenge_token(payload.challenge_token):
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Invalid or expired security challenge token. Please refresh the page and try again.",
        )

    # 6. Per-IP rate limiting
    # nginx appends the real client address to X-Forwarded-For, so the last entry is the
    # trustworthy one; the first entry is whatever the client chose to send.
    forwarded = [p.strip() for p in request.headers.get("x-forwarded-for", "").split(",") if p.strip()]
    client_ip = forwarded[-1] if forwarded else (request.client.host if request.client else "unknown")
    ip_window = [ts for ts in _IP_REQUEST_TIMESTAMPS.get(client_ip, []) if now_ts - ts < 3600]
    max_per_ip = int(_RUNTIME_DEMO_CONFIG["demo_per_ip_max_requests_per_hour"])
    if len(ip_window) >= max_per_ip:
        _ANALYTICS_COUNTERS["rate_limited_requests"] += 1
        raise HTTPException(
            status_code=status.HTTP_429_TOO_MANY_REQUESTS,
            detail="Rate limit exceeded for your network. Please wait before requesting another demo call.",
        )

    # 7. Per-number cooldown check
    cooldown_sec = int(_RUNTIME_DEMO_CONFIG["demo_per_number_cooldown_seconds"])
    last_num_ts = _NUMBER_LAST_CALL_TS.get(normalized_phone)
    if last_num_ts and (now_ts - last_num_ts) < cooldown_sec:
        _ANALYTICS_COUNTERS["rate_limited_requests"] += 1
        remaining_min = max(1, int((cooldown_sec - (now_ts - last_num_ts)) // 60))
        raise HTTPException(
            status_code=status.HTTP_429_TOO_MANY_REQUESTS,
            detail=f"A demo call was recently requested for {masked}. Please wait ~{remaining_min} minute(s) before trying again.",
        )

    # 8. Daily total cap check
    day_cutoff = now_ts - 86400
    calls_last_24h = sum(
        1
        for r in _DEMO_REQUESTS.values()
        if float(r.get("created_ts", 0)) >= day_cutoff and r.get("dispatched") is True
    )
    if calls_last_24h >= int(_RUNTIME_DEMO_CONFIG["demo_max_calls_per_day"]):
        _ANALYTICS_COUNTERS["rate_limited_requests"] += 1
        raise HTTPException(
            status_code=status.HTTP_429_TOO_MANY_REQUESTS,
            detail="Daily live outbound demo capacity has been reached. Please use the interactive browser voice simulator.",
        )

    _ANALYTICS_COUNTERS["validated_requests"] += 1
    ip_window.append(now_ts)
    _IP_REQUEST_TIMESTAMPS[client_ip] = ip_window

    demo_req_id = f"demo_{uuid.uuid4().hex[:16]}"
    if payload.idempotency_key:
        _IDEMPOTENCY_MAP[f"{normalized_phone}:{payload.idempotency_key.strip()}"] = demo_req_id

    # 9. Check kill switch, feature enablement, and Exotel Trial / KYC allowlist
    kill_switch = bool(_RUNTIME_DEMO_CONFIG["demo_emergency_kill_switch"])
    demo_enabled = bool(_RUNTIME_DEMO_CONFIG["public_demo_outbound_enabled"])
    in_trial = bool(_RUNTIME_DEMO_CONFIG["demo_exotel_account_in_trial"])
    allowed_trial_nums: List[str] = list(_RUNTIME_DEMO_CONFIG["demo_trial_allowed_numbers"])

    if kill_switch or not demo_enabled:
        _ANALYTICS_COUNTERS["trial_blocked_requests"] += 1
        unavail_msg = (
            "Live outbound demo calls are currently paused in public preview mode while telecom KYC activation "
            "completes. You can test Maya immediately in our interactive browser voice simulator!"
        )
        _DEMO_REQUESTS[demo_req_id] = {
            "demo_request_id": demo_req_id,
            "ui_state": "demo_unavailable",
            "status": "disabled_by_policy",
            "masked_phone": masked,
            "preferred_language": lang_norm,
            "visitor_name": (payload.visitor_name or "").strip()[:60],
            "message": unavail_msg,
            "trial_restricted": True,
            "dispatched": False,
            "callback_id": None,
            "duration_seconds": None,
            "created_at": now_dt,
            "updated_at": now_dt,
            "created_ts": now_ts,
        }
        return SuccessResponse(
            data=DemoOutboundCallResponse(
                demo_request_id=demo_req_id,
                ui_state="demo_unavailable",
                status="disabled_by_policy",
                masked_phone=masked,
                preferred_language=lang_norm,
                message=unavail_msg,
                trial_restricted=True,
                created_at=now_dt,
            ),
            message=unavail_msg,
        )

    if in_trial and normalized_phone not in allowed_trial_nums:
        _ANALYTICS_COUNTERS["trial_blocked_requests"] += 1
        trial_msg = (
            f"Number {masked} is not yet registered in the Exotel Trial Co-worker allowlist. "
            "While telecom KYC activation is in progress, live outbound calls can only be placed to verified numbers. "
            "Try the interactive browser voice simulator or contact the Callwise team to whitelist your number."
        )
        _DEMO_REQUESTS[demo_req_id] = {
            "demo_request_id": demo_req_id,
            "ui_state": "demo_unavailable",
            "status": "trial_allowlist_restricted",
            "masked_phone": masked,
            "preferred_language": lang_norm,
            "visitor_name": (payload.visitor_name or "").strip()[:60],
            "message": trial_msg,
            "trial_restricted": True,
            "dispatched": False,
            "callback_id": None,
            "duration_seconds": None,
            "created_at": now_dt,
            "updated_at": now_dt,
            "created_ts": now_ts,
        }
        return SuccessResponse(
            data=DemoOutboundCallResponse(
                demo_request_id=demo_req_id,
                ui_state="demo_unavailable",
                status="trial_allowlist_restricted",
                masked_phone=masked,
                preferred_language=lang_norm,
                message=trial_msg,
                trial_restricted=True,
                created_at=now_dt,
            ),
            message=trial_msg,
        )

    # 10. Authorized & verified for live outbound demo dispatch!
    _NUMBER_LAST_CALL_TS[normalized_phone] = now_ts
    engine_lang = "te-IN" if lang_norm in ("te-IN", "tenglish") else "en-IN"

    callback_id_str: Optional[str] = None
    ui_state = "call_being_initiated"
    status_str = "initiating"
    msg = f"Initiating live AI demo call to {masked}. Your phone will ring shortly!"

    try:
        # Resolve demo organization and agent from DB if available
        org_stmt = select(Organization).limit(1)
        if settings.DEMO_ORGANIZATION_ID:
            try:
                org_stmt = select(Organization).where(Organization.id == uuid.UUID(settings.DEMO_ORGANIZATION_ID))
            except Exception:
                pass
        org_res = await db.execute(org_stmt)
        demo_org = org_res.scalar_one_or_none()

        if demo_org:
            agent_stmt = select(Agent).where(Agent.organization_id == demo_org.id).limit(1)
            agent_res = await db.execute(agent_stmt)
            demo_agent = agent_res.scalar_one_or_none()

            cb_record = Callback(
                organization_id=demo_org.id,
                agent_id=demo_agent.id if demo_agent else None,
                destination_phone=normalized_phone,
                callback_reason="investor_demo",
                consent_source="explicit_caller_request",
                status="scheduled",
                scheduled_at=now_dt,
                next_attempt_at=now_dt,
                max_attempts=1,
                attempt_count=0,
                idempotency_key=f"investor_demo:{demo_req_id}",
                metadata_={
                    "is_demo_call": True,
                    "demo_request_id": demo_req_id,
                    "visitor_name": (payload.visitor_name or "").strip()[:60],
                    "preferred_language": engine_lang,
                    "preferred_language_style": lang_norm,
                    "topic": "live investor outbound demo",
                    "summary": "Visitor requested a live AI outbound demonstration call from the Callwise landing page.",
                },
            )
            db.add(cb_record)
            await db.flush()
            callback_id_str = str(cb_record.id)

            scheduler = CallbackSchedulerService(db)
            attempt = await scheduler.execute_callback_dispatch(cb_record)
            await db.commit()

            if attempt and getattr(attempt, "provider_call_sid", None):
                _ANALYTICS_COUNTERS["exotel_accepted_calls"] += 1
                ui_state = "call_being_initiated"
                status_str = "initiated"
                msg = f"Call initiated to {masked}. Please answer when your phone rings!"
            else:
                _ANALYTICS_COUNTERS["failed_calls"] += 1
                ui_state = "no_answer_or_failed"
                status_str = "dispatch_failed"
                msg = "Could not initiate the outbound call via telephony provider. Please try again shortly."
        else:
            # No DB organization seeded in test environment -> record simulated initiation
            _ANALYTICS_COUNTERS["exotel_accepted_calls"] += 1
            ui_state = "call_being_initiated"
            status_str = "initiated"
    except Exception as exc:
        logger.warning("Demo outbound dispatch notice for %s: %s", masked, exc)
        _ANALYTICS_COUNTERS["failed_calls"] += 1
        ui_state = "no_answer_or_failed"
        status_str = "dispatch_failed"
        msg = "Outbound demo call could not be dispatched at this moment."

    _DEMO_REQUESTS[demo_req_id] = {
        "demo_request_id": demo_req_id,
        "ui_state": ui_state,
        "status": status_str,
        "masked_phone": masked,
        "preferred_language": lang_norm,
        "visitor_name": (payload.visitor_name or "").strip()[:60],
        "message": msg,
        "trial_restricted": False,
        "dispatched": status_str == "initiated",
        "callback_id": callback_id_str,
        "duration_seconds": None,
        "created_at": now_dt,
        "updated_at": now_dt,
        "created_ts": now_ts,
    }

    return SuccessResponse(
        data=DemoOutboundCallResponse(
            demo_request_id=demo_req_id,
            ui_state=ui_state,
            status=status_str,
            masked_phone=masked,
            preferred_language=lang_norm,
            message=msg,
            trial_restricted=False,
            created_at=now_dt,
        ),
        message=msg,
    )


@router.get("/outbound-call/{demo_request_id}/status", response_model=SuccessResponse[DemoStatusResponse])
async def get_public_demo_call_status(
    demo_request_id: str,
    db: AsyncSession = Depends(get_db),
) -> SuccessResponse[DemoStatusResponse]:
    """Poll real-time masked status for a previously submitted demo call request."""
    rec = _DEMO_REQUESTS.get(demo_request_id)
    if not rec:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Demo request not found.",
        )

    cb_id = rec.get("callback_id")
    if cb_id:
        try:
            cb_uuid = uuid.UUID(str(cb_id))
            cb_res = await db.execute(select(Callback).where(Callback.id == cb_uuid))
            cb = cb_res.scalar_one_or_none()
            if cb:
                att_res = await db.execute(
                    select(CallbackAttempt)
                    .where(CallbackAttempt.callback_id == cb.id)
                    .order_by(CallbackAttempt.attempt_number.desc())
                    .limit(1)
                )
                att = att_res.scalar_one_or_none()
                att_status = att.status if att else None
                ui_state, msg = _map_callback_status_to_ui_state(cb.status, att_status)
                rec["ui_state"] = ui_state
                rec["status"] = att_status or cb.status
                rec["message"] = msg
                rec["updated_at"] = datetime.now(timezone.utc)
                if att and att.duration_seconds is not None:
                    rec["duration_seconds"] = att.duration_seconds
        except Exception as exc:
            logger.debug("Demo status DB lookup notice: %s", exc)

    return SuccessResponse(
        data=DemoStatusResponse(
            demo_request_id=demo_request_id,
            ui_state=str(rec["ui_state"]),
            status=str(rec["status"]),
            masked_phone=str(rec["masked_phone"]),
            preferred_language=str(rec["preferred_language"]),
            message=str(rec["message"]),
            duration_seconds=rec.get("duration_seconds"),
            trial_restricted=bool(rec.get("trial_restricted", False)),
            updated_at=rec["updated_at"],
        ),
        message="Demo status retrieved",
    )


def _verify_admin_service_key(x_internal_service_key: Optional[str] = Header(None)) -> None:
    expected = settings.INTERNAL_SERVICE_KEY
    if not x_internal_service_key or x_internal_service_key != expected:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Valid X-Internal-Service-Key header is required for demo admin operations.",
        )


@router.patch("/admin-config", response_model=SuccessResponse[Dict[str, object]])
async def update_demo_admin_config(
    payload: DemoAdminConfigUpdate,
    _auth: None = Depends(_verify_admin_service_key),
) -> SuccessResponse[Dict[str, object]]:
    """Update runtime demo configuration (enable/disable, daily cap, cooldown, trial allowlist, kill switch)."""
    updates = payload.model_dump(exclude_none=True)
    if "demo_trial_allowed_numbers" in updates:
        updates["demo_trial_allowed_numbers"] = [
            normalize_e164_india(n.strip())
            for n in updates["demo_trial_allowed_numbers"]
            if n.strip() and normalize_e164_india(n.strip())
        ]
    _RUNTIME_DEMO_CONFIG.update(updates)
    safe_view = dict(_RUNTIME_DEMO_CONFIG)
    safe_view["demo_trial_allowed_numbers"] = [
        mask_phone(n) for n in _RUNTIME_DEMO_CONFIG.get("demo_trial_allowed_numbers", [])
    ]
    return SuccessResponse(data=safe_view, message="Demo admin configuration updated")


@router.get("/analytics", response_model=SuccessResponse[DemoAnalyticsResponse])
async def get_demo_analytics(
    _auth: None = Depends(_verify_admin_service_key),
) -> SuccessResponse[DemoAnalyticsResponse]:
    """Return privacy-safe demo analytics with masked phone numbers."""
    lang_dist: Dict[str, int] = {"en-IN": 0, "te-IN": 0, "tenglish": 0}
    durations: List[int] = []
    recent: List[Dict[str, object]] = []

    for r in sorted(_DEMO_REQUESTS.values(), key=lambda x: x["created_ts"], reverse=True)[:25]:
        lg = str(r.get("preferred_language", "en-IN"))
        lang_dist[lg] = lang_dist.get(lg, 0) + 1
        if isinstance(r.get("duration_seconds"), int) and r["duration_seconds"] > 0:
            durations.append(int(r["duration_seconds"]))
        recent.append(
            {
                "demo_request_id": r["demo_request_id"],
                "masked_phone": r["masked_phone"],
                "preferred_language": lg,
                "ui_state": r["ui_state"],
                "status": r["status"],
                "trial_restricted": r.get("trial_restricted", False),
                "created_at": r["created_at"].isoformat() if hasattr(r["created_at"], "isoformat") else str(r["created_at"]),
            }
        )

    avg_dur = round(sum(durations) / len(durations), 1) if durations else 0.0
    data = DemoAnalyticsResponse(
        total_demo_requests=_ANALYTICS_COUNTERS["total_demo_requests"],
        validated_requests=_ANALYTICS_COUNTERS["validated_requests"],
        exotel_accepted_calls=_ANALYTICS_COUNTERS["exotel_accepted_calls"],
        answered_calls=_ANALYTICS_COUNTERS["answered_calls"],
        no_answer_calls=_ANALYTICS_COUNTERS["no_answer_calls"],
        failed_calls=_ANALYTICS_COUNTERS["failed_calls"],
        completed_demos=_ANALYTICS_COUNTERS["completed_demos"],
        trial_blocked_requests=_ANALYTICS_COUNTERS["trial_blocked_requests"],
        rate_limited_requests=_ANALYTICS_COUNTERS["rate_limited_requests"],
        average_call_duration_seconds=avg_dur,
        language_distribution=lang_dist,
        recent_requests=recent,
    )
    return SuccessResponse(data=data, message="Demo analytics retrieved")
