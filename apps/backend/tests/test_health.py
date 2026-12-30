"""
Edu-Voice-Ai — Health & Readiness Endpoint Tests
"""

import pytest
from httpx import AsyncClient
from app.core.config import settings


@pytest.mark.asyncio
async def test_root_endpoint(client: AsyncClient):
    """Test root metadata endpoint."""
    response = await client.get("/")
    assert response.status_code == 200
    data = response.json()
    assert data["service"] == settings.PROJECT_NAME
    assert data["docs"] == f"{settings.API_V1_PREFIX}/docs"
    assert data["health"] == f"{settings.API_V1_PREFIX}/health"


@pytest.mark.asyncio
async def test_root_health_endpoint(client: AsyncClient):
    """Test top-level /health liveness probe."""
    response = await client.get("/health")
    assert response.status_code == 200
    data = response.json()
    assert data["status"] == "ok"
    assert data["service"] == settings.PROJECT_NAME


@pytest.mark.asyncio
async def test_health_endpoint(client: AsyncClient):
    """Test /api/v1/health liveness probe."""
    response = await client.get("/api/v1/health")
    assert response.status_code == 200
    data = response.json()
    assert data["status"] == "ok"
    assert data["service"] == settings.PROJECT_NAME
    assert "environment" in data


@pytest.mark.asyncio
async def test_readiness_endpoint(client: AsyncClient):
    """Test /api/v1/health/ready readiness probe."""
    response = await client.get("/api/v1/health/ready")
    assert response.status_code == 200
    data = response.json()
    assert "status" in data
    assert "database" in data
    assert "details" in data
