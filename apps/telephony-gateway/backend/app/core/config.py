"""
Edu-Voice-Ai — Backend Core Configuration
Loads and validates all typed environment variables via Pydantic BaseSettings.
"""

from pathlib import Path
from typing import List, Union
from pydantic import AliasChoices, AnyHttpUrl, Field, field_validator, model_validator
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


class Settings(BaseSettings):
    model_config = SettingsConfigDict(
        env_file=_SHARED_ENV or (".env", "../.env"),
        env_file_encoding="utf-8",
        extra="ignore",
        case_sensitive=False,
    )

    # 1. Application & Server
    ENVIRONMENT: str = "development"
    DEBUG: bool = True
    HOST: str = "0.0.0.0"
    PORT: int = 8000
    PROJECT_NAME: str = "Edu-Voice-Ai Backend"
    API_V1_STR: str = "/api/v1"
    CORS_ORIGINS: List[str] = [
        "http://localhost:3000",
        "http://127.0.0.1:3000",
        "http://localhost:8000",
    ]

    @field_validator("CORS_ORIGINS", mode="before")
    @classmethod
    def assemble_cors_origins(cls, v: Union[str, List[str]]) -> List[str]:
        if isinstance(v, str) and not v.startswith("["):
            return [i.strip() for i in v.split(",") if i.strip()]
        elif isinstance(v, (list, str)):
            return v
        raise ValueError(v)

    # 2. Supabase PostgreSQL & Authentication (Server Secrets)
    SUPABASE_URL: str = "https://placeholder.supabase.co"
    SUPABASE_ANON_KEY: str = "placeholder_anon_key"
    SUPABASE_SERVICE_ROLE_KEY: str = "placeholder_service_role_key"
    SUPABASE_JWT_SECRET: str = "placeholder_jwt_secret"

    DATABASE_URL: str = "postgresql+asyncpg://postgres:placeholder@localhost:5432/postgres"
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
    INTERNAL_SERVICE_KEY: str = Field(
        default="placeholder_internal_service_key",
        validation_alias=AliasChoices("INTERNAL_SERVICE_KEY", "TELEPHONY_INTERNAL_SERVICE_KEY"),
    )
    EXOTEL_ACCOUNT_SID: str = Field(
        default="",
        validation_alias=AliasChoices("EXOTEL_ACCOUNT_SID", "TELEPHONY_EXOTEL_ACCOUNT_SID"),
    )
    EXOTEL_API_KEY: str = Field(
        default="",
        validation_alias=AliasChoices("EXOTEL_API_KEY", "TELEPHONY_EXOTEL_API_KEY"),
    )
    EXOTEL_API_TOKEN: str = Field(
        default="",
        validation_alias=AliasChoices("EXOTEL_API_TOKEN", "TELEPHONY_EXOTEL_API_TOKEN"),
    )
    EXOTEL_SUB_DOMAIN: str = "api.exotel.com"
    EXOTEL_BASE_URL: str = Field(
        default="https://api.exotel.com",
        validation_alias=AliasChoices("EXOTEL_BASE_URL", "TELEPHONY_EXOTEL_BASE_URL"),
    )
    EXOTEL_EXOPHONE: str = Field(
        default="",
        validation_alias=AliasChoices("EXOTEL_EXOPHONE", "TELEPHONY_EXOTEL_EXOPHONE", "EXOTEL_CALLER_ID"),
    )
    EXOTEL_CALLER_ID: str = Field(
        default="",
        validation_alias=AliasChoices("EXOTEL_CALLER_ID", "EXOTEL_EXOPHONE", "TELEPHONY_EXOTEL_EXOPHONE"),
    )
    EXOTEL_WEBHOOK_SECRET: str = Field(
        default="",
        validation_alias=AliasChoices("EXOTEL_WEBHOOK_SECRET", "TELEPHONY_WEBHOOK_SECRET"),
    )
    TELEPHONY_ENABLE_OUTBOUND_CALLS: bool = Field(
        default=False,
        validation_alias=AliasChoices("TELEPHONY_ENABLE_OUTBOUND_CALLS", "ENABLE_OUTBOUND_CALLS"),
    )
    TELEPHONY_OUTBOUND_KILL_SWITCH: bool = Field(
        default=True,
        validation_alias=AliasChoices("TELEPHONY_OUTBOUND_KILL_SWITCH", "OUTBOUND_KILL_SWITCH"),
    )

    # 7. AWS / S3 Storage
    AWS_REGION: str = "ap-south-1"
    AWS_ACCESS_KEY_ID: str = ""
    AWS_SECRET_ACCESS_KEY: str = ""
    S3_BUCKET_DOCUMENTS: str = "edu-voice-documents-dev"
    S3_BUCKET_RECORDINGS: str = "edu-voice-recordings-dev"

    @property
    def is_production(self) -> bool:
        return self.ENVIRONMENT.strip().lower() in ("production", "prod")

    @model_validator(mode="after")
    def _require_service_key_in_production(self) -> "Settings":
        """The default key is public (it is in this file), so production must set a real one.

        The same key authenticates the gateway to the backend and to the voice engine.
        """
        key = (self.INTERNAL_SERVICE_KEY or "").strip()
        unset = not key or key.startswith("<") or "placeholder" in key.lower() or len(key) < 16
        if self.is_production and unset:
            raise ValueError(
                "ENVIRONMENT=production requires INTERNAL_SERVICE_KEY (at least 16 characters, not a placeholder)"
            )
        return self


settings = Settings()
