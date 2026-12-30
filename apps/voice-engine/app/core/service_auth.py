"""Service-to-service authentication for callers of the voice engine (the telephony gateway).

The gateway sends the shared INTERNAL_SERVICE_KEY on every connection, either as an
``X-Internal-Service-Key`` header or as ``Authorization: Bearer <key>``.

Policy:
- APP_ENV=production: the key must be configured (startup fails otherwise, see
  ``Settings``) and every request must present it.
- Any other environment: if a key is configured it is enforced; if not, requests are
  allowed so local tools and tests keep working.

The key is never logged and never echoed back to the caller.
"""
import hmac
from typing import Mapping, Optional

from fastapi import HTTPException, Request, status

from app.core.config import Settings, get_settings
from app.core.logging import get_logger

logger = get_logger("core.service_auth")

SERVICE_KEY_HEADER = "x-internal-service-key"
_BEARER_PREFIX = "bearer "

_warned_open_access = False


def extract_presented_key(headers: Mapping[str, str]) -> Optional[str]:
    """Return the key the caller presented, from X-Internal-Service-Key or a Bearer token."""
    direct = headers.get(SERVICE_KEY_HEADER)
    if direct and direct.strip():
        return direct.strip()
    authorization = headers.get("authorization") or ""
    if authorization.lower().startswith(_BEARER_PREFIX):
        token = authorization[len(_BEARER_PREFIX):].strip()
        return token or None
    return None


def keys_match(presented: Optional[str], expected: str) -> bool:
    """Constant-time comparison of the presented key against the configured one."""
    if not presented or not expected:
        return False
    return hmac.compare_digest(presented.encode("utf-8"), expected.encode("utf-8"))


def is_authorized(headers: Mapping[str, str], settings: Optional[Settings] = None) -> bool:
    """Decide whether a request carrying these headers may use the voice engine."""
    global _warned_open_access
    settings = settings or get_settings()
    expected = settings.configured_service_key
    if expected is None:
        if settings.is_production:
            # Unreachable in practice: Settings refuses to load in production without a key.
            return False
        if not _warned_open_access:
            logger.warning(
                "[SERVICE_AUTH] INTERNAL_SERVICE_KEY is not set; accepting unauthenticated "
                "connections (allowed outside production only)."
            )
            _warned_open_access = True
        return True
    return keys_match(extract_presented_key(headers), expected)


async def require_service_key(request: Request) -> None:
    """FastAPI dependency for HTTP routes that only the gateway / operators may call."""
    if not is_authorized(request.headers):
        logger.warning(f"[SERVICE_AUTH] Rejected HTTP request to {request.url.path}: missing or invalid service key")
        raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail="Unauthorized")
