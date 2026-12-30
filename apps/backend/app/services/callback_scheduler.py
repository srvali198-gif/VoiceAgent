"""
Callwise — AI Callback Scheduler Service
Durable scheduled callbacks, atomic worker claiming (SKIP LOCKED),
Exotel outbound integration, retry policies, and eligibility safeguards.
"""

from datetime import datetime, timezone, timedelta
from typing import Any, Dict, List, Optional, Tuple
from uuid import UUID, uuid4
import asyncio
import re
import zoneinfo
import httpx
from sqlalchemy import select, func, and_, or_, text
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import selectinload

from app.core.config import settings as app_settings
from app.core.logging import logger
from app.db.models.callback import (
    OrganizationCallbackSettings,
    Callback,
    CallbackAttempt,
    CallbackSuppression,
)
from app.db.models.call import Call
from app.db.models.phone import PhoneNumber
from app.schemas.callback import (
    CallbackCreate,
    CallbackSettingsUpdate,
    CallbackStatsResponse,
)

ALLOWED_CALLBACK_REASONS = {
    "customer_requested",
    "missed_call",
    "retry",
    "manual_staff_request",
    "lead_followup",          # outbound list (CSV) of people who gave their number and agreed to be called
}
ALLOWED_CONSENT_SOURCES = {
    "explicit_caller_request",
    "missed_call_policy",
    "manual_staff_request",
    "lead_consent",           # staff confirmed every person on the uploaded list agreed to be called
}
LEAD_FOLLOWUP_REASON = "lead_followup"
PROHIBITED_MARKETING_KEYWORDS = {
    "marketing",
    "campaign",
    "promotional",
    "cold_call",
    "bulk",
    "blast",
}


def normalize_e164(phone: str) -> str:
    """Normalize phone number to E.164 format (+91 for 10-digit Indian numbers)."""
    cleaned = re.sub(r"[^\d+]", "", phone.strip())
    if cleaned.startswith("+"):
        return cleaned
    if cleaned.startswith("0") and len(cleaned) == 11:
        return "+91" + cleaned[1:]
    if len(cleaned) == 10:
        return "+91" + cleaned
    if len(cleaned) == 12 and cleaned.startswith("91"):
        return "+" + cleaned
    return cleaned if cleaned.startswith("+") else f"+{cleaned}"


def mask_phone_number(phone: Optional[str]) -> str:
    """Mask phone number preserving only country prefix and last 4 digits (e.g. +91******1040)."""
    if not phone:
        return "****"
    norm = normalize_e164(phone)
    if len(norm) <= 4:
        return "****"
    last4 = norm[-4:]
    if norm.startswith("+91") and len(norm) >= 13:
        return f"+91******{last4}"
    prefix = norm[:3] if norm.startswith("+") else ""
    masked_len = max(4, len(norm) - len(prefix) - 4)
    return f"{prefix}{'*' * masked_len}{last4}"


class CallbackSchedulerService:
    """Core domain logic for scheduled callbacks, retries, and telephony dispatch."""

    def __init__(self, db: AsyncSession):
        self.db = db

    # --------------------------------------------------------------------------
    # 1. Settings Management
    # --------------------------------------------------------------------------
    async def get_or_create_settings(self, organization_id: UUID) -> OrganizationCallbackSettings:
        stmt = select(OrganizationCallbackSettings).where(
            OrganizationCallbackSettings.organization_id == organization_id
        )
        res = await self.db.execute(stmt)
        record = res.scalar_one_or_none()
        if not record:
            record = OrganizationCallbackSettings(
                organization_id=organization_id,
                enabled=False,
                missed_call_callback_enabled=False,
                initial_delay_minutes=5,
                retry_delays_minutes=[10],
                max_attempts=2,
                calling_hours_start="09:00",
                calling_hours_end="19:00",
                timezone="Asia/Kolkata",
                allowed_days=[1, 2, 3, 4, 5, 6],
                retry_on_no_answer=True,
                retry_on_busy=True,
                retry_on_failure=True,
                workflow_type="maya",
            )
            self.db.add(record)
            await self.db.flush()
        return record

    async def update_settings(
        self, organization_id: UUID, payload: CallbackSettingsUpdate
    ) -> OrganizationCallbackSettings:
        cfg = await self.get_or_create_settings(organization_id)
        update_data = payload.model_dump(exclude_unset=True)
        for k, v in update_data.items():
            if v is not None:
                setattr(cfg, k, v)
        await self.db.flush()
        return cfg

    # --------------------------------------------------------------------------
    # 2. Eligibility & Safeguards
    # --------------------------------------------------------------------------
    async def check_eligibility(
        self,
        organization_id: UUID,
        destination_phone: str,
        reason: str,
        consent_source: str,
        cfg: Optional[OrganizationCallbackSettings] = None,
    ) -> Tuple[bool, Optional[str]]:
        """
        Validates whether a callback can legally and safely be scheduled.
        Returns: (is_eligible, error_reason)
        """
        if not cfg:
            cfg = await self.get_or_create_settings(organization_id)

        # A0. Prevent outbound marketing campaigns from using callback mechanism
        reason_clean = (reason or "").strip().lower()
        consent_clean = (consent_source or "").strip().lower()
        if (
            any(kw in reason_clean for kw in PROHIBITED_MARKETING_KEYWORDS)
            or any(kw in consent_clean for kw in PROHIBITED_MARKETING_KEYWORDS)
            or reason_clean not in ALLOWED_CALLBACK_REASONS
            or consent_clean not in ALLOWED_CONSENT_SOURCES
        ):
            return False, "MARKETING_CAMPAIGN_PROHIBITED"

        # A. Explicit organization-level activation check
        if reason_clean == "missed_call" and not (cfg.enabled and cfg.missed_call_callback_enabled):
            return False, "MISSED_CALL_CALLBACK_DISABLED"
        if not cfg.enabled and reason_clean != LEAD_FOLLOWUP_REASON:
            return False, "CALLBACK_FEATURE_DISABLED"

        # B. Number format validation
        norm_phone = normalize_e164(destination_phone)
        if len(norm_phone) < 10 or not norm_phone.startswith("+"):
            return False, "INVALID_PHONE_NUMBER"

        # C. Opt-out suppression check
        supp_stmt = select(CallbackSuppression).where(
            CallbackSuppression.organization_id == organization_id,
            CallbackSuppression.phone_number == norm_phone,
        )
        supp_res = await self.db.execute(supp_stmt)
        if supp_res.scalar_one_or_none():
            return False, "DESTINATION_OPTED_OUT_OR_SUPPRESSED"

        # D. Organization DID / Self-Calling check
        did_stmt = select(PhoneNumber).where(
            PhoneNumber.organization_id == organization_id
        )
        dids = (await self.db.execute(did_stmt)).scalars().all()
        for d in dids:
            if d.phone_number and normalize_e164(d.phone_number) == norm_phone:
                return False, "CANNOT_CALLBACK_ORGANIZATION_OWN_DID"
        # Check active system DID
        if norm_phone in ("+914041893649", "+914045903091"):
            return False, "CANNOT_CALLBACK_SYSTEM_INBOUND_DID"

        # E. Duplicate active callback prevention
        dup_stmt = select(Callback).where(
            Callback.organization_id == organization_id,
            Callback.destination_phone == norm_phone,
            Callback.status.in_(["scheduled", "processing", "calling"]),
        )
        existing = (await self.db.execute(dup_stmt)).scalar_one_or_none()
        if existing:
            return False, "ACTIVE_CALLBACK_ALREADY_SCHEDULED"

        return True, None

    def calculate_permitted_calling_window(
        self,
        target_time: datetime,
        cfg: OrganizationCallbackSettings,
    ) -> datetime:
        """
        Adjusts target_time into permitted calling hours if outside the window.
        Respects timezone, allowed days, and start/end hours.
        """
        try:
            tz = zoneinfo.ZoneInfo(cfg.timezone or "Asia/Kolkata")
        except Exception:
            tz = zoneinfo.ZoneInfo("Asia/Kolkata")

        # Convert target_time to org local timezone
        if target_time.tzinfo is None:
            local_target = target_time.replace(tzinfo=timezone.utc).astimezone(tz)
        else:
            local_target = target_time.astimezone(tz)

        start_str = cfg.calling_hours_start or "09:00"
        end_str = cfg.calling_hours_end or "19:00"
        start_h, start_m = map(int, start_str.split(":"))
        end_h, end_m = map(int, end_str.split(":"))
        # TRAI: never call before 9 AM or after 9 PM, whatever the organization setting says.
        if (start_h, start_m) < (9, 0):
            start_h, start_m = 9, 0
        if (end_h, end_m) > (21, 0):
            end_h, end_m = 21, 0
        allowed_days = cfg.allowed_days if cfg.allowed_days is not None else [1, 2, 3, 4, 5, 6]

        current = local_target
        # Look ahead up to 7 days for the next permitted calling slot
        for _ in range(7):
            iso_weekday = current.isoweekday()  # 1=Mon, 7=Sun
            if iso_weekday in allowed_days:
                window_start = current.replace(hour=start_h, minute=start_m, second=0, microsecond=0)
                window_end = current.replace(hour=end_h, minute=end_m, second=0, microsecond=0)

                if current < window_start:
                    return window_start.astimezone(timezone.utc)
                elif current <= window_end:
                    return current.astimezone(timezone.utc)
            # Advance to next day at window_start
            current = (current + timedelta(days=1)).replace(hour=start_h, minute=start_m, second=0, microsecond=0)

        return current.astimezone(timezone.utc)

    # --------------------------------------------------------------------------
    # 3. Schedule Callback
    # --------------------------------------------------------------------------
    async def schedule_callback(
        self,
        organization_id: UUID,
        payload: CallbackCreate,
        call_id: Optional[UUID] = None,
    ) -> Tuple[Optional[Callback], Optional[str]]:
        """
        Schedules a persistent callback job with idempotency and compliance checks.
        """
        # Resolve destination phone
        dest_phone = payload.destination_phone
        agent_id = payload.agent_id

        if not dest_phone and call_id:
            call_res = await self.db.execute(select(Call).where(Call.id == call_id, Call.organization_id == organization_id))
            call_obj = call_res.scalar_one_or_none()
            if call_obj:
                dest_phone = call_obj.caller_number
                agent_id = agent_id or call_obj.agent_id

        if not dest_phone:
            return None, "DESTINATION_PHONE_REQUIRED"

        # Prevent outbound marketing campaigns from using callback metadata
        meta_str = str(payload.metadata or {}).lower()
        if any(kw in meta_str for kw in PROHIBITED_MARKETING_KEYWORDS):
            return None, "MARKETING_CAMPAIGN_PROHIBITED"

        norm_phone = normalize_e164(dest_phone)

        cfg = await self.get_or_create_settings(organization_id)

        # Eligibility check
        eligible, err = await self.check_eligibility(
            organization_id=organization_id,
            destination_phone=norm_phone,
            reason=payload.callback_reason,
            consent_source=payload.consent_source,
            cfg=cfg,
        )
        if not eligible:
            return None, err

        now_utc = datetime.now(timezone.utc)

        # Compute next attempt time
        delay_minutes = (
            payload.delay_minutes
            if payload.delay_minutes is not None
            else (cfg.initial_delay_minutes if cfg.initial_delay_minutes is not None else 5)
        )
        if payload.requested_time and payload.requested_time > now_utc:
            proposed_time = payload.requested_time
        else:
            proposed_time = now_utc + timedelta(minutes=delay_minutes)

        # Enforce calling hours
        next_attempt_at = self.calculate_permitted_calling_window(proposed_time, cfg)

        # Generate idempotency key
        idem_key = payload.metadata.get("idempotency_key") or f"{organization_id}:{norm_phone}:{int(proposed_time.timestamp())}"

        effective_max_attempts = (
            payload.max_attempts
            if payload.max_attempts is not None
            else (cfg.max_attempts or 2)
        )

        cb = Callback(
            organization_id=organization_id,
            call_id=call_id,
            agent_id=agent_id,
            destination_phone=norm_phone,
            callback_reason=payload.callback_reason,
            consent_source=payload.consent_source,
            status="scheduled",
            requested_time=payload.requested_time,
            scheduled_at=now_utc,
            next_attempt_at=next_attempt_at,
            attempt_count=0,
            max_attempts=effective_max_attempts,
            idempotency_key=idem_key,
            metadata_=payload.metadata,
        )
        self.db.add(cb)
        await self.db.flush()
        logger.info(
            f"Scheduled callback {cb.id} for {mask_phone_number(norm_phone)} at {next_attempt_at.isoformat()} (Org {organization_id}, max_attempts={effective_max_attempts})"
        )
        return cb, None

    # --------------------------------------------------------------------------
    # 4. Missed Call Ingest
    # --------------------------------------------------------------------------
    async def process_missed_call(
        self, organization_id: UUID, call_id: UUID, caller_number: str
    ) -> Optional[Callback]:
        """Auto-triggers callback if missed call policy is active."""
        cfg = await self.get_or_create_settings(organization_id)
        if not (cfg.enabled and cfg.missed_call_callback_enabled):
            return None

        cb, err = await self.schedule_callback(
            organization_id=organization_id,
            payload=CallbackCreate(
                destination_phone=caller_number,
                callback_reason="missed_call",
                consent_source="missed_call_policy",
                metadata={"source_call_id": str(call_id)},
            ),
            call_id=call_id,
        )
        if err:
            logger.warning(f"Missed call callback skipped for {mask_phone_number(caller_number)}: {err}")
        return cb

    # --------------------------------------------------------------------------
    # 5. Worker Atomic Claim (SKIP LOCKED)
    # --------------------------------------------------------------------------
    async def claim_due_callbacks(
        self,
        batch_size: int = 5,
        worker_id: str = "worker-1",
        enforce_global_flag: bool = False,
    ) -> List[Callback]:
        """
        Atomically selects and leases callbacks that are due.
        Uses SELECT FOR UPDATE SKIP LOCKED to prevent duplicate execution across replicas.
        Strictly refuses to claim any jobs when global CALLBACK_ENABLED is False (when enforce_global_flag=True)
        or when organization callback settings are disabled.
        """
        if enforce_global_flag and not getattr(app_settings, "CALLBACK_ENABLED", False):
            return []

        now_utc = datetime.now(timezone.utc)
        stmt = (
            select(Callback)
            .outerjoin(
                OrganizationCallbackSettings,
                OrganizationCallbackSettings.organization_id == Callback.organization_id,
            )
            .where(
                Callback.status == "scheduled",
                Callback.next_attempt_at <= now_utc,
                or_(
                    OrganizationCallbackSettings.enabled.is_(True),
                    OrganizationCallbackSettings.id.is_(None),
                    Callback.callback_reason == LEAD_FOLLOWUP_REASON,
                ),
            )
            .order_by(Callback.next_attempt_at)
            .with_for_update(of=Callback, skip_locked=True)
            .limit(batch_size)
        )
        res = await self.db.execute(stmt)
        due_items = list(res.scalars().all())

        # Outbound lists: at most OUTBOUND_MAX_CONCURRENT_CALLS live calls per organization.
        # Calls stuck without a status update for 15 min no longer count.
        lead_items = [c for c in due_items if c.callback_reason == LEAD_FOLLOWUP_REASON]
        if lead_items:
            cap = max(1, int(getattr(app_settings, "OUTBOUND_MAX_CONCURRENT_CALLS", 2)))
            recent = now_utc - timedelta(minutes=15)
            busy_rows = (
                await self.db.execute(
                    select(Callback.organization_id, func.count())
                    .where(
                        Callback.callback_reason == LEAD_FOLLOWUP_REASON,
                        Callback.status.in_(["processing", "calling"]),
                        Callback.claimed_at >= recent,
                    )
                    .group_by(Callback.organization_id)
                )
            ).all()
            busy = {org: n for org, n in busy_rows}
            keep = []
            for item in due_items:
                if item.callback_reason == LEAD_FOLLOWUP_REASON:
                    if busy.get(item.organization_id, 0) >= cap:
                        continue  # stays 'scheduled'; picked up on a later tick
                    busy[item.organization_id] = busy.get(item.organization_id, 0) + 1
                keep.append(item)
            due_items = keep

        for item in due_items:
            item.status = "processing"
            item.claimed_at = now_utc
            item.claimed_by = worker_id

        await self.db.flush()
        return due_items

    # --------------------------------------------------------------------------
    # 6. Execute Callback
    # --------------------------------------------------------------------------
    async def execute_callback(
        self,
        callback: Callback,
        exotel_client: Optional[Any] = None,
        enforce_global_flag: bool = False,
    ) -> CallbackAttempt:
        """
        Submits outbound call via Exotel API and records attempt history.
        """
        now_utc = datetime.now(timezone.utc)
        attempt_num = (callback.attempt_count or 0) + 1

        attempt = CallbackAttempt(
            callback_id=callback.id,
            organization_id=callback.organization_id,
            attempt_number=attempt_num,
            status="initiated",
            started_at=now_utc,
            metadata_={"workflow": "maya_callback"},
        )
        self.db.add(attempt)
        callback.attempt_count = attempt_num
        callback.status = "calling"

        # Dispatch via Exotel REST API
        call_sid = None
        error_code = None
        masked_dest = mask_phone_number(callback.destination_phone)
        try:
            if enforce_global_flag and not getattr(app_settings, "CALLBACK_ENABLED", False):
                raise RuntimeError("CALLBACK_FEATURE_DISABLED: Global CALLBACK_ENABLED is False")

            # Telecom/privacy compliance gate: every outbound dial, real or not, must pass all gates.
            from app.services.outbound_compliance import enforce as enforce_outbound_compliance
            gate = await enforce_outbound_compliance(
                self.db, callback.organization_id, callback.destination_phone,
                app_settings.EXOTEL_EXOPHONE or app_settings.EXOTEL_CALLER_ID or "",
                "service", getattr(app_settings, "OUTBOUND_CALLBACK_DLT_TEMPLATE_ID", "") or None,
                path="callback_scheduler",
            )
            if not gate.allowed:
                error_code = gate.reason
                raise RuntimeError(f"{gate.reason}: failed gates {','.join(gate.failures)}")

            from app.services.credits import can_accept_call
            if not await can_accept_call(self.db, callback.organization_id):
                raise RuntimeError("CREDITS_EXHAUSTED: organization credit balance is below the allowed limit")

            # Use the credentials of the account the callback is placed from (not a hard-coded account).
            auth = app_settings.get_exotel_auth(app_settings.EXOTEL_ACCOUNT_SID or None)
            if not auth and app_settings.EXOTEL_API_KEY and app_settings.EXOTEL_API_TOKEN:
                auth = (app_settings.EXOTEL_API_KEY, app_settings.EXOTEL_API_TOKEN)

            caller_id = (
                app_settings.EXOTEL_EXOPHONE
                or app_settings.EXOTEL_CALLER_ID
                or "04041893649"
            )
            account_sid = app_settings.EXOTEL_ACCOUNT_SID or "eduvoice2"
            flow_id = getattr(app_settings, "EXOTEL_CALLBACK_FLOW_ID", "1379192") or "1379192"
            public_base = (
                getattr(app_settings, "PUBLIC_WEBHOOK_BASE_URL", "https://callwise.in")
                or "https://callwise.in"
            ).rstrip("/")
            status_cb_url = (
                f"{public_base}/api/backend/organizations/{callback.organization_id}/callbacks/exotel-status-webhook"
            )
            webhook_secret = (getattr(app_settings, "EXOTEL_WEBHOOK_SECRET", "") or "").strip()
            if webhook_secret:
                # Exotel does not sign status callbacks; a shared token in the URL lets the
                # webhook reject forged status updates.
                from urllib.parse import quote
                status_cb_url = f"{status_cb_url}?token={quote(webhook_secret, safe='')}"
            flow_url = f"http://my.exotel.com/{account_sid}/exoml/start_voice/{flow_id}"

            # If mock or client injected, use client
            if exotel_client and hasattr(exotel_client, "initiate_callback"):
                call_sid = await exotel_client.initiate_callback(
                    to_phone=callback.destination_phone,
                    caller_id=caller_id,
                )
            elif auth and auth[0] and auth[1] and getattr(app_settings, "CALLBACK_ENABLED", False):
                # Real Exotel Outbound Call Initiation Endpoint (eduvoice2)
                base_url = (app_settings.EXOTEL_BASE_URL or "https://api.exotel.com").rstrip("/")
                connect_url = f"{base_url}/v1/Accounts/{account_sid}/Calls/connect.json"
                form_payload = {
                    "From": callback.destination_phone,
                    "CallerId": caller_id,
                    "Url": flow_url,
                    "CallType": "trans",
                    "Record": "true",
                    "StatusCallback": status_cb_url,
                    "StatusCallbackContentType": "application/json",
                    "CustomField": f"callback:{callback.id}",
                }
                async with httpx.AsyncClient(timeout=15.0) as client:
                    resp = await client.post(
                        connect_url,
                        data=form_payload,
                        auth=(auth[0], auth[1]),
                        headers={"Accept": "application/json"},
                    )
                    if resp.status_code not in (200, 201, 202):
                        raise RuntimeError(f"Exotel HTTP {resp.status_code}: {resp.text[:200]}")
                    resp_json = resp.json()
                    call_data = resp_json.get("Call") or resp_json.get("call") or resp_json
                    call_sid = call_data.get("Sid") or call_data.get("sid")
                    if not call_sid:
                        raise RuntimeError("Exotel response missing Call.Sid")
                logger.info(
                    f"Initiated live Exotel callback {callback.id} to {masked_dest}: Provider SID {call_sid}"
                )
            else:
                # Deterministic test fallback when live credentials or CALLBACK_ENABLED are inactive
                call_sid = f"mock_exotel_{uuid4().hex[:16]}"
                logger.info(
                    f"Initiated simulated Exotel callback {callback.id} to {masked_dest}: Provider SID {call_sid}"
                )

            attempt.provider_call_sid = call_sid
            callback.last_provider_call_sid = call_sid
            callback.last_attempt_status = "initiated"

        except Exception as e:
            error_code = str(e).split(":", 1)[0] if str(e).startswith("OUTBOUND_COMPLIANCE_") else "CALL_DISPATCH_FAILED"
            logger.error(f"Failed to initiate callback for {callback.id} ({masked_dest}): {e}")
            attempt.status = "failed"
            attempt.error_code = error_code
            callback.last_error_code = error_code
            callback.last_attempt_status = "failed"
            if callback.attempt_count >= callback.max_attempts:
                callback.status = "failed"
                callback.completed_at = now_utc
                attempt.next_retry_decision = "permanent_failure"

        await self.db.flush()
        return attempt

    # --------------------------------------------------------------------------
    # 7. Status Webhook & Retry Decision
    # --------------------------------------------------------------------------
    async def handle_provider_status_webhook(
        self,
        provider_call_sid: str,
        status: str,
        duration_seconds: int = 0,
        recording_url: Optional[str] = None,
    ) -> Optional[Callback]:
        """
        Processes Exotel webhook status callback.
        Decides retry or completion based on configurable organization retry policy.
        """
        now_utc = datetime.now(timezone.utc)

        # Lookup attempt by provider Call SID
        stmt = select(CallbackAttempt).where(CallbackAttempt.provider_call_sid == provider_call_sid)
        res = await self.db.execute(stmt)
        attempt = res.scalar_one_or_none()
        if not attempt:
            logger.warning(f"No callback attempt found for Exotel SID: {provider_call_sid}")
            return None

        cb_stmt = select(Callback).where(Callback.id == attempt.callback_id)
        callback = (await self.db.execute(cb_stmt)).scalar_one()
        cfg = await self.get_or_create_settings(callback.organization_id)

        norm_status = status.lower().replace("-", "_")
        if norm_status in ("completed", "answered"):
            attempt.status = "answered"
        elif norm_status in ("initiated", "ringing", "no_answer", "busy", "failed", "canceled"):
            attempt.status = norm_status
        else:
            attempt.status = "failed"
        attempt.duration_seconds = max(attempt.duration_seconds or 0, duration_seconds or 0)
        attempt.ended_at = now_utc
        if recording_url:
            attempt.metadata_ = attempt.metadata_ or {}
            attempt.metadata_["recording_url"] = recording_url
            try:
                call_stmt = select(Call).where(
                    Call.organization_id == callback.organization_id,
                    Call.provider_call_id == provider_call_sid,
                )
                call_obj = (await self.db.execute(call_stmt)).scalar_one_or_none()
                if call_obj and not call_obj.recording_url:
                    call_obj.recording_url = recording_url
            except Exception:
                pass

        callback.last_attempt_status = norm_status

        # A. Success / Answered
        if norm_status in ("completed", "answered"):
            callback.status = "completed"
            callback.completed_at = now_utc
            attempt.next_retry_decision = "completed"
            logger.info(f"Callback {callback.id} successfully answered and completed.")

        # B. Unanswered / Busy / Failed -> Retry Policy
        else:
            can_retry = (
                (norm_status == "no_answer" and cfg.retry_on_no_answer)
                or (norm_status == "busy" and cfg.retry_on_busy)
                or (norm_status in ("failed", "temporary_failure") and cfg.retry_on_failure)
            )

            if can_retry and callback.attempt_count < callback.max_attempts:
                # Calculate delay for this retry attempt
                # e.g., attempt 1 -> index 0 in retry_delays_minutes
                retry_index = min(callback.attempt_count - 1, len(cfg.retry_delays_minutes) - 1)
                retry_minutes = cfg.retry_delays_minutes[retry_index] if cfg.retry_delays_minutes else 10

                proposed_time = now_utc + timedelta(minutes=retry_minutes)
                next_time = self.calculate_permitted_calling_window(proposed_time, cfg)

                callback.status = "scheduled"
                callback.next_attempt_at = next_time
                attempt.next_retry_decision = "retry_scheduled"
                logger.info(
                    f"Callback {callback.id} scheduled retry #{callback.attempt_count + 1} at {next_time.isoformat()} (Delay {retry_minutes}m)"
                )
            else:
                callback.status = "callback_exhausted"
                callback.completed_at = now_utc
                attempt.next_retry_decision = "exhausted"
                logger.info(f"Callback {callback.id} exhausted all attempts (Status: {norm_status}).")

        await self.db.flush()
        return callback

    # --------------------------------------------------------------------------
    # 8. Cancellation
    # --------------------------------------------------------------------------
    async def cancel_callback(
        self, organization_id: UUID, callback_id: UUID, reason: str = "canceled_by_user"
    ) -> Optional[Callback]:
        stmt = select(Callback).where(
            Callback.id == callback_id,
            Callback.organization_id == organization_id,
        )
        cb = (await self.db.execute(stmt)).scalar_one_or_none()
        if not cb:
            return None

        if cb.status in ("completed", "callback_exhausted", "canceled"):
            return cb  # Already terminal

        cb.status = "canceled"
        cb.completed_at = datetime.now(timezone.utc)
        cb.metadata_["cancel_reason"] = reason
        await self.db.flush()
        return cb

    # --------------------------------------------------------------------------
    # 9. Observability & Stats
    # --------------------------------------------------------------------------
    async def get_stats(self, organization_id: UUID) -> CallbackStatsResponse:
        """Computes aggregate analytics while protecting caller privacy."""
        stmt = select(
            func.count(Callback.id).label("total"),
            func.count(Callback.id).filter(Callback.status == "completed").label("completed"),
            func.count(Callback.id).filter(Callback.status == "callback_exhausted").label("exhausted"),
            func.count(Callback.id).filter(Callback.status == "canceled").label("canceled"),
            func.count(Callback.id).filter(Callback.status == "scheduled").label("pending"),
            func.count(Callback.id).filter(Callback.status.in_(["processing", "calling"])).label("in_progress"),
            func.count(Callback.id).filter(Callback.callback_reason == "customer_requested").label("requested"),
            func.count(Callback.id).filter(Callback.callback_reason == "missed_call").label("missed"),
        ).where(Callback.organization_id == organization_id)

        res = (await self.db.execute(stmt)).one()
        total = res.total or 0
        completed = res.completed or 0
        exhausted = res.exhausted or 0

        # Attempt stats for answer rates
        att_stmt = select(
            func.count(CallbackAttempt.id).label("total_attempts"),
            func.count(CallbackAttempt.id).filter(CallbackAttempt.status.in_(["answered", "completed"])).label("answered"),
            func.count(CallbackAttempt.id).filter(CallbackAttempt.status == "no_answer").label("no_answer"),
            func.count(CallbackAttempt.id).filter(CallbackAttempt.status == "busy").label("busy"),
            func.avg(CallbackAttempt.duration_seconds).filter(CallbackAttempt.duration_seconds > 0).label("avg_dur"),
        ).where(CallbackAttempt.organization_id == organization_id)

        att_res = (await self.db.execute(att_stmt)).one()
        tot_att = att_res.total_attempts or 0
        ans_att = att_res.answered or 0
        no_ans = att_res.no_answer or 0
        busy = att_res.busy or 0
        avg_dur = float(att_res.avg_dur or 0.0)

        ans_rate = round((ans_att / tot_att * 100.0), 1) if tot_att > 0 else 0.0
        no_ans_rate = round((no_ans / tot_att * 100.0), 1) if tot_att > 0 else 0.0
        busy_rate = round((busy / tot_att * 100.0), 1) if tot_att > 0 else 0.0

        return CallbackStatsResponse(
            total_scheduled=total,
            total_completed=completed,
            total_exhausted=exhausted,
            total_canceled=res.canceled or 0,
            pending_due=res.pending or 0,
            in_progress=res.in_progress or 0,
            customer_requested=res.requested or 0,
            missed_call_triggered=res.missed or 0,
            answer_rate_pct=ans_rate,
            no_answer_rate_pct=no_ans_rate,
            busy_rate_pct=busy_rate,
            average_time_to_connection_seconds=round(avg_dur, 1),
        )


# ==============================================================================
# Background Scheduler Worker Lifecycle & Safety Gate
# ==============================================================================

_worker_task: Optional[asyncio.Task] = None
_worker_state: Dict[str, Any] = {
    "running": False,
    "worker_id": f"callback-worker-{uuid4().hex[:8]}",
    "last_tick_at": None,
    "dispatched_count": 0,
}


def get_callback_worker_health() -> Dict[str, Any]:
    """Return current health and activation status of the background callback worker."""
    return {
        "running": bool(_worker_task and not _worker_task.done() and _worker_state["running"]),
        "worker_id": _worker_state["worker_id"],
        "global_callback_enabled": bool(getattr(app_settings, "CALLBACK_ENABLED", False)),
        "global_missed_call_enabled": bool(getattr(app_settings, "MISSED_CALL_CALLBACK_ENABLED", False)),
        "last_tick_at": _worker_state["last_tick_at"],
        "dispatched_count": _worker_state["dispatched_count"],
    }


async def _callback_worker_loop() -> None:
    """Background loop that polls due callbacks ONLY when global CALLBACK_ENABLED is True."""
    from app.db.session import AsyncSessionLocal

    poll_interval = max(5, int(getattr(app_settings, "CALLBACK_WORKER_POLL_INTERVAL_SECONDS", 15)))
    _worker_state["running"] = True
    logger.info(
        f"Callback Scheduler Worker ({_worker_state['worker_id']}) started "
        f"(global CALLBACK_ENABLED={getattr(app_settings, 'CALLBACK_ENABLED', False)})"
    )
    try:
        while _worker_state["running"]:
            _worker_state["last_tick_at"] = datetime.now(timezone.utc).isoformat()
            if getattr(app_settings, "CALLBACK_ENABLED", False):
                try:
                    async with AsyncSessionLocal() as db:
                        service = CallbackSchedulerService(db)
                        claimed = await service.claim_due_callbacks(
                            batch_size=5,
                            worker_id=_worker_state["worker_id"],
                            enforce_global_flag=True,
                        )
                        for cb in claimed:
                            cfg = await service.get_or_create_settings(cb.organization_id)
                            if not cfg.enabled:
                                cb.status = "canceled"
                                cb.metadata_ = cb.metadata_ or {}
                                cb.metadata_["cancel_reason"] = "organization_callbacks_disabled"
                                continue
                            await service.execute_callback(cb, enforce_global_flag=True)
                            _worker_state["dispatched_count"] += 1
                        if claimed:
                            await db.commit()
                except Exception as loop_err:
                    logger.warning(f"Callback scheduler worker tick notice: {loop_err}")
            await asyncio.sleep(poll_interval)
    except asyncio.CancelledError:
        pass
    finally:
        _worker_state["running"] = False
        logger.info(f"Callback Scheduler Worker ({_worker_state['worker_id']}) stopped.")


async def start_callback_scheduler_worker() -> None:
    """Start the background callback scheduler worker task."""
    global _worker_task
    if _worker_task and not _worker_task.done():
        return
    _worker_task = asyncio.create_task(_callback_worker_loop(), name="callback_scheduler_worker")


async def stop_callback_scheduler_worker() -> None:
    """Stop the background callback scheduler worker task cleanly."""
    global _worker_task
    _worker_state["running"] = False
    if _worker_task and not _worker_task.done():
        _worker_task.cancel()
        try:
            await _worker_task
        except asyncio.CancelledError:
            pass
    _worker_task = None

