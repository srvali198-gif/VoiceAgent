"""Per-call compliance state and the append-only audit trail (Supabase `compliance_events`).

The voice engine only ever appends events. Database triggers (migration 00018) turn
them into the per-call consent row (`call_consents`), the do-not-contact list
(`suppression_records`) and erasure requests (`data_erasure_requests`), using the
caller number already stored on the `calls` row. The voice engine never sees or
stores the caller's number for this.

Writes run in the background and never delay the call. Each event has a deterministic
id, so a retried write cannot create a duplicate. Event details never contain what
the caller said; only kinds, versions and counts.
"""
import asyncio
import time
import uuid
from dataclasses import dataclass, field
from datetime import datetime, timezone
from typing import Any, Dict, Optional, Set

from app.core.logging import get_logger

logger = get_logger("compliance.recorder")

_EVENT_NAMESPACE = uuid.UUID("2f8b7c1e-4d0a-4c55-9e3b-71a2c6d9f004")

# Must match the CHECK constraint on compliance_events.event_type (migration 00018).
EVENT_TYPES = frozenset({
    "ai_disclosure_given",
    "notice_given",
    "notice_interrupted",
    "notice_restated",
    "recording_declined",
    "data_consent_given",
    "data_consent_declined",
    "opt_out_requested",
    "erasure_requested",
    "sensitive_data_redacted",
    "lead_save_blocked",
})

_pending: Set[asyncio.Task] = set()


@dataclass
class CallCompliance:
    notice_version: Optional[str] = None
    notice_language: Optional[str] = None
    greeting_text: Optional[str] = None
    disclosure_given_at: Optional[float] = None
    notice_given_at: Optional[float] = None
    notice_method: Optional[str] = None  # "greeting" | "restated"
    notice_interrupted: bool = False
    notice_started_ms: float = 0.0
    notice_pending_until_ms: Optional[float] = None
    recording_declined_at: Optional[float] = None
    data_consent: Optional[bool] = None
    opted_out_at: Optional[float] = None
    opt_out_kind: Optional[str] = None
    erasure_requested: bool = False
    data_collection_blocked: bool = False
    redaction_count: int = 0
    event_seq: int = 0

    @property
    def notice_given(self) -> bool:
        return self.notice_given_at is not None


def _uuid_or_none(value: Any) -> Optional[str]:
    try:
        return str(uuid.UUID(str(value)))
    except (TypeError, ValueError, AttributeError):
        return None


def compliance_of(session) -> CallCompliance:
    state = getattr(session, "compliance", None)
    if state is None:
        state = CallCompliance()
        try:
            session.compliance = state
        except Exception:
            pass
    return state


def build_event(session, event_type: str, details: Optional[Dict[str, Any]] = None) -> Dict[str, Any]:
    if event_type not in EVENT_TYPES:
        raise ValueError(f"unknown compliance event type {event_type}")
    state = compliance_of(session)
    state.event_seq += 1
    session_id = str(getattr(session, "session_id", "") or "")
    call_ref = str(getattr(session, "call_id", None) or session_id)
    org = getattr(session, "organization_id", None)
    agent = getattr(session, "agent_id", None)
    row_details: Dict[str, Any] = dict(details or {})
    if org and not _uuid_or_none(org):
        row_details["org_ref"] = str(org)[:64]
    return {
        "id": str(uuid.uuid5(_EVENT_NAMESPACE, f"{session_id}:{event_type}:{state.event_seq}")),
        "organization_id": _uuid_or_none(org),
        "agent_id": _uuid_or_none(agent),
        "call_ref": call_ref[:128],
        "session_id": session_id[:128],
        "event_type": event_type,
        "notice_version": state.notice_version,
        "language": state.notice_language or getattr(session, "preferred_language", None) or getattr(session, "language", None),
        "source": "voice_engine",
        "details": row_details,
        "occurred_at": datetime.now(timezone.utc).isoformat(),
    }


async def _write(row: Dict[str, Any]) -> None:
    from app.core import supabase_rest
    try:
        await supabase_rest.insert("compliance_events", row)
    except Exception as e:  # never break a call over an audit write; log type + status only
        logger.error(
            f"[COMPLIANCE] Could not store event {row['event_type']} for call_ref={row['call_ref']}: "
            f"{type(e).__name__}: {e}"
        )


def record(session, event_type: str, details: Optional[Dict[str, Any]] = None) -> Optional[Dict[str, Any]]:
    """Queue one audit event in the background. Returns the row (tests), or None if it could not be built."""
    try:
        row = build_event(session, event_type, details)
    except Exception as e:
        logger.error(f"[COMPLIANCE] Could not build event {event_type}: {e}")
        return None
    logger.info(f"[COMPLIANCE] event={event_type} call_ref={row['call_ref']} session_id={row['session_id']}")
    try:
        loop = asyncio.get_running_loop()
    except RuntimeError:
        return row
    task = loop.create_task(_write(row), name=f"compliance_{event_type}")
    _pending.add(task)
    task.add_done_callback(_pending.discard)
    return row


async def flush(timeout: float = 3.0) -> None:
    """Wait briefly for queued writes (call end / tests)."""
    if _pending:
        await asyncio.wait(list(_pending), timeout=timeout)


def now() -> float:
    return time.time()
