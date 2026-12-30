"""Validated Pydantic Lead extraction schema and rule/LLM parser."""
import re
from typing import Optional, Dict, Any, List
from pydantic import BaseModel, Field
from app.conversation.caller_cues import cue
from app.core.logging import get_logger

logger = get_logger("intelligence.leads")


class LeadData(BaseModel):
    """Validated structured prospect lead information."""
    name: Optional[str] = None
    phone: Optional[str] = None
    course: Optional[str] = None
    qualification: Optional[str] = None
    interest_level: Optional[str] = Field(default=None, pattern="^(low|medium|high)$")
    follow_up_required: bool = False
    callback_requested: bool = False
    preferred_time: Optional[str] = None
    raw_notes: Optional[str] = None


class LeadExtractor:
    """Extracts and validates structured admission lead data from dialogue history."""

    PHONE_REGEX = re.compile(r"\b(?:(?:\+91|91|0)?[6-9]\d{9})\b")

    @classmethod
    def extract_from_messages(cls, messages: List[Dict[str, Any]]) -> LeadData:
        """Extract lead fields using heuristic pattern matching and text parsing."""
        caller = [str(m.get("content") or "") for m in messages
                  if m.get("role") in ("user", "caller", "customer")]
        full_text = " ".join(caller)
        
        # Phone extraction
        phone_match = cls.PHONE_REGEX.search(full_text)
        phone = phone_match.group(0) if phone_match else None

        # Course extraction
        course = None
        courses = ["btech cse", "cse", "btech ece", "ece", "mechanical", "mba", "bba", "mtech"]
        for c in courses:
            if c in full_text.lower():
                course = c.upper()
                break

        # Callback / Interest
        callback = any(w in full_text.lower() for w in ["call back", "callback", "call me", "reach me", "contact me"])
        signals = [cue(line)[0] for line in caller]
        if "stop" in signals:
            callback = False
            interest = "low"
        elif "next_step" in signals:
            interest = "high"
        elif "enquiry" in signals:
            interest = "medium"
        else:
            interest = None

        lead = LeadData(
            name=None,
            phone=phone,
            course=course,
            qualification=None,
            interest_level=interest,
            follow_up_required=callback,
            callback_requested=callback,
            raw_notes="Caller cues: " + ", ".join(dict.fromkeys(signals))
        )
        return lead
