"""Authoritative Backend Post-Call Persistence and Lifecycle Client.

Implements client-side integration with internal telephony persistence endpoints:
1. POST /api/v1/internal/telephony/calls/register (Idempotent call registration & UUID generation)
2. POST /api/v1/internal/telephony/calls/{call_id}/transcripts (Ordered turn persistence)
3. POST /api/v1/internal/telephony/calls/{call_id}/summary (Post-call AI analysis summary)
4. POST /api/v1/internal/telephony/calls/{call_id}/lead (Extracted student admission lead)
5. PATCH /api/v1/internal/telephony/calls/{call_id} (Final call status and duration update)

Protected by X-Internal-Service-Key with constant-time comparison.
Includes bounded exponential backoff retries for transient failures and network timeouts.
"""

from __future__ import annotations

import asyncio
import logging
import time
from abc import ABC, abstractmethod
from datetime import datetime
from typing import Any

import httpx
from pydantic import BaseModel, ConfigDict, Field

from backend.app.services.telephony.config import (
    TelephonySettings,
    get_telephony_settings,
)
from backend.app.services.telephony.logging import (
    StructuredGatewayLogger,
    mask_identifier,
    mask_phone_number,
)

logger = logging.getLogger("telephony.clients.backend_post_call")
slog = StructuredGatewayLogger("telephony.clients.backend_post_call")


class CallSessionCreatePayload(BaseModel):
    """Payload to register an initiated or active call session."""

    model_config = ConfigDict(extra="ignore")

    call_id: str = Field(..., description="Unique call identifier / Call SID")
    phone_number: str = Field(..., description="Dialed DID")
    caller_number: str | None = Field(
        default=None, description="Originating caller phone number"
    )
    agent_id: str = Field(..., description="Assigned agent UUID")
    direction: str = Field(default="inbound", description="Call direction")
    metadata: dict[str, Any] = Field(
        default_factory=dict, description="Session metadata"
    )


class TranscriptChunkPayload(BaseModel):
    """Payload to append a conversational transcript turn."""

    model_config = ConfigDict(extra="ignore")

    call_id: str = Field(..., description="Call identifier")
    speaker: str = Field(
        ..., description="Speaker identity ('caller', 'agent', 'system')"
    )
    text: str = Field(..., description="Transcribed or synthesized speech text")
    timestamp_ms: int = Field(
        default=0, description="Offset in milliseconds from call start"
    )
    confidence: float | None = Field(default=None, description="STT confidence score")
    turn_index: int = Field(default=0, description="Sequential turn index")


class CallSummaryPayload(BaseModel):
    """Payload to append post-call AI summary and extracted lead fields."""

    model_config = ConfigDict(extra="ignore")

    call_id: str = Field(..., description="Call identifier")
    summary: str = Field(..., description="Concise conversational summary")
    sentiment: str | None = Field(default=None, description="Analyzed caller sentiment")
    lead_score: int | None = Field(
        default=None, description="Extracted admission lead quality score"
    )
    key_topics: list[str] = Field(
        default_factory=list, description="Primary discussion topics"
    )
    intent: str | None = Field(default=None, description="Primary caller intent")
    action_items: list[str] = Field(
        default_factory=list, description="Follow-up action items"
    )
    caller_satisfaction_score: int | None = Field(
        default=None, description="Satisfaction score 1-100"
    )


class CallSessionUpdatePayload(BaseModel):
    """Payload to update final call duration, status, and recording URL."""

    model_config = ConfigDict(extra="ignore")

    status: str = Field(
        default="completed",
        description="Final call status ('completed', 'failed', 'transferred')",
    )
    duration_seconds: int = Field(
        default=0, description="Total call duration in seconds"
    )
    recording_url: str | None = Field(
        default=None, description="Audio recording S3 URL if enabled"
    )
    hangup_cause: str | None = Field(default=None, description="Termination reason")
    disconnect_reason: str | None = Field(default=None, description="Disconnect reason")
    metadata: dict[str, Any] | None = Field(
        default=None, description="Updated metadata"
    )


class BaseBackendPostCallClient(ABC):
    """Abstract interface for reporting post-call data to the authoritative backend."""

    @abstractmethod
    async def register_call(
        self,
        call_sid: str,
        organization_id: Any = None,
        agent_id: Any = None,
        caller_number: str | None = None,
        receiver_number: str | None = None,
        phone_number_id: str | None = None,
        direction: str = "inbound",
        metadata: dict[str, Any] | None = None,
        payload: CallSessionCreatePayload | None = None,
    ) -> str | None:
        """Register initiated call session."""

    @abstractmethod
    async def ingest_call(
        self,
        organization_id: str,
        call_sid: str,
        call_id: str | None = None,
        status: str = "completed",
        duration_seconds: int | None = None,
        recording_url: str | None = None,
        recording_status: str | None = None,
        recording_sid: str | None = None,
        disconnect_reason: str | None = None,
        language_detected: str | None = None,
        ended_at: datetime | str | None = None,
        transcripts: list[dict[str, Any]] | None = None,
        summary: dict[str, Any] | None = None,
        lead: dict[str, Any] | None = None,
        metadata: dict[str, Any] | None = None,
    ) -> bool:
        """Submit complete atomic post-call ingestion to authoritative backend."""

    @abstractmethod
    async def append_transcript(
        self,
        organization_id: str,
        call_id: str,
        payload: TranscriptChunkPayload,
    ) -> bool:
        """Append transcript turn."""

    @abstractmethod
    async def save_summary(
        self,
        organization_id: str,
        call_id: str,
        payload: CallSummaryPayload,
    ) -> bool:
        """Persist call summary."""

    @abstractmethod
    async def finalize_call(
        self,
        organization_id: str,
        call_id: str,
        payload: CallSessionUpdatePayload,
    ) -> bool:
        """Finalize call duration and status."""


INGEST_READ_TIMEOUT_S = 12.0


class BackendPostCallClient(BaseBackendPostCallClient):
    """Authoritative client for Gateway call registration, transcript persistence, and summaries."""

    def __init__(
        self,
        settings: TelephonySettings | None = None,
        http_client: httpx.AsyncClient | None = None,
        max_retries: int = 3,
        backoff_base_seconds: float = 0.05,
    ) -> None:
        self.settings = settings or get_telephony_settings()
        self._http_client = http_client
        self._owns_client = http_client is None
        self.max_retries = max(1, max_retries)
        self.backoff_base_seconds = backoff_base_seconds

    def _get_client(self) -> httpx.AsyncClient:
        if self._http_client is None:
            self._http_client = httpx.AsyncClient(
                timeout=httpx.Timeout(
                    connect=1.5,
                    read=3.0,
                    write=1.5,
                    pool=5.0,
                ),
                limits=httpx.Limits(max_keepalive_connections=20, max_connections=50),
            )
        return self._http_client

    async def close(self) -> None:
        """Close internal HTTP client if owned."""
        if self._owns_client and self._http_client is not None:
            await self._http_client.aclose()
            self._http_client = None

    def _get_auth_headers(self) -> dict[str, str]:
        secret_key = (
            self.settings.internal_service_key.get_secret_value()
            if self.settings.internal_service_key
            else ""
        )
        return {
            "Content-Type": "application/json",
            "X-Internal-Service-Key": secret_key,
        }

    async def _send_with_retry(
        self,
        method: str,
        url: str,
        payload: dict[str, Any],
        operation_name: str,
        call_identifier: str,
        read_timeout: float | None = None,
    ) -> httpx.Response | None:
        """Execute HTTP request with bounded exponential backoff for transient failures."""
        client = self._get_client()
        headers = self._get_auth_headers()
        extra: dict[str, Any] = {}
        if read_timeout is not None:
            extra["timeout"] = httpx.Timeout(connect=1.5, read=read_timeout, write=1.5, pool=5.0)

        last_exc: Exception | None = None
        for attempt in range(1, self.max_retries + 1):
            t0 = time.perf_counter()
            try:
                if method.upper() == "POST":
                    resp = await client.post(url, json=payload, headers=headers, **extra)
                elif method.upper() == "PATCH":
                    resp = await client.patch(url, json=payload, headers=headers, **extra)
                elif method.upper() == "PUT":
                    resp = await client.put(url, json=payload, headers=headers, **extra)
                else:
                    resp = await client.request(method, url, json=payload, headers=headers, **extra)

                dur_ms = round((time.perf_counter() - t0) * 1000.0, 2)

                # Success on 2xx
                if resp.status_code in (200, 201, 204):
                    return resp

                # Transient server errors: eligible for retry
                if resp.status_code in (502, 503, 504):
                    slog.warning(
                        f"{operation_name}_transient_http_error",
                        call_id=mask_identifier(call_identifier),
                        attempt=attempt,
                        status_code=resp.status_code,
                        duration_ms=dur_ms,
                    )
                else:
                    # Non-transient client errors (400, 401, 403, 404, 422) - do not retry
                    slog.warning(
                        f"{operation_name}_client_error",
                        call_id=mask_identifier(call_identifier),
                        status_code=resp.status_code,
                        duration_ms=dur_ms,
                        body=resp.text[:200],
                    )
                    return resp

            except (httpx.TimeoutException, httpx.ConnectError) as exc:
                last_exc = exc
                dur_ms = round((time.perf_counter() - t0) * 1000.0, 2)
                slog.warning(
                    f"{operation_name}_network_timeout",
                    call_id=mask_identifier(call_identifier),
                    attempt=attempt,
                    duration_ms=dur_ms,
                    error=str(exc),
                )
            except Exception as exc:  # noqa: BLE001
                last_exc = exc
                dur_ms = round((time.perf_counter() - t0) * 1000.0, 2)
                slog.warning(
                    f"{operation_name}_unexpected_network_error",
                    call_id=mask_identifier(call_identifier),
                    attempt=attempt,
                    duration_ms=dur_ms,
                    error=str(exc),
                )

            if attempt < self.max_retries:
                backoff = self.backoff_base_seconds * (2 ** (attempt - 1))
                await asyncio.sleep(backoff)

        slog.error(
            f"{operation_name}_retry_exhausted",
            call_id=mask_identifier(call_identifier),
            max_retries=self.max_retries,
            last_error=str(last_exc),
        )
        return None

    async def register_call(
        self,
        call_sid: str,
        organization_id: Any = None,
        agent_id: Any = None,
        caller_number: str | None = None,
        receiver_number: str | None = None,
        phone_number_id: str | None = None,
        direction: str = "inbound",
        metadata: dict[str, Any] | None = None,
        payload: CallSessionCreatePayload | None = None,
    ) -> str | None:
        """Register or retrieve call session. Returns canonical backend call UUID string or None."""
        # Backward compatibility with BaseBackendPostCallClient.register_call(org_id, payload)
        if isinstance(organization_id, CallSessionCreatePayload):
            payload = organization_id
            organization_id = call_sid
            call_sid = payload.call_id

        if payload is not None:
            c_sid = payload.call_id
            c_org = organization_id or ""
            c_agent = payload.agent_id
            c_caller = payload.caller_number or "unknown"
            c_receiver = payload.phone_number
            c_direction = payload.direction
            c_meta = payload.metadata
        else:
            c_sid = call_sid
            c_org = organization_id or ""
            c_agent = agent_id or ""
            c_caller = caller_number or "unknown"
            c_receiver = receiver_number or "unknown"
            c_direction = direction or "inbound"
            c_meta = metadata or {}

        # Exotel reports "incoming"/"outbound-api" etc.; the backend accepts only inbound|outbound.
        _dir = str(c_direction or "inbound").strip().lower()
        c_direction = "outbound" if _dir.startswith("out") else "inbound"

        url = f"{self.settings.backend_internal_url.rstrip('/')}/api/v1/internal/telephony/register-call"
        req_body = {
            "call_sid": c_sid,
            "organization_id": str(c_org),
            "agent_id": str(c_agent),
            "phone_number_id": str(phone_number_id) if phone_number_id else None,
            "caller_number": c_caller,
            "receiver_number": c_receiver,
            "direction": c_direction,
            "metadata": c_meta,
        }

        slog.info(
            "backend_register_call_start",
            call_sid=mask_identifier(c_sid),
            org_id=mask_identifier(str(c_org)),
            caller=mask_phone_number(c_caller),
            receiver=mask_phone_number(c_receiver),
        )

        resp = await self._send_with_retry(
            method="POST",
            url=url,
            payload=req_body,
            operation_name="backend_register_call",
            call_identifier=c_sid,
        )

        if resp and resp.status_code in (200, 201):
            try:
                body = resp.json()
                data = body.get("data", {})
                # The backend's register-call returns the call row (CallResponse), whose
                # primary key is "id". Reading only "call_id" meant the gateway never knew the
                # call was registered and re-registered it on every transcript (~20 per call).
                canonical_id = data.get("call_id") or data.get("id")
                if canonical_id:
                    slog.info(
                        "backend_register_call_success",
                        call_sid=mask_identifier(c_sid),
                        canonical_call_id=canonical_id,
                    )
                    return str(canonical_id)
            except Exception as parse_err:  # noqa: BLE001
                slog.warning("backend_register_call_json_error", error=str(parse_err))

        return None

    async def ingest_call(
        self,
        organization_id: str,
        call_sid: str,
        call_id: str | None = None,
        status: str = "completed",
        duration_seconds: int | None = None,
        recording_url: str | None = None,
        recording_status: str | None = None,
        recording_sid: str | None = None,
        disconnect_reason: str | None = None,
        language_detected: str | None = None,
        ended_at: datetime | str | None = None,
        transcripts: list[dict[str, Any]] | None = None,
        summary: dict[str, Any] | None = None,
        lead: dict[str, Any] | None = None,
        metadata: dict[str, Any] | None = None,
    ) -> bool:
        """Canonical atomic post-call persistence submitting transcripts, summary, lead, and status in one transaction."""
        if not organization_id or not call_sid:
            slog.warning(
                "backend_ingest_call_missing_identifiers",
                has_org_id=bool(organization_id),
                has_call_sid=bool(call_sid),
            )
            return False

        url = f"{self.settings.backend_internal_url.rstrip('/')}/api/v1/internal/telephony/ingest-call"

        ended_at_str: str | None = None
        if isinstance(ended_at, datetime):
            ended_at_str = ended_at.isoformat()
        elif isinstance(ended_at, str):
            ended_at_str = ended_at

        # Ensure summary and lead meet minimum schema requirements if provided
        valid_summary = (
            summary
            if isinstance(summary, dict) and summary.get("summary")
            else None
        )
        valid_lead = (
            lead
            if isinstance(lead, dict) and lead.get("phone_number")
            else None
        )

        req_body: dict[str, Any] = {
            "organization_id": str(organization_id),
            "call_sid": str(call_sid),
            "call_id": str(call_id) if call_id else None,
            "status": status,
            "duration_seconds": duration_seconds,
            "recording_url": recording_url,
            "recording_status": recording_status,
            "recording_sid": recording_sid,
            "disconnect_reason": disconnect_reason,
            "language_detected": language_detected,
            "ended_at": ended_at_str,
            "transcripts": transcripts or [],
            "summary": valid_summary,
            "lead": valid_lead,
            "metadata": metadata or {},
        }

        clean_body = {k: v for k, v in req_body.items() if v is not None}

        slog.info(
            "backend_ingest_call_start",
            call_sid=mask_identifier(call_sid),
            org_id=mask_identifier(str(organization_id)),
            status=status,
            transcripts_count=len(transcripts or []),
            has_summary=bool(summary),
            has_lead=bool(lead),
        )

        resp = await self._send_with_retry(
            method="POST",
            url=url,
            payload=clean_body,
            operation_name="backend_ingest_call",
            call_identifier=call_sid,
            # The backend needs 3-4 s per ingest (credit charge, transcript, summary writes
            # to Supabase); a 3 s read timeout made every call retry 2-3 times (22 Dec calls).
            read_timeout=INGEST_READ_TIMEOUT_S,
        )

        success = resp is not None and resp.status_code in (200, 201)
        if success:
            slog.info(
                "backend_ingest_call_success",
                call_sid=mask_identifier(call_sid),
                status=status,
                duration_seconds=duration_seconds,
                transcripts_count=len(transcripts or []),
                has_summary=bool(summary),
                has_lead=bool(lead),
            )
        return success

    async def append_transcript(
        self,
        organization_id: str | None = None,
        call_id: str | None = None,
        payload: TranscriptChunkPayload | None = None,
        speaker: str = "caller",
        message: str = "",
        turn_index: int = 0,
        language: str | None = None,
        confidence: float | None = None,
        audio_timestamp_offset_ms: int | None = None,
        latency_ms: int | None = None,
    ) -> bool:
        """Append turn-by-turn speech transcript chunk to authoritative backend."""
        # Detect if called as append_transcript(call_id, speaker, message, turn_index, ...)
        if payload is None and isinstance(call_id, str) and not isinstance(organization_id, str):
            actual_call_id = call_id
        elif isinstance(payload, TranscriptChunkPayload):
            actual_call_id = call_id or payload.call_id
            speaker = payload.speaker
            message = payload.text
            turn_index = payload.turn_index
            confidence = payload.confidence
            audio_timestamp_offset_ms = payload.timestamp_ms
        else:
            # Called with call_id as first positional argument
            actual_call_id = organization_id or call_id or ""

        if not actual_call_id:
            slog.warning("append_transcript_missing_call_id")
            return False

        # Map role/speaker to valid database values ('caller', 'agent', 'system', 'counselor')
        clean_speaker = str(speaker).lower()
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
                raw_speaker=speaker,
                fallback="system",
            )
            clean_speaker = "system"
        url = f"{self.settings.backend_internal_url.rstrip('/')}/api/v1/internal/telephony/calls/{actual_call_id}/transcripts"
        req_body = {
            "speaker": clean_speaker,
            "message": message,
            "turn_index": turn_index,
            "language": language,
            "confidence": confidence,
            "audio_timestamp_offset_ms": audio_timestamp_offset_ms,
            "latency_ms": latency_ms,
        }

        resp = await self._send_with_retry(
            method="POST",
            url=url,
            payload=req_body,
            operation_name="backend_append_transcript",
            call_identifier=actual_call_id,
        )

        success = resp is not None and resp.status_code in (200, 201)
        if success:
            slog.info(
                "backend_append_transcript_success",
                call_id=mask_identifier(actual_call_id),
                turn_index=turn_index,
                speaker=clean_speaker,
            )
        return success

    async def save_summary(
        self,
        organization_id: str | None = None,
        call_id: str | None = None,
        payload: CallSummaryPayload | None = None,
        summary: str = "",
        sentiment: str | None = None,
        intent: str | None = None,
        key_topics: list[str] | None = None,
        action_items: list[str] | None = None,
        caller_satisfaction_score: int | None = None,
    ) -> bool:
        """Persist AI conversational summary and caller sentiment."""
        if isinstance(payload, CallSummaryPayload):
            actual_call_id = call_id or payload.call_id
            summary = payload.summary
            sentiment = payload.sentiment
            intent = payload.intent
            key_topics = payload.key_topics
            action_items = payload.action_items
            caller_satisfaction_score = (
                payload.caller_satisfaction_score or payload.lead_score
            )
        else:
            actual_call_id = organization_id or call_id or ""

        if not actual_call_id:
            slog.warning("save_summary_missing_call_id")
            return False

        url = f"{self.settings.backend_internal_url.rstrip('/')}/api/v1/internal/telephony/calls/{actual_call_id}/summary"
        req_body = {
            "summary": summary,
            "sentiment": sentiment,
            "intent": intent,
            "key_topics": key_topics or [],
            "action_items": action_items or [],
            "caller_satisfaction_score": caller_satisfaction_score,
        }

        resp = await self._send_with_retry(
            method="POST",
            url=url,
            payload=req_body,
            operation_name="backend_save_summary",
            call_identifier=actual_call_id,
        )

        success = resp is not None and resp.status_code in (200, 201)
        if success:
            slog.info(
                "backend_save_summary_success",
                call_id=mask_identifier(actual_call_id),
                has_summary=bool(summary),
            )
        return success

    async def save_lead(
        self,
        call_id: str,
        phone_number: str,
        full_name: str | None = None,
        email: str | None = None,
        interested_course: str | None = None,
        qualification: str | None = None,
        preferred_batch: str | None = None,
        status: str = "new",
        interest_level: str = "medium",
        lead_score: int = 50,
        notes: str | None = None,
        extracted_data: dict[str, Any] | None = None,
    ) -> bool:
        """Persist structured student admission lead extracted from voice conversation."""
        if not call_id:
            slog.warning("save_lead_missing_call_id")
            return False

        url = f"{self.settings.backend_internal_url.rstrip('/')}/api/v1/internal/telephony/calls/{call_id}/lead"
        req_body = {
            "phone_number": phone_number,
            "full_name": full_name,
            "email": email,
            "interested_course": interested_course,
            "qualification": qualification,
            "preferred_batch": preferred_batch,
            "status": status,
            "interest_level": interest_level,
            "lead_score": lead_score,
            "notes": notes,
            "extracted_data": extracted_data or {},
        }

        resp = await self._send_with_retry(
            method="POST",
            url=url,
            payload=req_body,
            operation_name="backend_save_lead",
            call_identifier=call_id,
        )

        success = resp is not None and resp.status_code in (200, 201)
        if success:
            slog.info(
                "backend_save_lead_success",
                call_id=mask_identifier(call_id),
                lead_phone=mask_phone_number(phone_number),
                lead_name=full_name,
            )
        return success

    async def finalize_call(
        self,
        organization_id: str | None = None,
        call_id: str | None = None,
        payload: CallSessionUpdatePayload | None = None,
        status: str = "completed",
        duration_seconds: int = 0,
        recording_url: str | None = None,
        recording_status: str | None = None,
        recording_sid: str | None = None,
        disconnect_reason: str | None = None,
        language_detected: str | None = None,
        ended_at: datetime | str | None = None,
        metadata: dict[str, Any] | None = None,
    ) -> bool:
        """Update final call duration, status, and recording metadata in backend."""
        if isinstance(payload, CallSessionUpdatePayload):
            actual_call_id = call_id or ""
            status = payload.status
            duration_seconds = payload.duration_seconds
            recording_url = payload.recording_url
            disconnect_reason = payload.disconnect_reason or payload.hangup_cause
            metadata = payload.metadata
        else:
            actual_call_id = organization_id or call_id or ""

        if not actual_call_id:
            slog.warning("finalize_call_missing_call_id")
            return False

        url = f"{self.settings.backend_internal_url.rstrip('/')}/api/v1/internal/telephony/calls/{actual_call_id}"

        ended_at_str: str | None = None
        if isinstance(ended_at, datetime):
            ended_at_str = ended_at.isoformat()
        elif isinstance(ended_at, str):
            ended_at_str = ended_at

        req_body: dict[str, Any] = {
            "status": status,
            "duration_seconds": duration_seconds,
            "recording_url": recording_url,
            "recording_status": recording_status,
            "recording_sid": recording_sid,
            "disconnect_reason": disconnect_reason,
            "language_detected": language_detected,
            "ended_at": ended_at_str,
            "metadata": metadata,
        }
        # Filter None values
        clean_req_body = {k: v for k, v in req_body.items() if v is not None}

        resp = await self._send_with_retry(
            method="PATCH",
            url=url,
            payload=clean_req_body,
            operation_name="backend_finalize_call",
            call_identifier=actual_call_id,
        )

        success = resp is not None and resp.status_code in (200, 201)
        if success:
            slog.info(
                "backend_finalize_call_success",
                call_id=mask_identifier(actual_call_id),
                status=status,
                duration_seconds=duration_seconds,
            )
        return success