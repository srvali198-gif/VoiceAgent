"""
Edu-Voice-Ai — Multi-Tenant Isolation & RBAC Authorization Tests
"""

from uuid import uuid4
from datetime import datetime
import pytest
from httpx import AsyncClient
from app.main import app
from app.core.security import AuthenticatedUser
from app.dependencies.auth import get_current_user
from app.dependencies.tenant import get_tenant_membership
from app.db.models.organization import OrganizationMember, Organization
from app.db.session import get_db
from app.core.exceptions import TenantAccessDeniedException, ForbiddenException


@pytest.mark.asyncio
async def test_cross_tenant_access_denied(client: AsyncClient):
    """
    Simulates User from Org A attempting to access Org B.
    Should be rejected with 403 TENANT_ACCESS_DENIED.
    """
    user_id = str(uuid4())
    org_b_id = uuid4()

    async def mock_get_current_user():
        return AuthenticatedUser(id=user_id, email="user_a@institution.edu", role="authenticated")

    class MockResult:
        def scalar_one_or_none(self):
            return None

    class MockSession:
        async def execute(self, stmt, *args, **kwargs):
            return MockResult()

    async def mock_get_db():
        yield MockSession()

    app.dependency_overrides[get_current_user] = mock_get_current_user
    app.dependency_overrides[get_db] = mock_get_db

    # Attempting to access Org B (where no membership exists in db)
    response = await client.get(f"/api/v1/organizations/{org_b_id}")
    assert response.status_code == 403
    data = response.json()
    assert data["success"] is False
    assert data["error"]["code"] == "TENANT_ACCESS_DENIED"

    app.dependency_overrides.clear()


@pytest.mark.asyncio
async def test_rbac_counselor_denied_admin_endpoint(client: AsyncClient):
    """
    Simulates a Counselor attempting an Admin-only operation (updating org settings).
    Should be rejected with 403 FORBIDDEN.
    """
    user_id = uuid4()
    org_id = uuid4()

    async def mock_get_current_user():
        return AuthenticatedUser(id=str(user_id), email="counselor@institution.edu", role="authenticated")

    # Mock tenant membership with 'counselor' role
    async def mock_get_tenant_membership():
        return OrganizationMember(
            id=uuid4(),
            organization_id=org_id,
            user_id=user_id,
            role="counselor",
            created_at=datetime.now(),
        )

    app.dependency_overrides[get_current_user] = mock_get_current_user
    app.dependency_overrides[get_tenant_membership] = mock_get_tenant_membership

    # Patch org settings (requires owner or admin)
    response = await client.patch(
        f"/api/v1/organizations/{org_id}",
        json={"name": "New Institute Name"},
    )
    assert response.status_code == 403
    data = response.json()
    assert data["success"] is False
    assert data["error"]["code"] == "FORBIDDEN"
    assert "owner, admin" in data["error"]["message"]

    app.dependency_overrides.clear()


@pytest.mark.asyncio
async def test_rbac_viewer_denied_agent_creation(client: AsyncClient):
    """
    Simulates a Viewer attempting to create an Admission AI agent.
    Should be rejected with 403 FORBIDDEN.
    """
    user_id = uuid4()
    org_id = uuid4()

    async def mock_get_current_user():
        return AuthenticatedUser(id=str(user_id), email="viewer@institution.edu", role="authenticated")

    async def mock_get_tenant_membership():
        return OrganizationMember(
            id=uuid4(),
            organization_id=org_id,
            user_id=user_id,
            role="viewer",
            created_at=datetime.now(),
        )

    app.dependency_overrides[get_current_user] = mock_get_current_user
    app.dependency_overrides[get_tenant_membership] = mock_get_tenant_membership

    # The create-agent route checks the role itself (require_org_staff_or_service_key):
    # it verifies the JWT and loads the membership from the database. Feed it a valid
    # user and a database that returns the viewer membership.
    viewer = await mock_get_tenant_membership()

    class ViewerResult:
        def scalar_one_or_none(self):
            return viewer

    class ViewerSession:
        async def execute(self, stmt, *args, **kwargs):
            return ViewerResult()

    async def mock_get_db():
        yield ViewerSession()

    app.dependency_overrides[get_db] = mock_get_db

    from unittest.mock import patch

    try:
        with patch(
            "app.dependencies.auth.verify_supabase_jwt",
            return_value=AuthenticatedUser(id=str(user_id), email="viewer@institution.edu", role="authenticated"),
        ):
            response = await client.post(
                f"/api/v1/organizations/{org_id}/agents",
                json={"name": "Maya Admission AI", "agent_type": "admission_ai"},
                headers={"Authorization": "Bearer viewer_token"},
            )
        assert response.status_code == 403
        data = response.json()
        assert data["success"] is False
        assert data["error"]["code"] == "FORBIDDEN"
    finally:
        app.dependency_overrides.clear()


@pytest.mark.asyncio
async def test_two_orgs_tenant_isolation_boundary(client: AsyncClient):
    """
    Explicit two-tenant isolation verification:
    User A is an Admin in Org A.
    User A attempts to access Org B's resources.
    The tenant layer must reject the request with 403 TENANT_ACCESS_DENIED.
    """
    user_a_id = uuid4()
    org_a_id = uuid4()
    org_b_id = uuid4()

    async def mock_get_current_user():
        return AuthenticatedUser(id=str(user_a_id), email="admin@org-a.edu", role="authenticated")

    class MockSession:
        async def execute(self, stmt, *args, **kwargs):
            class R:
                def scalar_one_or_none(self):
                    return None  # No membership in Org B
            return R()

    async def mock_get_db():
        yield MockSession()

    app.dependency_overrides[get_current_user] = mock_get_current_user
    app.dependency_overrides[get_db] = mock_get_db

    from tests.conftest import create_test_jwt
    token_a = create_test_jwt(user_id=str(user_a_id))

    # User A tries to list Org B calls with a valid signed token
    res = await client.get(f"/api/v1/organizations/{org_b_id}/calls", headers={"Authorization": f"Bearer {token_a}"})
    assert res.status_code == 403
    data = res.json()
    assert data["success"] is False
    assert data["error"]["code"] in ("TENANT_ACCESS_DENIED", "FORBIDDEN")

    app.dependency_overrides.clear()


@pytest.mark.asyncio
async def test_voice_preview_unconfigured_sarvam_key_returns_503(client: AsyncClient):
    """
    Verifies that calling voice preview without SARVAM_API_KEY configured
    returns a controlled HTTP 503 CONFIGURATION_ERROR without fallback or secret leak.
    """
    org_id = uuid4()
    user_id = uuid4()

    async def mock_get_current_user():
        return AuthenticatedUser(id=str(user_id), email="admin@org.edu", role="authenticated")

    async def mock_get_tenant_membership():
        return OrganizationMember(
            id=uuid4(),
            organization_id=org_id,
            user_id=user_id,
            role="admin",
            created_at=datetime.now(),
        )

    from tests.conftest import create_test_jwt
    from app.dependencies.auth import require_org_member_or_service_key
    token = create_test_jwt(user_id=str(user_id))

    app.dependency_overrides[get_current_user] = mock_get_current_user
    app.dependency_overrides[get_tenant_membership] = mock_get_tenant_membership
    app.dependency_overrides[require_org_member_or_service_key] = mock_get_tenant_membership

    # Ensure SARVAM_API_KEY is not set in environment or settings
    from app.core.config import settings
    import os
    orig_env = os.environ.pop("SARVAM_API_KEY", None)
    orig_setting = settings.SARVAM_API_KEY
    settings.SARVAM_API_KEY = ""

    try:
        res = await client.post(
            f"/api/v1/organizations/{org_id}/agents/preview-voice",
            json={"text": "Hello, testing voice preview.", "voice_id": "pooja"},
            headers={"Authorization": f"Bearer {token}"},
        )
        assert res.status_code == 503
        data = res.json()
        assert data["success"] is False
        assert data["error"]["code"] == "CONFIGURATION_ERROR"
        assert "Missing SARVAM_API_KEY" in data["error"]["message"]
    finally:
        if orig_env:
            os.environ["SARVAM_API_KEY"] = orig_env
        settings.SARVAM_API_KEY = orig_setting
        app.dependency_overrides.clear()
