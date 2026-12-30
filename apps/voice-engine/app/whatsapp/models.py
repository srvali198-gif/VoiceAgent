"""Data models and enums for Voice Engine WhatsApp integration."""
from enum import Enum
from typing import Optional, Dict, Any
import time
from pydantic import BaseModel, Field


class WhatsAppTopic(str, Enum):
    """V1 taxonomy of topics eligible for WhatsApp delivery/follow-up."""
    FEES = "fees"
    COURSES = "courses"
    ELIGIBILITY = "eligibility"
    ADMISSION_DATES = "admission_dates"
    APPLICATION_PROCESS = "application_process"
    HOSTEL = "hostel"
    SCHOLARSHIP = "scholarship"
    PLACEMENT = "placement"
    DOCUMENTS_REQUIRED = "documents_required"
    CONTACT_COUNSELLOR = "contact_counsellor"


class ConsentState(str, Enum):
    """WhatsApp consent state tracking per topic and session."""
    NOT_OFFERED = "NOT_OFFERED"
    AWAITING_CONSENT = "AWAITING_CONSENT"
    EXPLICITLY_ACCEPTED = "EXPLICITLY_ACCEPTED"
    EXPLICITLY_DECLINED = "EXPLICITLY_DECLINED"
    AMBIGUOUS = "AMBIGUOUS"
    REQUEST_SUBMITTED = "REQUEST_SUBMITTED"
    REQUEST_FAILED = "REQUEST_FAILED"


class WhatsAppIntentType(str, Enum):
    """Backend intent classification."""
    EXPLICIT_REQUEST = "EXPLICIT_REQUEST"
    POST_CALL_POLICY_ELIGIBLE = "POST_CALL_POLICY_ELIGIBLE"


# Canonical topic aliases mapping to WhatsAppTopic enum
TOPIC_ALIASES: Dict[str, WhatsAppTopic] = {
    # fees
    "fees": WhatsAppTopic.FEES,
    "fee": WhatsAppTopic.FEES,
    "tuition": WhatsAppTopic.FEES,
    "cost": WhatsAppTopic.FEES,
    "pricing": WhatsAppTopic.FEES,
    "charges": WhatsAppTopic.FEES,
    "annual_fee": WhatsAppTopic.FEES,
    "admission_fee": WhatsAppTopic.FEES,
    "hostel_fee": WhatsAppTopic.FEES,
    "fee_structure": WhatsAppTopic.FEES,
    # courses
    "courses": WhatsAppTopic.COURSES,
    "course": WhatsAppTopic.COURSES,
    "programs": WhatsAppTopic.COURSES,
    "program": WhatsAppTopic.COURSES,
    "branches": WhatsAppTopic.COURSES,
    "branch": WhatsAppTopic.COURSES,
    "degrees": WhatsAppTopic.COURSES,
    "degree": WhatsAppTopic.COURSES,
    "streams": WhatsAppTopic.COURSES,
    "stream": WhatsAppTopic.COURSES,
    # eligibility
    "eligibility": WhatsAppTopic.ELIGIBILITY,
    "eligible": WhatsAppTopic.ELIGIBILITY,
    "criteria": WhatsAppTopic.ELIGIBILITY,
    "qualification": WhatsAppTopic.ELIGIBILITY,
    "cutoff": WhatsAppTopic.ELIGIBILITY,
    "cut_off": WhatsAppTopic.ELIGIBILITY,
    "cutoffs": WhatsAppTopic.ELIGIBILITY,
    "minimum_marks": WhatsAppTopic.ELIGIBILITY,
    # admission_dates
    "admission_dates": WhatsAppTopic.ADMISSION_DATES,
    "admission_date": WhatsAppTopic.ADMISSION_DATES,
    "dates": WhatsAppTopic.ADMISSION_DATES,
    "date": WhatsAppTopic.ADMISSION_DATES,
    "deadline": WhatsAppTopic.ADMISSION_DATES,
    "deadlines": WhatsAppTopic.ADMISSION_DATES,
    "last_date": WhatsAppTopic.ADMISSION_DATES,
    "start_date": WhatsAppTopic.ADMISSION_DATES,
    "schedule": WhatsAppTopic.ADMISSION_DATES,
    "important_dates": WhatsAppTopic.ADMISSION_DATES,
    # application_process
    "application_process": WhatsAppTopic.APPLICATION_PROCESS,
    "how_to_apply": WhatsAppTopic.APPLICATION_PROCESS,
    "apply": WhatsAppTopic.APPLICATION_PROCESS,
    "application": WhatsAppTopic.APPLICATION_PROCESS,
    "registration": WhatsAppTopic.APPLICATION_PROCESS,
    "admission_process": WhatsAppTopic.APPLICATION_PROCESS,
    "registration_process": WhatsAppTopic.APPLICATION_PROCESS,
    "apply_online": WhatsAppTopic.APPLICATION_PROCESS,
    # hostel
    "hostel": WhatsAppTopic.HOSTEL,
    "hostels": WhatsAppTopic.HOSTEL,
    "accommodation": WhatsAppTopic.HOSTEL,
    "room": WhatsAppTopic.HOSTEL,
    "rooms": WhatsAppTopic.HOSTEL,
    "boarding": WhatsAppTopic.HOSTEL,
    "mess": WhatsAppTopic.HOSTEL,
    # scholarship
    "scholarship": WhatsAppTopic.SCHOLARSHIP,
    "scholarships": WhatsAppTopic.SCHOLARSHIP,
    "financial_aid": WhatsAppTopic.SCHOLARSHIP,
    "fee_concession": WhatsAppTopic.SCHOLARSHIP,
    "concession": WhatsAppTopic.SCHOLARSHIP,
    # placement
    "placement": WhatsAppTopic.PLACEMENT,
    "placements": WhatsAppTopic.PLACEMENT,
    "packages": WhatsAppTopic.PLACEMENT,
    "package": WhatsAppTopic.PLACEMENT,
    "highest_package": WhatsAppTopic.PLACEMENT,
    "average_package": WhatsAppTopic.PLACEMENT,
    "campus_drive": WhatsAppTopic.PLACEMENT,
    "recruitment": WhatsAppTopic.PLACEMENT,
    "companies": WhatsAppTopic.PLACEMENT,
    # documents_required
    "documents_required": WhatsAppTopic.DOCUMENTS_REQUIRED,
    "documents": WhatsAppTopic.DOCUMENTS_REQUIRED,
    "document": WhatsAppTopic.DOCUMENTS_REQUIRED,
    "certificates": WhatsAppTopic.DOCUMENTS_REQUIRED,
    "certificate": WhatsAppTopic.DOCUMENTS_REQUIRED,
    "docs": WhatsAppTopic.DOCUMENTS_REQUIRED,
    "docs_required": WhatsAppTopic.DOCUMENTS_REQUIRED,
    "required_documents": WhatsAppTopic.DOCUMENTS_REQUIRED,
    # contact_counsellor
    "contact_counsellor": WhatsAppTopic.CONTACT_COUNSELLOR,
    "contact_counselor": WhatsAppTopic.CONTACT_COUNSELLOR,
    "counsellor": WhatsAppTopic.CONTACT_COUNSELLOR,
    "counselor": WhatsAppTopic.CONTACT_COUNSELLOR,
    "speak_to_human": WhatsAppTopic.CONTACT_COUNSELLOR,
    "call_counsellor": WhatsAppTopic.CONTACT_COUNSELLOR,
    "contact_details": WhatsAppTopic.CONTACT_COUNSELLOR,
    "advisor": WhatsAppTopic.CONTACT_COUNSELLOR,
}

# Ambiguous terms that must NOT be silently mapped to a specific canonical topic
AMBIGUOUS_TOPIC_ALIASES = {
    "general", "info", "information", "details", "help", "support",
    "admissions", "other", "unknown", "query", "question"
}


def normalize_topic(topic_input: Any) -> Optional[WhatsAppTopic]:
    """
    Normalizes an input topic string or enum to the canonical WhatsAppTopic enum.
    Returns None if the topic is ambiguous, unknown, or empty (does not guess).
    """
    if isinstance(topic_input, WhatsAppTopic):
        return topic_input
    if not topic_input or not isinstance(topic_input, str):
        return None
    cleaned = topic_input.strip().lower().replace("-", "_").replace(" ", "_")
    if cleaned in AMBIGUOUS_TOPIC_ALIASES:
        return None
    return TOPIC_ALIASES.get(cleaned)


def normalize_intent_type(intent_input: Any) -> Optional[WhatsAppIntentType]:
    """
    Normalizes an input intent_type to the canonical WhatsAppIntentType enum.
    """
    if isinstance(intent_input, WhatsAppIntentType):
        return intent_input
    if not intent_input or not isinstance(intent_input, str):
        return None
    cleaned = intent_input.strip().upper().replace("-", "_").replace(" ", "_")
    if cleaned in ("EXPLICIT_REQUEST", "EXPLICIT", "EXPLICIT_CONSENT"):
        return WhatsAppIntentType.EXPLICIT_REQUEST
    if cleaned in ("POST_CALL_POLICY_ELIGIBLE", "POST_CALL", "POST_CALL_CANDIDATE", "POLICY_ELIGIBLE"):
        return WhatsAppIntentType.POST_CALL_POLICY_ELIGIBLE
    return None


class TopicInterest(BaseModel):
    """Structured record of detected caller interest in a topic."""
    topic: WhatsAppTopic
    confidence: float = Field(ge=0.0, le=1.0)
    evidence: str
    detected_language: str = "en-IN"
    turn_id: Optional[str] = None
    is_direct_request: bool = False
    knowledge_item_id: Optional[str] = None
    timestamp_ms: float = Field(default_factory=lambda: time.time() * 1000)


class WhatsAppIntentRequest(BaseModel):
    """Request payload sent to Backend whatsapp-intents endpoint."""
    topic: str
    intent_type: str
    source: str = "voice_call"
    language: Optional[str] = None
    knowledge_item_id: Optional[str] = None
    content_reference: Optional[str] = None
    recipient_phone: Optional[str] = None
    idempotency_key: Optional[str] = None
    metadata: Optional[Dict[str, Any]] = None


class WhatsAppIntentResult(BaseModel):
    """Result of an intent submission to the Backend."""
    success: bool
    sent: bool = False  # True only when WhatsApp accepted the message
    status: str
    topic: str
    intent_type: str
    intent_id: Optional[str] = None
    message: Optional[str] = None
    status_code: Optional[int] = None
