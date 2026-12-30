"""
Edu-Voice-Ai — Security & JWT Verification Layer
Verifies Supabase Auth access tokens against the project's published JWKS
(asymmetric ES256 signing keys) and extracts the caller's identity.
"""

from functools import lru_cache
from typing import Any, Dict

import jwt
from jwt import PyJWKClient
from pydantic import BaseModel

from app.core.config import settings
from app.core.exceptions import UnauthorizedException
from app.core.logging import logger

ALLOWED_ALGORITHMS = ["ES256"]
EXPECTED_AUDIENCE = "authenticated"
JWKS_CACHE_SECONDS = 3600


class AuthenticatedUser(BaseModel):
    """Represents the authenticated Supabase user extracted from a valid JWT."""
    id: str  # UUID as string
    email: str
    role: str = "authenticated"
    app_metadata: Dict[str, Any] = {}
    user_metadata: Dict[str, Any] = {}


def _supabase_base_url() -> str:
    return (settings.SUPABASE_URL or "").rstrip("/")


def get_jwks_url() -> str:
    """JWKS endpoint: explicit SUPABASE_JWKS_URL, else derived from SUPABASE_URL."""
    explicit = (getattr(settings, "SUPABASE_JWKS_URL", "") or "").strip()
    if explicit:
        return explicit
    return f"{_supabase_base_url()}/auth/v1/.well-known/jwks.json"


def get_expected_issuer() -> str:
    return f"{_supabase_base_url()}/auth/v1"


@lru_cache(maxsize=4)
def _jwk_client(jwks_url: str) -> PyJWKClient:
    # PyJWKClient caches the key set in memory, so JWKS is fetched once per
    # JWKS_CACHE_SECONDS (or when an unknown key id appears), not per request.
    return PyJWKClient(jwks_url, cache_jwk_set=True, lifespan=JWKS_CACHE_SECONDS, timeout=5)


def get_signing_key(token: str) -> Any:
    """Resolve the public key that signed this token (overridable in tests)."""
    return _jwk_client(get_jwks_url()).get_signing_key_from_jwt(token).key


def _is_configured() -> bool:
    base = _supabase_base_url()
    return bool(base) and "placeholder" not in base


def verify_supabase_jwt(token: str) -> AuthenticatedUser:
    """
    Decodes and verifies a Supabase Auth access token (ES256 via JWKS).
    Raises UnauthorizedException on invalid, expired, or malformed tokens.
    There is no unverified fallback: if Supabase is not configured, every token is rejected.
    """
    if not token:
        raise UnauthorizedException("Authorization token is missing.")

    if not _is_configured():
        logger.error("SUPABASE_URL is not configured; rejecting token.")
        raise UnauthorizedException("Authentication is not configured.")

    try:
        signing_key = get_signing_key(token)
        payload = jwt.decode(
            token,
            signing_key,
            algorithms=ALLOWED_ALGORITHMS,
            audience=EXPECTED_AUDIENCE,
            issuer=get_expected_issuer(),
            options={"require": ["exp", "sub", "aud", "iss"]},
        )

        user_id = payload.get("sub")
        if not user_id:
            raise UnauthorizedException("Invalid token: missing subject (sub) claim.")

        email = payload.get("email") or payload.get("user_metadata", {}).get("email", "")

        return AuthenticatedUser(
            id=str(user_id),
            email=str(email),
            role=str(payload.get("role", "authenticated")),
            app_metadata=payload.get("app_metadata", {}),
            user_metadata=payload.get("user_metadata", {}),
        )

    except UnauthorizedException:
        raise
    except jwt.ExpiredSignatureError:
        logger.warning("Supabase JWT token has expired.")
        raise UnauthorizedException("Session has expired. Please log in again.")
    except jwt.PyJWKClientError as exc:
        logger.warning(f"Could not resolve JWT signing key: {exc}")
        raise UnauthorizedException("Invalid authentication token.")
    except jwt.InvalidTokenError as exc:
        logger.warning(f"Invalid Supabase JWT token: {exc}")
        raise UnauthorizedException("Invalid authentication token.")
    except Exception as exc:
        logger.error(f"Unexpected token verification failure: {exc}")
        raise UnauthorizedException("Authentication failed.")
