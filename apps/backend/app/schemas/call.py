"""
Edu-Voice-Ai - Call, Transcript and Summary Schemas
"""
from datetime import datetime
from typing import Any, Dict, List, Optional
from uuid import UUID
from pydantic import Field
from app.schemas.common import BaseSchema

class CallTranscriptCreate(BaseSchema):
    speaker: str = Field(default="caller", pattern="^(agent|caller|system|user|customer)$")
    message: Optional[str] = None
    content: Optional[str] = None
    text: Optional[str] = None
    turn_order: Optional[int] = None
    language: Optional[str] = "en-IN"
    confidence: Optional[float] = None
    turn_index: int = 0
    audio_timestamp_offset_ms: Optional[int] = None
    latency_ms: Optional[int] = None

class CallTranscriptResponse(BaseSchema):
    id: UUID
    call_id: UUID
    organization_id: UUID
    speaker: str
    message: str
    language: Optional[str] = None
    confidence: Optional[float] = None
    turn_index: int
    audio_timestamp_offset_ms: Optional[int] = None
    latency_ms: Optional[int] = None
    created_at: datetime

class CallSummaryCreate(BaseSchema):
    summary: Optional[str] = None
    summary_text: Optional[str] = None
    sentiment: Optional[str] = Field(default="neutral", pattern="^(positive|neutral|negative|mixed)$")
    intent: Optional[str] = None
    resolution_status: Optional[str] = None
    key_topics: List[str] = []
    action_items: List[str] = []
    caller_satisfaction_score: Optional[int] = Field(default=None, ge=1, le=5)

class CallSummaryResponse(BaseSchema):
    id: UUID
    call_id: UUID
    organization_id: UUID
    summary: str
    sentiment: Optional[str] = None
    intent: Optional[str] = None
    key_topics: List[str] = []
    action_items: List[str] = []
    caller_satisfaction_score: Optional[int] = None
    created_at: datetime

class CallCreate(BaseSchema):
    caller_number: Optional[str] = None
    customer_phone_number: Optional[str] = None
    from_number: Optional[str] = None
    receiver_number: Optional[str] = None
    to_number: Optional[str] = None
    direction: str = Field(default="inbound", pattern="^(inbound|outbound)$")
    call_direction: Optional[str] = None
    call_status: Optional[str] = None
    status: Optional[str] = None
    agent_id: Optional[UUID] = None
    phone_number_id: Optional[UUID] = None
    provider_call_id: Optional[str] = None
    metadata: Dict[str, Any] = {}
    session_metadata: Optional[Dict[str, Any]] = None

class CallUpdate(BaseSchema):
    status: Optional[str] = Field(None, pattern="^(queued|ringing|in_progress|completed|failed|busy|no_answer|canceled)$")
    started_at: Optional[datetime] = None
    answered_at: Optional[datetime] = None
    ended_at: Optional[datetime] = None
    duration_seconds: Optional[int] = None
    recording_url: Optional[str] = None
    transferred_to_human: Optional[bool] = None
    transferred_to_phone: Optional[str] = None
    handoff_reason: Optional[str] = None
    handoff_at: Optional[datetime] = None
    disconnect_reason: Optional[str] = None
    language_detected: Optional[str] = None
    metadata: Optional[Dict[str, Any]] = None

class CallResponse(BaseSchema):
    id: UUID
    organization_id: UUID
    agent_id: Optional[UUID] = None
    phone_number_id: Optional[UUID] = None
    provider_call_id: Optional[str] = None
    caller_number: str
    receiver_number: str
    direction: str
    status: str
    started_at: Optional[datetime] = None
    answered_at: Optional[datetime] = None
    ended_at: Optional[datetime] = None
    duration_seconds: Optional[int] = 0
    recording_url: Optional[str] = None
    transferred_to_human: Optional[bool] = False
    transferred_to_phone: Optional[str] = None
    handoff_reason: Optional[str] = None
    handoff_at: Optional[datetime] = None
    disconnect_reason: Optional[str] = None
    language_detected: Optional[str] = None
    created_at: Optional[datetime] = None
    updated_at: Optional[datetime] = None
    # What happened on the call: {'label': 'interested'|'not_interested'|'opted_out'|..., 'reason': '...'}
    outcome: Optional[Dict[str, Any]] = None
    # Name of the AI agent that took the call (agents.name).
    agent_name: Optional[str] = None
    # Name the agent says on calls (its picked voice's name, e.g. "Varun"), for transcript labels.
    agent_spoken_name: Optional[str] = None
    # Credits used by this call: call charges net of refunds, in paise, and billed minutes.
    credits_used_paise: Optional[int] = None
    credit_minutes: Optional[int] = None

class CallDetailResponse(CallResponse):
    metadata: Dict[str, Any] = {}
    transcripts: List[CallTranscriptResponse] = []
    summary: Optional[CallSummaryResponse] = None


class CallLeadIngest(BaseSchema):
    name: Optional[str] = None
    full_name: Optional[str] = None
    phone: Optional[str] = None
    phone_number: Optional[str] = None
    email: Optional[str] = None
    course_interested: Optional[str] = None
    interested_course: Optional[str] = None
    qualification: Optional[str] = None
    status: Optional[str] = "new"
    interest_level: Optional[str] = "medium"
    notes: Optional[str] = None
    metadata: Dict[str, Any] = {}


class CallAtomicIngestRequest(BaseSchema):
    call_sid: str = Field(..., description="Provider call SID or unique call identifier")
    organization_id: Optional[UUID] = None
    agent_id: Optional[UUID] = None
    caller_number: Optional[str] = None
    customer_phone_number: Optional[str] = None
    from_number: Optional[str] = None
    receiver_number: Optional[str] = None
    to_number: Optional[str] = None
    direction: str = Field(default="inbound", pattern="^(inbound|outbound)$")
    status: str = Field(default="completed")
    started_at: Optional[datetime] = None
    answered_at: Optional[datetime] = None
    ended_at: Optional[datetime] = None
    duration_seconds: Optional[int] = 0
    recording_url: Optional[str] = None
    transferred_to_human: Optional[bool] = False
    transferred_to_phone: Optional[str] = None
    handoff_reason: Optional[str] = None
    disconnect_reason: Optional[str] = None
    language_detected: Optional[str] = None
    metadata: Dict[str, Any] = {}
    transcripts: List[CallTranscriptCreate] = []
    summary: Optional[CallSummaryCreate] = None
    lead: Optional[CallLeadIngest] = None


class CallRegisterRequest(BaseSchema):
    call_sid: str = Field(..., description="Provider call SID or unique call identifier")
    organization_id: UUID = Field(..., description="Resolved tenant organization UUID")
    agent_id: UUID = Field(..., description="Assigned agent UUID")
    phone_number_id: Optional[UUID] = Field(default=None, description="DID database ID")
    caller_number: str = Field(default="unknown", description="Originating caller phone number")
    receiver_number: str = Field(default="unknown", description="Dialed DID receiver number")
    direction: str = Field(default="inbound", pattern="^(inbound|outbound)$")
    status: str = Field(default="in_progress", pattern="^(initiated|ringing|in_progress)$")
    started_at: Optional[datetime] = None
    metadata: Dict[str, Any] = Field(default_factory=dict)
