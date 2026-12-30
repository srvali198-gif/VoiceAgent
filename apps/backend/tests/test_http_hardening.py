"""Security headers, body size limits, rate limits, strict CORS and trusted client IPs."""

import re

import pytest
from fastapi import FastAPI, Request
from fastapi.testclient import TestClient
from pydantic import ValidationError

from app.core.config import Settings, settings
from app.core.http_hardening import (
    BodySizeLimitMiddleware,
    RateLimitMiddleware,
    RateLimitRule,
    SecurityHeadersMiddleware,
    client_ip,
)
from app.main import app


def test_security_headers_on_api_responses():
    with TestClient(app) as client:
        resp = client.get("/health")
    assert resp.headers["x-content-type-options"] == "nosniff"
    assert resp.headers["x-frame-options"] == "DENY"
    assert resp.headers["referrer-policy"] == "no-referrer"
    assert "default-src 'none'" in resp.headers["content-security-policy"]


def test_docs_page_keeps_working_without_api_csp():
    with TestClient(app) as client:
        resp = client.get(f"{settings.API_V1_PREFIX}/docs")
    assert resp.status_code == 200
    assert "content-security-policy" not in resp.headers


def test_hsts_only_when_enabled():
    inner = FastAPI()

    @inner.get("/x")
    async def x():
        return {"ok": True}

    with TestClient(SecurityHeadersMiddleware(inner, enable_hsts=True)) as client:
        assert "max-age=31536000" in client.get("/x").headers["strict-transport-security"]
    with TestClient(SecurityHeadersMiddleware(inner, enable_hsts=False)) as client:
        assert "strict-transport-security" not in client.get("/x").headers


def _echo_app() -> FastAPI:
    inner = FastAPI()

    @inner.post("/{path:path}")
    async def echo(request: Request):
        return {"size": len(await request.body())}

    return inner


def test_body_limit_by_content_length_and_by_stream():
    limited = BodySizeLimitMiddleware(
        _echo_app(), default_limit=100, large_limit=1000, large_paths=re.compile(r"/upload$")
    )
    with TestClient(limited) as client:
        assert client.post("/json", content=b"x" * 100).status_code == 200
        assert client.post("/json", content=b"x" * 101).status_code == 413
        assert client.post("/upload", content=b"x" * 900).status_code == 200
        assert client.post("/upload", content=b"x" * 1001).status_code == 413

        def chunks():
            for _ in range(5):
                yield b"x" * 50

        assert client.post("/json", content=chunks()).status_code == 413


def test_backend_rejects_oversized_json_with_413():
    with TestClient(app) as client:
        resp = client.post(
            "/api/v1/public/demo/outbound-call",
            content=b"{" + b" " * (settings.MAX_REQUEST_BODY_BYTES + 10) + b"}",
            headers={"content-type": "application/json"},
        )
    assert resp.status_code == 413
    assert resp.json()["error"]["code"] == "PAYLOAD_TOO_LARGE"


def test_rate_limit_per_client_with_retry_after():
    now = [0.0]
    inner = FastAPI()

    @inner.get("/public/thing")
    async def thing():
        return {"ok": True}

    limited = RateLimitMiddleware(
        inner, [RateLimitRule("public", re.compile(r"^/public/"), limit=3, window_seconds=60)], clock=lambda: now[0]
    )
    with TestClient(limited) as client:
        for _ in range(3):
            assert client.get("/public/thing", headers={"x-forwarded-for": "1.1.1.1"}).status_code == 200
        blocked = client.get("/public/thing", headers={"x-forwarded-for": "1.1.1.1"})
        assert blocked.status_code == 429 and int(blocked.headers["retry-after"]) >= 1
        # Another client is unaffected; spoofing a leading address does not reset the limit.
        assert client.get("/public/thing", headers={"x-forwarded-for": "2.2.2.2"}).status_code == 200
        assert client.get("/public/thing", headers={"x-forwarded-for": "9.9.9.9, 1.1.1.1"}).status_code == 429
        now[0] = 61.0
        assert client.get("/public/thing", headers={"x-forwarded-for": "1.1.1.1"}).status_code == 200


def test_client_ip_uses_last_forwarded_entry():
    scope = {"headers": [(b"x-forwarded-for", b"6.6.6.6, 203.0.113.7")], "client": ("172.17.0.1", 1)}
    assert client_ip(scope) == "203.0.113.7"
    assert client_ip({"headers": [], "client": ("10.0.0.5", 1)}) == "10.0.0.5"


def test_cors_allows_configured_origin_only():
    origin = settings.CORS_ORIGINS[0]
    with TestClient(app) as client:
        ok = client.options("/health", headers={"Origin": origin, "Access-Control-Request-Method": "GET"})
        bad = client.options("/health", headers={"Origin": "https://evil.example", "Access-Control-Request-Method": "GET"})
    assert ok.headers.get("access-control-allow-origin") == origin
    assert "access-control-allow-origin" not in bad.headers


def test_production_rejects_wildcard_cors():
    with pytest.raises(ValidationError, match="CORS_ORIGINS"):
        Settings(
            _env_file=None,
            ENVIRONMENT="production",
            SUPABASE_URL="https://example-project.supabase.co",
            DATABASE_URL="postgresql+asyncpg://app:pw@db.example.internal:5432/app",
            INTERNAL_SERVICE_KEY="k" * 32,
            CORS_ORIGINS=["*"],
        )
