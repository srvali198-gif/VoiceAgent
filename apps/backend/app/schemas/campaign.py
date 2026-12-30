"""
Edu-Voice-Ai — Outbound Campaign & Suppression Schemas
Defines request/response schemas for campaign management, dry-run previews,
suppression list management, and internal Gateway service contracts.
"""

from datetime import datetime, time
from enum import Enum
from typing import Any, Dict, List, Optional
from uuid import UUID
from pydantic import Field, validator
from app.schemas.common import BaseSchema


class CampaignStatus(str, Enum):
    DRAFT = "draft"
    VALIDATED = "validated"
    SCHEDULED = "scheduled"
    RUNNING = "running"
    PAUSED = "paused"
    COMPLETED = "completed"
    CANCELLED = "cancelled"
    FAILED = "failed"


class RecipientStatus(str, Enum):
    PENDING = "pending"
    ELIGIBLE = "eligible"
    SUPPRESSED = "suppressed"
    DISPATCHED = "dispatched"
    COMPLETED = "completed"
    FAILED = "failed"
    OPT_OUT = "opt_out"


class AttemptStatus(str, Enum):
    ACCEPTED = "accepted"
    REJECTED = "rejected"
    RINGING = "ringing"
    ANSWERED = "answered"
    COMPLETED = "completed"
    FAILED = "failed"
    NO_ANSWER = "no_answer"
    BUSY = "busy"
    CANCELLED = "cancelled"


# --- Campaign Request / Response Schemas ---

class CampaignCreate(BaseSchema):
    name: str = Field(..., min_length=3, max_length=255, description="Campaign name")
    description: Optional[str] = Field(None, max_length=1000)
    agent_id: UUID = Field(..., description="Target Voice AI agent ID")
    caller_id: str = Field(..., description="Authorized E.164 phone number reference")
    max_concurrent_calls: int = Field(5, ge=1, le=50, description="Max concurrent dispatches")
    allowed_window_start: str = Field("09:00:00", description="HH:MM:SS format window start")
    allowed_window_end: str = Field("19:00:00", description="HH:MM:SS format window end")
    scheduled_start_at: Optional[datetime] = None


class CampaignUpdate(BaseSchema):
    name: Optional[str] = Field(None, min_length=3, max_length=255)
    description: Optional[str] = None
    max_concurrent_calls: Optional[int] = Field(None, ge=1, le=50)
    allowed_window_start: Optional[str] = None
    allowed_window_end: Optional[str] = None
    scheduled_start_at: Optional[datetime] = None


class RecipientImportItem(BaseSchema):
    phone_number: str = Field(..., description="Destination E.164 or standard Indian phone number")
    contact_name: Optional[str] = None
    variables: Optional[Dict[str, Any]] = Field(default_factory=dict)
    consent_reference: Optional[str] = None


class RecipientImportRequest(BaseSchema):
    recipients: List[RecipientImportItem] = Field(..., min_items=1, max_items=1000)


class DryRunPreviewResponse(BaseSchema):
    campaign_id: UUID
    total_imported: int
    eligible_count: int
    suppressed_count: int
    invalid_format_count: int
    duplicate_count: int
    blocked_count: int
    estimated_duration_minutes: float
    ready_for_approval: bool


class CampaignResponse(BaseSchema):
    id: UUID
    organization_id: UUID
    agent_id: UUID
    name: str
    description: Optional[str] = None
    status: CampaignStatus
    caller_id: str
    max_concurrent_calls: int
    scheduled_start_at: Optional[datetime] = None
    allowed_window_start: str
    allowed_window_end: str
    total_recipients: int
    eligible_recipients: int
    suppressed_recipients: int
    completed_recipients: int
    failed_recipients: int
    created_at: datetime
    updated_at: datetime


# --- Suppression Schemas ---

class SuppressionCreate(BaseSchema):
    phone_number: str = Field(..., description="Phone number to suppress/opt-out")
    reason: Optional[str] = Field(None, description="Reason for suppression")
    source: str = Field("manual_dnc", description="Source: manual_dnc | recipient_opt_out | compliance")


class SuppressionResponse(BaseSchema):
    id: UUID
    organization_id: UUID
    phone_number: str
    source: str
    reason: Optional[str] = None
    created_at: datetime


# --- Internal Gateway Service Contracts ---

class OutboundAttemptCommand(BaseSchema):
    call_id: UUID
    attempt_id: UUID
    organization_id: UUID
    agent_id: UUID
    destination: str = Field(..., description="E.164 normalized recipient phone number")
    caller_id_ref: str = Field(..., description="Approved provider phone number reference")
    voice_session: Dict[str, Any] = Field(default_factory=dict)
    idempotency_key: str
    callback_correlation_id: UUID


class GatewayEventCallback(BaseSchema):
    event_id: UUID
    event_type: str = Field(..., description="e.g. outbound.attempt.accepted, outbound.call.answered, outbound.call.completed, outbound.recipient.opt_out")
    call_id: UUID
    attempt_id: UUID
    organization_id: UUID
    provider_call_id: Optional[str] = None
    status: AttemptStatus
    timestamp: datetime
    duration_ms: Optional[int] = 0
    outcome_code: Optional[str] = None
    summary: Optional[str] = None
    recipient_opt_out: bool = False
    error_code: Optional[str] = None
