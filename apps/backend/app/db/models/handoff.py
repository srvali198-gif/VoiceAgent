"""
Callwise — Human Counselor Handoff Database Models
Direct Counselor & Counselor Group Data Structures
"""

from datetime import datetime
from typing import Optional, List, Dict, Any
from uuid import UUID, uuid4
from sqlalchemy.orm import Mapped, mapped_column, relationship
from sqlalchemy import Text, Boolean, Integer, DateTime, ForeignKey, UniqueConstraint, func
from sqlalchemy.dialects.postgresql import UUID as PG_UUID, JSONB
from app.db.base import Base


class HandoffCounselor(Base):
    __tablename__ = "handoff_counselors"

    id: Mapped[UUID] = mapped_column(PG_UUID(as_uuid=True), primary_key=True, default=uuid4)
    organization_id: Mapped[UUID] = mapped_column(PG_UUID(as_uuid=True), ForeignKey("organizations.id", ondelete="CASCADE"), nullable=False)
    name: Mapped[str] = mapped_column(Text, nullable=False)
    phone_number: Mapped[str] = mapped_column(Text, nullable=False)
    department: Mapped[Optional[str]] = mapped_column(Text, default="Admissions", nullable=True)
    verification_status: Mapped[str] = mapped_column(Text, default="verified", nullable=False)  # 'pending', 'verified', 'rejected'
    active: Mapped[bool] = mapped_column(Boolean, default=True, nullable=False)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now(), nullable=False)
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now(), onupdate=func.now(), nullable=False)

    # Relationships
    group_memberships = relationship("HandoffGroupMember", back_populates="counselor", cascade="all, delete-orphan")


class HandoffCounselorGroup(Base):
    __tablename__ = "handoff_counselor_groups"

    id: Mapped[UUID] = mapped_column(PG_UUID(as_uuid=True), primary_key=True, default=uuid4)
    organization_id: Mapped[UUID] = mapped_column(PG_UUID(as_uuid=True), ForeignKey("organizations.id", ondelete="CASCADE"), nullable=False)
    name: Mapped[str] = mapped_column(Text, nullable=False)
    department: Mapped[Optional[str]] = mapped_column(Text, default="Admissions", nullable=True)
    active: Mapped[bool] = mapped_column(Boolean, default=True, nullable=False)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now(), nullable=False)
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now(), onupdate=func.now(), nullable=False)

    # Relationships
    members = relationship("HandoffGroupMember", back_populates="group", cascade="all, delete-orphan", order_by="HandoffGroupMember.priority_order")


class HandoffGroupMember(Base):
    __tablename__ = "handoff_group_members"

    id: Mapped[UUID] = mapped_column(PG_UUID(as_uuid=True), primary_key=True, default=uuid4)
    organization_id: Mapped[UUID] = mapped_column(PG_UUID(as_uuid=True), ForeignKey("organizations.id", ondelete="CASCADE"), nullable=False)
    group_id: Mapped[UUID] = mapped_column(PG_UUID(as_uuid=True), ForeignKey("handoff_counselor_groups.id", ondelete="CASCADE"), nullable=False)
    counselor_id: Mapped[UUID] = mapped_column(PG_UUID(as_uuid=True), ForeignKey("handoff_counselors.id", ondelete="CASCADE"), nullable=False)
    priority_order: Mapped[int] = mapped_column(Integer, nullable=False)
    active: Mapped[bool] = mapped_column(Boolean, default=True, nullable=False)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now(), nullable=False)

    __table_args__ = (
        UniqueConstraint("group_id", "counselor_id", name="uq_group_counselor"),
        UniqueConstraint("group_id", "priority_order", name="uq_group_priority"),
    )

    # Relationships
    group = relationship("HandoffCounselorGroup", back_populates="members")
    counselor = relationship("HandoffCounselor", back_populates="group_memberships")


class OrganizationHandoffConfig(Base):
    __tablename__ = "organization_handoff_configs"

    id: Mapped[UUID] = mapped_column(PG_UUID(as_uuid=True), primary_key=True, default=uuid4)
    organization_id: Mapped[UUID] = mapped_column(PG_UUID(as_uuid=True), ForeignKey("organizations.id", ondelete="CASCADE"), nullable=False)
    active_method: Mapped[str] = mapped_column(Text, default="direct_counselor", nullable=False)  # 'direct_counselor', 'counselor_group'
    enabled: Mapped[bool] = mapped_column(Boolean, default=False, nullable=False)
    direct_counselor_id: Mapped[Optional[UUID]] = mapped_column(PG_UUID(as_uuid=True), ForeignKey("handoff_counselors.id", ondelete="SET NULL"), nullable=True)
    counselor_group_id: Mapped[Optional[UUID]] = mapped_column(PG_UUID(as_uuid=True), ForeignKey("handoff_counselor_groups.id", ondelete="SET NULL"), nullable=True)
    fallback_action: Mapped[str] = mapped_column(Text, default="ai_announcement", nullable=False)
    fallback_message: Mapped[str] = mapped_column(
        Text,
        default="All our admission counselors are currently assisting other callers. Please leave your details or we will arrange a callback.",
        nullable=False,
    )
    ring_timeout_seconds: Mapped[int] = mapped_column(Integer, default=25, nullable=False)
    publication_status: Mapped[str] = mapped_column(Text, default="draft", nullable=False)  # 'draft', 'validated', 'published', 'awaiting_provisioning'
    config_version: Mapped[int] = mapped_column(Integer, default=1, nullable=False)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now(), nullable=False)
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now(), onupdate=func.now(), nullable=False)

    __table_args__ = (
        UniqueConstraint("organization_id", name="uq_org_handoff_config"),
    )

    # Relationships
    direct_counselor = relationship("HandoffCounselor", foreign_keys=[direct_counselor_id])
    counselor_group = relationship("HandoffCounselorGroup", foreign_keys=[counselor_group_id])


class CallHandoffAttempt(Base):
    __tablename__ = "call_handoff_attempts"

    id: Mapped[UUID] = mapped_column(PG_UUID(as_uuid=True), primary_key=True, default=uuid4)
    handoff_id: Mapped[UUID] = mapped_column(PG_UUID(as_uuid=True), ForeignKey("call_handoffs.id", ondelete="CASCADE"), nullable=False)
    organization_id: Mapped[UUID] = mapped_column(PG_UUID(as_uuid=True), ForeignKey("organizations.id", ondelete="CASCADE"), nullable=False)
    counselor_id: Mapped[Optional[UUID]] = mapped_column(PG_UUID(as_uuid=True), ForeignKey("handoff_counselors.id", ondelete="SET NULL"), nullable=True)
    counselor_name: Mapped[Optional[str]] = mapped_column(Text, nullable=True)
    destination_phone_number: Mapped[str] = mapped_column(Text, nullable=False)
    priority: Mapped[int] = mapped_column(Integer, default=1, nullable=False)
    status: Mapped[str] = mapped_column(Text, default="initiated", nullable=False)  # 'initiated', 'ringing', 'answered', 'busy', 'no_answer', 'failed', 'canceled', 'completed'
    provider_attempt_sid: Mapped[Optional[str]] = mapped_column(Text, nullable=True)
    started_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now(), nullable=False)
    ended_at: Mapped[Optional[datetime]] = mapped_column(DateTime(timezone=True), nullable=True)
    duration_seconds: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    failure_reason: Mapped[Optional[str]] = mapped_column(Text, nullable=True)
    metadata_: Mapped[Dict[str, Any]] = mapped_column("metadata", JSONB, default=dict, nullable=False)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now(), nullable=False)
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now(), onupdate=func.now(), nullable=False)

    __table_args__ = (
        UniqueConstraint("handoff_id", "priority", name="uq_handoff_attempt_priority"),
    )

    # Relationships
    counselor = relationship("HandoffCounselor", foreign_keys=[counselor_id])

