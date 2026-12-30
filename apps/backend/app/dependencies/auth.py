"""
Edu-Voice-Ai — Authentication Dependency Injections
Extracts Bearer token from headers and validates against Supabase Auth.
"""

from typing import Optional
from uuid import UUID
from fastapi import Depends, Header
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer
from sqlalchemy.ext.asyncio import AsyncSession
from app.core.exceptions import UnauthorizedException
from app.core.security import AuthenticatedUser, verify_supabase_jwt
from app.db.session import get_db

security_scheme = HTTPBearer(auto_error=False)


async def get_current_user(
    auth_header: Optional[HTTPAuthorizationCredentials] = Depends(security_scheme),
) -> AuthenticatedUser:
    """
    Extracts Bearer JWT from Authorization header and verifies it.
    Raises 401 UnauthorizedException if missing or invalid.
    """
    if not auth_header or not auth_header.credentials:
        raise UnauthorizedException("Authorization header is missing or malformed. Expected 'Bearer <token>'.")

    return verify_supabase_jwt(auth_header.credentials)


async def require_authenticated_user(
    current_user: AuthenticatedUser = Depends(get_current_user),
) -> AuthenticatedUser:
    """Explicit dependency ensuring the caller is an authenticated user."""
    if not current_user or not current_user.id:
        raise UnauthorizedException("Authenticated session is required.")
    return current_user


async def verify_internal_service_key(
    x_internal_service_key: Optional[str] = Header(None, alias="X-Internal-Service-Key"),
) -> bool:
    """
    Validates service-to-service authentication for internal endpoints (e.g. Telephony Voice Gateway).
    Enforces constant-time string comparison to prevent timing attacks.
    """
    import secrets
    from app.core.config import settings
    from app.core.exceptions import AppException
    from fastapi import status

    expected_key = settings.INTERNAL_SERVICE_KEY
    if not x_internal_service_key or not expected_key or not secrets.compare_digest(x_internal_service_key, expected_key):
        raise AppException(
            message="Invalid or missing X-Internal-Service-Key header.",
            status_code=status.HTTP_401_UNAUTHORIZED,
            error_code="UNAUTHORIZED_INTERNAL_SERVICE",
        )
    return True


async def require_org_staff_or_service_key(
    organization_id: UUID,
    x_internal_service_key: Optional[str] = Header(None, alias="X-Internal-Service-Key"),
    auth_header: Optional[HTTPAuthorizationCredentials] = Depends(security_scheme),
    db: AsyncSession = Depends(get_db),
):
    """
    Dual-auth dependency for call lifecycle, transcripts, summaries, and lead ingestion:
    1. Service-to-Service: Allows Voice Engine / Gateway via X-Internal-Service-Key.
    2. Frontend User: Allows authenticated staff members (owner, admin, counselor) via Authorization: Bearer <JWT>.
    """
    import secrets
    from app.core.config import settings
    from app.core.exceptions import AppException, ForbiddenException, ValidationException
    from app.db.models.organization import OrganizationMember
    from sqlalchemy import select
    from fastapi import status

    # 1. Check Voice Engine S2S Key
    if x_internal_service_key:
        expected_key = settings.INTERNAL_SERVICE_KEY
        if expected_key and secrets.compare_digest(x_internal_service_key, expected_key):
            return True
        raise AppException(
            message="Invalid or missing X-Internal-Service-Key header.",
            status_code=status.HTTP_401_UNAUTHORIZED,
            error_code="UNAUTHORIZED_INTERNAL_SERVICE",
        )

    # 2. Check User JWT Bearer Token
    if auth_header and auth_header.credentials:
        current_user = verify_supabase_jwt(auth_header.credentials)
        try:
            user_uuid = UUID(current_user.id)
        except ValueError:
            raise ValidationException("Invalid user identity format.")

        stmt = select(OrganizationMember).where(
            OrganizationMember.organization_id == organization_id,
            OrganizationMember.user_id == user_uuid,
        )
        result = await db.execute(stmt)
        membership = result.scalar_one_or_none()
        if not membership or membership.role not in ["owner", "admin", "counselor"]:
            raise ForbiddenException(message="Access denied: Operation requires staff role.")
        return membership

    raise UnauthorizedException("Authentication required: Provide Bearer JWT or X-Internal-Service-Key.")


async def require_org_member_or_service_key(
    organization_id: UUID,
    x_internal_service_key: Optional[str] = Header(None, alias="X-Internal-Service-Key"),
    auth_header: Optional[HTTPAuthorizationCredentials] = Depends(security_scheme),
    db: AsyncSession = Depends(get_db),
):
    """
    Dual-auth dependency for reading calls/leads and voice preview:
    1. Service-to-Service: Allows via X-Internal-Service-Key.
    2. Frontend User: Allows any member (owner, admin, counselor, viewer) via Bearer JWT.
    """
    import secrets
    from app.core.config import settings
    from app.core.exceptions import AppException, ForbiddenException, ValidationException
    from app.db.models.organization import OrganizationMember
    from sqlalchemy import select
    from fastapi import status

    if x_internal_service_key:
        expected_key = settings.INTERNAL_SERVICE_KEY
        if expected_key and secrets.compare_digest(x_internal_service_key, expected_key):
            return True
        raise AppException(
            message="Invalid or missing X-Internal-Service-Key header.",
            status_code=status.HTTP_401_UNAUTHORIZED,
            error_code="UNAUTHORIZED_INTERNAL_SERVICE",
        )

    if auth_header and auth_header.credentials:
        current_user = verify_supabase_jwt(auth_header.credentials)
        try:
            user_uuid = UUID(current_user.id)
        except ValueError:
            raise ValidationException("Invalid user identity format.")

        stmt = select(OrganizationMember).where(
            OrganizationMember.organization_id == organization_id,
            OrganizationMember.user_id == user_uuid,
        )
        result = await db.execute(stmt)
        membership = result.scalar_one_or_none()
        if not membership:
            raise ForbiddenException(message="Access denied: Not an organization member.")
        return membership

    raise UnauthorizedException("Authentication required: Provide Bearer JWT or X-Internal-Service-Key.")

