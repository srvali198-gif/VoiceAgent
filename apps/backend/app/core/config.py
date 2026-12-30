"""
Edu-Voice-Ai — Backend Core Configuration
Loads and validates all typed environment variables via Pydantic BaseSettings.
"""


from pathlib import Path
import json
import os

from pydantic import AliasChoices, Field, field_validator, model_validator
from pydantic_settings import BaseSettings, SettingsConfigDict
from dotenv import load_dotenv

PRODUCTION_ENV_NAMES = frozenset({"production", "prod"})
_LOCAL_DEV_DATABASE_URL = "postgresql+asyncpg://callwise_local:placeholder@127.0.0.1:5432/callwise_local"
_PUBLIC_WHATSAPP_VERIFY_TOKEN = "edu_voice_whatsapp_verify_token"
_PUBLIC_DEMO_CHALLENGE_SECRET = "swaram-investor-demo-v1"


# Local runs: every backend service shares apps/backend/.env. The file is absent in
# containers and on servers, where the previous behaviour applies.
_SHARED_ENV = next((p / "backend" / ".env" for p in Path(__file__).resolve().parents if p.name == "apps"), None)
if _SHARED_ENV is not None and _SHARED_ENV.is_file():
    # Also export it, for settings read with os.getenv. Terminal variables still win.
    load_dotenv(_SHARED_ENV, override=False, interpolate=False, encoding="utf-8-sig")
else:
    _SHARED_ENV = None


class Settings(BaseSettings):
    model_config = SettingsConfigDict(
        env_file=_SHARED_ENV or ".env",
        env_file_encoding="utf-8",
        extra="ignore",
        case_sensitive=True,
    )

    # 1. Application & Server
    ENVIRONMENT: str = "development"
    DEBUG: bool = True
    HOST: str = "0.0.0.0"
    PORT: int = 8000
    PROJECT_NAME: str = "Edu-Voice-Ai Backend"
    VERSION: str = "1.0.0"
    API_V1_STR: str = "/api/v1"
    API_V1_PREFIX: str = "/api/v1"
    CORS_ORIGINS: list[str] = [
        "http://localhost:3000",
        "http://127.0.0.1:3000",
        "http://localhost:8000",
    ]

    # Request body limits (bytes): JSON endpoints vs. the file-upload endpoints.
    MAX_REQUEST_BODY_BYTES: int = 5 * 1024 * 1024
    MAX_UPLOAD_BODY_BYTES: int = 20 * 1024 * 1024

    @field_validator("CORS_ORIGINS", mode="before")
    @classmethod
    def assemble_cors_origins(cls, v: str | list[str]) -> list[str]:
        if isinstance(v, list):
            return v
        if isinstance(v, str):
            if not v.startswith("["):
                return [i.strip() for i in v.split(",") if i.strip()]
            import json
            parsed = json.loads(v)
            if isinstance(parsed, list):
                return [str(item) for item in parsed]
        raise ValueError(v)

    # 2. Supabase PostgreSQL & Authentication (Server Secrets)
    SUPABASE_URL: str = "https://placeholder.supabase.co"
    SUPABASE_ANON_KEY: str = "placeholder_anon_key"
    SUPABASE_SERVICE_ROLE_KEY: str = "placeholder_service_role_key"
    # Supabase Auth JWKS endpoint (ES256 signing keys). Defaults to <SUPABASE_URL>/auth/v1/.well-known/jwks.json
    SUPABASE_JWKS_URL: str = ""

    DATABASE_URL: str = _LOCAL_DEV_DATABASE_URL
    DATABASE_POOL_SIZE: int = 20
    DATABASE_MAX_OVERFLOW: int = 10

    @property
    def async_database_url(self) -> str:
        """Ensure DATABASE_URL uses the asyncpg driver."""
        url = self.DATABASE_URL
        if url.startswith("postgresql://"):
            return url.replace("postgresql://", "postgresql+asyncpg://", 1)
        elif url.startswith("postgres://"):
            return url.replace("postgres://", "postgresql+asyncpg://", 1)
        return url

    # 3. LLM Engine (Groq)
    GROQ_API_KEY: str = ""
    GROQ_MODEL: str = "llama-3.3-70b-versatile"
    GROQ_TEMPERATURE: float = 0.2
    GROQ_MAX_TOKENS: int = 1024
    SARVAM_API_KEY: str = ""
    # Self-hosted OpenAI-compatible LLM (vLLM). When set, it replaces the Sarvam and Groq LLM calls.
    SELF_HOSTED_LLM_URL: str = ""             # e.g. http://127.0.0.1:8200/v1
    SELF_HOSTED_LLM_MODEL: str = "Qwen/Qwen2.5-7B-Instruct-AWQ"

    # 4. Embeddings & RAG
    EMBEDDING_MODEL: str = "BAAI/bge-m3"
    EMBEDDING_DIMENSION: int = 1024
    RAG_TOP_K: int = 5
    RAG_SIMILARITY_THRESHOLD: float = 0.65

    # 5. Voice Engine (Separate Service / Container)
    VOICE_ENGINE_URL: str = "http://localhost:8001"
    VOICE_ENGINE_API_KEY: str = ""
    VOICE_ENGINE_TIMEOUT_SECONDS: int = 10

    # 6. Telephony (Exotel) & Internal Service Auth
    INTERNAL_SERVICE_KEY: str = "placeholder_internal_service_key"
    EXOTEL_ACCOUNT_SID: str = ""
    EXOTEL_API_KEY: str = ""
    EXOTEL_API_TOKEN: str = ""
    EXOTEL_BASE_URL: str = "https://api.exotel.com"
    EXOTEL_EXOPHONE: str = ""
    EXOTEL_SUB_DOMAIN: str = "api.exotel.com"
    EXOTEL_CALLER_ID: str = ""
    EXOTEL_WEBHOOK_SECRET: str = ""
    EXOTEL_ACCOUNTS_CONFIG: str = "{}"
    # Premium plan Exotel account. Its key/token go in EXOTEL_API_KEY_<SID> /
    # EXOTEL_API_TOKEN_<SID> (or EXOTEL_ACCOUNTS_CONFIG), typed on the server only.
    EXOTEL_PREMIUM_ACCOUNT_SID: str = ""
    EXOTEL_API_KEY_EDUVOICE1: str = ""
    EXOTEL_API_TOKEN_EDUVOICE1: str = ""
    EXOTEL_API_KEY_EDUVOICE2: str = ""
    EXOTEL_API_TOKEN_EDUVOICE2: str = ""

    def get_exotel_auth(self, account_sid: str | None = None) -> tuple[str, str] | None:
        """Retrieve (api_key, api_token) for an Exotel account from environment configuration."""
        if account_sid and self.EXOTEL_ACCOUNTS_CONFIG:
            try:
                mapping = json.loads(self.EXOTEL_ACCOUNTS_CONFIG)
                if isinstance(mapping, dict) and account_sid in mapping:
                    acc = mapping[account_sid]
                    key = acc.get("api_key") or acc.get("key")
                    token = acc.get("api_token") or acc.get("token")
                    if key and token:
                        return (key, token)
            except (json.JSONDecodeError, TypeError, KeyError):
                pass

        if account_sid:
            env_key = getattr(self, f"EXOTEL_API_KEY_{account_sid.upper()}", "") or os.getenv(f"EXOTEL_API_KEY_{account_sid.upper()}")
            env_token = getattr(self, f"EXOTEL_API_TOKEN_{account_sid.upper()}", "") or os.getenv(f"EXOTEL_API_TOKEN_{account_sid.upper()}")
            if env_key and env_token:
                return (env_key, env_token)

        if (not account_sid or account_sid == self.EXOTEL_ACCOUNT_SID) and (self.EXOTEL_API_KEY and self.EXOTEL_API_TOKEN):
            return (self.EXOTEL_API_KEY, self.EXOTEL_API_TOKEN)

        return None

    # 7. AWS / S3 Storage
    AWS_REGION: str = "ap-south-1"
    AWS_ACCESS_KEY_ID: str = ""
    AWS_SECRET_ACCESS_KEY: str = ""
    S3_BUCKET_DOCUMENTS: str = "edu-voice-documents-dev"
    S3_BUCKET_RECORDINGS: str = "edu-voice-recordings-dev"

    # 8. Outbound Campaigns & Feature Flags
    ENABLE_OUTBOUND_CAMPAIGNS: bool = False
    OUTBOUND_KILL_SWITCH: bool = False
    TELEPHONY_ENABLE_OUTBOUND_CALLS: bool = Field(
        default=False,
        validation_alias=AliasChoices("TELEPHONY_ENABLE_OUTBOUND_CALLS", "ENABLE_OUTBOUND_CALLS"),
    )
    TELEPHONY_OUTBOUND_KILL_SWITCH: bool = Field(
        default=True,
        validation_alias=AliasChoices("TELEPHONY_OUTBOUND_KILL_SWITCH", "OUTBOUND_KILL_SWITCH"),
    )
    TELEPHONY_GATEWAY_URL: str = "http://localhost:8002"
    # Outbound compliance gate (app/services/outbound_compliance.py). Neither unlocks calling on its own.
    # Notice version the deployed voice engine speaks (jarvis app/compliance/notice.py NOTICE_VERSION).
    VOICE_ENGINE_COMPLIANCE_NOTICE_VERSION: str = ""
    # DLT template declared for AI callbacks (service purpose); empty = callbacks stay blocked.
    OUTBOUND_CALLBACK_DLT_TEMPLATE_ID: str = ""

    @property
    def is_outbound_calls_allowed(self) -> bool:
        """
        Controlled Release Gate for Outbound Calls:
        Governed by application-level feature flags and safety kill switches.
        """
        outbound_enabled = self.TELEPHONY_ENABLE_OUTBOUND_CALLS or self.ENABLE_OUTBOUND_CAMPAIGNS
        kill_switch = self.TELEPHONY_OUTBOUND_KILL_SWITCH or self.OUTBOUND_KILL_SWITCH
        return outbound_enabled and not kill_switch

    # 9. WhatsApp Automation (Meta Cloud API / Mock)
    WHATSAPP_PROVIDER: str = "mock"
    WHATSAPP_API_BASE_URL: str = "https://graph.facebook.com/v21.0"
    WHATSAPP_ACCESS_TOKEN: str = ""
    WHATSAPP_PHONE_NUMBER_ID: str = ""
    WHATSAPP_BUSINESS_ACCOUNT_ID: str = ""
    WHATSAPP_WEBHOOK_VERIFY_TOKEN: str = _PUBLIC_WHATSAPP_VERIFY_TOKEN
    WHATSAPP_APP_SECRET: str = ""
    # Coexistence onboarding (Embedded Signup with the WhatsApp Business app)
    META_APP_ID: str = ""                       # public; shown to the browser for FB.init
    META_EMBEDDED_SIGNUP_CONFIG_ID: str = ""    # public; Embedded Signup configuration id
    WHATSAPP_GRAPH_VERSION: str = "v21.0"
    WHATSAPP_TOKEN_ENCRYPTION_KEY: str = ""     # Fernet key; business tokens are stored encrypted with it
    # WhatsApp chatbot (same RAG knowledge base as the voice agent)
    WHATSAPP_CHATBOT_ENABLED: bool = True
    WHATSAPP_CHATBOT_MODEL: str = "sarvam-105b-conversations"
    WHATSAPP_CHATBOT_API_URL: str = "https://api.sarvam.ai/v1/chat/completions"
    WHATSAPP_CHATBOT_TIMEOUT_SECONDS: float = 20.0
    # Campaigns: coexistence numbers have lower throughput, so stay conservative
    WHATSAPP_CAMPAIGN_RATE_PER_SECOND: float = 5.0
    WHATSAPP_CAMPAIGN_MAX_RECIPIENTS: int = 5000

    # 9b. Prepaid call credits (1 credit = Rs 1; values in paise)
    CREDITS_RATE_STANDARD_PAISE: int = 500        # Rs 5 per started minute
    CREDITS_RATE_PREMIUM_PAISE: int = 700         # Rs 7 per started minute
    CREDITS_FREE_SECONDS: int = 5                 # calls shorter than this are not charged
    CREDITS_DEFAULT_OVERDRAFT_PAISE: int = 2000   # new calls blocked at or below -Rs 20
    CREDITS_DEFAULT_LOW_BALANCE_PAISE: int = 10000  # Rs 100 low-balance warning
    CREDITS_ENFORCE_BLOCKING: bool = False        # off until every org has an opening balance
    CREDITS_MIN_TOPUP_RUPEES: int = 100
    CREDITS_MAX_TOPUP_RUPEES: int = 100000
    PLATFORM_ADMIN_EMAILS: str = ""               # comma-separated Callwise admins (manual adjustments, plan changes)
    # Razorpay (online top-ups)
    RAZORPAY_KEY_ID: str = ""                     # public (rzp_test_... / rzp_live_...)
    RAZORPAY_KEY_SECRET: str = ""                 # secret
    RAZORPAY_WEBHOOK_SECRET: str = ""             # secret set on the Razorpay webhook
    # Outbound call lists (CSV): consented lead follow-up calls through the callback worker
    OUTBOUND_MAX_CONCURRENT_CALLS: int = 2        # per organization, protects call quality on the server
    OUTBOUND_MAX_ROWS: int = 1000                 # per uploaded list
    # Low-balance alerts
    BILLING_PAGE_URL: str = "https://callwise.in/dashboard/billing"
    SMTP_HOST: str = ""                           # e.g. smtp.gmail.com / smtp.resend.com
    SMTP_PORT: int = 587
    SMTP_USERNAME: str = ""
    SMTP_PASSWORD: str = ""                       # secret (Gmail: app password)
    SMTP_FROM: str = ""                           # e.g. "Callwise <alerts@callwise.in>"
    SMTP_USE_SSL: bool = False                    # True for port 465; otherwise STARTTLS is used
    ALERT_WHATSAPP_PHONE_NUMBER_ID: str = ""      # Callwise's own WhatsApp number (Cloud API)
    ALERT_WHATSAPP_ACCESS_TOKEN: str = ""         # secret
    ALERT_WHATSAPP_TEMPLATE: str = "low_balance_alert"   # approved template: {{1}} college, {{2}} balance, {{3}} status
    ALERT_WHATSAPP_TEMPLATE_LANG: str = "en"

    # 10. AI Callback Scheduler & Safety Gates (Strictly FALSE by default)
    CALLBACK_ENABLED: bool = False
    MISSED_CALL_CALLBACK_ENABLED: bool = False
    CALLBACK_WORKER_POLL_INTERVAL_SECONDS: int = 15
    PUBLIC_WEBHOOK_BASE_URL: str = "https://callwise.in"
    EXOTEL_CALLBACK_FLOW_ID: str = "1379192"

    # 11. Public Investor Outbound AI Demo (Strictly FALSE by default until operator authorization)
    PUBLIC_DEMO_OUTBOUND_ENABLED: bool = False
    DEMO_MAX_CALLS_PER_DAY: int = 25
    DEMO_PER_NUMBER_COOLDOWN_SECONDS: int = 3600
    DEMO_PER_IP_MAX_REQUESTS_PER_HOUR: int = 5
    DEMO_ALLOWED_COUNTRY_CODES: list[str] = ["+91"]
    DEMO_TRIAL_ALLOWED_NUMBERS: str = ""
    DEMO_EXOTEL_ACCOUNT_IN_TRIAL: bool = True
    DEMO_DEFAULT_LANGUAGE: str = "en-IN"
    DEMO_MAX_DURATION_SECONDS: int = 180
    DEMO_EXOTEL_FLOW_ID: str = "1379192"
    DEMO_EMERGENCY_KILL_SWITCH: bool = False
    DEMO_CHALLENGE_SECRET: str = _PUBLIC_DEMO_CHALLENGE_SECRET
    DEMO_ORGANIZATION_ID: str = ""
    DEMO_AGENT_ID: str = ""

    @property
    def is_production(self) -> bool:
        return self.ENVIRONMENT.strip().lower() in PRODUCTION_ENV_NAMES

    def production_config_errors(self) -> list[str]:
        """Names (never values) of settings that are missing or still on a public default.

        Only enforced when ENVIRONMENT=production; every default listed here is visible in
        this source file, so running production on it would let anyone authenticate.
        """
        errors: list[str] = []

        def is_unset(value: str, *public_defaults: str) -> bool:
            v = (value or "").strip()
            return not v or v in public_defaults or v.startswith("<") or "placeholder" in v.lower()

        if is_unset(self.SUPABASE_URL):
            errors.append("SUPABASE_URL")
        if self.DATABASE_URL == _LOCAL_DEV_DATABASE_URL or is_unset(self.DATABASE_URL):
            errors.append("DATABASE_URL")
        if is_unset(self.INTERNAL_SERVICE_KEY) or len(self.INTERNAL_SERVICE_KEY.strip()) < 16:
            errors.append("INTERNAL_SERVICE_KEY (at least 16 characters)")
        if self.WHATSAPP_PROVIDER.strip().lower() == "meta":
            if is_unset(self.WHATSAPP_WEBHOOK_VERIFY_TOKEN, _PUBLIC_WHATSAPP_VERIFY_TOKEN):
                errors.append("WHATSAPP_WEBHOOK_VERIFY_TOKEN (WHATSAPP_PROVIDER=meta)")
            if is_unset(self.WHATSAPP_APP_SECRET):
                errors.append("WHATSAPP_APP_SECRET (WHATSAPP_PROVIDER=meta)")
        if self.PUBLIC_DEMO_OUTBOUND_ENABLED and is_unset(self.DEMO_CHALLENGE_SECRET, _PUBLIC_DEMO_CHALLENGE_SECRET):
            errors.append("DEMO_CHALLENGE_SECRET (PUBLIC_DEMO_OUTBOUND_ENABLED=true)")
        if self.RAZORPAY_KEY_ID.strip() and is_unset(self.RAZORPAY_WEBHOOK_SECRET):
            errors.append("RAZORPAY_WEBHOOK_SECRET (RAZORPAY_KEY_ID is set)")
        if any(origin.strip() == "*" for origin in self.CORS_ORIGINS):
            errors.append("CORS_ORIGINS (a wildcard is not allowed with credentials)")
        return errors

    @model_validator(mode="after")
    def _fail_fast_in_production(self) -> "Settings":
        if self.is_production:
            missing = self.production_config_errors()
            if missing:
                raise ValueError(
                    "ENVIRONMENT=production but these settings are missing or use a public default: "
                    + ", ".join(missing)
                )
        return self


settings = Settings()
