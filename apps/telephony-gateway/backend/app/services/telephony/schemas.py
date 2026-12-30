"""Pydantic schemas and models for Telephony / Voice Gateway.

Contracts are typed and validated for provider-neutral telephony operation.
"""

from datetime import datetime, timezone
from enum import Enum
from typing import Any

from pydantic import BaseModel, Field, field_validator, model_validator


class CallDirection(str, Enum):
    """Call direction enum."""

    INBOUND = "inbound"
    OUTBOUND = "outbound"


class CallStatus(str, Enum):
    """Standardized telephony call status enum."""

    INITIATED = "initiated"
    RINGING = "ringing"
    IN_PROGRESS = "in_progress"
    COMPLETED = "completed"
    BUSY = "busy"
    NO_ANSWER = "no_answer"
    FAILED = "failed"
    CANCELED = "canceled"


class CallEventType(str, Enum):
    """Telephony lifecycle event types."""

    CALL_INITIATED = "call_initiated"
    CALL_CONNECTED = "call_connected"
    CALL_DISCONNECTED = "call_disconnected"
    CALL_FAILED = "call_failed"
    STATUS_UPDATE = "status_update"


class InboundCallPayload(BaseModel):
    """Normalized payload model for incoming inbound call webhooks.

    Validates core fields required for intake, tenant routing, and session creation.
    """

    call_sid: str = Field(
        ...,
        min_length=1,
        max_length=128,
        description="Unique provider-assigned call session identifier",
    )
    from_number: str = Field(
        ...,
        min_length=3,
        max_length=32,
        description="Caller's phone number (E.164 or national format)",
    )
    to_number: str = Field(
        ...,
        min_length=3,
        max_length=32,
        description="Dialed inbound DID number belonging to the institution/tenant",
    )
    direction: CallDirection = Field(
        default=CallDirection.INBOUND,
        description="Direction of the call",
    )
    call_status: CallStatus = Field(
        default=CallStatus.INITIATED,
        description="Current state of the call reported by the telephony provider",
    )
    timestamp: datetime | None = Field(
        default_factory=lambda: datetime.now(timezone.utc),
        description="Timestamp of the event in UTC",
    )
    custom_parameters: dict[str, Any] = Field(
        default_factory=dict,
        description="Generic extensible container for provider-specific attributes (Pending Contract)",
    )

    @field_validator("from_number", "to_number")
    @classmethod
    def validate_phone_not_empty(cls, v: str) -> str:
        """Validate phone numbers have stripped non-empty content."""
        clean = v.strip()
        if not clean:
            raise ValueError("Phone number cannot be blank")
        return clean

    @field_validator("call_sid")
    @classmethod
    def validate_call_sid(cls, v: str) -> str:
        """Validate call_sid is not whitespace."""
        clean = v.strip()
        if not clean:
            raise ValueError("Call SID cannot be blank")
        return clean


class CallStatusEventPayload(BaseModel):
    """Payload model for asynchronous call status/event callback notifications."""

    call_sid: str = Field(
        ...,
        min_length=1,
        max_length=128,
        description="Provider-assigned call session identifier",
    )
    event_type: CallEventType = Field(
        default=CallEventType.STATUS_UPDATE,
        description="Type of lifecycle event being reported",
    )
    call_status: CallStatus = Field(
        ...,
        description="Updated call status",
    )
    duration_seconds: int | None = Field(
        default=None,
        ge=0,
        description="Duration of the call in seconds, if completed",
    )
    hangup_cause: str | None = Field(
        default=None,
        description="Reason for disconnect/hangup if available",
    )
    recording_url: str | None = Field(
        default=None,
        description="URL of call recording if generated",
    )
    recording_sid: str | None = Field(
        default=None,
        description="Provider recording identifier",
    )
    from_number: str | None = Field(
        default=None,
        description="Originating caller phone number",
    )
    to_number: str | None = Field(
        default=None,
        description="Dialed ExoPhone/DID number",
    )
    direction: str | None = Field(
        default="inbound",
        description="Call direction (inbound/outbound)",
    )
    timestamp: datetime | None = Field(
        default_factory=lambda: datetime.now(timezone.utc),
        description="Timestamp of the event in UTC",
    )
    raw_payload: dict[str, Any] = Field(
        default_factory=dict,
        description="Original unmapped payload fields for diagnostics",
    )

    @model_validator(mode="before")
    @classmethod
    def normalize_exotel_fields(cls, data: Any) -> Any:
        """Seamlessly normalize Exotel PascalCase form/JSON fields to canonical schema."""
        if not isinstance(data, dict):
            return data

        normalized = dict(data)
        raw_copy = dict(data)

        # 1. call_sid from CallSid / call_sid / Sid / CallUUID
        if not normalized.get("call_sid"):
            call_sid = (
                normalized.get("CallSid")
                or normalized.get("call_id")
                or normalized.get("Sid")
                or normalized.get("CallUUID")
            )
            if call_sid:
                normalized["call_sid"] = str(call_sid).strip()

        # 2. call_status from Status / call_status
        if not normalized.get("call_status"):
            status_val = (
                normalized.get("Status")
                or normalized.get("CallStatus")
                or normalized.get("status")
            )
            if status_val:
                s = str(status_val).strip().lower().replace("-", "_")
                if s in ("completed", "complete"):
                    normalized["call_status"] = CallStatus.COMPLETED
                elif s in ("busy",):
                    normalized["call_status"] = CallStatus.BUSY
                elif s in ("no_answer", "noanswer"):
                    normalized["call_status"] = CallStatus.NO_ANSWER
                elif s in ("failed",):
                    normalized["call_status"] = CallStatus.FAILED
                elif s in ("in_progress", "in_call", "connected"):
                    normalized["call_status"] = CallStatus.IN_PROGRESS
                elif s in ("ringing",):
                    normalized["call_status"] = CallStatus.RINGING
                elif s in ("canceled", "cancelled"):
                    normalized["call_status"] = CallStatus.CANCELED
                else:
                    normalized["call_status"] = CallStatus.COMPLETED
            else:
                normalized["call_status"] = CallStatus.COMPLETED

        # 3. event_type infer if missing
        if not normalized.get("event_type"):
            st = normalized.get("call_status")
            if st in (
                CallStatus.COMPLETED,
                CallStatus.FAILED,
                CallStatus.BUSY,
                CallStatus.NO_ANSWER,
                CallStatus.CANCELED,
            ) or str(st) in (
                "completed",
                "failed",
                "busy",
                "no_answer",
                "canceled",
            ):
                normalized["event_type"] = CallEventType.CALL_DISCONNECTED
            elif st == CallStatus.IN_PROGRESS or str(st) == "in_progress":
                normalized["event_type"] = CallEventType.CALL_CONNECTED
            elif st == CallStatus.RINGING or str(st) == "ringing":
                normalized["event_type"] = CallEventType.CALL_INITIATED
            else:
                normalized["event_type"] = CallEventType.STATUS_UPDATE

        # 4. duration_seconds
        if normalized.get("duration_seconds") is None:
            dur = (
                normalized.get("Duration")
                or normalized.get("DialCallDuration")
                or normalized.get("duration")
            )
            if dur is not None and str(dur).strip() != "":
                try:
                    normalized["duration_seconds"] = int(float(dur))
                except (ValueError, TypeError):
                    normalized["duration_seconds"] = None

        # 5. recording_url
        if not normalized.get("recording_url"):
            rec = (
                normalized.get("RecordingUrl")
                or normalized.get("recording_url")
                or normalized.get("RecordingURL")
            )
            if rec and str(rec).strip():
                normalized["recording_url"] = str(rec).strip()
            else:
                normalized["recording_url"] = None

        # 6. recording_sid
        if not normalized.get("recording_sid"):
            rec_sid = normalized.get("RecordingSid") or normalized.get("recording_sid")
            if rec_sid:
                normalized["recording_sid"] = str(rec_sid).strip()

        # 7. from_number & to_number & direction
        if not normalized.get("from_number"):
            from_val = (
                normalized.get("From")
                or normalized.get("CallFrom")
                or normalized.get("Caller")
                or normalized.get("from_number")
            )
            if from_val:
                normalized["from_number"] = str(from_val).strip()

        if not normalized.get("to_number"):
            to_val = (
                normalized.get("To")
                or normalized.get("CallTo")
                or normalized.get("DialWhomNumber")
                or normalized.get("to_number")
            )
            if to_val:
                normalized["to_number"] = str(to_val).strip()

        if not normalized.get("direction"):
            dir_val = (
                normalized.get("Direction")
                or normalized.get("direction")
                or "inbound"
            )
            normalized["direction"] = str(dir_val).strip().lower()

        if not normalized.get("hangup_cause"):
            hc = (
                normalized.get("HangupCause")
                or normalized.get("hangup_cause")
                or normalized.get("Reason")
            )
            if hc:
                normalized["hangup_cause"] = str(hc).strip()

        normalized["raw_payload"] = raw_copy
        return normalized


class TelephonyWebhookResponse(BaseModel):
    """Standardized HTTP response for accepted webhook intake."""

    status: str = Field(
        default="accepted",
        description="Acknowledgment status",
    )
    call_sid: str = Field(
        ...,
        description="Call session identifier associated with this response",
    )
    action: str = Field(
        default="process",
        description="Directive action returned to the provider (e.g. process, stream, reject)",
    )
    message: str = Field(
        default="Webhook received and queued for processing",
        description="Human-readable processing summary",
    )


class HealthResponse(BaseModel):
    """Application process health response."""

    status: str = Field(default="ok")
    service: str = Field(default="edu-voice-ai-gateway")
    timestamp: datetime = Field(default_factory=lambda: datetime.now(timezone.utc))
    environment: str = Field(default="development")
