"""
Edu-Voice-Ai — Backend Test Fixtures & Mock Helpers
"""

import os
import sys
from datetime import datetime, timedelta, timezone
from typing import AsyncGenerator
from uuid import uuid4
import jwt
import pytest
from httpx import AsyncClient, ASGITransport

# Add backend directory to sys.path
sys.path.insert(0, os.path.abspath(os.path.join(os.path.dirname(__file__), "..")))

from app.main import app
from app.core.config import settings
from app.core.security import AuthenticatedUser
from app.dependencies.auth import get_current_user
from app.db.session import get_db


from cryptography.hazmat.primitives.asymmetric import ec
from app.core import security as _security

# Tests sign tokens with a throwaway ES256 key pair and stub out the JWKS lookup,
# so no network access to Supabase is needed.
TEST_SUPABASE_URL = "https://testproject.supabase.co"
TEST_ISSUER = f"{TEST_SUPABASE_URL}/auth/v1"
_TEST_PRIVATE_KEY = ec.generate_private_key(ec.SECP256R1())
_TEST_PUBLIC_KEY = _TEST_PRIVATE_KEY.public_key()
settings.SUPABASE_URL = TEST_SUPABASE_URL
_security.get_signing_key = lambda token: _TEST_PUBLIC_KEY


def create_test_jwt(
    user_id: str = str(uuid4()),
    email: str = "test@eduvoice.ai",
    role: str = "authenticated",
    expires_in_seconds: int = 3600,
) -> str:
    """Generates a valid Supabase-compatible JWT signed with the ES256 test key."""
    now = datetime.now(timezone.utc)
    payload = {
        "sub": user_id,
        "email": email,
        "role": role,
        "aud": "authenticated",
        "iss": TEST_ISSUER,
        "iat": int(now.timestamp()),
        "exp": int((now + timedelta(seconds=expires_in_seconds)).timestamp()),
        "user_metadata": {"full_name": "Test User", "avatar_url": "https://avatar.com/test"},
        "app_metadata": {"provider": "email"},
    }
    return jwt.encode(payload, _TEST_PRIVATE_KEY, algorithm="ES256", headers={"kid": "test-key"})


import pytest_asyncio

@pytest_asyncio.fixture
async def client() -> AsyncGenerator[AsyncClient, None]:
    """Provides an AsyncClient for testing FastAPI endpoints."""
    transport = ASGITransport(app=app)
    async with AsyncClient(transport=transport, base_url="http://test") as ac:
        yield ac


@pytest.fixture
def auth_headers() -> dict:
    """Returns valid Authorization Bearer headers with a test user."""
    token = create_test_jwt()
    return {"Authorization": f"Bearer {token}"}
