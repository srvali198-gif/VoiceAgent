"""
Edu-Voice-Ai - WhatsApp Automation Schemas
Defines request and response models for WhatsApp integrations, intents, messages, and webhooks.
"""

from datetime import datetime
from typing import Any, Dict, List, Optional
from uuid import UUID
from pydantic import Field
from app.schemas.common import BaseSchema


# ==============================================================================
# 1. WhatsApp Integration Schemas
# ==============================================================================

class WhatsAppConnectRequest(BaseSchema):
    provider: str = Field(default="meta", pattern="^(meta|mock)$")
    business_account_id: Optional[str] = None
    phone_number_id: Optional[str] = None
    display_phone_number: Optional[str] = None
    access_token: Optional[str] = None  # Processed server-side; NEVER returned in responses
    enabled: bool = True
    allow_inferred_followup: bool = False
    config_metadata: Dict[str, Any] = {}


class WhatsAppUpdateRequest(BaseSchema):
    enabled: Optional[bool] = None
    allow_inferred_followup: Optional[bool] = None
    display_phone_number: Optional[str] = None
    config_metadata: Optional[Dict[str, Any]] = None


class WhatsAppIntegrationResponse(BaseSchema):
    id: UUID
    organization_id: UUID
    provider: str
    business_account_id: Optional[str] = None
    phone_number_id: Optional[str] = None
    display_phone_number: Optional[str] = None
    status: str
    enabled: bool
    allow_inferred_followup: bool
    webhook_verified: bool
    config_metadata: Dict[str, Any] = {}
    created_at: datetime
    updated_at: datetime


# ==============================================================================
# 2. WhatsApp Delivery Intent Schemas
# ==============================================================================

class WhatsAppIntentCreate(BaseSchema):
    topic: str = Field(..., min_length=2, max_length=100)
    intent_type: Optional[str] = Field(default="EXPLICIT_REQUEST", pattern="^(EXPLICIT_REQUEST|POST_CALL_POLICY_ELIGIBLE|STAFF_REQUESTED)$")
    consent: Optional[str] = None  # alias: 'explicit', 'inferred', 'staff'
    recipient_phone: Optional[str] = None
    recipient_phone_e164: Optional[str] = None  # alias
    source: Optional[str] = Field(default="voice_call", pattern="^(voice_call|post_call_analysis|staff_dashboard)$")
    source_session_id: Optional[str] = None
    session_id: Optional[str] = None  # alias
    agent_id: Optional[UUID] = None
    contact_id: Optional[UUID] = None
    content_reference: Dict[str, Any] = {}
    template_key: Optional[str] = None
    idempotency_key: Optional[str] = None


class WhatsAppIntentResponse(BaseSchema):
    id: UUID
    organization_id: UUID
    call_id: Optional[UUID] = None
    session_id: Optional[str] = None
    agent_id: Optional[UUID] = None
    contact_id: Optional[UUID] = None
    recipient_phone_e164: str
    topic: str
    consent_type: str
    source: str
    status: str
    content_reference: Dict[str, Any] = {}
    created_at: datetime


# ==============================================================================
# 3. WhatsApp Message Schemas
# ==============================================================================

class WhatsAppMessageCreate(BaseSchema):
    call_id: Optional[UUID] = None
    lead_id: Optional[UUID] = None
    recipient_phone: Optional[str] = None
    topic: str = Field(..., min_length=2, max_length=100)
    template_key: Optional[str] = "admission_fee_details"
    message_body: Optional[str] = None
    delivery_reason: str = Field(default="explicit_consent", pattern="^(explicit_consent|policy_eligible_followup|staff_sent)$")
    idempotency_key: Optional[str] = None


class WhatsAppMessageResponse(BaseSchema):
    id: UUID
    organization_id: UUID
    intent_id: Optional[UUID] = None
    call_id: Optional[UUID] = None
    lead_id: Optional[UUID] = None
    recipient_phone_e164: str
    topic: str
    template_key: Optional[str] = None
    message_body: Optional[str] = None
    provider_message_id: Optional[str] = None
    status: str
    failure_code: Optional[str] = None
    failure_reason: Optional[str] = None
    delivery_reason: str
    idempotency_key: str
    sent_at: Optional[datetime] = None
    delivered_at: Optional[datetime] = None
    read_at: Optional[datetime] = None
    created_at: datetime
    updated_at: datetime


# ==============================================================================
# 4. WhatsApp Webhook & Event Schemas
# ==============================================================================

class WhatsAppWebhookStatusUpdate(BaseSchema):
    provider_message_id: str
    status: str = Field(..., pattern="^(sent|delivered|read|failed)$")
    timestamp: Optional[datetime] = None
    failure_code: Optional[str] = None
    failure_reason: Optional[str] = None
    raw_payload: Dict[str, Any] = {}
