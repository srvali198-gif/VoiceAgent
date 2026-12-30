"""Telephony service configuration using Pydantic Settings.

Secrets are protected using SecretStr to prevent accidental exposure in
logs, tracebacks, or string representations.
"""

from pathlib import Path
from functools import lru_cache

from pydantic import AliasChoices, Field, SecretStr, field_validator
from pydantic_settings import BaseSettings, SettingsConfigDict
from dotenv import load_dotenv


# Local runs: every backend service shares apps/backend/.env. The file is absent in
# containers and on servers, where the previous behaviour applies.
_SHARED_ENV = next((p / "backend" / ".env" for p in Path(__file__).resolve().parents if p.name == "apps"), None)
if _SHARED_ENV is not None and _SHARED_ENV.is_file():
    # Also export it, for settings read with os.getenv. Terminal variables still win.
    load_dotenv(_SHARED_ENV, override=False, interpolate=False, encoding="utf-8-sig")
else:
    _SHARED_ENV = None


class TelephonySettings(BaseSettings):
    """Configuration settings for Telephony / Voice Gateway."""

    model_config = SettingsConfigDict(
        env_prefix="TELEPHONY_",
        env_file=_SHARED_ENV or (".env", "../.env"),
        env_file_encoding="utf-8",
        extra="ignore",
    )

    # Internal Backend Communication (FastAPI service)
    backend_internal_url: str = Field(
        default="http://127.0.0.1:8001",
        validation_alias=AliasChoices(
            "TELEPHONY_BACKEND_INTERNAL_URL", "BACKEND_INTERNAL_URL"
        ),
        description="Base URL for internal FastAPI backend service calls",
    )
    internal_service_key: SecretStr = Field(
        default=SecretStr(""),
        validation_alias=AliasChoices(
            "TELEPHONY_INTERNAL_SERVICE_KEY", "INTERNAL_SERVICE_KEY"
        ),
        description="Shared secret key for authenticating internal service requests (X-Internal-Service-Key)",
    )
    did_resolve_timeout_ms: int = Field(
        default=2000,
        ge=100,
        le=10000,
        validation_alias=AliasChoices(
            "TELEPHONY_DID_RESOLVE_TIMEOUT_MS", "DID_RESOLVE_TIMEOUT_MS"
        ),
        description="Timeout in milliseconds for internal DID resolution requests",
    )
    backend_handoff_timeout_ms: int = Field(
        default=2000,
        ge=100,
        le=10000,
        validation_alias=AliasChoices(
            "TELEPHONY_BACKEND_HANDOFF_TIMEOUT_MS", "BACKEND_HANDOFF_TIMEOUT_MS"
        ),
        description="Timeout in milliseconds for internal handoff resolution requests (2-second SLA)",
    )

    # Webhook Verification Configuration
    webhook_secret: SecretStr = Field(
        default=SecretStr(""),
        description="Secret key used for HMAC-SHA256 signature verification",
    )
    exotel_applet_token: SecretStr = Field(
        default=SecretStr(""),
        validation_alias=AliasChoices(
            "TELEPHONY_EXOTEL_APPLET_TOKEN", "EXOTEL_APPLET_TOKEN"
        ),
        description=(
            "Optional shared token for the Exotel applet callbacks (resolve, handoff-decision, "
            "handoff-number). Optional since the IP allowlist: a valid ?token= is still "
            "accepted, but token-free URLs work when the caller IP is in EXOTEL_ALLOWED_IPS. "
            "With a token set and no allowlist, token-less requests are rejected unless "
            "EXOTEL_ALLOW_UNAUTHENTICATED=true."
        ),
    )
    exotel_allowed_ips: str = Field(
        default="",
        validation_alias=AliasChoices(
            "TELEPHONY_EXOTEL_ALLOWED_IPS", "EXOTEL_ALLOWED_IPS"
        ),
        description=(
            "Comma-separated IPs/CIDRs Exotel calls the gateway from. When set, the Exotel "
            "applet URLs and unsigned Exotel status callbacks are accepted without a token "
            "only from these addresses; anything else gets 403."
        ),
    )
    exotel_trusted_proxy_ips: str = Field(
        default="127.0.0.0/8,::1/128,10.0.0.0/8,172.16.0.0/12,192.168.0.0/16",
        validation_alias=AliasChoices(
            "TELEPHONY_EXOTEL_TRUSTED_PROXY_IPS", "EXOTEL_TRUSTED_PROXY_IPS"
        ),
        description=(
            "TCP peers (the Cloudflare Tunnel connector) whose CF-Connecting-IP header is "
            "trusted as the real caller IP. Direct internet peers can never spoof it."
        ),
    )
    exotel_allow_unauthenticated: bool = Field(
        default=False,
        validation_alias=AliasChoices(
            "TELEPHONY_EXOTEL_ALLOW_UNAUTHENTICATED", "EXOTEL_ALLOW_UNAUTHENTICATED"
        ),
        description=(
            "Explicit opt-in to accept token-less applet callbacks from any IP while "
            "EXOTEL_APPLET_TOKEN is set and EXOTEL_ALLOWED_IPS is empty (e.g. to learn "
            "Exotel's IPs from the log). Every such request is logged with its source IP."
        ),
    )
    exotel_callback_rate_limit_per_minute: int = Field(
        default=120,
        ge=0,
        le=100000,
        validation_alias=AliasChoices(
            "TELEPHONY_EXOTEL_CALLBACK_RATE_LIMIT_PER_MINUTE",
            "EXOTEL_CALLBACK_RATE_LIMIT_PER_MINUTE",
        ),
        description="Per-source-IP requests/minute on Exotel callback URLs (0 = off).",
    )
    signature_verification_enabled: bool = Field(
        default=True,
        description="Whether to enforce webhook signature verification",
    )
    webhook_tolerance_seconds: int = Field(
        default=300,
        description="Maximum allowed clock skew / timestamp drift in seconds (replay protection)",
    )

    # Realtime Voice Gateway Settings (Phase 2 & 3)
    max_audio_queue_size: int = Field(
        default=500,
        ge=10,
        le=1000,
        description="Bounded queue capacity for audio frames to prevent unbounded memory growth",
    )
    session_timeout_seconds: int = Field(
        default=1800,
        ge=60,
        description="Maximum idle lifetime in seconds for inactive realtime sessions",
    )
    max_session_duration_seconds: int = Field(
        default=3600,
        ge=300,
        description="Maximum absolute lifetime in seconds for any single call session",
    )
    max_active_sessions: int = Field(
        default=500,
        ge=1,
        le=10000,
        description="Maximum concurrent active realtime sessions allowed across the gateway",
    )
    max_audio_frame_size_bytes: int = Field(
        default=65536,
        ge=128,
        le=1048576,
        description="Maximum allowed raw payload size in bytes for a single audio frame (64KB)",
    )
    max_message_size_bytes: int = Field(
        default=131072,
        ge=256,
        le=2097152,
        description="Maximum allowed JSON/text wire message size in bytes (128KB)",
    )
    rate_limit_enabled: bool = Field(
        default=True,
        description="Whether WebSocket connection rate limiting is active across the gateway",
    )
    rate_limit_connections_per_min: int = Field(
        default=60,
        ge=1,
        description="Maximum connection attempts allowed per client IP/key per minute",
    )
    session_cleanup_interval_seconds: int = Field(
        default=30,
        ge=5,
        description="Interval in seconds between automated session pruning sweeps",
    )
    ws_ping_interval_seconds: int = Field(
        default=20,
        ge=5,
        description="WebSocket ping heartbeat interval in seconds",
    )
    ws_ping_timeout_seconds: int = Field(
        default=10,
        ge=2,
        description="WebSocket ping response timeout in seconds",
    )
    backpressure_drop_strategy: str = Field(
        default="drop_oldest",
        description="Backpressure policy when audio queues are full: 'drop_oldest' or 'reject'",
    )

    # Voice Engine Transport Configuration (Contract v1.0)
    voice_engine_ws_url: str = Field(
        default="ws://127.0.0.1:8000/ws/voice",
        validation_alias=AliasChoices(
            "TELEPHONY_VOICE_ENGINE_WS_URL", "VOICE_ENGINE_WS_URL"
        ),
        description="WebSocket URL for downstream Voice Engine (e.g. ws://127.0.0.1:8000/ws/voice)",
    )
    voice_engine_sample_rate: int = Field(
        default=16000,
        validation_alias=AliasChoices(
            "TELEPHONY_VOICE_ENGINE_SAMPLE_RATE", "VOICE_ENGINE_SAMPLE_RATE"
        ),
        description="Target client sample rate for Voice Engine audio streaming (16000 or 8000)",
    )
    voice_engine_connect_timeout_seconds: float = Field(
        default=5.0,
        ge=0.5,
        le=30.0,
        description="Timeout in seconds for establishing WebSocket connection with Voice Engine",
    )
    voice_engine_init_timeout_seconds: float = Field(
        default=5.0,
        ge=0.5,
        le=30.0,
        description="Timeout in seconds to wait for session.ready from Voice Engine after session.start",
    )
    voice_engine_enabled: bool = Field(
        default=True,
        description="Whether Voice Engine integration is active (can be disabled for mock testing)",
    )

    # Exotel Telecom Carrier Configuration
    exotel_account_sid: str = Field(
        default="",
        validation_alias=AliasChoices(
            "TELEPHONY_EXOTEL_ACCOUNT_SID", "EXOTEL_ACCOUNT_SID"
        ),
        description="Exotel Account SID",
    )
    exotel_api_key: SecretStr = Field(
        default=SecretStr(""),
        validation_alias=AliasChoices(
            "TELEPHONY_EXOTEL_API_KEY", "EXOTEL_API_KEY"
        ),
        description="Exotel API Key for authentication",
    )
    exotel_api_token: SecretStr = Field(
        default=SecretStr(""),
        validation_alias=AliasChoices(
            "TELEPHONY_EXOTEL_API_TOKEN", "EXOTEL_API_TOKEN"
        ),
        description="Exotel API Token for authentication",
    )
    exotel_base_url: str = Field(
        default="https://api.exotel.com",
        validation_alias=AliasChoices(
            "TELEPHONY_EXOTEL_BASE_URL", "EXOTEL_BASE_URL"
        ),
        description="Exotel REST API Base URL",
    )
    exotel_exophone: str = Field(
        default="",
        validation_alias=AliasChoices(
            "TELEPHONY_EXOTEL_EXOPHONE", "EXOTEL_EXOPHONE"
        ),
        description="Assigned Exotel virtual number / ExoPhone",
    )

    # Premium plan: its own Exotel account and number(s). Calls that come in on a
    # premium number get the ElevenLabs voice and use these credentials for transfers
    # and hang-ups. Keys are typed on the server only, never committed.
    exotel_premium_account_sid: str = Field(
        default="",
        validation_alias=AliasChoices(
            "TELEPHONY_EXOTEL_PREMIUM_ACCOUNT_SID", "EXOTEL_PREMIUM_ACCOUNT_SID"
        ),
        description="Exotel Account SID for the Premium plan",
    )
    exotel_premium_api_key: SecretStr = Field(
        default=SecretStr(""),
        validation_alias=AliasChoices(
            "TELEPHONY_EXOTEL_PREMIUM_API_KEY", "EXOTEL_PREMIUM_API_KEY"
        ),
        description="Exotel API Key for the Premium plan",
    )
    exotel_premium_api_token: SecretStr = Field(
        default=SecretStr(""),
        validation_alias=AliasChoices(
            "TELEPHONY_EXOTEL_PREMIUM_API_TOKEN", "EXOTEL_PREMIUM_API_TOKEN"
        ),
        description="Exotel API Token for the Premium plan",
    )
    exotel_premium_exophones: str = Field(
        default="",
        validation_alias=AliasChoices(
            "TELEPHONY_EXOTEL_PREMIUM_EXOPHONES", "EXOTEL_PREMIUM_EXOPHONES"
        ),
        description="Comma-separated Premium plan ExoPhone number(s); the first is the account's ExoPhone",
    )
    exotel_premium_base_url: str = Field(
        default="",
        validation_alias=AliasChoices(
            "TELEPHONY_EXOTEL_PREMIUM_BASE_URL", "EXOTEL_PREMIUM_BASE_URL"
        ),
        description="Exotel API base URL for the Premium account (defaults to EXOTEL_BASE_URL)",
    )

    @field_validator("exotel_base_url")
    @classmethod
    def normalize_base_url(cls, v: str) -> str:
        if not v:
            return "https://api.exotel.com"
        cleaned = str(v).strip().rstrip("/")
        if "/v1" in cleaned:
            cleaned = cleaned.split("/v1")[0].rstrip("/")
        if not cleaned.startswith(("http://", "https://")):
            cleaned = f"https://{cleaned}"
        return cleaned

    @field_validator("exotel_account_sid")
    @classmethod
    def normalize_account_sid(cls, v: str) -> str:
        return str(v).strip() if v else ""

    @field_validator("exotel_exophone")
    @classmethod
    def normalize_exophone(cls, v: str) -> str:
        return str(v).strip() if v else ""

    # Operational / Environment Settings
    environment: str = Field(
        default="development",
        validation_alias=AliasChoices(
            "TELEPHONY_ENVIRONMENT", "ENVIRONMENT"
        ),
        description="Application environment (development, staging, production)",
    )
    service_name: str = Field(
        default="edu-voice-ai-gateway",
        validation_alias=AliasChoices(
            "TELEPHONY_SERVICE_NAME", "SERVICE_NAME"
        ),
        description="Application service identifier",
    )
    port: int = Field(
        default=8000,
        validation_alias=AliasChoices(
            "TELEPHONY_PORT", "PORT"
        ),
        description="Application listening port (default 8000; staging 8012)",
    )
    default_country_code: str = Field(
        default="+91",
        description="Default country dialing prefix (India +91)",
    )
    gateway_public_host: str = Field(
        default="gateway.callwise.in",
        validation_alias=AliasChoices(
            "GATEWAY_PUBLIC_HOST", "PUBLIC_HOST", "TELEPHONY_GATEWAY_PUBLIC_HOST"
        ),
        description="Public hostname or domain for the Voice Gateway",
    )
    gateway_public_ws_scheme: str = Field(
        default="wss",
        validation_alias=AliasChoices(
            "GATEWAY_PUBLIC_WS_SCHEME", "TELEPHONY_GATEWAY_PUBLIC_WS_SCHEME"
        ),
        description="Public WebSocket scheme (wss or ws)",
    )

    # Human Handoff Configuration (Fallback Defaults)
    human_handoff_enabled: bool = Field(
        default=True,
        validation_alias=AliasChoices(
            "TELEPHONY_HUMAN_HANDOFF_ENABLED", "HUMAN_HANDOFF_ENABLED"
        ),
        description="Fallback toggle for human handoff when not defined by backend agent config",
    )
    human_handoff_number: str | None = Field(
        default=None,
        validation_alias=AliasChoices(
            "TELEPHONY_HUMAN_HANDOFF_NUMBER", "HUMAN_HANDOFF_NUMBER"
        ),
        description="Fallback authorized destination phone number in E.164 format",
    )

    # Version 1 Release Gates: Outbound Calling Controls (Version 1: Inbound-Only)
    enable_outbound_calls: bool = Field(
        default=False,
        validation_alias=AliasChoices(
            "TELEPHONY_ENABLE_OUTBOUND_CALLS", "ENABLE_OUTBOUND_CALLS"
        ),
        description="Version 1 Release Gate: Outbound PSTN calling strictly disabled (deferred to Version 2)",
    )
    outbound_kill_switch: bool = Field(
        default=True,
        validation_alias=AliasChoices(
            "TELEPHONY_OUTBOUND_KILL_SWITCH", "OUTBOUND_KILL_SWITCH"
        ),
        description="Emergency kill switch permanently active in Version 1 to prevent automated dialing",
    )

    @property
    def is_exotel_configured(self) -> bool:
        """Check whether all required Exotel carrier settings are present and non-empty."""
        return bool(
            self.exotel_account_sid.strip()
            and self.exotel_api_key.get_secret_value().strip()
            and self.exotel_api_token.get_secret_value().strip()
            and self.exotel_exophone.strip()
            and self.exotel_base_url.strip()
        )

    def get_exotel_status_report(self) -> dict[str, str]:
        """Return safe status dictionary of Exotel configuration without secrets."""
        has_key = bool(self.exotel_api_key.get_secret_value().strip())
        has_token = bool(self.exotel_api_token.get_secret_value().strip())
        sid = self.exotel_account_sid.strip()
        exo = self.exotel_exophone.strip()
        masked_sid = f"{sid[:2]}***{sid[-2:]}" if len(sid) > 4 else ("***" if sid else "none")
        masked_exo = f"{exo[:2]}***{exo[-2:]}" if len(exo) > 4 else ("***" if exo else "none")
        return {
            "exotel_configuration": "configured" if self.is_exotel_configured else "missing",
            "exotel_account": "configured" if bool(sid) else "missing",
            "exotel_account_sid_masked": masked_sid,
            "exotel_api_credentials": "configured" if (has_key and has_token) else "missing",
            "exotel_exophone": "configured" if bool(exo) else "missing",
            "exotel_exophone_masked": masked_exo,
            "exotel_base_url": self.exotel_base_url,
        }


@lru_cache
def get_telephony_settings() -> TelephonySettings:
    """Return a cached instance of the telephony configuration."""
    return TelephonySettings()
