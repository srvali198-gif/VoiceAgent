"""
Callwise — AI Callback Scheduler Pydantic Schemas
Validation and serialization schemas for Callback Jobs, Attempts, and Organization Settings.
"""

from datetime import datetime
from typing import Any, Dict, List, Optional
from uuid import UUID
from pydantic import BaseModel, ConfigDict, Field


class CallbackCreate(BaseModel):
    model_config = ConfigDict(extra="ignore")

    destination_phone: Optional[str] = Field(None, description="E.164 normalized customer phone number (defaults to caller_number if call_id provided)")
    callback_reason: str = Field("customer_requested", description="Reason: 'customer_requested', 'missed_call', 'retry', 'manual_staff_request'")
    consent_source: str = Field("explicit_caller_request", description="Source of consent: 'explicit_caller_request', 'missed_call_policy', 'manual_staff_request'")
    requested_time: Optional[datetime] = Field(None, description="Optional explicit callback time requested by caller")
    delay_minutes: Optional[int] = Field(None, ge=0, le=1440, description="Override initial delay in minutes")
    max_attempts: Optional[int] = Field(None, ge=1, le=10, description="Optional override for max attempts (e.g. 1 for controlled single-attempt test)")
    agent_id: Optional[UUID] = None
    metadata: Dict[str, Any] = Field(default_factory=dict)


class CallbackAttemptResponse(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: UUID
    callback_id: UUID
    organization_id: UUID
    attempt_number: int
    provider_call_sid: Optional[str] = None
    status: str
    error_code: Optional[str] = None
    started_at: datetime
    ended_at: Optional[datetime] = None
    duration_seconds: int = 0
    next_retry_decision: Optional[str] = None
    metadata: Dict[str, Any] = Field(default_factory=dict, alias="metadata_")
    created_at: datetime


class CallbackResponse(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: UUID
    organization_id: UUID
    call_id: Optional[UUID] = None
    agent_id: Optional[UUID] = None
    destination_phone: str
    callback_reason: str
    consent_source: str
    status: str
    requested_time: Optional[datetime] = None
    scheduled_at: datetime
    next_attempt_at: datetime
    attempt_count: int
    max_attempts: int
    last_attempt_status: Optional[str] = None
    last_provider_call_sid: Optional[str] = None
    last_error_code: Optional[str] = None
    idempotency_key: str
    metadata: Dict[str, Any] = Field(default_factory=dict, alias="metadata_")
    completed_at: Optional[datetime] = None
    created_at: datetime
    updated_at: datetime


class CallbackDetailResponse(CallbackResponse):
    attempts: List[CallbackAttemptResponse] = Field(default_factory=list)


class CallbackCancelRequest(BaseModel):
    reason: str = Field("canceled_by_user", min_length=2, max_length=255)


class CallbackSettingsUpdate(BaseModel):
    model_config = ConfigDict(extra="ignore")

    enabled: Optional[bool] = None
    missed_call_callback_enabled: Optional[bool] = None
    initial_delay_minutes: Optional[int] = Field(None, ge=0, le=1440)
    retry_delays_minutes: Optional[List[int]] = None
    max_attempts: Optional[int] = Field(None, ge=1, le=10)
    calling_hours_start: Optional[str] = Field(None, pattern=r"^\d{2}:\d{2}$")
    calling_hours_end: Optional[str] = Field(None, pattern=r"^\d{2}:\d{2}$")
    timezone: Optional[str] = None
    allowed_days: Optional[List[int]] = None
    retry_on_no_answer: Optional[bool] = None
    retry_on_busy: Optional[bool] = None
    retry_on_failure: Optional[bool] = None
    workflow_type: Optional[str] = Field(None, pattern=r"^(maya|human_counselor)$")


class CallbackSettingsResponse(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: UUID
    organization_id: UUID
    enabled: bool
    missed_call_callback_enabled: bool
    initial_delay_minutes: int
    retry_delays_minutes: List[int]
    max_attempts: int
    calling_hours_start: str
    calling_hours_end: str
    timezone: str
    allowed_days: List[int]
    retry_on_no_answer: bool
    retry_on_busy: bool
    retry_on_failure: bool
    workflow_type: str
    created_at: datetime
    updated_at: datetime


class CallbackStatsResponse(BaseModel):
    total_scheduled: int = 0
    total_completed: int = 0
    total_exhausted: int = 0
    total_canceled: int = 0
    pending_due: int = 0
    in_progress: int = 0
    customer_requested: int = 0
    missed_call_triggered: int = 0
    answer_rate_pct: float = 0.0
    no_answer_rate_pct: float = 0.0
    busy_rate_pct: float = 0.0
    average_time_to_connection_seconds: float = 0.0


class CallbackWebhookPayload(BaseModel):
    model_config = ConfigDict(extra="ignore")

    CallSid: Optional[str] = Field(None, alias="CallSid")
    Status: Optional[str] = Field(None, alias="Status")
    Duration: Optional[int] = Field(0, alias="Duration")
    DialCallDuration: Optional[int] = Field(0, alias="DialCallDuration")
    RecordingUrl: Optional[str] = Field(None, alias="RecordingUrl")

