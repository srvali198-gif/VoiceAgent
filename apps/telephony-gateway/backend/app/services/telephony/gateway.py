"""Realtime WebSocket Audio Gateway.

Coordinates bidirectional audio streaming, rate limiting, heartbeat monitoring,
inbound/outbound async loop separation, backpressure enforcement, interruption signaling,
and deterministic connection teardown.
"""

import asyncio
import base64
import binascii
import json
import logging
import re
import time
from datetime import datetime, timezone
from typing import Any

import httpx
from fastapi import WebSocket, WebSocketDisconnect
from starlette.websockets import WebSocketState

from backend.app.services.telephony.audio_codec import (
    transcode_carrier_to_voice_engine,
    transcode_voice_engine_to_carrier,
    Downsampler16kTo8k,
)
from backend.app.services.telephony.clients.backend_handoff_client import (
    BackendHandoffClient,
    HandoffResolveRequest,
    HandoffStatusRequest,
)
from backend.app.services.telephony.clients.backend_post_call import (
    BackendPostCallClient,
)
from backend.app.services.telephony.clients.exotel_client import ExotelApiClient
from backend.app.services.telephony.plans import (
    PREMIUM,
    STANDARD,
    premium_exotel_configured,
    settings_for_plan,
    voice_plan_for_did,
)
from backend.app.services.telephony.config import (
    TelephonySettings,
    get_telephony_settings,
)
from backend.app.services.telephony.errors import GatewayError
from backend.app.services.telephony.events import (
    NormalizedTelephonyEvent,
    TelephonyEventType,
)
from backend.app.services.telephony.frames import (
    AudioFrame,
    FrameType,
    InternalAudioMessage,
)
from backend.app.services.telephony.limiter import (
    GatewayRateLimiter,
    get_gateway_rate_limiter,
)
from backend.app.services.telephony.logging import (
    StructuredGatewayLogger,
    mask_identifier,
    mask_phone_number,
)
from backend.app.services.telephony.metrics import GatewayMetrics, get_gateway_metrics
from backend.app.services.telephony.normalization import (
    is_valid_e164,
    normalize_phone_number_e164,
)
from backend.app.services.telephony.realtime_session import (
    CallSessionState,
    ConnectionState,
    HandoffState,
    RealtimeVoiceSession,
)
from backend.app.services.telephony.routing.phone_assignment import (
    BackendPhoneAssignmentResolver,
    PhoneAssignmentRequest,
)
from backend.app.services.telephony.session_manager import (
    RealtimeSessionManager,
    get_realtime_session_manager,
)
from backend.app.services.telephony.voice_engine_contract import (
    BaseVoiceEngineTransport,
    WsVoiceEngineTransport,
)
from backend.app.services.telephony.voice_engine_schemas import (
    HandoffRequestedEvent,
)

logger = logging.getLogger("telephony.gateway")
slog = StructuredGatewayLogger("telephony.gateway")


class WebSocketAudioGateway:
    """Orchestrates bidirectional WebSocket streaming for an active voice session."""

    def __init__(
        self,
        session_manager: RealtimeSessionManager | None = None,
        rate_limiter: GatewayRateLimiter | None = None,
        metrics: GatewayMetrics | None = None,
        settings: TelephonySettings | None = None,
        voice_engine_transport: BaseVoiceEngineTransport | None = None,
        exotel_client: ExotelApiClient | None = None,
        phone_assignment_resolver: Any | None = None,
        backend_handoff_client: BackendHandoffClient | None = None,
        backend_post_call_client: BackendPostCallClient | None = None,
    ) -> None:
        self.settings: TelephonySettings = settings or get_telephony_settings()
        self.session_manager: RealtimeSessionManager = (
            session_manager or get_realtime_session_manager()
        )
        self.rate_limiter: GatewayRateLimiter = (
            rate_limiter
            or get_gateway_rate_limiter(
                max_connections=self.settings.rate_limit_connections_per_min
            )
        )
        self.metrics: GatewayMetrics = metrics or get_gateway_metrics()
        self.voice_engine_transport: BaseVoiceEngineTransport | None = (
            voice_engine_transport
        )
        self.exotel_client: ExotelApiClient = exotel_client or ExotelApiClient(
            settings=self.settings
        )
        # Premium plan calls use their own Exotel account (see plans.py).
        self.premium_exotel_client: ExotelApiClient | None = (
            ExotelApiClient(settings=settings_for_plan(self.settings, PREMIUM))
            if exotel_client is None and premium_exotel_configured(self.settings)
            else None
        )
        self.phone_assignment_resolver: Any = (
            phone_assignment_resolver
            or BackendPhoneAssignmentResolver(settings=self.settings)
        )
        self.backend_handoff_client: BackendHandoffClient = (
            backend_handoff_client or BackendHandoffClient(settings=self.settings)
        )
        self.backend_post_call_client: BackendPostCallClient = (
            backend_post_call_client or BackendPostCallClient(settings=self.settings)
        )

    def voice_plan_for(self, session: Any) -> str:
        """standard or premium.

        The organization/agent tier from Supabase (resolve-did "plan") wins. Only when the
        backend sent no plan does the dialled number decide (EXOTEL_PREMIUM_EXOPHONES).
        """
        agent_cfg = getattr(session, "agent_config", None)
        plan = str(getattr(agent_cfg, "plan", None) or "").strip().lower()
        if plan in (STANDARD, PREMIUM):
            return plan
        meta = getattr(session, "provider_metadata", None) or {}
        did = getattr(session, "did", None) or meta.get("did_e164") or meta.get("did")
        return voice_plan_for_did(self.settings, did)

    def exotel_client_for(self, session: Any) -> ExotelApiClient | None:
        """Exotel REST client for the account that owns this call.

        A Premium call lives on the Premium Exotel account. If EXOTEL_PREMIUM_ACCOUNT_SID /
        _API_KEY / _API_TOKEN are not set, there is no client for it: returns None, so
        callers skip the REST action (calling the Standard account with a Premium CallSid
        only fails) and let the Exotel call flow carry on.
        """
        if self.voice_plan_for(session) == PREMIUM and self.exotel_client is not None:
            if self.premium_exotel_client is not None:
                return self.premium_exotel_client
            if premium_exotel_configured(self.settings) or not self._premium_creds_required():
                return self.exotel_client
            slog.error(
                "premium_exotel_credentials_missing",
                session_id=getattr(session, "session_id", None),
                action="skipping Exotel REST call; set EXOTEL_PREMIUM_ACCOUNT_SID, "
                "EXOTEL_PREMIUM_API_KEY, EXOTEL_PREMIUM_API_TOKEN in gateway.secrets.env",
            )
            return None
        return self.exotel_client

    def _premium_creds_required(self) -> bool:
        """Premium numbers are listed (so Premium calls exist) but have no account creds."""
        return bool((self.settings.exotel_premium_exophones or "").strip())

    async def _ensure_backend_call_registered(
        self,
        session: RealtimeVoiceSession,
    ) -> str | None:
        """Ensure the call is registered in authoritative backend database and return canonical UUID."""
        if session.backend_call_id and session.is_registered_in_backend:
            return session.backend_call_id

        # Check if an existing registration task is already in-flight
        curr_task = asyncio.current_task()
        for t in list(session.pending_persistence_tasks):
            if (
                t.get_name() == f"register_call_{session.session_id}"
                and not t.done()
                and t is not curr_task
            ):
                try:
                    await asyncio.shield(t)
                    if session.backend_call_id and session.is_registered_in_backend:
                        return session.backend_call_id
                except Exception as exc:  # noqa: BLE001
                    logger.debug("Background registration task shield completed with error: %s", exc)

        # Registration requires call_sid and tenant identity
        c_sid = session.call_sid
        org_id = session.organization_id
        agent_id = session.agent_id
        if not c_sid or not org_id or not agent_id:
            slog.warning(
                "backend_call_registration_deferred_missing_fields",
                session_id=session.session_id,
                has_call_sid=bool(c_sid),
                has_org=bool(org_id),
                has_agent=bool(agent_id),
            )
            return None

        caller_num = session.caller_number_e164 or session.from_number or "unknown"
        receiver_num = session.did or session.to_number or "unknown"
        meta = dict(session.provider_metadata or {})
        meta.update(
            {
                "session_id": session.session_id,
                "stream_sid": session.stream_sid,
                "provider": session.provider,
                "contact_id": session.contact_id,
            }
        )

        try:
            canonical_id = await self.backend_post_call_client.register_call(
                call_sid=c_sid,
                organization_id=org_id,
                agent_id=agent_id,
                phone_number_id=getattr(session, "phone_number_id", None),
                caller_number=caller_num,
                receiver_number=receiver_num,
                direction=session.call_direction or "inbound",
                metadata=meta,
            )
            if canonical_id:
                session.backend_call_id = canonical_id
                session.call_id = canonical_id
                session.is_registered_in_backend = True
                slog.info(
                    "backend_call_registered_for_streaming",
                    session_id=session.session_id,
                    call_sid=mask_identifier(c_sid),
                    backend_call_id=canonical_id,
                )
                return canonical_id
        except Exception as reg_err:  # noqa: BLE001
            slog.warning(
                "backend_call_registration_error",
                session_id=session.session_id,
                call_sid=mask_identifier(c_sid),
                error=str(reg_err),
            )
        return None

    async def handle_stream(
        self,
        websocket: WebSocket,
        session_id: str | None = None,
    ) -> None:
        """Entrypoint for WebSocket lifecycle management."""
        client_host = websocket.client.host if websocket.client else "unknown"

        # Dynamically generate session_id if connecting directly without explicit URL path parameter
        if not session_id or not session_id.strip():
            import uuid

            session_id = f"exotel_ws_{uuid.uuid4().hex[:12]}"

        # 1. Rate Limiting Protection Check
        if self.settings.rate_limit_enabled and not self.rate_limiter.is_allowed(
            client_host
        ):
            self.metrics.record_rate_limited()
            slog.warning(
                "connection_rate_limited",
                session_id=session_id,
                client_ip=client_host,
            )
            await websocket.close(code=1008, reason="Rate limit exceeded")
            return

        # 2. Retrieve or validate session
        try:
            session = await self.session_manager.get_session(session_id)
            if not session:
                is_exotel_stream = "exotel" in session_id
                session = await self.session_manager.get_or_create_session(
                    session_id=session_id,
                    provider="exotel" if is_exotel_stream else "generic",
                )
            # Extract stream_sid from query parameters if provided during WebSocket connect
            if websocket.query_params:
                q_sid = (
                    websocket.query_params.get("streamSid")
                    or websocket.query_params.get("stream_sid")
                    or websocket.query_params.get("StreamSid")
                    or websocket.query_params.get("streamId")
                    or websocket.query_params.get("stream_id")
                )
                if q_sid and not session.stream_sid:
                    session.set_stream_sid(str(q_sid).strip())
        except GatewayError as ge:
            self.metrics.record_connection_failure()
            slog.warning(
                "session_initialization_failed",
                session_id=session_id,
                error_code=ge.code.value,
                message=ge.message,
            )
            await websocket.close(code=1008, reason=ge.message)
            return

        # 3. Check for duplicate connection
        if (
            session.active_websocket is not None
            and session.active_websocket != websocket
        ):
            self.metrics.record_connection_failure()
            slog.warning(
                "duplicate_connection_rejected",
                session_id=session_id,
            )
            await websocket.close(
                code=1008,
                reason="Duplicate active connection for session",
            )
            return

        # 4. Accept WebSocket connection
        await websocket.accept()
        session, registered = await self.session_manager.register_connection(
            session_id=session_id,
            websocket=websocket,
        )

        if not session or not registered:
            self.metrics.record_connection_failure()
            if websocket.client_state == WebSocketState.CONNECTED:
                await websocket.close(code=1008, reason="Registration failed")
            return

        if session.provider == "exotel" or session_id.startswith("exotel_"):
            session.provider = "exotel"
            slog.info(
                "exotel_ws_connected",
                session_id=session_id,
                stream_sid=mask_identifier(session.stream_sid),
                provider="exotel",
            )
        else:
            slog.info(
                "websocket_streaming_connected",
                session_id=session_id,
                call_sid=mask_identifier(session.call_sid),
            )

        # 5. Initialize Voice Engine transport if tenant identity is already resolved
        if self.settings.voice_engine_enabled and self.voice_engine_transport is None:
            self.voice_engine_transport = WsVoiceEngineTransport(settings=self.settings)

        is_exotel_unstarted = (
            session.provider == "exotel" or session_id.startswith("exotel_")
        ) and not session.stream_sid

        if is_exotel_unstarted:
            slog.info(
                "voice_engine_init_deferred_awaiting_start_event",
                session_id=session_id,
            )
        elif (
            self.voice_engine_transport is not None
            and session.organization_id
            and session.agent_id
            and not session.organization_id.startswith("pending_")
            and not session.agent_id.startswith("pending_")
        ):
            await self._initialize_voice_engine_for_session(session, websocket)

        inbound_task: asyncio.Task[None] | None = None
        outbound_task: asyncio.Task[None] | None = None
        heartbeat_task: asyncio.Task[None] | None = None

        try:
            # 6. Spawn independent inbound, outbound, and heartbeat tasks
            inbound_task = asyncio.create_task(
                self._inbound_receive_loop(websocket, session),
                name=f"inbound_{session_id}",
            )
            outbound_task = asyncio.create_task(
                self._outbound_send_loop(websocket, session),
                name=f"outbound_{session_id}",
            )
            heartbeat_task = asyncio.create_task(
                self._heartbeat_loop(websocket, session),
                name=f"heartbeat_{session_id}",
            )

            session.active_tasks.add(inbound_task)
            session.active_tasks.add(outbound_task)
            session.active_tasks.add(heartbeat_task)

            # 7. Wait until any critical stream terminates
            _done, pending = await asyncio.wait(
                [inbound_task, outbound_task, heartbeat_task],
                return_when=asyncio.FIRST_COMPLETED,
            )

            # Cancel remaining pending stream tasks
            for task in pending:
                task.cancel()
                try:
                    await task
                except asyncio.CancelledError:
                    pass
                except (RuntimeError, WebSocketDisconnect):
                    pass

        except WebSocketDisconnect:
            self.metrics.record_disconnect()
            slog.info("client_disconnected", session_id=session_id)
        except (RuntimeError, OSError) as stream_err:
            self.metrics.record_connection_failure()
            slog.warning(
                "connection_ended",
                session_id=session_id,
                error=str(stream_err),
            )
        finally:
            t_teardown_start = time.perf_counter()
            # 8. Deterministic cleanup
            for t in (inbound_task, outbound_task, heartbeat_task):
                if t and t in session.active_tasks:
                    session.active_tasks.remove(t)

            # Handle caller hangup during pending handoff (Phase 15)
            if (
                session.handoff_state == HandoffState.IN_PROGRESS
                and self.backend_handoff_client is not None
            ):
                session.handoff_state = HandoffState.FAILED
                session.handoff_error = "caller_hung_up"
                call_id_for_status = (
                    session.call_sid or session.call_id or session.session_id
                )
                if session.voice_engine_client is not None:
                    try:
                        await session.voice_engine_client.send_handoff_cancelled(
                            call_id=call_id_for_status,
                            reason="caller_hung_up",
                        )
                    except Exception as ve_cancel_err:  # noqa: BLE001
                        logger.debug("voice_engine_cancel_error: %s", ve_cancel_err)
                try:
                    await self.backend_handoff_client.report_handoff_status(
                        HandoffStatusRequest(
                            handoff_id=session.handoff_id,
                            call_id=call_id_for_status,
                            organization_id=session.organization_id or "",
                            status="canceled",
                            failure_reason="caller_hung_up",
                        )
                    )
                except Exception as status_cancel_err:  # noqa: BLE001
                    logger.debug("backend_status_cancel_error: %s", status_cancel_err)

            if self.voice_engine_transport is not None:
                try:
                    await self.voice_engine_transport.close_session(session_id)
                except (GatewayError, OSError, RuntimeError) as ve_close_err:
                    slog.debug(
                        "voice_engine_session_close_error",
                        session_id=session_id,
                        error=str(ve_close_err),
                    )

            session.active_websocket = None
            session.connection_state = ConnectionState.CLOSED
            session.lifecycle_state = CallSessionState.DISCONNECTED
            session.drain_outbound_queue()

            # 1. Ensure backend call registration completes if pending
            if not session.backend_call_id and not session.is_registered_in_backend:
                try:
                    await self._ensure_backend_call_registered(session)
                except Exception as reg_fin_err:  # noqa: BLE001
                    slog.warning(
                        "backend_call_registration_teardown_error",
                        session_id=session_id,
                        error=str(reg_fin_err),
                    )

            # 2. Bounded drain of pending persistence tasks (transcripts, lead, summary) (up to 3.0s)
            if session.pending_persistence_tasks:
                try:
                    pending_to_drain = [
                        t for t in session.pending_persistence_tasks if not t.done()
                    ]
                    if pending_to_drain:
                        await asyncio.wait(pending_to_drain, timeout=3.0)
                except Exception as drain_err:  # noqa: BLE001
                    slog.warning(
                        "draining_persistence_tasks_error",
                        session_id=session_id,
                        error=str(drain_err),
                    )

            # 3. Canonical Atomic Post-Call Ingestion (or fallback to finalize_call)
            target_call_id = (
                session.backend_call_id or session.call_id or session.call_sid
            )
            if target_call_id and self.backend_post_call_client is not None:
                duration_sec = max(
                    0,
                    int((datetime.now(timezone.utc) - session.created_at).total_seconds()),
                )
                final_status = (
                    "transferred"
                    if session.handoff_state == HandoffState.COMPLETED
                    else "completed"
                )
                disc_reason = session.handoff_error or "normal_clearing"

                # Dual-recording preservation:
                # 1. Voicebot AI recording is primary in recording_url
                # 2. Connect recording (if transferred) is preserved in metadata_['recordings']['connect']
                voicebot_rec = getattr(session, "recording_url", None)
                connect_rec = getattr(session, "connect_recording_url", None)
                if not voicebot_rec and session.call_sid:
                    try:
                        from backend.app.services.telephony.session_manager import (
                            get_realtime_session_manager,
                        )

                        voicebot_rec = get_realtime_session_manager().get_voicebot_recording(
                            session.call_sid
                        )
                    except Exception as exc:  # noqa: BLE001
                        logger.debug("Failed querying voicebot recording from session manager: %s", exc)

                merged_meta = dict(session.provider_metadata or {})
                recordings_meta = dict(merged_meta.get("recordings") or {})
                if voicebot_rec:
                    recordings_meta["voicebot"] = {
                        "url": voicebot_rec,
                        "source": "exotel_voicebot",
                        "status": "available",
                    }
                if connect_rec:
                    recordings_meta["connect"] = {
                        "url": connect_rec,
                        "source": "exotel_connect",
                        "status": "available",
                    }
                    merged_meta["connect_recording_url"] = connect_rec
                if recordings_meta:
                    merged_meta["recordings"] = recordings_meta

                # Execute atomic post-call ingestion if available, else finalize_call
                if hasattr(self.backend_post_call_client, "ingest_call"):
                    try:
                        await self.backend_post_call_client.ingest_call(
                            organization_id=session.organization_id or "",
                            call_sid=session.call_sid or target_call_id,
                            call_id=session.backend_call_id or session.call_id,
                            status=final_status,
                            duration_seconds=duration_sec,
                            recording_url=voicebot_rec,
                            recording_status="available" if voicebot_rec else None,
                            recording_sid=getattr(session, "recording_sid", None),
                            disconnect_reason=disc_reason,
                            language_detected=getattr(session, "language_detected", None),
                            ended_at=datetime.now(timezone.utc),
                            transcripts=session.transcripts,
                            summary=(
                                session.call_summary_data
                                if isinstance(session.call_summary_data, dict)
                                and session.call_summary_data.get("summary")
                                else None
                            ),
                            lead=(
                                session.lead_data
                                if isinstance(session.lead_data, dict)
                                and session.lead_data.get("phone_number")
                                else None
                            ),
                            metadata=merged_meta,
                        )
                    except Exception as ing_err:  # noqa: BLE001
                        slog.warning(
                            "backend_ingest_call_error",
                            session_id=session_id,
                            error=str(ing_err),
                        )
                elif hasattr(self.backend_post_call_client, "finalize_call"):
                    try:
                        await self.backend_post_call_client.finalize_call(
                            call_id=target_call_id,
                            status=final_status,
                            duration_seconds=duration_sec,
                            disconnect_reason=disc_reason,
                        )
                    except Exception as fin_err:  # noqa: BLE001
                        slog.warning(
                            "backend_finalize_call_error",
                            session_id=session_id,
                            error=str(fin_err),
                        )

            # If client is still connected, close cleanly
            if websocket.client_state == WebSocketState.CONNECTED:
                try:
                    await websocket.close(code=1000, reason="Gateway stream finished")
                except (RuntimeError, WebSocketDisconnect, OSError):
                    pass

            session_teardown_ms = round(
                (time.perf_counter() - t_teardown_start) * 1000, 2
            )
            self.metrics.record_latency("session_teardown_ms", session_teardown_ms)

            if session.provider == "exotel":
                slog.info(
                    "exotel_session_cleanup",
                    session_id=session_id,
                    frames_received=session.stats.frames_received,
                    frames_sent=session.stats.frames_sent,
                    frames_dropped=session.stats.frames_dropped,
                    interruptions=session.stats.interruptions_triggered,
                    session_teardown_ms=session_teardown_ms,
                )
            else:
                slog.info(
                    "streaming_closed",
                    session_id=session_id,
                    frames_received=session.stats.frames_received,
                    frames_sent=session.stats.frames_sent,
                    frames_dropped=session.stats.frames_dropped,
                    interruptions=session.stats.interruptions_triggered,
                    session_teardown_ms=session_teardown_ms,
                )

    async def _initialize_voice_engine_for_session(
        self,
        session: RealtimeVoiceSession,
        websocket: WebSocket,
    ) -> bool:
        """Connect and initialize downstream Voice Engine for an authenticated tenant session."""
        if not self.settings.voice_engine_enabled:
            return True

        if self.voice_engine_transport is None:
            self.voice_engine_transport = WsVoiceEngineTransport(settings=self.settings)

        # Security check: Voice Engine initialization is permitted ONLY if organization_id and agent_id are authoritative
        org = (session.organization_id or "").strip()
        agt = (session.agent_id or "").strip()
        if (
            not org
            or not agt
            or org in ("pending_contract_org", "unknown", "default")
            or agt in ("pending_contract_admission_agent", "unknown", "default")
            or org.startswith("pending_")
            or agt.startswith("pending_")
        ):
            slog.warning(
                "voice_engine_init_blocked_unresolved_identity",
                session_id=session.session_id,
                organization_id=session.organization_id,
                agent_id=session.agent_id,
                reason="Voice Engine session rejected: tenant identity is missing or unverified",
            )
            return False

        # Guarantee Backend Call Registration before starting Voice Engine session
        await self._ensure_backend_call_registered(session)

        async def on_audio_output(out_evt: Any, frame: AudioFrame) -> None:
            if session.last_caller_audio_sent_at is not None:
                turnaround_ms = round(
                    (time.perf_counter() - session.last_caller_audio_sent_at) * 1000, 2
                )
                self.metrics.record_latency(
                    "gateway_observed_turnaround_ms", turnaround_ms
                )
                if not session.turnaround_measured:
                    session.turnaround_measured = True
                    slog.info(
                        "gateway_observed_turnaround",
                        call_id=mask_identifier(session.call_sid),
                        session_id=session.session_id,
                        organization_id=session.organization_id,
                        agent_id=session.agent_id,
                        component="end_to_end_turnaround",
                        status="success",
                        gateway_observed_turnaround_ms=turnaround_ms,
                        latency_ms=turnaround_ms,
                    )

        async def on_response_cancelled(evt: Any) -> None:
            cancelled_gen = getattr(evt, "generation_id", None)
            session.trigger_interruption(generation_id=cancelled_gen)
            if websocket.client_state == WebSocketState.CONNECTED:
                try:
                    if session.provider == "exotel" or session.stream_sid:
                        actual_sid = session.stream_sid or ""
                        if actual_sid.lower() == "none":
                            actual_sid = ""
                        clear_pkt = {
                            "event": "clear",
                            "streamSid": actual_sid,
                        }
                        await websocket.send_text(json.dumps(clear_pkt))
                    else:
                        clear_msg = InternalAudioMessage(type=FrameType.INTERRUPT)
                        await websocket.send_text(clear_msg.to_json_str())
                except (RuntimeError, WebSocketDisconnect, OSError):
                    pass

        async def on_transcript_final(evt: Any) -> None:
            """Handle transcript.final event from Voice Engine."""
            try:
                data_dict = (
                    getattr(evt, "data", {})
                    if isinstance(getattr(evt, "data", {}), dict)
                    else {}
                )
                msg_text = (
                    getattr(evt, "text", None)
                    or getattr(evt, "transcript", None)
                    or data_dict.get("text")
                    or data_dict.get("transcript")
                    or (evt.get("text") if isinstance(evt, dict) else None)
                    or (evt.get("transcript") if isinstance(evt, dict) else None)
                    or ""
                )
                if not msg_text or not str(msg_text).strip():
                    return

                turn_idx = (
                    getattr(evt, "turn_index", None)
                    or data_dict.get("turn_index")
                    or (evt.get("turn_index") if isinstance(evt, dict) else None)
                )
                if turn_idx is None or turn_idx <= 0:
                    turn_idx = session.next_turn_index()

                speaker_role = (
                    getattr(evt, "speaker", None)
                    or getattr(evt, "role", None)
                    or data_dict.get("speaker")
                    or data_dict.get("role")
                    or (evt.get("speaker") if isinstance(evt, dict) else None)
                    or (evt.get("role") if isinstance(evt, dict) else None)
                    or "caller"
                )
                confidence = (
                    getattr(evt, "confidence", None)
                    or data_dict.get("confidence")
                    or (evt.get("confidence") if isinstance(evt, dict) else None)
                )
                language = (
                    getattr(evt, "language", None)
                    or data_dict.get("language")
                    or (evt.get("language") if isinstance(evt, dict) else None)
                )
                offset_ms = (
                    getattr(evt, "audio_timestamp_offset_ms", None)
                    or data_dict.get("audio_timestamp_offset_ms")
                    or (evt.get("audio_timestamp_offset_ms") if isinstance(evt, dict) else None)
                )
                latency = (
                    getattr(evt, "latency_ms", None)
                    or data_dict.get("latency_ms")
                    or (evt.get("latency_ms") if isinstance(evt, dict) else None)
                )

                if not session.backend_call_id and not session.is_registered_in_backend:
                    await self._ensure_backend_call_registered(session)

                # Map role/speaker to valid values ('caller', 'agent', 'system', 'counselor')
                clean_speaker = str(speaker_role).lower()
                if clean_speaker in ("user", "caller"):
                    clean_speaker = "caller"
                elif clean_speaker in ("assistant", "agent", "bot"):
                    clean_speaker = "agent"
                elif clean_speaker in ("counselor", "counsellor"):
                    clean_speaker = "counselor"
                elif clean_speaker == "system":
                    clean_speaker = "system"
                else:
                    slog.warning(
                        "unrecognized_transcript_speaker",
                        speaker_role=speaker_role,
                        call_id=mask_identifier(session.call_id or session.call_sid),
                        turn_index=turn_idx,
                        fallback="system",
                    )
                    clean_speaker = "system"

                session.add_transcript(
                    speaker=clean_speaker,
                    message=str(msg_text),
                    turn_index=turn_idx,
                    language=transcript_language(str(msg_text), str(language) if language else None),
                    confidence=float(confidence) if confidence is not None else None,
                    audio_timestamp_offset_ms=int(offset_ms) if offset_ms is not None else None,
                    latency_ms=int(latency) if latency is not None else None,
                )
            except Exception as tr_err:  # noqa: BLE001
                slog.warning(
                    "transcript_final_persistence_dispatch_error",
                    session_id=session.session_id,
                    error=str(tr_err),
                )

        async def on_lead_extracted(evt: Any) -> None:
            extracted = getattr(evt, "lead", None) or (
                evt.get("lead") if isinstance(evt, dict) else None
            )
            if not extracted and hasattr(evt, "data") and isinstance(evt.data, dict) and evt.data:
                extracted = evt.data.get("lead") or evt.data
            elif not extracted and isinstance(evt, dict) and isinstance(evt.get("data"), dict):
                extracted = evt["data"].get("lead") or evt["data"]
            # Normalise the lead BEFORE any await. lead.extracted usually arrives
            # while the call is being torn down; if we awaited first, teardown's
            # ingest could read the raw dict (keys "name"/"phone", no
            # "phone_number") and drop the lead.
            lead_dict = extracted if isinstance(extracted, dict) else {}
            extracted_phone = lead_dict.get("phone_number") or lead_dict.get("phone")
            fallback_phone = session.caller_number_e164 or session.from_number
            raw_phone = extracted_phone or fallback_phone

            lead_phone: str | None = None
            if raw_phone:
                candidate = str(raw_phone).strip()
                if candidate.lower() not in (
                    "unknown",
                    "anonymous",
                    "withheld",
                    "private",
                    "restricted",
                    "none",
                    "null",
                    "",
                ):
                    lead_phone = candidate

            if lead_phone:
                full_name = lead_dict.get("full_name") or lead_dict.get("name")
                email = lead_dict.get("email")
                interested_course = (
                    lead_dict.get("interested_course")
                    or lead_dict.get("course")
                )
                qualification = lead_dict.get("qualification")
                preferred_batch = (
                    lead_dict.get("preferred_batch")
                    or lead_dict.get("batch")
                )
                status_val = lead_dict.get("status", "new")
                interest_lvl = lead_dict.get("interest_level", "medium")
                lead_score_raw = lead_dict.get("lead_score", 50)
                try:
                    lead_score = int(lead_score_raw)
                except (ValueError, TypeError):
                    lead_score = 50
                notes_val = lead_dict.get("notes") or lead_dict.get("raw_notes")

                session.lead_data = {
                    "phone_number": lead_phone,
                    "full_name": str(full_name).strip() if full_name else None,
                    "email": str(email).strip() if email else None,
                    "interested_course": str(interested_course).strip() if interested_course else None,
                    "qualification": str(qualification).strip() if qualification else None,
                    "preferred_batch": str(preferred_batch).strip() if preferred_batch else None,
                    "status": str(status_val) if status_val else "new",
                    "interest_level": str(interest_lvl) if interest_lvl else "medium",
                    "lead_score": lead_score,
                    "notes": str(notes_val).strip() if notes_val else None,
                    "extracted_data": lead_dict,
                }
            else:
                session.lead_data = lead_dict

            slog.info(
                "post_call_events_captured",
                session_id=session.session_id,
                event_type="lead.extracted",
                has_data=bool(lead_dict),
                has_phone=bool(lead_phone),
            )
            if not session.backend_call_id and not session.is_registered_in_backend:
                await self._ensure_backend_call_registered(session)

        async def on_call_summary(evt: Any) -> None:
            sum_payload = getattr(evt, "summary", None) or (
                evt.get("summary") if isinstance(evt, dict) else None
            )
            if not sum_payload and hasattr(evt, "data") and isinstance(evt.data, dict) and evt.data:
                sum_payload = evt.data.get("summary") or evt.data
            elif not sum_payload and isinstance(evt, dict) and isinstance(evt.get("data"), dict):
                sum_payload = evt["data"].get("summary") or evt["data"]
            session.call_summary_data = sum_payload

            slog.info(
                "post_call_events_captured",
                session_id=session.session_id,
                event_type="call.summary",
                has_data=bool(session.call_summary_data),
            )
            if not session.backend_call_id and not session.is_registered_in_backend:
                await self._ensure_backend_call_registered(session)

            target_call_id = (
                session.backend_call_id or session.call_id or session.call_sid
            )
            sum_data = session.call_summary_data
            sum_text: str | None = None
            sentiment: str | None = None
            intent: str | None = None
            key_topics: list[str] = []
            action_items: list[str] = []
            score: int | None = None

            if isinstance(sum_data, dict):
                raw_summary = (
                    sum_data.get("summary")
                    or sum_data.get("key_outcome")
                    or sum_data.get("outcome")
                )
                if raw_summary is not None and str(raw_summary).strip():
                    sum_text = str(raw_summary).strip()

                sentiment = sum_data.get("sentiment")
                intent = sum_data.get("intent")

                raw_topics = sum_data.get("key_topics") or sum_data.get("topics_discussed")
                if isinstance(raw_topics, list):
                    key_topics = [str(t) for t in raw_topics if t is not None]
                elif isinstance(raw_topics, str) and raw_topics.strip():
                    key_topics = [raw_topics.strip()]

                raw_actions = sum_data.get("action_items")
                if isinstance(raw_actions, list):
                    action_items = [str(a) for a in raw_actions if a is not None]
                elif isinstance(raw_actions, str) and raw_actions.strip():
                    action_items = [raw_actions.strip()]

                raw_score = (
                    sum_data.get("caller_satisfaction_score")
                    or sum_data.get("satisfaction_score")
                )
                if raw_score is not None:
                    try:
                        score = int(raw_score)
                    except (ValueError, TypeError):
                        score = None
            elif isinstance(sum_data, str) and sum_data.strip():
                sum_text = sum_data.strip()
            elif sum_data is not None and not isinstance(sum_data, (dict, list)):
                val_str = str(sum_data).strip()
                if val_str:
                    sum_text = val_str

            if target_call_id and sum_text:
                session.call_summary_data = {
                    "summary": str(sum_text),
                    "sentiment": str(sentiment) if sentiment else None,
                    "intent": str(intent) if intent else None,
                    "key_topics": key_topics or [],
                    "action_items": action_items or [],
                    "caller_satisfaction_score": score,
                }

        async def on_response_end(evt: Any) -> None:
            session.response_latencies = getattr(evt, "data", None)
            # Store the agent's side of the conversation (the voice engine only sends
            # transcript.final for the caller). Never let this disturb the live call.
            try:
                client = getattr(session, "voice_engine_client", None)
                reply_text = (getattr(client, "last_response_text", "") or "").strip()
                if reply_text:
                    client.last_response_text = ""
                    session.add_transcript(
                        speaker="agent",
                        message=reply_text,
                        turn_index=session.next_turn_index(),
                        language=transcript_language(reply_text, None),
                        latency_ms=response_latency_ms(getattr(evt, "data", None)),
                    )
            except Exception as tr_err:  # noqa: BLE001
                slog.warning(
                    "agent_transcript_capture_error",
                    session_id=session.session_id,
                    error=str(tr_err),
                )

        async def on_voice_engine_error(evt: Any) -> None:
            """The voice engine asks to end the call (e.g. Sarvam out of credits).

            It has already played its apology; wait for the last audio to reach the
            caller, then hang up at the carrier and close the media stream so the
            caller is never left in silence.
            """
            data = getattr(evt, "data", None) or {}
            if data.get("action") != "end_call":
                return
            slog.error(
                "voice_engine_requested_end_call",
                session_id=session.session_id,
                code=data.get("code"),
                provider=data.get("provider"),
                kind=data.get("kind"),
                stage=data.get("stage"),
            )
            task = asyncio.create_task(
                _hang_up_after_apology(), name=f"ve_end_call_{session.session_id}"
            )
            session.active_tasks.add(task)
            task.add_done_callback(session.active_tasks.discard)

        async def _hang_up_after_apology() -> None:
            await asyncio.sleep(1.5)
            if session.call_sid:
                try:
                    await self.terminate_carrier_call(session)
                except Exception as term_err:  # noqa: BLE001
                    slog.warning(
                        "voice_engine_end_call_termination_failed",
                        session_id=session.session_id,
                        error=str(term_err),
                    )
            try:
                if websocket.client_state == WebSocketState.CONNECTED:
                    await websocket.close(code=1000, reason="Provider unavailable")
            except Exception:  # noqa: BLE001
                pass
            session.cancellation_event.set()

        async def on_whatsapp_delivery_requested(evt: Any) -> None:
            """Handle whatsapp.delivery_requested event from Voice Engine.

            Guarantees failure isolation: WhatsApp processing NEVER disrupts active voice call.
            Extracts trusted call context (call_id, session_id, organization_id, agent_id,
            contact_id, caller_number_e164, did, call_sid).
            """
            try:
                # 1. Tenant & active session validation
                if not session.is_active:
                    slog.warning(
                        "whatsapp_event_ignored_inactive_session",
                        session_id=session.session_id,
                        event_type="whatsapp.delivery_requested",
                    )
                    return

                # Check tenant isolation
                evt_org = getattr(evt, "organization_id", None) or (
                    evt.get("organization_id") if isinstance(evt, dict) else None
                )
                if evt_org and evt_org != session.organization_id:
                    slog.warning(
                        "whatsapp_event_rejected_tenant_mismatch",
                        session_id=session.session_id,
                        expected_org=session.organization_id,
                        received_org=evt_org,
                    )
                    return

                context = session.get_call_context()
                session.whatsapp_delivery_requested = (
                    evt
                    if isinstance(evt, dict)
                    else (evt.model_dump() if hasattr(evt, "model_dump") else str(evt))
                )

                slog.info(
                    "whatsapp_delivery_requested_received",
                    session_id=session.session_id,
                    call_id=mask_identifier(context.get("call_id")),
                    call_sid=mask_identifier(context.get("call_sid")),
                    organization_id=context.get("organization_id"),
                    agent_id=context.get("agent_id"),
                    caller_number_e164=mask_phone_number(
                        context.get("caller_number_e164")
                    ),
                    did=mask_phone_number(context.get("did")),
                )
            except Exception as wa_err:  # noqa: BLE001
                # Failure isolation: Log error safely without impacting voice call
                slog.error(
                    "whatsapp_delivery_requested_error_isolated",
                    session_id=session.session_id,
                    error=str(wa_err),
                )

        async def on_whatsapp_followup_candidate(evt: Any) -> None:
            """Handle whatsapp.followup_candidate event from Voice Engine.

            Guarantees failure isolation: WhatsApp processing NEVER disrupts active voice call.
            """
            try:
                if not session.is_active:
                    return
                evt_org = getattr(evt, "organization_id", None) or (
                    evt.get("organization_id") if isinstance(evt, dict) else None
                )
                if evt_org and evt_org != session.organization_id:
                    slog.warning(
                        "whatsapp_candidate_rejected_tenant_mismatch",
                        session_id=session.session_id,
                        expected_org=session.organization_id,
                        received_org=evt_org,
                    )
                    return

                context = session.get_call_context()
                session.whatsapp_followup_candidate = (
                    evt
                    if isinstance(evt, dict)
                    else (evt.model_dump() if hasattr(evt, "model_dump") else str(evt))
                )

                slog.info(
                    "whatsapp_followup_candidate_received",
                    session_id=session.session_id,
                    call_id=mask_identifier(context.get("call_id")),
                    call_sid=mask_identifier(context.get("call_sid")),
                    organization_id=context.get("organization_id"),
                    agent_id=context.get("agent_id"),
                    caller_number_e164=mask_phone_number(
                        context.get("caller_number_e164")
                    ),
                )
            except Exception as wa_err:  # noqa: BLE001
                slog.error(
                    "whatsapp_followup_candidate_error_isolated",
                    session_id=session.session_id,
                    error=str(wa_err),
                )

        async def on_human_handoff(evt: HandoffRequestedEvent | Any) -> None:
            """Handle human handoff request from downstream Voice Engine according to authoritative contracts."""
            # 1. Active session check
            if not session.is_active or session.lifecycle_state in (
                CallSessionState.DISCONNECTED,
                CallSessionState.FAILED,
            ):
                slog.warning(
                    "handoff_rejected_session_inactive",
                    session_id=session.session_id,
                    lifecycle_state=session.lifecycle_state.value,
                )
                return

            # 2. Duplicate / in-progress handoff check
            can_handoff, handoff_block_reason = session.can_initiate_handoff()
            if not can_handoff:
                slog.warning(
                    "handoff_rejected_duplicate_or_invalid_state",
                    session_id=session.session_id,
                    reason=handoff_block_reason,
                    current_handoff_state=session.handoff_state.value,
                )
                return

            # 3. Tenant / Identity validation
            event_org = getattr(evt, "organization_id", None)
            if event_org and event_org != session.organization_id:
                slog.warning(
                    "handoff_rejected_tenant_mismatch",
                    session_id=session.session_id,
                    expected_org=session.organization_id,
                    received_org=event_org,
                )
                session.handoff_state = HandoffState.FAILED
                session.handoff_error = "organization_id_mismatch"
                return

            event_agent = getattr(evt, "agent_id", None)
            if event_agent and event_agent != session.agent_id:
                slog.warning(
                    "handoff_rejected_agent_mismatch",
                    session_id=session.session_id,
                    expected_agent=session.agent_id,
                    received_agent=event_agent,
                )
                session.handoff_state = HandoffState.FAILED
                session.handoff_error = "agent_id_mismatch"
                return

            # 4. Call ID validation
            event_call_id = getattr(evt, "call_id", None)
            valid_call_ids = {session.call_id, session.call_sid} - {None, ""}
            if event_call_id and valid_call_ids and event_call_id not in valid_call_ids:
                slog.warning(
                    "handoff_rejected_call_id_mismatch",
                    session_id=session.session_id,
                    expected_call_ids=list(valid_call_ids),
                    received_call_id=event_call_id,
                )
                session.handoff_state = HandoffState.FAILED
                session.handoff_error = "call_id_mismatch"
                return

            # 5. Authoritative handoff configuration check
            agent_cfg = session.agent_config
            handoff_enabled = False
            if agent_cfg is not None:
                handoff_enabled = getattr(agent_cfg, "human_handoff_enabled", False)
            else:
                handoff_enabled = self.settings.human_handoff_enabled

            # Correlated call identifier
            call_to_transfer = session.call_sid or session.call_id or session.session_id

            if not handoff_enabled:
                slog.warning(
                    "handoff_rejected_disabled_in_config",
                    session_id=session.session_id,
                    organization_id=session.organization_id,
                    agent_id=session.agent_id,
                )
                session.handoff_state = HandoffState.FAILED
                session.handoff_error = "human_handoff_disabled"
                if session.voice_engine_client is not None:
                    await session.voice_engine_client.send_handoff_fallback(
                        call_id=call_to_transfer,
                        reason="HANDOFF_DISABLED",
                        prompt_instruction="Inform the caller politely that human counselor transfer is not available at this time.",
                    )
                return

            # 6. Mark handoff in progress and capture event metadata
            session.handoff_state = HandoffState.IN_PROGRESS
            raw_reason = getattr(evt, "reason", "caller_requested_human")
            reason = (
                str(raw_reason)
                if isinstance(raw_reason, str) and raw_reason.strip()
                else "caller_requested_human"
            )
            session.handoff_reason = reason
            raw_role = getattr(evt, "requested_role", "admission_counselor")
            requested_role = (
                str(raw_role)
                if isinstance(raw_role, str) and raw_role.strip()
                else "admission_counselor"
            )
            raw_dept = getattr(evt, "requested_department", "admissions")
            requested_dept = (
                str(raw_dept)
                if isinstance(raw_dept, str) and raw_dept.strip()
                else "admissions"
            )
            session.requested_role = requested_role
            session.requested_department = requested_dept
            raw_handoff_id = getattr(evt, "handoff_id", None)
            event_handoff_id = (
                str(raw_handoff_id)
                if isinstance(raw_handoff_id, str) and raw_handoff_id.strip()
                else None
            )
            if event_handoff_id:
                session.handoff_id = event_handoff_id

            slog.info(
                "human_handoff_started",
                session_id=session.session_id,
                call_id=call_to_transfer,
                call_sid=session.call_sid,
                stream_sid=session.stream_sid,
                organization_id=session.organization_id,
                agent_id=session.agent_id,
                reason=reason,
                requested_role=requested_role,
            )

            # 7. Immediately acknowledge receipt to Voice Engine (hold_media=True)
            if session.voice_engine_client is not None:
                await session.voice_engine_client.send_handoff_acknowledged(
                    call_id=call_to_transfer,
                    status="resolving_target",
                    hold_media=True,
                )

            # 8. Stop and flush AI audio (carrier clear + drain queue)
            session.trigger_interruption()
            session.drain_outbound_queue()

            if websocket.client_state == WebSocketState.CONNECTED:
                try:
                    if session.provider == "exotel" or session.stream_sid:
                        actual_sid = session.stream_sid or ""
                        if actual_sid.lower() == "none":
                            actual_sid = ""
                        clear_pkt = {
                            "event": "clear",
                            "streamSid": actual_sid,
                        }
                        await websocket.send_text(json.dumps(clear_pkt))
                    else:
                        clear_msg = InternalAudioMessage(type=FrameType.INTERRUPT)
                        await websocket.send_text(clear_msg.to_json_str())
                except (RuntimeError, WebSocketDisconnect, OSError):
                    pass

            # Resolve caller number to pass:
            # - If caller explicitly requested another number in the event, validate and normalize it
            # - Otherwise reuse trusted caller_number_e164 already extracted from Exotel
            # - Otherwise fallback to normalizing session.from_number
            # - If unavailable or invalid, pass None safely without prompting caller
            explicit_caller_num = getattr(evt, "caller_phone_number", None) or getattr(
                evt, "contact_number", None
            )
            caller_num_to_pass: str | None = None
            if explicit_caller_num:
                caller_num_to_pass = normalize_phone_number_e164(
                    str(explicit_caller_num)
                )
            if not caller_num_to_pass:
                if session.caller_number_e164 and is_valid_e164(
                    session.caller_number_e164
                ):
                    caller_num_to_pass = session.caller_number_e164
                elif session.from_number:
                    caller_num_to_pass = normalize_phone_number_e164(
                        session.from_number
                    )

            # 9. Query authoritative Backend resolve-handoff endpoint
            req_staff_id = getattr(evt, "requested_staff_id", None)
            if req_staff_id is not None and not isinstance(req_staff_id, str):
                req_staff_id = None

            conf_val = getattr(evt, "confidence", None)
            if conf_val is not None and not isinstance(conf_val, (int, float)):
                conf_val = None

            resolve_req = HandoffResolveRequest(
                call_id=call_to_transfer,
                organization_id=session.organization_id or "",
                agent_id=session.agent_id or "",
                requested_role=requested_role,
                requested_department=requested_dept,
                requested_staff_id=req_staff_id,
                caller_phone_number=caller_num_to_pass,
                reason=reason,
                confidence=conf_val,
            )

            resolve_resp = await self.backend_handoff_client.resolve_handoff(
                resolve_req
            )

            # 10. Handle NO_ELIGIBLE_STAFF or Backend Error (Fail Closed)
            if not resolve_resp.success or not resolve_resp.data.eligible:
                error_code = resolve_resp.data.error_code or "NO_ELIGIBLE_STAFF"
                fallback_msg = (
                    resolve_resp.data.fallback_message
                    or "All our admission counselors are currently assisting other callers. Please leave your details or we will arrange a callback."
                )
                slog.warning(
                    "handoff_backend_resolution_rejected",
                    session_id=session.session_id,
                    call_id=call_to_transfer,
                    error_code=error_code,
                    message=resolve_resp.message,
                )
                session.handoff_state = HandoffState.FAILED
                session.handoff_error = error_code

                # Report failed status to Backend if handoff_id is assigned
                if resolve_resp.data.handoff_id:
                    await self.backend_handoff_client.report_handoff_status(
                        HandoffStatusRequest(
                            handoff_id=resolve_resp.data.handoff_id,
                            call_id=call_to_transfer,
                            organization_id=session.organization_id or "",
                            status="failed",
                            failure_reason=error_code,
                        )
                    )

                # Send handoff.fallback to Voice Engine so AI conversation resumes gracefully
                if session.voice_engine_client is not None:
                    await session.voice_engine_client.send_handoff_fallback(
                        call_id=call_to_transfer,
                        reason=error_code,
                        prompt_instruction=fallback_msg,
                    )
                return

            # 11. Validate Backend Response: Tenant Isolation & Destination E.164
            staff_data = resolve_resp.data
            backend_org = staff_data.organization_id
            if backend_org and backend_org != session.organization_id:
                slog.warning(
                    "handoff_rejected_backend_tenant_mismatch",
                    session_id=session.session_id,
                    session_org=session.organization_id,
                    backend_org=backend_org,
                )
                session.handoff_state = HandoffState.FAILED
                session.handoff_error = "backend_tenant_mismatch"
                if session.voice_engine_client is not None:
                    await session.voice_engine_client.send_handoff_fallback(
                        call_id=call_to_transfer,
                        reason="TENANT_MISMATCH",
                    )
                return

            raw_destination = (staff_data.destination_phone_number or "").strip()
            # Strict E.164 normalization and validation (+91XXXXXXXXXX, 13 chars)
            cleaned_target = re.sub(r"[\s\-\(\)\.]", "", raw_destination)
            if cleaned_target.startswith("91") and len(cleaned_target) == 12:
                cleaned_target = f"+{cleaned_target}"
            elif cleaned_target.startswith("0") and len(cleaned_target) == 11:
                cleaned_target = f"+91{cleaned_target[1:]}"
            elif len(cleaned_target) == 10 and cleaned_target.isdigit():
                cleaned_target = f"+91{cleaned_target}"

            if not (
                cleaned_target.startswith("+91")
                and len(cleaned_target) == 13
                and cleaned_target[3:].isdigit()
            ):
                slog.warning(
                    "handoff_rejected_invalid_backend_destination",
                    session_id=session.session_id,
                    call_id=call_to_transfer,
                    destination=mask_phone_number(raw_destination),
                )
                session.handoff_state = HandoffState.FAILED
                session.handoff_error = "invalid_destination_phone_number"
                if session.voice_engine_client is not None:
                    await session.voice_engine_client.send_handoff_fallback(
                        call_id=call_to_transfer,
                        reason="INVALID_DESTINATION",
                    )
                return

            target_number = cleaned_target
            session.handoff_id = staff_data.handoff_id
            session.staff_member_id = staff_data.staff_member_id
            session.staff_name = staff_data.staff_name
            session.handoff_target_number = target_number
            session.handoff_announcement = (
                staff_data.holding_announcement or staff_data.announcement_message
            )

            # 12. Report 'ringing' to Backend
            await self.backend_handoff_client.report_handoff_status(
                HandoffStatusRequest(
                    handoff_id=session.handoff_id,
                    call_id=call_to_transfer,
                    organization_id=session.organization_id or "",
                    status="ringing",
                    staff_member_id=session.staff_member_id,
                )
            )

            # 13. Record handoff state & cache in session manager for Exotel Call Flow lookup
            session.handoff_state = HandoffState.COMPLETED
            session.handoff_completed_at = datetime.now(timezone.utc)
            if self.session_manager is not None:
                self.session_manager.record_handoff(
                    call_sid=call_to_transfer,
                    target_number=target_number,
                    session_id=session.session_id,
                    organization_id=session.organization_id,
                    agent_id=session.agent_id,
                    reason=reason,
                    handoff_id=session.handoff_id,
                    staff_member_id=session.staff_member_id,
                    staff_name=session.staff_name,
                )

            # 14. Execute Exotel Transfer
            plan_client = self.exotel_client_for(session) if self.exotel_client is not None else None
            if self.exotel_client is not None and plan_client is None:
                # Premium call without Premium Exotel creds: no REST transfer. The call is not
                # dropped; the voice engine is closed below and Exotel's own call flow
                # (Passthru handoff-decision -> Connect handoff-number) performs the transfer.
                slog.warning(
                    "human_handoff_rest_transfer_skipped_missing_premium_creds",
                    session_id=session.session_id,
                    call_id=call_to_transfer,
                )
            elif plan_client is not None:
                try:
                    transfer_result = await plan_client.transfer_call(
                        call_id=call_to_transfer,
                        target_phone_number=target_number,
                    )
                    transfer_status = (
                        transfer_result.get("status")
                        if isinstance(transfer_result, dict)
                        else "initiated"
                    )
                    slog.info(
                        "human_handoff_transfer_succeeded",
                        session_id=session.session_id,
                        call_id=call_to_transfer,
                        transfer_status=transfer_status,
                    )
                except GatewayError as ge:
                    if "502" in ge.message:
                        session.handoff_state = HandoffState.FAILED
                        session.handoff_error = ge.message
                        slog.warning(
                            "human_handoff_transfer_failed",
                            session_id=session.session_id,
                            call_id=call_to_transfer,
                            error=ge.message,
                        )
                        await self.backend_handoff_client.report_handoff_status(
                            HandoffStatusRequest(
                                handoff_id=session.handoff_id,
                                call_id=call_to_transfer,
                                organization_id=session.organization_id or "",
                                status="failed",
                                staff_member_id=session.staff_member_id,
                                failure_reason=ge.message,
                            )
                        )
                        if session.voice_engine_client is not None:
                            await session.voice_engine_client.send_handoff_fallback(
                                call_id=call_to_transfer,
                                reason="CARRIER_TRANSFER_FAILED",
                            )
                        return
                    # On live accounts where REST mid-call transfer is disabled (403),
                    # Exotel Call Flow applet progression serves as the primary carrier transfer.
                    slog.info(
                        "exotel_rest_transfer_not_supported_using_call_flow",
                        session_id=session.session_id,
                        call_id=call_to_transfer,
                        status_code=403,
                    )
                except (httpx.HTTPError, OSError, RuntimeError) as exc:
                    slog.warning(
                        "human_handoff_transfer_failed_unexpected",
                        session_id=session.session_id,
                        call_id=call_to_transfer,
                        error=str(exc),
                    )

            # 15. Send session.end(reason="transferred_to_human") and close Voice Engine
            if session.voice_engine_client is not None:
                try:
                    await session.voice_engine_client.send_session_end(
                        reason="transferred_to_human",
                        call_id=call_to_transfer,
                    )
                    await session.voice_engine_client.close(
                        reason="transferred_to_human"
                    )
                except Exception as close_err:  # noqa: BLE001
                    logger.debug("voice_engine_close_error_on_handoff: %s", close_err)

            # 16. Report 'completed' status to Backend
            await self.backend_handoff_client.report_handoff_status(
                HandoffStatusRequest(
                    handoff_id=session.handoff_id,
                    call_id=call_to_transfer,
                    organization_id=session.organization_id or "",
                    status="completed",
                    staff_member_id=session.staff_member_id,
                    provider_transfer_sid=session.call_sid,
                )
            )

            # 17. Signal Exotel Call Flow progression: Gracefully close carrier WebSocket
            slog.info(
                "human_handoff_carrier_progression_signaled",
                session_id=session.session_id,
                call_id=call_to_transfer,
                target_number=mask_phone_number(target_number),
            )
            session.cancellation_event.set()
            if websocket.client_state == WebSocketState.CONNECTED:
                try:
                    await websocket.close(
                        code=1000, reason="Handoff to human counselor"
                    )
                except (RuntimeError, OSError):
                    pass

        try:
            if self.voice_engine_transport is not None and hasattr(
                self.voice_engine_transport, "initialize_session"
            ):
                ve_client = await self.voice_engine_transport.initialize_session(
                    session_id=session.session_id,
                    outbound_queue=session.outbound_audio_queue,
                    organization_id=session.organization_id,
                    agent_id=session.agent_id,
                    agent_config=session.agent_config,
                    call_id=session.backend_call_id or session.call_id or session.call_sid,
                    call_direction=session.call_direction or "inbound",
                    voice_plan=self.voice_plan_for(session),
                    on_audio_output=on_audio_output,
                    on_response_cancelled=on_response_cancelled,
                    on_transcript_final=on_transcript_final,
                    on_lead_extracted=on_lead_extracted,
                    on_call_summary=on_call_summary,
                    on_response_end=on_response_end,
                    on_human_handoff=on_human_handoff,
                    on_error=on_voice_engine_error,
                    on_whatsapp_delivery_requested=on_whatsapp_delivery_requested,
                    on_whatsapp_followup_candidate=on_whatsapp_followup_candidate,
                )
                session.voice_engine_client = ve_client
            return True
        except (GatewayError, OSError, RuntimeError) as ve_init_err:
            slog.warning(
                "voice_engine_transport_init_failed",
                session_id=session.session_id,
                error=str(ve_init_err),
            )
            return False

    async def terminate_carrier_call(
        self,
        session: RealtimeVoiceSession,
    ) -> dict[str, Any]:
        """Issue carrier-side PSTN call termination for the active session.

        Distinguishes local WebSocket/session cleanup from confirmed carrier-side termination.
        Safe against duplicate calls: records carrier_termination_requested and carrier_terminated.
        """
        call_id = session.call_sid or session.call_id
        if not call_id:
            slog.warning(
                "carrier_termination_skipped_missing_call_id",
                session_id=session.session_id,
            )
            return {"status": "skipped", "reason": "missing_call_id"}

        if session.carrier_terminated:
            slog.info(
                "carrier_termination_already_completed",
                session_id=session.session_id,
                call_id=mask_identifier(call_id),
            )
            return {"status": "already_terminated", "call_sid": call_id}

        session.carrier_termination_requested = True
        slog.info(
            "carrier_termination_initiating",
            session_id=session.session_id,
            call_id=mask_identifier(call_id),
            provider=session.provider,
        )

        term_client = self.exotel_client_for(session)
        if term_client is None:
            session.carrier_termination_requested = False
            return {"status": "skipped", "reason": "premium_exotel_credentials_missing"}

        try:
            result = await term_client.terminate_call(
                call_sid=call_id,
                caller_number=session.from_number,
                call_direction=session.call_direction,
            )
            status = result.get("status")
            if status in ("hangup_accepted", "already_terminated", "no_active_legs"):
                session.carrier_terminated = True
                if result.get("leg_sid"):
                    session.set_leg_sid(str(result["leg_sid"]))

            slog.info(
                "carrier_termination_result",
                session_id=session.session_id,
                call_id=mask_identifier(call_id),
                result_status=status,
            )
            return result
        except GatewayError as ge:
            slog.warning(
                "carrier_termination_gateway_error",
                session_id=session.session_id,
                call_id=mask_identifier(call_id),
                error_code=ge.code.value,
                message=ge.message,
            )
            return {
                "status": "failed",
                "error": ge.message,
                "error_code": ge.code.value,
            }
        except Exception as exc:  # noqa: BLE001
            slog.warning(
                "carrier_termination_unexpected_error",
                session_id=session.session_id,
                call_id=mask_identifier(call_id),
                error=str(exc),
            )
            return {"status": "failed", "error": str(exc)}

    async def _inbound_receive_loop(
        self,
        websocket: WebSocket,
        session: RealtimeVoiceSession,
    ) -> None:
        """Receive caller audio messages, validate payload safety, and buffer."""
        while not session.cancellation_event.is_set():
            try:
                message = await websocket.receive()
                msg_type = message.get("type")

                if msg_type == "websocket.disconnect":
                    break

                raw_bytes = message.get("bytes")
                raw_text = message.get("text")

                raw_data = raw_bytes if raw_bytes is not None else raw_text
                if raw_data is None:
                    continue

                # 1. Native Exotel AgentStream packet parsing
                is_exotel_event = False
                text_content = ""
                if isinstance(raw_data, str):
                    text_content = raw_data
                elif isinstance(raw_data, bytes) and raw_data.strip().startswith(b"{"):
                    try:
                        text_content = raw_data.decode("utf-8")
                    except UnicodeDecodeError:
                        text_content = ""

                if text_content and text_content.strip().startswith("{"):
                    try:
                        json_obj = json.loads(text_content)
                        if isinstance(json_obj, dict) and "event" in json_obj:
                            is_exotel_event = True
                            await self._handle_exotel_inbound_message(
                                websocket=websocket,
                                session=session,
                                msg=json_obj,
                                slog=slog,
                            )
                    except json.JSONDecodeError:
                        is_exotel_event = False

                if is_exotel_event:
                    continue

                # 2. Generic internal frame parsing fallback (local simulator / generic clients)
                try:
                    internal_msg = InternalAudioMessage.from_raw_input(
                        raw_data=raw_data,
                        max_message_size=self.settings.max_message_size_bytes,
                        max_frame_size=self.settings.max_audio_frame_size_bytes,
                    )
                except GatewayError as g_err:
                    slog.warning(
                        "frame_validation_rejected",
                        session_id=session.session_id,
                        error_code=g_err.code.value,
                        message=g_err.message,
                    )
                    continue

                # Process message type
                if internal_msg.type == FrameType.INTERRUPT:
                    session.trigger_interruption()
                elif internal_msg.type == FrameType.PING:
                    pong = InternalAudioMessage(type=FrameType.PONG)
                    await websocket.send_text(pong.to_json_str())
                elif internal_msg.type == FrameType.PONG:
                    session.touch_activity()
                elif internal_msg.type == FrameType.AUDIO:
                    try:
                        audio_frame = internal_msg.to_audio_frame(
                            max_frame_size_bytes=self.settings.max_audio_frame_size_bytes
                        )
                        await session.push_inbound_frame(audio_frame)

                        # Forward to Voice Engine if transport is active
                        if self.voice_engine_transport is not None:
                            try:
                                await self.voice_engine_transport.send_audio(
                                    session.session_id, audio_frame
                                )
                            except (GatewayError, OSError, RuntimeError) as ve_fwd_err:
                                slog.debug(
                                    "voice_engine_audio_fwd_failed",
                                    session_id=session.session_id,
                                    error=str(ve_fwd_err),
                                )

                        # Dequeue from session inbound buffer now that frame has been delivered to Voice Engine
                        if not session.inbound_audio_queue.empty():
                            try:
                                session.inbound_audio_queue.get_nowait()
                                session.inbound_audio_queue.task_done()
                            except (asyncio.QueueEmpty, ValueError):
                                pass
                    except GatewayError as ge:
                        slog.warning(
                            "audio_frame_rejected",
                            session_id=session.session_id,
                            error_code=ge.code.value,
                            message=ge.message,
                        )

            except WebSocketDisconnect:
                break
            except asyncio.CancelledError:
                break
            except (RuntimeError, ValueError, OSError) as loop_err:
                slog.warning(
                    "inbound_loop_error",
                    session_id=session.session_id,
                    error=str(loop_err),
                )
                break

    async def _handle_exotel_inbound_message(
        self,
        websocket: WebSocket,
        session: RealtimeVoiceSession,
        msg: dict[str, Any],
        slog: StructuredGatewayLogger,
    ) -> None:
        """Handle native Exotel AgentStream wire protocol events."""
        t_evt_start = time.perf_counter()
        event = str(msg.get("event", "")).lower()
        session.provider = "exotel"
        session.touch_activity()

        # Extract top-level streamSid across possible casing and naming variations
        top_stream_sid = (
            msg.get("streamSid")
            or msg.get("stream_sid")
            or msg.get("StreamSid")
            or msg.get("streamId")
            or msg.get("stream_id")
            or msg.get("StreamId")
            or msg.get("sid")
        )
        if top_stream_sid and not session.stream_sid:
            session.set_stream_sid(str(top_stream_sid))

        if event == "connected":
            ev_ms = round((time.perf_counter() - t_evt_start) * 1000, 2)
            self.metrics.record_latency("exotel_event_processing_ms", ev_ms)
            slog.info(
                "exotel_connected",
                session_id=session.session_id,
                exotel_event_processing_ms=ev_ms,
            )

        elif event == "start":
            # Guard against duplicate start frames if session already initialized
            if session.voice_engine_client is not None and session.stream_sid:
                slog.info(
                    "exotel_start_event_already_processed",
                    session_id=session.session_id,
                    stream_sid=session.stream_sid,
                    call_sid=session.call_sid,
                )
                return

            start_data = msg.get("start", {})
            if isinstance(start_data, dict):
                start_stream_sid = (
                    start_data.get("streamSid")
                    or start_data.get("stream_sid")
                    or start_data.get("StreamSid")
                    or start_data.get("streamId")
                    or start_data.get("stream_id")
                    or start_data.get("StreamId")
                    or start_data.get("sid")
                    or top_stream_sid
                )
                if start_stream_sid:
                    session.set_stream_sid(str(start_stream_sid))

                call_sid = (
                    start_data.get("callSid")
                    or start_data.get("CallSid")
                    or start_data.get("call_sid")
                    or msg.get("callSid")
                    or msg.get("CallSid")
                    or msg.get("call_sid")
                    or session.call_sid
                )
                if not call_sid and session.session_id.startswith("exotel_"):
                    parts = session.session_id.split("_")
                    if len(parts) >= 2 and parts[1] and parts[1] not in ("", "unknown"):
                        call_sid = parts[1]
                if call_sid:
                    session.call_sid = str(call_sid)
                    if not session.call_id:
                        session.call_id = str(call_sid)

                custom_params = start_data.get("customParameters", {})
                if isinstance(custom_params, dict):
                    session.provider_metadata.update(custom_params)
                    for cp_k in (
                        "to",
                        "To",
                        "callTo",
                        "CallTo",
                        "called",
                        "Called",
                        "exophone",
                        "ExoPhone",
                    ):
                        if cp_k in custom_params and not session.to_number:
                            session.to_number = str(custom_params[cp_k])
                    for cp_k in (
                        "from",
                        "From",
                        "callFrom",
                        "CallFrom",
                        "caller",
                        "Caller",
                    ):
                        if cp_k in custom_params and not session.from_number:
                            session.from_number = str(custom_params[cp_k])
                    cp_cid = (
                        custom_params.get("contact_id")
                        or custom_params.get("contactId")
                        or custom_params.get("contact_uuid")
                        or custom_params.get("ContactId")
                    )
                    if cp_cid:
                        session.set_contact_id(str(cp_cid))

                for k in (
                    "from",
                    "to",
                    "direction",
                    "callFrom",
                    "callTo",
                    "From",
                    "To",
                    "CallFrom",
                    "CallTo",
                    "Direction",
                    "Called",
                    "ExoPhone",
                ):
                    val = start_data.get(k)
                    if val:
                        session.provider_metadata[k] = val

                for fk in ("from", "From", "callFrom", "CallFrom", "caller", "Caller"):
                    if fk in start_data and not session.from_number:
                        session.from_number = str(start_data[fk])
                        break

                for tk in (
                    "to",
                    "To",
                    "callTo",
                    "CallTo",
                    "called",
                    "Called",
                    "exophone",
                    "ExoPhone",
                    "destination",
                    "Destination",
                ):
                    if tk in start_data and not session.to_number:
                        val = str(start_data[tk]).strip()
                        if val:
                            session.to_number = val
                        break

                sd_cid = (
                    start_data.get("contact_id")
                    or start_data.get("contactId")
                    or start_data.get("contact_uuid")
                    or start_data.get("ContactId")
                )
                if sd_cid and not session.contact_id:
                    session.set_contact_id(str(sd_cid))

                # Negotiate carrier media format from start event
                media_format = start_data.get("mediaFormat", {})
                if isinstance(media_format, dict):
                    enc = media_format.get("encoding")
                    rate = media_format.get("sampleRate")
                    session.update_carrier_media_format(
                        encoding=str(enc) if enc else None,
                        sample_rate=int(rate) if rate else None,
                    )

            # Fail closed: call_sid is required for call identity
            if not session.call_sid or session.call_sid.strip() in ("", "unknown"):
                slog.warning(
                    "exotel_start_missing_call_sid_fail_closed",
                    session_id=session.session_id,
                )
                if websocket.client_state == WebSocketState.CONNECTED:
                    await websocket.close(
                        code=1008, reason="Missing CallSid in start event"
                    )
                session.cancellation_event.set()
                return

            # Fail closed: destination DID is required for tenant routing
            dest_did = session.to_number or ""
            if not dest_did or dest_did.strip() in ("", "unknown"):
                slog.warning(
                    "exotel_start_missing_did_fail_closed",
                    session_id=session.session_id,
                    call_sid=mask_identifier(session.call_sid),
                )
                if websocket.client_state == WebSocketState.CONNECTED:
                    await websocket.close(
                        code=1008, reason="Missing destination DID in start event"
                    )
                session.cancellation_event.set()
                return

            # Canonicalize caller number and called DID
            if session.from_number:
                session.set_caller_number(session.from_number)
            if dest_did:
                session.set_called_did(dest_did)
            if session.caller_number_e164:
                session.provider_metadata["caller_number_e164"] = (
                    session.caller_number_e164
                )
            if session.did:
                session.provider_metadata["did_e164"] = session.did
            if session.contact_id:
                session.provider_metadata["contact_id"] = session.contact_id

            # If tenant identity not yet resolved, resolve DID authoritatively
            if (
                not session.organization_id
                or not session.agent_id
                or session.organization_id.startswith("pending_")
                or session.agent_id.startswith("pending_")
            ):
                slog.info(
                    "exotel_start_did_resolution_started",
                    session_id=session.session_id,
                    destination_did=mask_phone_number(dest_did),
                    call_sid=mask_identifier(session.call_sid),
                )
                try:
                    caller_for_resolve = (
                        session.caller_number_e164 or session.from_number
                    )
                    did_for_resolve = session.did or dest_did
                    resolution = (
                        await self.phone_assignment_resolver.resolve_phone_assignment(
                            PhoneAssignmentRequest(
                                phone_number=dest_did,
                                caller_number=caller_for_resolve,
                                provider="exotel",
                                call_sid=session.call_sid,
                                did=did_for_resolve,
                            )
                        )
                    )
                except Exception as res_err:  # noqa: BLE001
                    slog.warning(
                        "exotel_start_did_resolution_failed_fail_closed",
                        session_id=session.session_id,
                        destination_did=mask_phone_number(dest_did),
                        error=str(res_err),
                    )
                    if websocket.client_state == WebSocketState.CONNECTED:
                        await websocket.close(code=1008, reason="DID resolution failed")
                    session.cancellation_event.set()
                    return

                # Strict validation: fail closed if tenant or agent is inactive or placeholder
                org = (resolution.organization_id or "").strip()
                agt = (resolution.agent_id or "").strip()
                if (
                    not org
                    or not agt
                    or org in ("pending_contract_org", "unknown", "default")
                    or agt in ("pending_contract_admission_agent", "unknown", "default")
                    or org.startswith("pending_")
                    or agt.startswith("pending_")
                    or not resolution.is_active
                    or (
                        resolution.agent_config
                        and not resolution.agent_config.is_active
                    )
                ):
                    slog.warning(
                        "exotel_start_inactive_or_invalid_tenant_fail_closed",
                        session_id=session.session_id,
                        organization_id=org,
                        agent_id=agt,
                        is_active=resolution.is_active,
                    )
                    if websocket.client_state == WebSocketState.CONNECTED:
                        await websocket.close(
                            code=1008, reason="Tenant or agent inactive/unauthorized"
                        )
                    session.cancellation_event.set()
                    return

                session.organization_id = org
                session.agent_id = agt
                session.agent_config = resolution.agent_config
                if resolution.transfer_number:
                    session.transfer_number = resolution.transfer_number

                slog.info(
                    "exotel_start_did_resolution_success",
                    session_id=session.session_id,
                    destination_did=mask_phone_number(dest_did),
                    organization_id=mask_identifier(org),
                    agent_id=mask_identifier(agt),
                )

            slog.info(
                "exotel_stream_started",
                session_id=session.session_id,
                stream_sid=session.stream_sid,
                call_sid=session.call_sid,
            )

            # Ensure backend call is registered in authoritative database (non-blocking for real-time audio loop)
            if not session.backend_call_id and not session.is_registered_in_backend:
                reg_task = asyncio.create_task(
                    self._ensure_backend_call_registered(session),
                    name=f"register_call_{session.session_id}",
                )
                session.pending_persistence_tasks.append(reg_task)
                session.active_tasks.add(reg_task)
                def _on_reg_done(t: asyncio.Task[Any]) -> None:
                    if t in session.pending_persistence_tasks:
                        session.pending_persistence_tasks.remove(t)
                    session.active_tasks.discard(t)

                reg_task.add_done_callback(_on_reg_done)

            # Connect and initialize Voice Engine transport if not already initialized
            if (
                session.voice_engine_client is None
                and self.settings.voice_engine_enabled
            ):
                ve_success = await self._initialize_voice_engine_for_session(
                    session, websocket
                )
                if not ve_success:
                    slog.warning(
                        "exotel_start_voice_engine_connect_failed_fail_closed",
                        session_id=session.session_id,
                    )
                    if session.call_sid and self.exotel_client is not None:
                        try:
                            await self.terminate_carrier_call(session)
                        except Exception as term_err:  # noqa: BLE001
                            slog.warning(
                                "exotel_start_carrier_termination_failed",
                                session_id=session.session_id,
                                error=str(term_err),
                            )
                    if websocket.client_state == WebSocketState.CONNECTED:
                        await websocket.close(
                            code=1008, reason="Voice Engine connection failed"
                        )
                    session.cancellation_event.set()
                    return

            stream_setup_ms = round((time.perf_counter() - t_evt_start) * 1000, 2)
            self.metrics.record_latency("exotel_stream_setup_ms", stream_setup_ms)
            slog.info(
                "exotel_stream_setup_timing",
                call_id=mask_identifier(session.call_sid),
                session_id=session.session_id,
                stream_sid=session.stream_sid,
                component="exotel_boundary",
                status="ready",
                exotel_stream_setup_ms=stream_setup_ms,
                latency_ms=stream_setup_ms,
            )

        elif event == "media":
            t_media_start = time.perf_counter()
            media_info = msg.get("media", {})
            # Extract stream_sid from media packet if not yet established
            media_stream_sid = (
                top_stream_sid
                or (
                    media_info.get("streamSid")
                    if isinstance(media_info, dict)
                    else None
                )
                or (
                    media_info.get("stream_sid")
                    if isinstance(media_info, dict)
                    else None
                )
                or (
                    media_info.get("StreamSid")
                    if isinstance(media_info, dict)
                    else None
                )
                or (
                    media_info.get("streamId") if isinstance(media_info, dict) else None
                )
            )
            if media_stream_sid and not session.stream_sid:
                session.set_stream_sid(str(media_stream_sid))

            b64_payload = ""
            if isinstance(media_info, dict):
                b64_payload = str(media_info.get("payload", ""))
            elif "payload" in msg:
                b64_payload = str(msg.get("payload", ""))

            if not b64_payload:
                return

            try:
                carrier_raw = base64.b64decode(b64_payload)
            except (ValueError, binascii.Error) as dec_err:
                slog.warning(
                    "exotel_media_decode_error",
                    session_id=session.session_id,
                    error=str(dec_err),
                )
                return

            if not carrier_raw:
                return

            # Transcode carrier audio using negotiated format to Voice Engine (16kHz PCM16)
            t_tc_start = time.perf_counter()
            pcm16_16k = transcode_carrier_to_voice_engine(
                carrier_raw,
                encoding=session.carrier_encoding,
                source_rate=session.carrier_sample_rate,
                target_rate=16000,
            )
            tc_ms = round((time.perf_counter() - t_tc_start) * 1000, 2)
            self.metrics.record_latency("audio_processing_ms", tc_ms)

            frame = AudioFrame(
                data=pcm16_16k,
                timestamp_ms=int(time.time() * 1000),
                format="pcm16_16k",
                metadata={"sample_rate": 16000, "channels": 1},
                enqueued_at=time.perf_counter(),
            )
            session.last_caller_audio_sent_at = time.perf_counter()

            await session.push_inbound_frame(frame)
            if (
                session.stats.frames_received == 1
                or session.stats.frames_received % 50 == 0
            ):
                slog.info(
                    "exotel_media_received",
                    session_id=session.session_id,
                    frame_count=session.stats.frames_received,
                    carrier_bytes=len(carrier_raw),
                    pcm_bytes=len(pcm16_16k),
                )

            if self.voice_engine_transport is not None:
                t_ve_fwd = time.perf_counter()
                try:
                    await self.voice_engine_transport.send_audio(
                        session.session_id, frame
                    )
                    self.metrics.record_latency(
                        "voice_engine_transport_ms",
                        round((time.perf_counter() - t_ve_fwd) * 1000, 2),
                    )
                except (GatewayError, OSError, RuntimeError) as ve_err:
                    slog.debug(
                        "voice_engine_exotel_audio_fwd_failed",
                        session_id=session.session_id,
                        error=str(ve_err),
                    )

            # Dequeue from session inbound buffer now that frame has been delivered to Voice Engine
            if not session.inbound_audio_queue.empty():
                try:
                    session.inbound_audio_queue.get_nowait()
                    session.inbound_audio_queue.task_done()
                except (asyncio.QueueEmpty, ValueError):
                    pass

            frame_proc_ms = round((time.perf_counter() - t_media_start) * 1000, 2)
            self.metrics.record_latency("audio_frame_processing_ms", frame_proc_ms)

        elif event == "dtmf":
            self.metrics.record_latency(
                "exotel_event_processing_ms",
                round((time.perf_counter() - t_evt_start) * 1000, 2),
            )
            dtmf_obj = msg.get("dtmf", {})
            digit = ""
            if isinstance(dtmf_obj, dict):
                digit = str(dtmf_obj.get("digit", ""))
            elif "digit" in msg:
                digit = str(msg.get("digit", ""))

            slog.info(
                "exotel_dtmf_received",
                session_id=session.session_id,
                digit=digit[:1],
            )
            if self.voice_engine_transport is not None:
                try:
                    norm_event = NormalizedTelephonyEvent(
                        event_type=TelephonyEventType.DTMF,
                        call_id=session.call_sid or session.session_id,
                        session_id=session.session_id,
                        timestamp=datetime.now(timezone.utc),
                        dtmf_digit=digit,
                    )
                    await self.voice_engine_transport.send_event(
                        session.session_id, norm_event
                    )
                except Exception as dtmf_err:  # noqa: BLE001
                    slog.debug("dtmf_forward_failed", error=str(dtmf_err))

        elif event == "clear":
            session.drain_outbound_queue()
            self.metrics.record_latency(
                "exotel_event_processing_ms",
                round((time.perf_counter() - t_evt_start) * 1000, 2),
            )
            slog.info("exotel_clear_processed", session_id=session.session_id)

        elif event == "stop":
            self.metrics.record_latency(
                "exotel_event_processing_ms",
                round((time.perf_counter() - t_evt_start) * 1000, 2),
            )
            slog.info("exotel_stop_received", session_id=session.session_id)
            if self.voice_engine_transport is not None:
                try:
                    stop_evt = NormalizedTelephonyEvent(
                        event_type=TelephonyEventType.STOP,
                        call_id=session.call_sid or session.session_id,
                        session_id=session.session_id,
                        timestamp=datetime.now(timezone.utc),
                        stop_reason="exotel_stream_stop",
                    )
                    await self.voice_engine_transport.send_event(
                        session.session_id, stop_evt
                    )
                except (GatewayError, OSError, RuntimeError) as stop_err:
                    slog.debug(
                        "exotel_stop_forward_failed",
                        session_id=session.session_id,
                        error=str(stop_err),
                    )
            session.cancellation_event.set()

        else:
            slog.warning(
                "unknown_exotel_event",
                session_id=session.session_id,
                event=event,
            )

    async def _outbound_send_loop(
        self,
        websocket: WebSocket,
        session: RealtimeVoiceSession,
    ) -> None:
        """Dequeue outbound synthesized audio frames and stream over WebSocket with 20ms pacing."""
        frame_duration_sec: float = 0.020
        max_drift_lag_sec: float = 0.040  # Reset clock if lag exceeds 2 frames
        next_frame_time: float | None = None

        while not session.cancellation_event.is_set():
            try:
                frame = await session.outbound_audio_queue.get()
                queue_wait_ms = round(
                    (time.perf_counter() - frame.enqueued_at) * 1000, 2
                )
                self.metrics.record_latency("queue_wait_ms", queue_wait_ms)

                # Filter out stale audio from cancelled generations (Barge-in contract)
                frame_gen = frame.metadata.get("generation_id", "")
                if frame_gen and frame_gen in session.cancelled_generations:
                    session.outbound_audio_queue.task_done()
                    next_frame_time = None
                    continue

                if session.interruption_event.is_set():
                    session.interruption_event.clear()
                    next_frame_time = None

                if session.provider == "exotel" or session.stream_sid:
                    # If this is an Exotel session and stream_sid is not yet established, wait for start event
                    if (
                        session.provider == "exotel"
                        or session.session_id.startswith("exotel_")
                    ) and not session.stream_sid:
                        while (
                            not session.stream_sid
                            and not session.cancellation_event.is_set()
                        ):
                            try:
                                await asyncio.wait_for(
                                    session.stream_started_event.wait(), timeout=0.1
                                )
                            except asyncio.TimeoutError:
                                pass
                        if (
                            session.cancellation_event.is_set()
                            or not session.stream_sid
                        ):
                            session.outbound_audio_queue.task_done()
                            continue

                    actual_stream_sid = session.stream_sid or ""
                    if actual_stream_sid.lower() == "none":
                        actual_stream_sid = ""

                    if (
                        session.provider == "exotel"
                        or session.session_id.startswith("exotel_")
                    ) and not actual_stream_sid:
                        session.outbound_audio_queue.task_done()
                        continue

                    # Transcode Voice Engine PCM16 audio to carrier format (e.g. 8kHz linear PCM or mu-law)
                    t_trans = time.perf_counter()
                    downsampler = getattr(session, "carrier_downsampler", None)
                    if downsampler is None:
                        downsampler = Downsampler16kTo8k()
                        session.carrier_downsampler = downsampler
                    carrier_audio = transcode_voice_engine_to_carrier(
                        frame.data,
                        target_encoding=session.carrier_encoding,
                        target_rate=session.carrier_sample_rate,
                        downsampler=downsampler,
                    )
                    self.metrics.record_latency(
                        "audio_processing_ms",
                        round((time.perf_counter() - t_trans) * 1000, 2),
                    )

                    is_mulaw = (
                        "mulaw" in session.carrier_encoding.lower()
                        or "ulaw" in session.carrier_encoding.lower()
                    )
                    frame_bytes = 160 if is_mulaw else 320

                    # Chunk into exact 20ms frames (160 bytes for mu-law, 320 bytes for linear PCM)
                    raw_chunks = [
                        carrier_audio[i : i + frame_bytes]
                        for i in range(0, len(carrier_audio), frame_bytes)
                    ]
                    chunks: list[bytes] = []
                    for c in raw_chunks:
                        if len(c) < frame_bytes:
                            c = c + b"\x00" * (frame_bytes - len(c))
                        chunks.append(c)

                    if not chunks:
                        chunks = [b"\x00" * frame_bytes]

                    for chunk in chunks:
                        now = time.monotonic()
                        if (
                            next_frame_time is None
                            or (now - next_frame_time) > max_drift_lag_sec
                        ):
                            next_frame_time = now

                        delay = next_frame_time - now
                        if delay > 0:
                            await asyncio.sleep(delay)

                        if session.cancellation_event.is_set():
                            break
                        if session.interruption_event.is_set() or (
                            frame_gen and frame_gen in session.cancelled_generations
                        ):
                            next_frame_time = None
                            break

                        b64_payload = base64.b64encode(chunk).decode("ascii")
                        exotel_packet = {
                            "event": "media",
                            "streamSid": actual_stream_sid,
                            "media": {
                                "payload": b64_payload,
                            },
                        }
                        await websocket.send_text(json.dumps(exotel_packet))
                        session.stats.frames_sent += 1
                        session.stats.bytes_sent += len(chunk)
                        self.metrics.record_frame_sent(byte_count=len(chunk))

                        if (
                            session.stats.frames_sent == 1
                            or session.stats.frames_sent % 50 == 0
                        ):
                            slog.info(
                                "exotel_media_sent",
                                session_id=session.session_id,
                                frame_count=session.stats.frames_sent,
                                carrier_bytes=len(chunk),
                                stream_sid=mask_identifier(actual_stream_sid)
                                if actual_stream_sid
                                else "pending",
                            )

                        next_frame_time += frame_duration_sec

                    if session.outbound_audio_queue.empty():
                        next_frame_time = None

                else:
                    now = time.monotonic()
                    if (
                        next_frame_time is None
                        or (now - next_frame_time) > max_drift_lag_sec
                    ):
                        next_frame_time = now

                    delay = next_frame_time - now
                    if delay > 0:
                        await asyncio.sleep(delay)

                    if not session.cancellation_event.is_set():
                        outbound_msg = InternalAudioMessage.from_audio_frame(frame)
                        await websocket.send_text(outbound_msg.to_json_str())
                        session.stats.frames_sent += 1
                        session.stats.bytes_sent += len(frame.data)
                        self.metrics.record_frame_sent(byte_count=len(frame.data))
                        next_frame_time += frame_duration_sec

                    if session.outbound_audio_queue.empty():
                        next_frame_time = None

                session.outbound_audio_queue.task_done()

            except asyncio.CancelledError:
                break
            except WebSocketDisconnect:
                break
            except (RuntimeError, ValueError, OSError) as loop_err:
                slog.warning(
                    "outbound_loop_error",
                    session_id=session.session_id,
                    error=str(loop_err),
                )
                break

    async def _heartbeat_loop(
        self,
        websocket: WebSocket,
        session: RealtimeVoiceSession,
    ) -> None:
        """Monitor connection heartbeat and send periodic keepalive pings."""
        ping_interval = self.settings.ws_ping_interval_seconds
        while not session.cancellation_event.is_set():
            try:
                await asyncio.sleep(ping_interval)
                if session.cancellation_event.is_set():
                    break

                # Send active server ping only for generic / simulator clients.
                # Exotel AgentStream protocol is strictly audio/clear envelopes; arbitrary JSON pings are not accepted.
                if session.provider != "exotel" and not session.stream_sid:
                    ping = InternalAudioMessage(type=FrameType.PING)
                    await websocket.send_text(ping.to_json_str())

            except asyncio.CancelledError:
                break
            except (WebSocketDisconnect, RuntimeError, OSError):
                break


def transcript_language(text: str, reported: str | None) -> str | None:
    """Language of a transcript line, judged from its script.

    The voice engine's STT reports en-IN even for Telugu text (16 Dec calls: every row was
    en-IN), so Telugu or Devanagari script wins over the reported code.
    """
    te = sum(1 for c in text or "" if "\u0c00" <= c <= "\u0c7f")
    hi = sum(1 for c in text or "" if "\u0900" <= c <= "\u097f")
    if te >= 2 and te >= hi:
        return "te-IN"
    if hi >= 2:
        return "hi-IN"
    if any(c.isalpha() for c in text or ""):
        return "en-IN"
    return reported


def response_latency_ms(data: Any) -> int | None:
    """Caller-stops to first agent audio, from the voice engine's response.end metrics."""
    if not isinstance(data, dict):
        return None
    for key in ("first_audio_latency_ms", "speech_end_to_first_audio_ms"):
        val = data.get(key)
        if isinstance(val, (int, float)) and val > 0:
            return int(round(val))
    return None

