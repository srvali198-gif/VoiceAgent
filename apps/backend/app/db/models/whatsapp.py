"""
Edu-Voice-Ai — WhatsApp Automation Database Models
Implements WhatsAppIntegration, WhatsAppDeliveryIntent, WhatsAppMessage, and WhatsAppEvent.
"""

from datetime import datetime, timezone
from typing import Any, Dict, List, Optional
from uuid import UUID, uuid4
from sqlalchemy.orm import Mapped, mapped_column, relationship
from sqlalchemy import Text, Boolean, Integer, DateTime, ForeignKey, UniqueConstraint, func
from sqlalchemy.dialects.postgresql import UUID as PG_UUID, JSONB
from app.db.base import Base


class WhatsAppIntegration(Base):
    __tablename__ = "whatsapp_integrations"

    id: Mapped[UUID] = mapped_column(PG_UUID(as_uuid=True), primary_key=True, default=uuid4)
    organization_id: Mapped[UUID] = mapped_column(PG_UUID(as_uuid=True), ForeignKey("organizations.id", ondelete="CASCADE"), nullable=False, unique=True)
    provider: Mapped[str] = mapped_column(Text, default="meta", nullable=False)  # 'meta', 'mock', etc.
    business_account_id: Mapped[Optional[str]] = mapped_column(Text, nullable=True)
    phone_number_id: Mapped[Optional[str]] = mapped_column(Text, nullable=True)
    display_phone_number: Mapped[Optional[str]] = mapped_column(Text, nullable=True)
    status: Mapped[str] = mapped_column(Text, default="connected", nullable=False)  # 'connected', 'disconnected', 'pending'
    enabled: Mapped[bool] = mapped_column(Boolean, default=True, nullable=False)
    allow_inferred_followup: Mapped[bool] = mapped_column(Boolean, default=False, nullable=False)  # Safe default: explicit consent required
    webhook_verified: Mapped[bool] = mapped_column(Boolean, default=False, nullable=False)
    config_metadata: Mapped[Dict[str, Any]] = mapped_column(JSONB, default=dict, nullable=False)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=lambda: datetime.now(timezone.utc), server_default=func.now(), nullable=False)
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=lambda: datetime.now(timezone.utc), server_default=func.now(), onupdate=func.now(), nullable=False)

    __table_args__ = (
        UniqueConstraint("organization_id", name="uq_whatsapp_integrations_org"),
    )

    # Relationships
    organization = relationship("Organization", backref="whatsapp_integration", foreign_keys=[organization_id])


class WhatsAppDeliveryIntent(Base):
    __tablename__ = "whatsapp_delivery_intents"

    id: Mapped[UUID] = mapped_column(PG_UUID(as_uuid=True), primary_key=True, default=uuid4)
    organization_id: Mapped[UUID] = mapped_column(PG_UUID(as_uuid=True), ForeignKey("organizations.id", ondelete="CASCADE"), nullable=False)
    call_id: Mapped[Optional[UUID]] = mapped_column(PG_UUID(as_uuid=True), ForeignKey("calls.id", ondelete="SET NULL"), nullable=True)
    session_id: Mapped[Optional[str]] = mapped_column(Text, nullable=True)
    agent_id: Mapped[Optional[UUID]] = mapped_column(PG_UUID(as_uuid=True), ForeignKey("agents.id", ondelete="SET NULL"), nullable=True)
    contact_id: Mapped[Optional[UUID]] = mapped_column(PG_UUID(as_uuid=True), nullable=True)
    recipient_phone_e164: Mapped[str] = mapped_column(Text, nullable=False)
    topic: Mapped[str] = mapped_column(Text, nullable=False)  # e.g., 'fees', 'admissions', 'courses', 'btech_cse'
    consent_type: Mapped[str] = mapped_column(Text, nullable=False)  # 'EXPLICIT_REQUEST', 'POST_CALL_POLICY_ELIGIBLE', 'STAFF_REQUESTED'
    source: Mapped[str] = mapped_column(Text, default="voice_call", nullable=False)  # 'voice_call', 'post_call_analysis', 'staff_dashboard'
    status: Mapped[str] = mapped_column(Text, default="pending", nullable=False)  # 'pending', 'queued', 'declined', 'completed', 'cancelled'
    content_reference: Mapped[Dict[str, Any]] = mapped_column(JSONB, default=dict, nullable=False)
    idempotency_key: Mapped[Optional[str]] = mapped_column(Text, unique=True, nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=lambda: datetime.now(timezone.utc), server_default=func.now(), nullable=False)

    __table_args__ = (
        UniqueConstraint("organization_id", "call_id", "topic", "consent_type", name="uq_whatsapp_delivery_intents_dedup"),
    )

    # Relationships
    organization = relationship("Organization", foreign_keys=[organization_id])
    call = relationship("Call", foreign_keys=[call_id])
    agent = relationship("Agent", foreign_keys=[agent_id])


class WhatsAppMessage(Base):
    __tablename__ = "whatsapp_messages"

    id: Mapped[UUID] = mapped_column(PG_UUID(as_uuid=True), primary_key=True, default=uuid4)
    organization_id: Mapped[UUID] = mapped_column(PG_UUID(as_uuid=True), ForeignKey("organizations.id", ondelete="CASCADE"), nullable=False)
    intent_id: Mapped[Optional[UUID]] = mapped_column(PG_UUID(as_uuid=True), ForeignKey("whatsapp_delivery_intents.id", ondelete="SET NULL"), nullable=True)
    call_id: Mapped[Optional[UUID]] = mapped_column(PG_UUID(as_uuid=True), ForeignKey("calls.id", ondelete="SET NULL"), nullable=True)
    lead_id: Mapped[Optional[UUID]] = mapped_column(PG_UUID(as_uuid=True), ForeignKey("leads.id", ondelete="SET NULL"), nullable=True)
    contact_id: Mapped[Optional[UUID]] = mapped_column(PG_UUID(as_uuid=True), nullable=True)
    recipient_phone_e164: Mapped[str] = mapped_column(Text, nullable=False)
    topic: Mapped[str] = mapped_column(Text, nullable=False)
    template_key: Mapped[Optional[str]] = mapped_column(Text, nullable=True)  # e.g., 'admission_fee_details'
    message_body: Mapped[Optional[str]] = mapped_column(Text, nullable=True)
    provider_message_id: Mapped[Optional[str]] = mapped_column(Text, unique=True, nullable=True, index=True)
    status: Mapped[str] = mapped_column(Text, default="queued", nullable=False)  # 'queued', 'sent', 'delivered', 'read', 'failed'
    failure_code: Mapped[Optional[str]] = mapped_column(Text, nullable=True)
    failure_reason: Mapped[Optional[str]] = mapped_column(Text, nullable=True)
    delivery_reason: Mapped[str] = mapped_column(Text, default="explicit_consent", nullable=False)
    idempotency_key: Mapped[str] = mapped_column(Text, unique=True, nullable=False, index=True)
    sent_at: Mapped[Optional[datetime]] = mapped_column(DateTime(timezone=True), nullable=True)
    delivered_at: Mapped[Optional[datetime]] = mapped_column(DateTime(timezone=True), nullable=True)
    read_at: Mapped[Optional[datetime]] = mapped_column(DateTime(timezone=True), nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=lambda: datetime.now(timezone.utc), server_default=func.now(), nullable=False)
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=lambda: datetime.now(timezone.utc), server_default=func.now(), onupdate=func.now(), nullable=False)

    __table_args__ = (
        UniqueConstraint("idempotency_key", name="uq_whatsapp_messages_idempotency"),
    )

    # Relationships
    organization = relationship("Organization", foreign_keys=[organization_id])
    intent = relationship("WhatsAppDeliveryIntent", foreign_keys=[intent_id])
    call = relationship("Call", foreign_keys=[call_id])
    lead = relationship("Lead", foreign_keys=[lead_id])


class WhatsAppEvent(Base):
    __tablename__ = "whatsapp_events"

    id: Mapped[UUID] = mapped_column(PG_UUID(as_uuid=True), primary_key=True, default=uuid4)
    organization_id: Mapped[Optional[UUID]] = mapped_column(PG_UUID(as_uuid=True), ForeignKey("organizations.id", ondelete="SET NULL"), nullable=True)
    provider: Mapped[str] = mapped_column(Text, default="meta", nullable=False)
    provider_event_id: Mapped[Optional[str]] = mapped_column(Text, unique=True, nullable=True, index=True)
    message_id: Mapped[Optional[UUID]] = mapped_column(PG_UUID(as_uuid=True), ForeignKey("whatsapp_messages.id", ondelete="SET NULL"), nullable=True)
    event_type: Mapped[str] = mapped_column(Text, nullable=False)  # 'sent', 'delivered', 'read', 'failed', 'inbound_message'
    payload_hash: Mapped[str] = mapped_column(Text, index=True, nullable=False)  # SHA-256 hash for deduplication
    raw_payload: Mapped[Dict[str, Any]] = mapped_column(JSONB, default=dict, nullable=False)
    received_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=lambda: datetime.now(timezone.utc), server_default=func.now(), nullable=False)

    __table_args__ = (
        UniqueConstraint("payload_hash", name="uq_whatsapp_events_payload_hash"),
    )

    # Relationships
    message = relationship("WhatsAppMessage", foreign_keys=[message_id])


class WhatsAppTemplate(Base):
    __tablename__ = "whatsapp_templates"

    id: Mapped[UUID] = mapped_column(PG_UUID(as_uuid=True), primary_key=True, default=uuid4)
    organization_id: Mapped[UUID] = mapped_column(PG_UUID(as_uuid=True), ForeignKey("organizations.id", ondelete="CASCADE"), nullable=False)
    name: Mapped[str] = mapped_column(Text, nullable=False)
    category: Mapped[str] = mapped_column(Text, default="MARKETING", nullable=False)
    language: Mapped[str] = mapped_column(Text, default="en", nullable=False)
    status: Mapped[str] = mapped_column(Text, default="PENDING", nullable=False)  # PENDING | APPROVED | REJECTED | PAUSED | DISABLED
    components: Mapped[List[Dict[str, Any]]] = mapped_column(JSONB, default=list, nullable=False)
    meta_template_id: Mapped[Optional[str]] = mapped_column(Text, nullable=True)
    rejected_reason: Mapped[Optional[str]] = mapped_column(Text, nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=lambda: datetime.now(timezone.utc), server_default=func.now(), nullable=False)
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=lambda: datetime.now(timezone.utc), server_default=func.now(), onupdate=func.now(), nullable=False)


class WhatsAppConversation(Base):
    __tablename__ = "whatsapp_conversations"

    id: Mapped[UUID] = mapped_column(PG_UUID(as_uuid=True), primary_key=True, default=uuid4)
    organization_id: Mapped[UUID] = mapped_column(PG_UUID(as_uuid=True), ForeignKey("organizations.id", ondelete="CASCADE"), nullable=False)
    contact_phone_e164: Mapped[str] = mapped_column(Text, nullable=False)
    contact_name: Mapped[Optional[str]] = mapped_column(Text, nullable=True)
    lead_id: Mapped[Optional[UUID]] = mapped_column(PG_UUID(as_uuid=True), ForeignKey("leads.id", ondelete="SET NULL"), nullable=True)
    status: Mapped[str] = mapped_column(Text, default="active", nullable=False)  # active | needs_human | resolved
    bot_enabled: Mapped[bool] = mapped_column(Boolean, default=True, nullable=False)
    assigned_user_id: Mapped[Optional[UUID]] = mapped_column(PG_UUID(as_uuid=True), nullable=True)
    last_inbound_at: Mapped[Optional[datetime]] = mapped_column(DateTime(timezone=True), nullable=True)
    last_message_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=lambda: datetime.now(timezone.utc), server_default=func.now(), nullable=False)
    last_message_preview: Mapped[Optional[str]] = mapped_column(Text, nullable=True)
    unread_count: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    metadata_: Mapped[Dict[str, Any]] = mapped_column("metadata", JSONB, default=dict, nullable=False)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=lambda: datetime.now(timezone.utc), server_default=func.now(), nullable=False)
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=lambda: datetime.now(timezone.utc), server_default=func.now(), onupdate=func.now(), nullable=False)

    __table_args__ = (UniqueConstraint("organization_id", "contact_phone_e164", name="uq_whatsapp_conversations_org_phone"),)


def _now() -> datetime:
    return datetime.now(timezone.utc)


class WhatsAppChatMessage(Base):
    """One message in a conversation: customer, bot, staff, WhatsApp Business app echo, or campaign."""
    __tablename__ = "whatsapp_chat_messages"

    id: Mapped[UUID] = mapped_column(PG_UUID(as_uuid=True), primary_key=True, default=uuid4)
    organization_id: Mapped[UUID] = mapped_column(PG_UUID(as_uuid=True), ForeignKey("organizations.id", ondelete="CASCADE"), nullable=False)
    conversation_id: Mapped[UUID] = mapped_column(PG_UUID(as_uuid=True), ForeignKey("whatsapp_conversations.id", ondelete="CASCADE"), nullable=False)
    direction: Mapped[str] = mapped_column(Text, nullable=False)  # inbound | outbound | echo
    sender: Mapped[str] = mapped_column(Text, nullable=False)  # customer | bot | staff | business_app | campaign
    message_type: Mapped[str] = mapped_column(Text, default="text", nullable=False)
    body: Mapped[Optional[str]] = mapped_column(Text, nullable=True)
    payload: Mapped[Dict[str, Any]] = mapped_column(JSONB, default=dict, nullable=False)
    provider_message_id: Mapped[Optional[str]] = mapped_column(Text, unique=True, nullable=True)
    status: Mapped[str] = mapped_column(Text, default="received", nullable=False)
    failure_reason: Mapped[Optional[str]] = mapped_column(Text, nullable=True)
    created_by_user_id: Mapped[Optional[UUID]] = mapped_column(PG_UUID(as_uuid=True), nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=_now, server_default=func.now(), nullable=False)


class WhatsAppCampaign(Base):
    """Bulk template send to opted-in contacts."""
    __tablename__ = "whatsapp_campaigns"

    id: Mapped[UUID] = mapped_column(PG_UUID(as_uuid=True), primary_key=True, default=uuid4)
    organization_id: Mapped[UUID] = mapped_column(PG_UUID(as_uuid=True), ForeignKey("organizations.id", ondelete="CASCADE"), nullable=False)
    name: Mapped[str] = mapped_column(Text, nullable=False)
    template_name: Mapped[str] = mapped_column(Text, nullable=False)
    template_language: Mapped[str] = mapped_column(Text, default="en", nullable=False)
    variable_mapping: Mapped[Dict[str, Any]] = mapped_column(JSONB, default=dict, nullable=False)
    header: Mapped[Dict[str, Any]] = mapped_column(JSONB, default=dict, nullable=False)
    audience: Mapped[Dict[str, Any]] = mapped_column(JSONB, default=dict, nullable=False)
    status: Mapped[str] = mapped_column(Text, default="draft", nullable=False)  # draft | scheduled | running | paused | completed | cancelled
    consent_confirmed: Mapped[bool] = mapped_column(Boolean, default=False, nullable=False)
    scheduled_at: Mapped[Optional[datetime]] = mapped_column(DateTime(timezone=True), nullable=True)
    started_at: Mapped[Optional[datetime]] = mapped_column(DateTime(timezone=True), nullable=True)
    completed_at: Mapped[Optional[datetime]] = mapped_column(DateTime(timezone=True), nullable=True)
    total_recipients: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    sent_count: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    delivered_count: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    read_count: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    replied_count: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    failed_count: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    skipped_count: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    created_by_user_id: Mapped[Optional[UUID]] = mapped_column(PG_UUID(as_uuid=True), nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=_now, server_default=func.now(), nullable=False)
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=_now, server_default=func.now(), onupdate=func.now(), nullable=False)


class WhatsAppCampaignRecipient(Base):
    __tablename__ = "whatsapp_campaign_recipients"

    id: Mapped[UUID] = mapped_column(PG_UUID(as_uuid=True), primary_key=True, default=uuid4)
    organization_id: Mapped[UUID] = mapped_column(PG_UUID(as_uuid=True), ForeignKey("organizations.id", ondelete="CASCADE"), nullable=False)
    campaign_id: Mapped[UUID] = mapped_column(PG_UUID(as_uuid=True), ForeignKey("whatsapp_campaigns.id", ondelete="CASCADE"), nullable=False)
    phone_e164: Mapped[str] = mapped_column(Text, nullable=False)
    name: Mapped[Optional[str]] = mapped_column(Text, nullable=True)
    lead_id: Mapped[Optional[UUID]] = mapped_column(PG_UUID(as_uuid=True), ForeignKey("leads.id", ondelete="SET NULL"), nullable=True)
    variables: Mapped[Dict[str, Any]] = mapped_column(JSONB, default=dict, nullable=False)
    status: Mapped[str] = mapped_column(Text, default="pending", nullable=False)  # pending | sent | delivered | read | replied | failed | skipped
    skip_reason: Mapped[Optional[str]] = mapped_column(Text, nullable=True)
    provider_message_id: Mapped[Optional[str]] = mapped_column(Text, unique=True, nullable=True)
    failure_reason: Mapped[Optional[str]] = mapped_column(Text, nullable=True)
    sent_at: Mapped[Optional[datetime]] = mapped_column(DateTime(timezone=True), nullable=True)
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=_now, server_default=func.now(), onupdate=func.now(), nullable=False)

    __table_args__ = (UniqueConstraint("campaign_id", "phone_e164", name="uq_wa_campaign_recipient"),)


class WhatsAppOptOut(Base):
    """Customer replied STOP: campaigns never message this number again for the organization."""
    __tablename__ = "whatsapp_opt_outs"

    id: Mapped[UUID] = mapped_column(PG_UUID(as_uuid=True), primary_key=True, default=uuid4)
    organization_id: Mapped[UUID] = mapped_column(PG_UUID(as_uuid=True), ForeignKey("organizations.id", ondelete="CASCADE"), nullable=False)
    phone_e164: Mapped[str] = mapped_column(Text, nullable=False)
    reason: Mapped[str] = mapped_column(Text, default="customer_stop", nullable=False)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=_now, server_default=func.now(), nullable=False)

    __table_args__ = (UniqueConstraint("organization_id", "phone_e164", name="uq_whatsapp_opt_outs_org_phone"),)
