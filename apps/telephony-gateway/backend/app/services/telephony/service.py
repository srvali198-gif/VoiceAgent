"""Telephony service orchestration layer.

Coordinates webhook ingestion, verification, routing resolution, and session lifecycle.
"""

import logging

from backend.app.services.telephony.config import (
    TelephonySettings,
    get_telephony_settings,
)
from backend.app.services.telephony.lifecycle.session import (
    CallSessionLifecycleManager,
    CallSessionState,
)
import asyncio
from datetime import datetime, timezone
from uuid import UUID

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

try:
    from app.db.models.call import Call
    from app.db.models.phone import PhoneNumber
    from app.db.session import async_session_factory
except ModuleNotFoundError:
    from backend.app.db.models.call import Call
    from backend.app.db.models.phone import PhoneNumber
    from backend.app.db.session import async_session_factory
from backend.app.services.telephony.clients.exotel_client import ExotelApiClient
from backend.app.services.telephony.normalization import normalize_phone_number_e164
from backend.app.services.telephony.routing.resolver import (
    BaseTenantCallRouter,
    UnresolvedBackendTenantCallRouter,
)
from backend.app.services.telephony.schemas import (
    CallEventType,
    CallStatus,
    CallStatusEventPayload,
    InboundCallPayload,
    TelephonyWebhookResponse,
)
from backend.app.services.telephony.security.verifier import (
    BaseWebhookVerifier,
    HMACSHA256WebhookVerifier,
)

logger = logging.getLogger("telephony.service")

# Default fallback organization (Apex Engineering College) and agent (Maya)
DEFAULT_ORG_ID = UUID("a0000000-0000-0000-0000-000000000001")
DEFAULT_AGENT_ID = UUID("c0000000-0000-0000-0000-000000000001")


async def reconcile_call_recording(
    call_sid: str,
    settings: TelephonySettings | None = None,
    max_retries: int = 4,
    base_delay_seconds: float = 2.0,
    db: AsyncSession | None = None,
    organization_id: UUID | None = None,
) -> bool:
    """Bounded asynchronous reconciliation of call recording via single-call Call Details API."""
    logger.info("Starting bounded recording reconciliation for call_sid=%s", call_sid)
    client = ExotelApiClient(settings=settings)

    for attempt in range(1, max_retries + 1):
        if base_delay_seconds > 0:
            await asyncio.sleep(base_delay_seconds * attempt)
        try:
            details = await client.get_call_details(call_sid=call_sid)
            rec_url = details.get("RecordingUrl") or details.get("recording_url")
            if rec_url and str(rec_url).strip():
                clean_rec = str(rec_url).strip()
                logger.info(
                    "Reconciliation found recording for call_sid=%s on attempt %s",
                    call_sid,
                    attempt,
                )
                try:
                    async def _apply_update(target_session: AsyncSession):
                        stmt = select(Call).where(Call.provider_call_id == call_sid)
                        res = await target_session.execute(stmt)
                        call = res.scalar_one_or_none()
                        if call:
                            call.recording_url = clean_rec
                            call.recording_status = "available"
                            call.recording_last_checked_at = datetime.now(timezone.utc)
                            dur = details.get("Duration") or details.get("duration")
                            if dur and not call.duration_seconds:
                                try:
                                    call.duration_seconds = int(dur)
                                except (ValueError, TypeError):
                                    pass
                            await target_session.commit()

                    if db is not None:
                        await _apply_update(db)
                    else:
                        async with async_session_factory() as session:
                            await _apply_update(session)
                    return True
                except Exception as db_err:
                    logger.warning("Failed saving reconciled recording to DB: %s", db_err)
                return True
        except Exception as api_err:
            logger.warning(
                "Reconciliation attempt %s failed for call_sid=%s: %s",
                attempt,
                call_sid,
                api_err,
            )

    # If recording was not found after max_retries, mark as unavailable
    try:
        async def _mark_unavailable(target_session: AsyncSession):
            stmt = select(Call).where(Call.provider_call_id == call_sid)
            res = await target_session.execute(stmt)
            call = res.scalar_one_or_none()
            if call and call.recording_status == "pending":
                call.recording_status = "unavailable"
                call.recording_last_checked_at = datetime.now(timezone.utc)
                await target_session.commit()

        if db is not None:
            await _mark_unavailable(db)
        else:
            async with async_session_factory() as session:
                await _mark_unavailable(session)
    except Exception as db_err:
        logger.warning("Failed marking recording as unavailable: %s", db_err)

    logger.info("Recording reconciliation concluded for call_sid=%s: recording unavailable", call_sid)
    return False


class TelephonyService:
    """Service layer for telephony webhooks and call gateway operations."""

    def __init__(
        self,
        settings: TelephonySettings | None = None,
        verifier: BaseWebhookVerifier | None = None,
        router: BaseTenantCallRouter | None = None,
        session_manager: CallSessionLifecycleManager | None = None,
    ) -> None:
        self.settings = settings or get_telephony_settings()
        self.verifier = verifier or HMACSHA256WebhookVerifier()
        self.router = router or UnresolvedBackendTenantCallRouter()
        self.session_manager = session_manager or CallSessionLifecycleManager()

    async def reconcile_call_recording(
        self,
        call_sid: str,
        db: AsyncSession | None = None,
        max_retries: int = 4,
        initial_delay_sec: float = 2.0,
        organization_id: UUID | None = None,
    ) -> bool:
        """Expose call recording reconciliation via TelephonyService."""
        return await reconcile_call_recording(
            call_sid=call_sid,
            settings=self.settings,
            max_retries=max_retries,
            base_delay_seconds=initial_delay_sec,
            db=db,
            organization_id=organization_id,
        )

    def verify_webhook_signature(
        self,
        payload_bytes: bytes,
        signature: str | None,
        timestamp_header: str | None = None,
    ) -> tuple[bool, str | None]:
        """Verify the cryptographic signature of an incoming webhook."""
        if not self.settings.signature_verification_enabled:
            return True, None

        secret_val = self.settings.webhook_secret.get_secret_value()
        result = self.verifier.verify(
            payload_bytes=payload_bytes,
            signature=signature,
            timestamp_header=timestamp_header,
            secret=secret_val,
            tolerance_seconds=self.settings.webhook_tolerance_seconds,
        )
        return result.is_valid, result.error_message

    async def process_inbound_call(
        self,
        payload: InboundCallPayload,
    ) -> TelephonyWebhookResponse:
        """Process validated inbound call webhook and initialize session tracking."""
        logger.info(
            "Processing inbound call: call_sid=%s, direction=%s",
            payload.call_sid,
            payload.direction,
        )

        # Resolve DID to tenant organization & AI agent
        resolution = await self.router.resolve_did(inbound_did=payload.to_number)

        # Register session in lifecycle manager
        session = self.session_manager.create_session(
            call_sid=payload.call_sid,
            from_number=payload.from_number,
            to_number=payload.to_number,
            organization_id=resolution.organization_id,
            agent_id=resolution.agent_id,
        )

        logger.info(
            "Call session created: call_sid=%s, org_id=%s, state=%s",
            session.call_sid,
            session.organization_id,
            session.state,
        )

        return TelephonyWebhookResponse(
            status="accepted",
            call_sid=payload.call_sid,
            action="process",
            message="Inbound call accepted and session initialized",
        )

    async def process_status_event(
        self,
        payload: CallStatusEventPayload,
        db: AsyncSession | None = None,
    ) -> TelephonyWebhookResponse:
        """Process call status/lifecycle update callback and persist call record."""
        logger.info(
            "Processing status event: call_sid=%s, event_type=%s, status=%s",
            payload.call_sid,
            payload.event_type,
            payload.call_status,
        )

        # 1. Update In-Memory Lifecycle Manager
        if payload.event_type == CallEventType.CALL_DISCONNECTED:
            self.session_manager.end_session(
                call_sid=payload.call_sid,
                reason=payload.hangup_cause or "provider_hangup",
            )
        elif payload.event_type == CallEventType.CALL_CONNECTED:
            self.session_manager.transition_state(
                call_sid=payload.call_sid,
                new_state=CallSessionState.CONNECTED,
            )

        # 2. Database Persistence & Upsert
        schedule_reconciliation = False
        try:
            async def _upsert_call(session: AsyncSession) -> None:
                nonlocal schedule_reconciliation
                stmt = select(Call).where(Call.provider_call_id == payload.call_sid)
                res = await session.execute(stmt)
                existing_call = res.scalar_one_or_none()

                status_str = (
                    payload.call_status.value
                    if isinstance(payload.call_status, CallStatus)
                    else str(payload.call_status)
                )

                if existing_call:
                    # Update status
                    existing_call.status = status_str
                    if payload.duration_seconds is not None:
                        existing_call.duration_seconds = max(
                            existing_call.duration_seconds or 0,
                            payload.duration_seconds,
                        )

                    # Dual-recording preservation:
                    # 1. Voicebot recording is canonical primary in existing_call.recording_url
                    # 2. Connect recording (if transferred) is preserved in metadata_['recordings']['connect']
                    call_meta = dict(existing_call.metadata_ or {})
                    recordings = dict(call_meta.get("recordings") or {})

                    cached_vb = None
                    if hasattr(self.session_manager, "get_voicebot_recording"):
                        cached_vb = self.session_manager.get_voicebot_recording(payload.call_sid)
                    if not cached_vb:
                        try:
                            from backend.app.services.telephony.session_manager import get_realtime_session_manager
                            cached_vb = get_realtime_session_manager().get_voicebot_recording(payload.call_sid)
                        except Exception:
                            pass
                    existing_vb_meta = recordings.get("voicebot")
                    existing_vb_url = (
                        (existing_vb_meta.get("url") if isinstance(existing_vb_meta, dict) else None)
                        or call_meta.get("voicebot_recording_url")
                    )
                    canonical_vb = cached_vb or existing_vb_url

                    is_transferred = bool(
                        existing_call.transferred_to_human
                        or getattr(existing_call, "transferred_to_phone", None)
                    )

                    incoming_rec = str(payload.recording_url).strip() if payload.recording_url else None

                    if is_transferred:
                        # Call was handed off to human counselor; incoming_rec is the Connect leg recording
                        if incoming_rec:
                            recordings["connect"] = {
                                "url": incoming_rec,
                                "source": "exotel_connect",
                                "status": "available",
                            }
                            call_meta["connect_recording_url"] = incoming_rec
                        if canonical_vb:
                            existing_call.recording_url = canonical_vb
                            recordings["voicebot"] = {
                                "url": canonical_vb,
                                "source": "exotel_voicebot",
                                "status": "available",
                            }
                            call_meta["voicebot_recording_url"] = canonical_vb
                        elif not existing_call.recording_url and incoming_rec:
                            existing_call.recording_url = incoming_rec
                    else:
                        # Normal non-transferred AI call; incoming_rec is the Voicebot recording
                        active_vb = canonical_vb or incoming_rec
                        if active_vb:
                            existing_call.recording_url = active_vb
                            recordings["voicebot"] = {
                                "url": active_vb,
                                "source": "exotel_voicebot",
                                "status": "available",
                            }
                            call_meta["voicebot_recording_url"] = active_vb

                    call_meta["recordings"] = recordings
                    if recordings.get("voicebot") and recordings.get("connect"):
                        call_meta["dual_recording"] = True
                    existing_call.metadata_ = call_meta

                    if existing_call.recording_url or recordings.get("voicebot") or recordings.get("connect"):
                        existing_call.recording_status = "available"
                    else:
                        if status_str in ("completed", "complete"):
                            existing_call.recording_status = "pending"
                            schedule_reconciliation = True
                        else:
                            existing_call.recording_status = "unavailable"

                    if payload.recording_sid:
                        existing_call.recording_sid = payload.recording_sid
                    if payload.hangup_cause:
                        existing_call.disconnect_reason = payload.hangup_cause
                    existing_call.updated_at = datetime.now(timezone.utc)
                    await session.commit()
                else:
                    # Call not pre-registered; resolve tenant and agent via dialed DID
                    resolved_org_id = DEFAULT_ORG_ID
                    resolved_agent_id = DEFAULT_AGENT_ID
                    resolved_phone_id = None

                    to_did = payload.to_number or self.settings.exotel_exophone or "+914041893634"
                    norm_did = normalize_phone_number_e164(to_did) or to_did

                    pn_stmt = select(PhoneNumber).where(
                        PhoneNumber.phone_number.in_([norm_did, to_did])
                    )
                    pn_res = await session.execute(pn_stmt)
                    pn = pn_res.scalar_one_or_none()
                    if pn:
                        resolved_org_id = pn.organization_id
                        resolved_phone_id = pn.id

                    rec_status = "unavailable"
                    cached_vb = None
                    if hasattr(self.session_manager, "get_voicebot_recording"):
                        cached_vb = self.session_manager.get_voicebot_recording(payload.call_sid)
                    if not cached_vb:
                        try:
                            from backend.app.services.telephony.session_manager import get_realtime_session_manager
                            cached_vb = get_realtime_session_manager().get_voicebot_recording(payload.call_sid)
                        except Exception:
                            pass
                    incoming_rec = str(payload.recording_url).strip() if payload.recording_url else None
                    primary_rec = cached_vb or incoming_rec

                    new_meta = dict(payload.raw_payload or {})
                    new_recordings = {}
                    if primary_rec:
                        new_recordings["voicebot"] = {
                            "url": primary_rec,
                            "source": "exotel_voicebot",
                            "status": "available",
                        }
                        new_meta["voicebot_recording_url"] = primary_rec
                        new_meta["recordings"] = new_recordings
                        rec_status = "available"
                    elif status_str in ("completed", "complete"):
                        rec_status = "pending"
                        schedule_reconciliation = True

                    new_call = Call(
                        organization_id=resolved_org_id,
                        agent_id=resolved_agent_id,
                        phone_number_id=resolved_phone_id,
                        provider_call_id=payload.call_sid,
                        caller_number=payload.from_number or "anonymous",
                        receiver_number=to_did,
                        direction=str(payload.direction or "inbound").lower(),
                        status=status_str,
                        duration_seconds=payload.duration_seconds or 0,
                        recording_url=primary_rec,
                        recording_status=rec_status,
                        recording_sid=payload.recording_sid,
                        disconnect_reason=payload.hangup_cause,
                        metadata_=new_meta,
                    )
                    session.add(new_call)
                    await session.commit()

            if db is not None:
                await _upsert_call(db)
            else:
                async with async_session_factory() as auto_db:
                    await _upsert_call(auto_db)

        except Exception as db_exc:
            logger.warning(
                "Database upsert during call status event encountered error: %s",
                db_exc,
            )

        # 3. Trigger bounded background recording reconciliation if recording is pending
        if schedule_reconciliation and self.settings.is_exotel_configured:
            asyncio.create_task(
                reconcile_call_recording(
                    call_sid=payload.call_sid,
                    settings=self.settings,
                )
            )

        return TelephonyWebhookResponse(
            status="accepted",
            call_sid=payload.call_sid,
            action="acknowledged",
            message="Status event processed successfully",
        )

