"""Configuration settings for Callwise Voice Engine."""
from pathlib import Path
from typing import Optional, ClassVar
from pydantic_settings import BaseSettings, SettingsConfigDict
from pydantic import Field
from dotenv import load_dotenv

CALLWISE_DOMAIN = "callwise.in"

KNOWN_SARVAM_PLACEHOLDERS: set = {
    "<YOUR_SARVAM_API_KEY>",
    "your_sarvam_api_key_here",
    "placeholder",
    "sk_placeholder_key_here",
    ""
}


# Local runs: every backend service shares apps/backend/.env. The file is absent in
# containers and on servers, where the previous behaviour applies.
_SHARED_ENV = next((p / "backend" / ".env" for p in Path(__file__).resolve().parents if p.name == "apps"), None)
if _SHARED_ENV is not None and _SHARED_ENV.is_file():
    # Also export it, for settings read with os.getenv. Terminal variables still win.
    load_dotenv(_SHARED_ENV, override=False, interpolate=False, encoding="utf-8-sig")
else:
    _SHARED_ENV = None


class Settings(BaseSettings):
    """Voice Engine runtime configuration."""
    model_config = SettingsConfigDict(
        env_file=_SHARED_ENV or Path(__file__).resolve().parents[2] / ".env",
        env_file_encoding="utf-8",
        extra="ignore"
    )

    # General
    app_env: str = Field(default="development", alias="APP_ENV")
    debug: bool = Field(default=True, alias="DEBUG")
    log_level: str = Field(default="INFO", alias="LOG_LEVEL")

    # Server
    host: str = Field(default="0.0.0.0", alias="HOST")
    port: int = Field(default=8000, alias="PORT")

    # API Keys (names only in env template, loaded safely here)
    sarvam_api_key: Optional[str] = Field(default=None, alias="SARVAM_API_KEY")
    elevenlabs_api_key: Optional[str] = Field(default=None, alias="ELEVENLABS_API_KEY")

    # Provider Stack Selection
    vad_provider: str = Field(default="silero", alias="VAD_PROVIDER")
    stt_provider: str = Field(default="sarvam", alias="STT_PROVIDER")
    llm_provider: str = Field(default="sarvam", alias="LLM_PROVIDER")
    tts_provider: str = Field(default="sarvam", alias="TTS_PROVIDER")

    # Self-hosted model endpoints (STT_PROVIDER=faster_whisper, TTS_PROVIDER=selfhosted, LLM_PROVIDER=vllm)
    stt_endpoint: str = Field(default="http://127.0.0.1:8100", alias="STT_ENDPOINT")
    tts_endpoint: str = Field(default="http://127.0.0.1:8100", alias="TTS_ENDPOINT")
    llm_base_url: str = Field(default="http://127.0.0.1:8200/v1", alias="LLM_BASE_URL")

    # Persona & Voice specifications
    agent_name: str = Field(default="Callwise", alias="AGENT_NAME")
    tts_voice_mode: str = Field(default="standard", alias="TTS_VOICE_MODE")
    voice_id: Optional[str] = Field(default=None, alias="VOICE_ID")
    llm_model: str = Field(default="sarvam-105b-conversations", alias="LLM_MODEL")
    stt_model: str = Field(default="saaras:v3", alias="STT_MODEL")
    tts_model: str = Field(default="bulbul:v3", alias="TTS_MODEL")
    tts_speaker: str = Field(default="ishita", alias="TTS_SPEAKER")
    tts_telugu_speaker: str = Field(default="neha", alias="TTS_TELUGU_SPEAKER")
    tts_transport: str = Field(default="websocket", alias="TTS_TRANSPORT")
    # Model used over REST when the primary TTS model fails (e.g. Sarvam 503 'model is currently unavailable').
    tts_fallback_model: str = Field(default="bulbul:v3", alias="TTS_FALLBACK_MODEL")
    tts_pace: float = Field(default=1.0, alias="TTS_PACE")
    tts_telugu_pace: float = Field(default=1.10, alias="TTS_TELUGU_PACE")
    tts_telugu_output_gain: float = Field(default=1.10, alias="TTS_TELUGU_OUTPUT_GAIN")

    KNOWN_SARVAM_PLACEHOLDERS: ClassVar[set] = KNOWN_SARVAM_PLACEHOLDERS

    @property
    def is_standard_voice_mode(self) -> bool:
        return (self.tts_voice_mode or "standard").lower() == "standard"

    def get_speaker_for_language(self, language_code: Optional[str] = None) -> str:
        """Resolve standard natural female speaker based on model version and language."""
        is_telugu = bool(language_code and (language_code.startswith("te") or language_code in ("te-IN", "telugu")))
        is_v4 = bool(self.tts_model and self.tts_model.lower().startswith("bulbul:v4"))

        if is_telugu:
            if is_v4:
                if self.tts_telugu_speaker and ("_te_" in self.tts_telugu_speaker.lower() or "pooja" in self.tts_telugu_speaker.lower() or "kavitha" in self.tts_telugu_speaker.lower()):
                    return self.tts_telugu_speaker.lower()
                return "kavitha_te_conversation"
            # v3 model
            if self.tts_telugu_speaker and not ("_te_" in self.tts_telugu_speaker.lower()):
                return self.tts_telugu_speaker.lower()
            return "neha"

        # Non-Telugu (English / fallback)
        if is_v4:
            if self.tts_speaker and ("_en_" in self.tts_speaker.lower() or "simran" in self.tts_speaker.lower()):
                return self.tts_speaker.lower()
            return "simran_en_customer"
        if self.tts_speaker and not ("_en_" in self.tts_speaker.lower()):
            return self.tts_speaker.lower()
        return "ishita"

    def get_pace_for_language(self, language_code: Optional[str] = None) -> float:
        """Resolve speaking pace based on language. Telugu defaults to 1.10 for receptionist cadence; English stays 1.0."""
        is_telugu = bool(language_code and (language_code.startswith("te") or language_code in ("te-IN", "telugu")))
        if is_telugu:
            return float(self.tts_telugu_pace if self.tts_telugu_pace is not None else 1.10)
        return float(self.tts_pace if self.tts_pace is not None else 1.0)

    def get_output_gain_for_language(self, language_code: Optional[str] = None) -> float:
        """Resolve PCM output gain multiplier based on language. Telugu defaults to 1.10 for safe telephone headroom; English stays 1.0."""
        is_telugu = bool(language_code and (language_code.startswith("te") or language_code in ("te-IN", "telugu")))
        if is_telugu:
            return float(self.tts_telugu_output_gain if self.tts_telugu_output_gain is not None else 1.10)
        return 1.0

    @property
    def has_valid_sarvam_key(self) -> bool:
        key = self.sarvam_api_key
        if not key or not isinstance(key, str):
            return False
        clean = key.strip()
        if clean in self.KNOWN_SARVAM_PLACEHOLDERS or clean.startswith("<") or len(clean) < 10:
            return False
        return True

    # Audio Parameters
    sample_rate: int = Field(default=16000, alias="SAMPLE_RATE")
    channels: int = Field(default=1, alias="CHANNELS")
    frame_duration_ms: int = Field(default=20, alias="FRAME_DURATION_MS")

    # Voice Ambience / Background Room Tone Settings
    voice_ambience_enabled: bool = Field(default=False, alias="VOICE_AMBIENCE_ENABLED")
    voice_ambience_type: str = Field(default="natural_office", alias="VOICE_AMBIENCE_TYPE")
    voice_ambience_level_db: float = Field(default=-36.0, alias="VOICE_AMBIENCE_LEVEL_DB")
    voice_ambience_dir: Optional[str] = Field(default=None, alias="VOICE_AMBIENCE_DIR")
    voice_ambience_stall_timeout_sec: float = Field(default=5.0, alias="VOICE_AMBIENCE_STALL_TIMEOUT_SEC")

    # VAD Parameters
    vad_threshold: float = Field(default=0.50, alias="VAD_THRESHOLD")
    vad_barge_in_threshold: float = Field(default=0.45, alias="VAD_BARGE_IN_THRESHOLD")
    min_silence_duration_ms: int = Field(default=350, alias="MIN_SILENCE_DURATION_MS")
    min_speech_duration_ms: int = Field(default=60, alias="MIN_SPEECH_DURATION_MS")

    # Conversation Response Profile
    response_style: str = Field(default="concise", alias="RESPONSE_STYLE")
    max_sentences: int = Field(default=2, alias="MAX_SENTENCES")
    max_chars_soft: int = Field(default=180, alias="MAX_CHARS_SOFT")

    # TTS Chunking & Prefetching Parameters
    tts_min_chars: int = Field(default=35, alias="TTS_MIN_CHARS")
    tts_max_chars: int = Field(default=180, alias="TTS_MAX_CHARS")

    # Hard TTS Cost & Safety Guardrails
    max_tts_chars_per_turn: int = Field(default=800, alias="MAX_TTS_CHARS_PER_TURN")
    max_tts_requests_per_call: int = Field(default=30, alias="MAX_TTS_REQUESTS_PER_CALL")
    max_tts_chars_per_call: int = Field(default=5000, alias="MAX_TTS_CHARS_PER_CALL")
    enable_startup_tts_precache: bool = Field(default=False, alias="ENABLE_STARTUP_TTS_PRECACHE")

    # Controlled Latency Experiment Parameters (Baseline: 350ms/60chars, Experiment: 300ms/45chars)
    voice_latency_experiment: bool = Field(default=False, alias="VOICE_LATENCY_EXPERIMENT")
    tts_first_chunk_min_chars: int = Field(default=60, alias="TTS_FIRST_CHUNK_MIN_CHARS")
    experimental_silence_ms: int = Field(default=300, alias="EXPERIMENTAL_SILENCE_MS")
    experimental_first_chunk_min_chars: int = Field(default=45, alias="EXPERIMENTAL_FIRST_CHUNK_MIN_CHARS")

    # Turn Detection & Structured Input Parameters
    normal_silence_ms: int = Field(default=350, alias="NORMAL_SILENCE_MS")
    short_utterance_silence_ms: int = Field(default=350, alias="SHORT_UTTERANCE_SILENCE_MS")
    language_selection_silence_ms: int = Field(default=350, alias="LANGUAGE_SELECTION_SILENCE_MS")
    structured_input_silence_ms: int = Field(default=1200, alias="STRUCTURED_INPUT_SILENCE_MS")

    @property
    def effective_conversational_silence_ms(self) -> int:
        """Return experimental silence threshold if experiment flag is active, else baseline normal silence."""
        if self.voice_latency_experiment:
            return self.experimental_silence_ms
        return self.normal_silence_ms

    @property
    def effective_first_chunk_min_chars(self) -> int:
        """Return experimental first-chunk character threshold if experiment flag is active, else baseline threshold."""
        if self.voice_latency_experiment:
            return self.experimental_first_chunk_min_chars
        return self.tts_first_chunk_min_chars
    barge_in_confirmation_ms: int = Field(default=180, alias="BARGE_IN_CONFIRMATION_MS")
    barge_in_min_confidence: float = Field(default=0.70, alias="BARGE_IN_MIN_CONFIDENCE")
    barge_in_min_rms: float = Field(default=0.025, alias="BARGE_IN_MIN_RMS")
    vocal_energy_ratio_threshold: float = Field(default=0.50, alias="VOCAL_ENERGY_RATIO_THRESHOLD")
    barge_in_acknowledgment_enabled: bool = Field(default=False, alias="BARGE_IN_ACKNOWLEDGMENT_ENABLED")
    phone_number_min_digits: int = Field(default=10, alias="PHONE_NUMBER_MIN_DIGITS")
    phone_number_max_digits: int = Field(default=15, alias="PHONE_NUMBER_MAX_DIGITS")
    supported_languages: list = Field(default_factory=lambda: ["en-IN", "hi-IN", "te-IN"], alias="SUPPORTED_LANGUAGES")

    # RAG Settings
    rag_endpoint: str = Field(default="http://127.0.0.1:8001/api/v1/internal/knowledge/retrieve", alias="RAG_ENDPOINT")
    rag_use_mock: bool = Field(default=True, alias="RAG_USE_MOCK")
    rag_internal_service_key: Optional[str] = Field(default=None, alias="INTERNAL_SERVICE_KEY")
    rag_timeout_seconds: float = Field(default=0.800, alias="RAG_TIMEOUT_SECONDS")

    # WhatsApp Integration Settings
    whatsapp_enabled: bool = Field(default=True, alias="WHATSAPP_ENABLED")
    whatsapp_endpoint_template: str = Field(
        default="http://127.0.0.1:8001/api/v1/organizations/{organization_id}/calls/{call_id}/whatsapp-intents",
        alias="WHATSAPP_INTENT_ENDPOINT"
    )
    whatsapp_timeout_seconds: float = Field(default=8.0, alias="WHATSAPP_TIMEOUT_SECONDS")
    whatsapp_max_retries: int = Field(default=1, alias="WHATSAPP_MAX_RETRIES")

    tts_routing_table: Optional[str] = Field(default=None, alias="TTS_ROUTING_TABLE")
    tts_route_first_audio_timeout_ms: int = Field(default=2500, alias="TTS_ROUTE_FIRST_AUDIO_TIMEOUT_MS")
    elevenlabs_model: str = Field(default="eleven_flash_v2_5", alias="ELEVENLABS_MODEL")
    elevenlabs_voice_en: Optional[str] = Field(default=None, alias="ELEVENLABS_VOICE_EN")
    elevenlabs_voice_hi: Optional[str] = Field(default=None, alias="ELEVENLABS_VOICE_HI")
    elevenlabs_voice_te: Optional[str] = Field(default=None, alias="ELEVENLABS_VOICE_TE")
    supabase_url: Optional[str] = Field(default=None, alias="SUPABASE_URL")
    supabase_secret_key: Optional[str] = Field(default=None, alias="SUPABASE_SECRET_KEY", repr=False)
    compliance_grievance_contact: Optional[str] = Field(default=None, alias="COMPLIANCE_GRIEVANCE_CONTACT")

    @property
    def is_production(self) -> bool:
        return self.app_env.strip().lower() in {"production", "prod"}

    @property
    def configured_service_key(self) -> Optional[str]:
        key = (self.rag_internal_service_key or "").strip()
        if key.startswith("<") or key in {"your_internal_service_key_here", "placeholder_internal_service_key"}:
            return None
        return key or None

    @property
    def effective_internal_service_key(self) -> Optional[str]:
        """Return configured internal service key for backend communication."""
        return self.rag_internal_service_key


_settings_instance: Optional[Settings] = None


def get_settings() -> Settings:
    """Retrieve or initialize the global settings instance."""
    global _settings_instance
    if _settings_instance is None:
        _settings_instance = Settings()
    return _settings_instance
