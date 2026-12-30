"""
Callwise — Human Counselor Handoff Schemas
Customer-Facing Direct Counselor & Counselor Group Data Contracts
Strict Callwise branding only. Never exposes internal telephony provider terminology.
"""

from datetime import datetime
from typing import List, Optional
from uuid import UUID
from pydantic import Field, field_validator
from app.schemas.common import BaseSchema
import re


class CounselorMemberCreate(BaseSchema):
    counselor_id: Optional[UUID] = None
    name: str = Field(..., min_length=2, max_length=100)
    phone_number: str = Field(..., description="Indian phone number or E.164 (+91XXXXXXXXXX)")
    department: Optional[str] = Field(default="Admissions", max_length=100)
    priority_order: int = Field(..., ge=1, le=50)
    active: bool = True


class CounselorMemberResponse(BaseSchema):
    id: UUID
    counselor_id: UUID
    name: str
    phone_number: str
    department: Optional[str] = None
    priority_order: int
    active: bool
    verification_status: str = "verified"


class DirectCounselorRequest(BaseSchema):
    name: str = Field(..., min_length=2, max_length=100)
    phone_number: str = Field(..., description="Mobile number")
    country_code: str = Field(default="+91", max_length=5)
    department: Optional[str] = Field(default="Admissions", max_length=100)
    ring_timeout_seconds: int = Field(default=25, ge=10, le=60)
    fallback_action: str = Field(default="ai_announcement")
    fallback_message: Optional[str] = Field(
        default="All our admission counselors are currently assisting other callers. Please leave your details or we will arrange a callback."
    )
    enabled: Optional[bool] = None


class DirectCounselorResponse(BaseSchema):
    id: Optional[UUID] = None
    name: str
    phone_number: str
    country_code: str = "+91"
    department: Optional[str] = "Admissions"
    verification_status: str = "verified"
    active: bool = True


class CounselorGroupRequest(BaseSchema):
    name: str = Field(..., min_length=2, max_length=100)
    department: Optional[str] = Field(default="Admissions", max_length=100)
    ring_timeout_seconds: int = Field(default=25, ge=10, le=60)
    fallback_action: str = Field(default="ai_announcement")
    fallback_message: Optional[str] = Field(
        default="All our admission counselors are currently assisting other callers. Please leave your details or we will arrange a callback."
    )
    enabled: Optional[bool] = None
    members: List[CounselorMemberCreate] = Field(default_factory=list)


class CounselorGroupResponse(BaseSchema):
    id: Optional[UUID] = None
    name: str
    department: Optional[str] = "Admissions"
    active: bool = True
    members: List[CounselorMemberResponse] = Field(default_factory=list)


class HandoffConfigResponse(BaseSchema):
    organization_id: UUID
    active_method: str = "direct_counselor"  # 'direct_counselor' | 'counselor_group'
    enabled: bool = False
    publication_status: str = "draft"  # 'draft', 'validated', 'published'
    config_version: int = 1
    ring_timeout_seconds: int = 25
    fallback_action: str = "ai_announcement"
    fallback_message: str
    direct_counselor: Optional[DirectCounselorResponse] = None
    counselor_group: Optional[CounselorGroupResponse] = None
    all_counselors: List[DirectCounselorResponse] = Field(default_factory=list)


class HandoffValidationRequest(BaseSchema):
    method: str = Field(..., pattern="^(direct_counselor|counselor_group)$")


class HandoffValidationItem(BaseSchema):
    field: str
    message: str
    severity: str = "error"  # "error" | "warning"


class HandoffValidationResponse(BaseSchema):
    is_valid: bool
    method: str
    issues: List[HandoffValidationItem] = Field(default_factory=list)
    resolved_destination_count: int = 0


class HandoffActivationRequest(BaseSchema):
    method: str = Field(..., pattern="^(direct_counselor|counselor_group)$")


class HandoffHistoryItem(BaseSchema):
    id: UUID
    call_id: Optional[UUID] = None
    swaram_call_id: Optional[str] = None
    handoff_method: str
    counselor_name: Optional[str] = None
    group_name: Optional[str] = None
    destination_phone_number: Optional[str] = None
    status: str
    duration_seconds: int = 0
    failure_reason: Optional[str] = None
    routing_attempts_count: int = 1
    answered_counselor_name: Optional[str] = None
    created_at: datetime
    completed_at: Optional[datetime] = None


class HandoffHistoryDetailResponse(BaseSchema):
    id: UUID
    call_id: Optional[UUID] = None
    swaram_call_id: Optional[str] = None
    handoff_method: str
    counselor_name: Optional[str] = None
    group_name: Optional[str] = None
    destination_phone_number: Optional[str] = None
    status: str
    duration_seconds: int = 0
    failure_reason: Optional[str] = None
    routing_attempts: List[dict] = Field(default_factory=list)
    answered_counselor_name: Optional[str] = None
    requested_at: Optional[str] = None
    answered_at: Optional[str] = None
    bridged_at: Optional[str] = None
    completed_at: Optional[str] = None
    created_at: datetime

