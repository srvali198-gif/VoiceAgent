"""
Callwise — AI Callback Scheduler Database Models
Persistent Scheduled Callbacks, Attempts History, and Organization Settings.
"""

from datetime import datetime
from typing import Any, Dict, List, Optional
from uuid import UUID, uuid4
from sqlalchemy.orm import Mapped, mapped_column, relationship
from sqlalchemy import Text, Boolean, Integer, DateTime, ForeignKey, UniqueConstraint, func
from sqlalchemy.dialects.postgresql import UUID as PG_UUID, JSONB, ARRAY
from app.db.base import Base


class OrganizationCallbackSettings(Base):
    __tablename__ = "organization_callback_settings"

    id: Mapped[UUID] = mapped_column(PG_UUID(as_uuid=True), primary_key=True, default=uuid4)
    organization_id: Mapped[UUID] = mapped_column(PG_UUID(as_uuid=True), ForeignKey("organizations.id", ondelete="CASCADE"), nullable=False, unique=True)
    enabled: Mapped[bool] = mapped_column(Boolean, default=False, nullable=False)
    missed_call_callback_enabled: Mapped[bool] = mapped_column(Boolean, default=False, nullable=False)
    initial_delay_minutes: Mapped[int] = mapped_column(Integer, default=5, nullable=False)
    retry_delays_minutes: Mapped[List[int]] = mapped_column(ARRAY(Integer), default=lambda: [10], nullable=False)
    max_attempts: Mapped[int] = mapped_column(Integer, default=2, nullable=False)
    calling_hours_start: Mapped[str] = mapped_column(Text, default="09:00", nullable=False)
    calling_hours_end: Mapped[str] = mapped_column(Text, default="19:00", nullable=False)
    timezone: Mapped[str] = mapped_column(Text, default="Asia/Kolkata", nullable=False)
    allowed_days: Mapped[List[int]] = mapped_column(ARRAY(Integer), default=lambda: [1, 2, 3, 4, 5, 6], nullable=False)
    retry_on_no_answer: Mapped[bool] = mapped_column(Boolean, default=True, nullable=False)
    retry_on_busy: Mapped[bool] = mapped_column(Boolean, default=True, nullable=False)
    retry_on_failure: Mapped[bool] = mapped_column(Boolean, default=True, nullable=False)
    workflow_type: Mapped[str] = mapped_column(Text, default="maya", nullable=False)  # 'maya', 'human_counselor'
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now(), nullable=False)
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now(), onupdate=func.now(), nullable=False)


class Callback(Base):
    __tablename__ = "callbacks"

    id: Mapped[UUID] = mapped_column(PG_UUID(as_uuid=True), primary_key=True, default=uuid4)
    organization_id: Mapped[UUID] = mapped_column(PG_UUID(as_uuid=True), ForeignKey("organizations.id", ondelete="CASCADE"), nullable=False)
    call_id: Mapped[Optional[UUID]] = mapped_column(PG_UUID(as_uuid=True), ForeignKey("calls.id", ondelete="SET NULL"), nullable=True)
    agent_id: Mapped[Optional[UUID]] = mapped_column(PG_UUID(as_uuid=True), ForeignKey("agents.id", ondelete="SET NULL"), nullable=True)
    destination_phone: Mapped[str] = mapped_column(Text, nullable=False)
    callback_reason: Mapped[str] = mapped_column(Text, nullable=False)  # 'customer_requested', 'missed_call', 'retry', 'manual_staff_request'
    consent_source: Mapped[str] = mapped_column(Text, nullable=False)   # 'explicit_caller_request', 'missed_call_policy', 'manual_staff_request'
    status: Mapped[str] = mapped_column(Text, default="scheduled", nullable=False)
    # Statuses: 'scheduled', 'processing', 'calling', 'answered', 'no_answer', 'busy', 'failed', 'completed', 'canceled', 'callback_exhausted'
    requested_time: Mapped[Optional[datetime]] = mapped_column(DateTime(timezone=True), nullable=True)
    scheduled_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now(), nullable=False)
    next_attempt_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    attempt_count: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    max_attempts: Mapped[int] = mapped_column(Integer, default=2, nullable=False)
    last_attempt_status: Mapped[Optional[str]] = mapped_column(Text, nullable=True)
    last_provider_call_sid: Mapped[Optional[str]] = mapped_column(Text, nullable=True)
    last_error_code: Mapped[Optional[str]] = mapped_column(Text, nullable=True)
    idempotency_key: Mapped[str] = mapped_column(Text, nullable=False)
    metadata_: Mapped[Dict[str, Any]] = mapped_column("metadata", JSONB, default=dict, nullable=False)
    claimed_at: Mapped[Optional[datetime]] = mapped_column(DateTime(timezone=True), nullable=True)
    claimed_by: Mapped[Optional[str]] = mapped_column(Text, nullable=True)
    completed_at: Mapped[Optional[datetime]] = mapped_column(DateTime(timezone=True), nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now(), nullable=False)
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now(), onupdate=func.now(), nullable=False)

    __table_args__ = (
        UniqueConstraint("organization_id", "idempotency_key", name="uq_callbacks_org_idempotency"),
        UniqueConstraint("id", "organization_id", name="uq_callbacks_id_org"),
    )

    # Relationships
    attempts = relationship("CallbackAttempt", back_populates="callback", cascade="all, delete-orphan", order_by="CallbackAttempt.attempt_number")


class CallbackAttempt(Base):
    __tablename__ = "callback_attempts"

    id: Mapped[UUID] = mapped_column(PG_UUID(as_uuid=True), primary_key=True, default=uuid4)
    callback_id: Mapped[UUID] = mapped_column(PG_UUID(as_uuid=True), ForeignKey("callbacks.id", ondelete="CASCADE"), nullable=False)
    organization_id: Mapped[UUID] = mapped_column(PG_UUID(as_uuid=True), ForeignKey("organizations.id", ondelete="CASCADE"), nullable=False)
    attempt_number: Mapped[int] = mapped_column(Integer, nullable=False)
    provider_call_sid: Mapped[Optional[str]] = mapped_column(Text, nullable=True)
    status: Mapped[str] = mapped_column(Text, default="initiated", nullable=False)  # 'initiated', 'ringing', 'answered', 'no_answer', 'busy', 'failed', 'canceled'
    error_code: Mapped[Optional[str]] = mapped_column(Text, nullable=True)
    started_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now(), nullable=False)
    ended_at: Mapped[Optional[datetime]] = mapped_column(DateTime(timezone=True), nullable=True)
    duration_seconds: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    next_retry_decision: Mapped[Optional[str]] = mapped_column(Text, nullable=True)  # 'retry_scheduled', 'exhausted', 'completed', 'opted_out', 'permanent_failure'
    metadata_: Mapped[Dict[str, Any]] = mapped_column("metadata", JSONB, default=dict, nullable=False)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now(), nullable=False)

    __table_args__ = (
        UniqueConstraint("callback_id", "attempt_number", name="uq_callback_attempts_num"),
    )

    # Relationships
    callback = relationship("Callback", back_populates="attempts")


class CallbackSuppression(Base):
    __tablename__ = "callback_suppressions"

    id: Mapped[UUID] = mapped_column(PG_UUID(as_uuid=True), primary_key=True, default=uuid4)
    organization_id: Mapped[UUID] = mapped_column(PG_UUID(as_uuid=True), ForeignKey("organizations.id", ondelete="CASCADE"), nullable=False)
    phone_number: Mapped[str] = mapped_column(Text, nullable=False)
    reason: Mapped[str] = mapped_column(Text, default="caller_opt_out", nullable=False)  # 'caller_opt_out', 'org_did', 'internal_system', 'admin_suppressed'
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now(), nullable=False)

    __table_args__ = (
        UniqueConstraint("organization_id", "phone_number", name="uq_callback_suppressions_org_phone"),
    )

