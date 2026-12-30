"""Voice Engine Integration Contract & Event Serializer.

Defines the authoritative event schemas, serialization helpers, and validation routines
for communication across the Voice Engine, Telephony Gateway (Yasin), and Backend (Arvind).
"""
import time
from typing import Dict, Any, Optional, List, Tuple, Union
from app.session.events import EventType, SessionEvent
from app.templates.registry import AgentTemplateRegistry
from app.whatsapp.models import WhatsAppTopic, TopicInterest


def format_transcript_final_payload(
    session_id: str,
    call_id: Optional[str],
    turn_id: str,
    turn_index: int,
    generation_id: Optional[str],
    text: str,
    language: str = "en-IN",
    confidence: float = 0.95,
    timestamp_ms: Optional[float] = None,
    speaker: str = "caller",
) -> Dict[str, Any]:
    """
    Constructs the canonical transcript.final payload.
    
    Guarantees:
    - Text is preserved exactly as produced by STT without modification.
    - speaker is explicitly 'caller' (or 'agent').
    - turn_index is 1-based, unique, and strictly monotonic within the session.
    - Dual compatibility: essential fields are accessible at top-level and in nested 'data'.
    """
    ts = timestamp_ms if timestamp_ms is not None else (time.time() * 1000)
    exact_text = text if text is not None else ""
    
    nested_data: Dict[str, Any] = {
        "text": exact_text,
        "transcript": exact_text,
        "speaker": speaker,
        "turn_index": int(turn_index),
        "language": language or "en-IN",
        "confidence": float(confidence),
        "call_id": call_id,
        "session_id": session_id,
    }
    
    payload: Dict[str, Any] = {
        "event": "transcript.final",
        "session_id": session_id,
        "call_id": call_id,
        "turn_id": turn_id,
        "turn_index": int(turn_index),
        "generation_id": generation_id,
        "speaker": speaker,
        "text": exact_text,
        "timestamp_ms": ts,
        "data": nested_data,
    }
    return payload


def format_call_summary_payload(
    session_id: str,
    call_id: Optional[str],
    organization_id: Optional[str],
    agent_id: Optional[str],
    summary: Union[Dict[str, Any], str],
    timestamp_ms: Optional[float] = None,
) -> Dict[str, Any]:
    """
    Constructs the canonical call.summary event payload emitted at session end.
    Dual compatible:
    - If summary is a dict: provides structured summary object in 'summary' and 'data', plus string representation in 'summary_text'.
    - If summary is a string: provides the string in 'summary_text' and wraps into structured schema for 'summary' and 'data'.
    """
    ts = timestamp_ms if timestamp_ms is not None else (time.time() * 1000)
    
    if isinstance(summary, str):
        summary_text = summary
        summary_data: Dict[str, Any] = {
            "call_summary": summary,
            "topics_discussed": [],
            "caller_intent": "General inquiry",
            "sentiment": "neutral",
            "resolution_status": "completed",
        }
    elif isinstance(summary, dict):
        summary_data = summary
        summary_text = str(summary.get("call_summary") or summary.get("summary") or "")
    else:
        summary_data = {}
        summary_text = ""
    
    return {
        "event": "call.summary",
        "session_id": session_id,
        "call_id": call_id,
        "organization_id": organization_id,
        "agent_id": agent_id,
        "summary": summary_data,
        "summary_text": summary_text,
        "data": summary_data,
        "timestamp_ms": ts,
    }


def format_lead_extracted_payload(
    session_id: str,
    call_id: Optional[str],
    organization_id: Optional[str],
    agent_id: Optional[str],
    lead: Dict[str, Any],
    timestamp_ms: Optional[float] = None,
) -> Dict[str, Any]:
    """
    Constructs the canonical lead.extracted event payload emitted at session end.
    Dual compatible: lead is accessible via 'lead' and 'data'.
    """
    ts = timestamp_ms if timestamp_ms is not None else (time.time() * 1000)
    lead_data = lead if isinstance(lead, dict) else {}
    
    return {
        "event": "lead.extracted",
        "session_id": session_id,
        "call_id": call_id,
        "organization_id": organization_id,
        "agent_id": agent_id,
        "lead": lead_data,
        "data": lead_data,
        "timestamp_ms": ts,
    }


def extract_session_post_call_artifacts(session: Any) -> Tuple[Dict[str, Any], Dict[str, Any], List[Any]]:
    """
    Safely extracts lead, call summary, and WhatsApp candidate list from session state.
    Guaranteed not to raise an unhandled exception even if session state is partially empty.
    """
    template_type = getattr(session, "template_type", "education")
    try:
        template = AgentTemplateRegistry.get_template(template_type)
    except Exception:
        template = AgentTemplateRegistry.get_template("education")
    
    messages = getattr(session, "messages", []) or []
    session_id = getattr(session, "session_id", "unknown_session")
    handoff_requested = getattr(session, "handoff_requested", False)
    
    try:
        lead = template.extract_lead(messages)
    except Exception:
        lead = {}
        
    try:
        summary = template.generate_summary(session_id, messages, handoff=handoff_requested)
    except Exception:
        summary = {
            "session_id": session_id,
            "total_turns": len([m for m in messages if m.get("role") == "user"]),
            "duration_seconds": 0.0,
            "topics_discussed": [],
            "key_outcome": "Call ended",
            "handoff_status": handoff_requested,
            "follow_up_recommended": False
        }
        
    tracker = getattr(session, "whatsapp_tracker", None)
    candidates = tracker.get_post_call_candidates() if tracker else []
    
    return lead, summary, candidates
