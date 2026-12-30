"""
Edu-Voice-Ai - FastAPI Main Application Entrypoint
Orchestrates lifespan lifecycle, CORS, standardized error handlers, v1 API routing,
and live Telephony WebSocket Audio Gateway.
"""

from contextlib import asynccontextmanager
import logging
import re

from fastapi import FastAPI, Request, WebSocket
from fastapi.middleware.cors import CORSMiddleware
from fastapi.exceptions import RequestValidationError
from starlette.exceptions import HTTPException as StarletteHTTPException

from app.core.config import settings
from app.core.logging import setup_logging, logger
from app.core.request_context import RequestIdMiddleware
from app.core.http_hardening import (
    BodySizeLimitMiddleware,
    RateLimitMiddleware,
    RateLimitRule,
    SecurityHeadersMiddleware,
)
from app.core.exceptions import (
    AppException,
    app_exception_handler,
    http_exception_handler,
    validation_exception_handler,
    unhandled_exception_handler,
)
from app.api.v1.router import api_v1_router
from app.db.session import init_db, close_db, check_database_health
from app.services.callback_scheduler import (
    start_callback_scheduler_worker,
    stop_callback_scheduler_worker,
    get_callback_worker_health,
)


@asynccontextmanager
async def lifespan(app: FastAPI):
    """Application lifespan context manager for startup & shutdown."""
    setup_logging()
    logger.info("Initializing Edu-Voice-Ai Backend & Business API Services...")
    await init_db()
    await start_callback_scheduler_worker()
    yield
    logger.info("Shutting down Edu-Voice-Ai Backend & Business API Services...")
    await stop_callback_scheduler_worker()
    await close_db()


app = FastAPI(
    title=settings.PROJECT_NAME,
    version=settings.VERSION,
    openapi_url=f"{settings.API_V1_PREFIX}/openapi.json",
    docs_url=f"{settings.API_V1_PREFIX}/docs",
    redoc_url=f"{settings.API_V1_PREFIX}/redoc",
    lifespan=lifespan,
)

# CORS Middleware
if settings.CORS_ORIGINS:
    app.add_middleware(
        CORSMiddleware,
        allow_origins=[str(origin) for origin in settings.CORS_ORIGINS],
        allow_credentials=True,
        allow_methods=["GET", "POST", "PUT", "PATCH", "DELETE", "OPTIONS"],
        allow_headers=["Authorization", "Content-Type", "Accept", "X-Request-ID"],
        expose_headers=["X-Request-ID"],
    )

# Request body limits: small for JSON, larger only for the file-upload routes.
app.add_middleware(
    BodySizeLimitMiddleware,
    default_limit=settings.MAX_REQUEST_BODY_BYTES,
    large_limit=settings.MAX_UPLOAD_BODY_BYTES,
    large_paths=re.compile(r"(/knowledge/upload|/agents/transcribe-instruction|/outbound/lists)/?$"),
)

# Per-IP rate limits on the unauthenticated surface (public demo and provider webhooks).
app.add_middleware(
    RateLimitMiddleware,
    rules=[
        RateLimitRule("public_demo", re.compile(r"^/api/v1/public/demo/"), limit=30, window_seconds=60),
        RateLimitRule(
            "webhooks",
            re.compile(r"^/api/v1/internal/(whatsapp|razorpay)/webhook|/callbacks/exotel-status-webhook$"),
            limit=600,
            window_seconds=60,
        ),
    ],
)

# Security headers on every response (HSTS only in production, where HTTPS is guaranteed).
app.add_middleware(SecurityHeadersMiddleware, enable_hsts=settings.is_production)

# Request id on every HTTP response and log line (outermost)
app.add_middleware(RequestIdMiddleware)

# Exception handlers
app.add_exception_handler(AppException, app_exception_handler)
app.add_exception_handler(StarletteHTTPException, http_exception_handler)
app.add_exception_handler(RequestValidationError, validation_exception_handler)
app.add_exception_handler(Exception, unhandled_exception_handler)

# Include v1 master router
app.include_router(api_v1_router, prefix=settings.API_V1_PREFIX)


# ==============================================================================
# TELEPHONY REALTIME WEBSOCKET AUDIO GATEWAY
# ==============================================================================

@app.websocket("/ws/telephony/stream")
@app.websocket("/ws/telephony")
@app.websocket("/api/v1/telephony/exotel/stream")
@app.websocket("/ws/telephony/stream/{session_id}")
@app.websocket("/ws/telephony/{session_id}")
@app.websocket("/api/v1/telephony/exotel/stream/{session_id}")
async def handle_telephony_websocket(websocket: WebSocket, session_id: str | None = None):
    """Legacy telephony stream path; live audio is handled by the telephony gateway service.

    This used to call an undefined ``ws_gateway`` and crash with a NameError. It now closes
    the connection cleanly with a clear log line, so a misrouted stream is easy to spot.
    """
    logger.warning(
        "Telephony WebSocket reached the backend; audio streams are served by the gateway (port 8002)."
    )
    await websocket.close(code=1011)


@app.get("/")
async def root():
    return {
        "service": settings.PROJECT_NAME,
        "version": settings.VERSION,
        "docs": f"{settings.API_V1_PREFIX}/docs",
        "health": f"{settings.API_V1_PREFIX}/health",
    }


@app.get("/health", tags=["Health"])
async def root_health():
    """Top-level liveness probe for orchestrators and container healthchecks."""
    import datetime
    return {
        "status": "ok",
        "service": settings.PROJECT_NAME,
        "version": settings.VERSION,
        "environment": settings.ENVIRONMENT,
        "callback_worker": get_callback_worker_health(),
        "timestamp": datetime.datetime.now(datetime.timezone.utc).isoformat(),
    }


@app.get("/ready", tags=["Health"])
async def root_ready():
    """Top-level readiness probe for orchestrators and container healthchecks."""
    db_ok = await check_database_health()
    return {
        "status": "ready" if db_ok else "degraded",
        "service": settings.PROJECT_NAME,
        "database": db_ok,
        "callback_worker": get_callback_worker_health(),
    }


@app.get("/metrics", tags=["Health"])
async def root_metrics():
    """Top-level metrics snapshot for monitoring."""
    return {
        "service": settings.PROJECT_NAME,
        "status": "ok",
        "version": settings.VERSION,
    }
