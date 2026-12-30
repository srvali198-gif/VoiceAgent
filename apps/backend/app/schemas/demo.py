"""
Callwise — Public Investor Outbound AI Demo Schemas
"""

from datetime import datetime
from typing import Dict, List, Optional
from pydantic import BaseModel, Field


class DemoPublicConfigResponse(BaseModel):
    enabled: bool = Field(..., description="Whether public outbound demo calling is currently enabled")
    emergency_kill_switch: bool = Field(False, description="Whether emergency kill switch is active")
    exotel_in_trial_mode: bool = Field(True, description="Whether Exotel account is in pre-KYC/trial mode")
    allowed_country_codes: List[str] = Field(default_factory=lambda: ["+91"])
    supported_languages: List[Dict[str, str]] = Field(
        default_factory=lambda: [
            {"code": "en-IN", "label": "English (Indian)"},
            {"code": "te-IN", "label": "Telugu (తెలుగు)"},
            {"code": "tenglish", "label": "Tenglish (Telugu + English)"},
        ]
    )
    default_language: str = "en-IN"
    max_duration_seconds: int = 180
    challenge_token: str = Field(..., description="Abuse-protection signed challenge token")
    status_message: str = Field(..., description="Clear human-readable availability status")


class DemoOutboundCallRequest(BaseModel):
    phone_number: str = Field(..., min_length=8, max_length=20, description="Visitor phone number")
    country_code: str = Field("+91", description="Country dial code, default +91")
    visitor_name: Optional[str] = Field(None, max_length=80, description="Optional visitor name")
    preferred_language: str = Field("en-IN", description="en-IN, te-IN, or tenglish")
    consent_granted: bool = Field(..., description="Explicit visitor consent to receive one automated AI demo call")
    challenge_token: Optional[str] = Field(None, description="Abuse protection challenge token")
    idempotency_key: Optional[str] = Field(None, max_length=120, description="Client idempotency key to prevent double-clicks")


class DemoOutboundCallResponse(BaseModel):
    demo_request_id: str
    ui_state: str = Field(
        ...,
        description=(
            "One of: validating_number, consent_confirmation, demo_request_submitted, "
            "call_being_initiated, phone_ringing, call_connected, demo_completed, "
            "no_answer_or_failed, demo_unavailable"
        ),
    )
    status: str
    masked_phone: str
    preferred_language: str
    message: str
    trial_restricted: bool = False
    created_at: datetime


class DemoStatusResponse(BaseModel):
    demo_request_id: str
    ui_state: str
    status: str
    masked_phone: str
    preferred_language: str
    message: str
    duration_seconds: Optional[int] = None
    trial_restricted: bool = False
    updated_at: datetime


class DemoAdminConfigUpdate(BaseModel):
    public_demo_outbound_enabled: Optional[bool] = None
    demo_max_calls_per_day: Optional[int] = Field(None, ge=1, le=500)
    demo_per_number_cooldown_seconds: Optional[int] = Field(None, ge=60, le=86400)
    demo_per_ip_max_requests_per_hour: Optional[int] = Field(None, ge=1, le=100)
    demo_allowed_country_codes: Optional[List[str]] = None
    demo_trial_allowed_numbers: Optional[List[str]] = None
    demo_exotel_account_in_trial: Optional[bool] = None
    demo_default_language: Optional[str] = None
    demo_max_duration_seconds: Optional[int] = Field(None, ge=30, le=600)
    demo_exotel_flow_id: Optional[str] = None
    demo_emergency_kill_switch: Optional[bool] = None


class DemoAnalyticsResponse(BaseModel):
    total_demo_requests: int
    validated_requests: int
    exotel_accepted_calls: int
    answered_calls: int
    no_answer_calls: int
    failed_calls: int
    completed_demos: int
    trial_blocked_requests: int
    rate_limited_requests: int
    average_call_duration_seconds: float
    language_distribution: Dict[str, int]
    recent_requests: List[Dict[str, object]]

