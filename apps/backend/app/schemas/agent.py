"""
Edu-Voice-Ai — Agent & AgentConfig Pydantic Schemas
"""

from datetime import datetime
from typing import Any, Dict, List, Optional
from uuid import UUID
from pydantic import Field
from app.schemas.common import BaseSchema


class AgentConfigBase(BaseSchema):
    primary_language: str = "en-IN"
    supported_languages: List[str] = ["en-IN", "hi-IN", "te-IN"]
    response_language_policy: str = "locked_with_explicit_switch"
    allowed_switch_languages: List[str] = ["en-IN", "hi-IN", "te-IN"]
    voice_id: str = "qwen3_indian_female_1"
    voice_speed: float = 1.00
    system_prompt: str = Field(..., min_length=10, description="Core counseling and personality instructions")
    welcome_message: Optional[str] = "Hello! Thank you for calling our admissions office. How may I assist you today?"
    allow_barge_in: bool = True
    vad_silence_threshold_ms: int = 400
    human_handoff_enabled: bool = True
    human_handoff_number: Optional[str] = None
    human_handoff_condition: str = "on_request_or_unknown"
    operating_hours: Dict[str, Any] = {"enabled": False, "timezone": "Asia/Kolkata", "start_time": "09:00", "end_time": "19:00", "working_days": [1, 2, 3, 4, 5, 6]}
    max_call_duration_seconds: int = 600
    custom_settings: Dict[str, Any] = {}


class AgentConfigResponse(AgentConfigBase):
    id: UUID
    agent_id: UUID
    organization_id: UUID
    created_at: datetime
    updated_at: datetime


class AgentConfigUpdate(BaseSchema):
    primary_language: Optional[str] = None
    supported_languages: Optional[List[str]] = None
    response_language_policy: Optional[str] = None
    allowed_switch_languages: Optional[List[str]] = None
    original_instruction: Optional[str] = None
    industry_template: Optional[str] = None
    voice_id: Optional[str] = None
    voice_speed: Optional[float] = None
    system_prompt: Optional[str] = None
    welcome_message: Optional[str] = None
    allow_barge_in: Optional[bool] = None
    vad_silence_threshold_ms: Optional[int] = None
    human_handoff_enabled: Optional[bool] = None
    human_handoff_number: Optional[str] = None
    human_handoff_condition: Optional[str] = None
    operating_hours: Optional[Dict[str, Any]] = None
    max_call_duration_seconds: Optional[int] = None
    custom_settings: Optional[Dict[str, Any]] = None


class AgentPromptGenerateRequest(BaseSchema):
    instruction: str = Field(..., min_length=3, description="Customer text or transcribed voice description of the agent requirements")
    industry: Optional[str] = Field(default="general", description="Industry preset, e.g. coaching, real_estate, hospital, dealership, general")
    primary_language: Optional[str] = Field(default="en-IN", description="Primary spoken language for telephone calls, e.g. te-IN, en-IN, hi-IN")
    allowed_switch_languages: Optional[List[str]] = Field(default=None, description="Permitted languages for explicit mid-call caller switching")
    business_name: Optional[str] = Field(default=None, description="Operating business / institution name")
    agent_name: Optional[str] = Field(default=None, description="Preferred persona / employee name")
    force_industry_template: Optional[bool] = Field(default=False, description="Whether to strictly force selected industry template even if description indicates a different domain")


class AgentPromptGenerateResponse(BaseSchema):
    system_prompt: str
    sections: Dict[str, str]
    recommended_voice_id: str
    primary_language: str
    allowed_switch_languages: List[str]
    original_instruction: str
    industry_template: str
    inferred_role: Optional[str] = None
    detected_industry: Optional[str] = None
    template_conflict_warning: Optional[str] = None
    clarification_questions: Optional[List[str]] = None
    agent_name: Optional[str] = None


class AgentInstructionTranscribeResponse(BaseSchema):
    transcription: str
    language_code: str = "en-IN"
    duration_seconds: float = 0.0
    detected_intent: Optional[str] = None


class AgentCreate(BaseSchema):
    name: str = Field(..., min_length=2, max_length=100, description="Agent name e.g. Maya - Admission Counselor")
    agent_type: str = Field(default="admission_ai", pattern="^(admission_ai|attendance_ai|fee_reminder_ai|general_enquiry_ai)$")
    description: Optional[str] = None
    is_active: bool = True
    status: Optional[str] = Field(default="published", description="Agent publication status: draft | published | archived")
    config: Optional[AgentConfigBase] = None


class AgentResponse(BaseSchema):
    id: UUID
    organization_id: UUID
    name: str
    agent_type: str
    description: Optional[str] = None
    is_active: bool
    status: str = Field(default="published", description="draft | published | archived")
    created_at: datetime
    updated_at: datetime
    config: Optional[AgentConfigResponse] = None


class AgentDetailResponse(AgentResponse):
    pass


class VoiceItemResponse(BaseSchema):
    supported_languages: List[str] = Field(default_factory=list)
    id: str
    name: str
    gender: str = "Female"  # "Female" | "Male" | "Neutral"
    language: str
    accent: str
    tone: str
    sample_text: str
    sample_audio: str = ""
    latency_ms: int = 120
    tag: Optional[str] = None
    recommended_for: str = "General Assistance"
    provider: str = "sarvam"
    model: str = "bulbul:v3"
    is_active: bool = False
    ready_for_telephony: bool = True
    supports_ambience: bool = True


class AgentVoiceUpdateRequest(BaseSchema):
    voice_id: str
    provider: str = "sarvam"
    model: str = "bulbul:v3"
    language: Optional[str] = None
    speaking_rate: Optional[float] = 1.00
    # Voice adjustments (bulbul:v3). None = keep the agent's current value.
    pitch: Optional[float] = None
    loudness: Optional[float] = None
    temperature: Optional[float] = None  # shown as "Expressiveness"
    ambient_profile: Optional[str] = "natural_office"
    ambient_enabled: Optional[bool] = True
    configuration_version: Optional[int] = 1
    # Name the agent says on calls. Empty = the picked voice's name.
    persona_name: Optional[str] = None


class VoicePreviewRequest(BaseSchema):
    voice_id: Optional[str] = None
    text: Optional[str] = None
    language_code: Optional[str] = None
    speed: Optional[float] = 1.0
    pitch: Optional[float] = None
    loudness: Optional[float] = None
    temperature: Optional[float] = None
    include_ambience: Optional[bool] = False
    ambient_profile: Optional[str] = "natural_office"


class VoicePreviewResponse(BaseSchema):
    audio_base64: str
    content_type: str = "audio/wav"
    duration_seconds: float = 0.0
    voice_id: str
    language_code: str
    text: str
    provider: str = "sarvam"
    model: str = "bulbul:v3"
    cached: bool = False
    with_ambience: bool = False

