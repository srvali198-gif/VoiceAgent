"""Supabase access tokens: only ES256 tokens signed by the project key, for this issuer and audience."""

from datetime import datetime, timedelta, timezone
from uuid import uuid4

import jwt
import pytest
from cryptography.hazmat.primitives.asymmetric import ec

from app.core.exceptions import UnauthorizedException
from app.core.security import verify_supabase_jwt
from tests.conftest import TEST_ISSUER, _TEST_PRIVATE_KEY, create_test_jwt


def _claims(**overrides):
    now = datetime.now(timezone.utc)
    claims = {
        "sub": str(uuid4()),
        "email": "staff@example.edu",
        "role": "authenticated",
        "aud": "authenticated",
        "iss": TEST_ISSUER,
        "iat": int(now.timestamp()),
        "exp": int((now + timedelta(hours=1)).timestamp()),
    }
    claims.update(overrides)
    return claims


def test_valid_token_is_accepted():
    user = verify_supabase_jwt(create_test_jwt(email="staff@example.edu"))
    assert user.email == "staff@example.edu"


@pytest.mark.parametrize("token_factory", [
    pytest.param(lambda: "", id="empty"),
    pytest.param(lambda: "not-a-jwt", id="garbage"),
    pytest.param(lambda: jwt.encode(_claims(), ec.generate_private_key(ec.SECP256R1()), algorithm="ES256"), id="other-key"),
    pytest.param(lambda: jwt.encode(_claims(), "shared-secret", algorithm="HS256"), id="hs256-alg-confusion"),
    pytest.param(lambda: jwt.encode(_claims(aud="anon"), _TEST_PRIVATE_KEY, algorithm="ES256"), id="wrong-audience"),
    pytest.param(lambda: jwt.encode(_claims(iss="https://evil.example/auth/v1"), _TEST_PRIVATE_KEY, algorithm="ES256"), id="wrong-issuer"),
    pytest.param(lambda: jwt.encode({k: v for k, v in _claims().items() if k != "exp"}, _TEST_PRIVATE_KEY, algorithm="ES256"), id="no-expiry"),
    pytest.param(lambda: create_test_jwt(expires_in_seconds=-60), id="expired"),
    pytest.param(lambda: create_test_jwt()[:-4] + "AAAA", id="tampered-signature"),
])
def test_bad_tokens_are_rejected(token_factory):
    with pytest.raises(UnauthorizedException):
        verify_supabase_jwt(token_factory())


@pytest.mark.asyncio
async def test_protected_route_rejects_bad_bearer_without_leaking_details(client):
    forged = jwt.encode(_claims(), "shared-secret", algorithm="HS256")
    resp = await client.get("/api/v1/me", headers={"Authorization": f"Bearer {forged}"})
    assert resp.status_code == 401
    assert forged not in resp.text and "Traceback" not in resp.text
