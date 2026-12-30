"""Edu-Voice-AI Backend Application Entrypoint."""

import logging
from collections.abc import AsyncGenerator
from contextlib import asynccontextmanager

from fastapi import FastAPI, WebSocket
from fastapi.middleware.cors import CORSMiddleware

import os
import sys

# Ensure backend root is on sys.path for app module imports
backend_dir = os.path.abspath(os.path.join(os.path.dirname(__file__), ".."))
if backend_dir not in sys.path:
    sys.path.insert(0, backend_dir)

from fastapi.exceptions import RequestValidationError
from starlette.exceptions import HTTPException as StarletteHTTPException

from app.api.v1.router import api_v1_router
from app.core.exceptions import (
    AppException,
    app_exception_handler,
    http_exception_handler,
    validation_exception_handler,
)
from backend.app.api.v1.health import router as health_router
from backend.app.services.telephony.gateway import WebSocketAudioGateway
from backend.app.services.telephony.session_manager import get_realtime_session_manager

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s [%(levelname)s] %(name)s: %(message)s",
)
logger = logging.getLogger("edu_voice_ai")


@asynccontextmanager
async def app_lifespan(app_instance: FastAPI) -> AsyncGenerator[None, None]:
    """Application lifespan context manager for startup and graceful shutdown."""
    from backend.app.services.telephony.config import get_telephony_settings

    settings = get_telephony_settings()
    exotel_report = settings.get_exotel_status_report()
    logger.info(
        "Exotel configuration: %s | Exotel account: %s | Exotel API credentials: %s | Exotel Exophone: %s",
        exotel_report["exotel_configuration"],
        exotel_report["exotel_account"],
        exotel_report["exotel_api_credentials"],
        exotel_report["exotel_exophone"],
    )

    manager = get_realtime_session_manager()
    logger.info("Initializing Voice Gateway background pruners...")
    manager.reset_shutdown_state()
    manager.start_cleanup_loop()

    yield

    logger.info("Gracefully shutting down Voice Gateway...")
    await manager.close_all(reason="server_shutdown")
    manager.stop_cleanup_loop()
    logger.info("Voice Gateway shutdown complete.")


def create_app() -> FastAPI:
    """FastAPI application factory."""
    application = FastAPI(
        title="Edu-Voice-AI Gateway & Backend",
        description="Multi-tenant AI communication SaaS platform for educational institutions.",
        version="0.1.0",
        lifespan=app_lifespan,
    )

    # Configure CORS with explicit allowed origins
    from app.core.config import Settings
    core_settings = Settings()
    cors_origins = [
        "http://localhost:3000",
        "http://127.0.0.1:3000",
        "https://callwise.in",
        "https://gateway.callwise.in",
    ]
    if hasattr(core_settings, "CORS_ORIGINS") and core_settings.CORS_ORIGINS:
        cors_origins = list(set(cors_origins + list(core_settings.CORS_ORIGINS)))

    application.add_middleware(
        CORSMiddleware,
        allow_origins=cors_origins,
        allow_credentials=True,
        allow_methods=["*"],
        allow_headers=["*"],
    )

    # Register custom AppException Handler (preserve FastAPI standard HTTPException schema)
    application.add_exception_handler(AppException, app_exception_handler)

    # Mount Root Health probes
    application.include_router(health_router, tags=["Health"])

    # Mount Master API v1 Router (aggregates all domain sub-routers under /api/v1)
    application.include_router(api_v1_router, prefix="/api/v1")

    @application.get("/", tags=["Root"])
    async def root_info():
        """Root metadata endpoint."""
        return {
            "project": "Edu-Voice-Ai",
            "service": "FastAPI Backend",
            "api_v1": "/api/v1",
            "docs": "/docs",
            "health": "/api/v1/health",
        }

    # Realtime Voice Gateway WebSocket Endpoints
    async def _handle_gateway_ws(websocket: WebSocket, session_id: str | None = None) -> None:
        from backend.app.api.v1.telephony import get_phone_assignment_resolver
        from backend.app.services.telephony.config import get_telephony_settings
        from backend.app.services.telephony.routing.phone_assignment import (
            BackendPhoneAssignmentResolver,
        )

        settings_getter = application.dependency_overrides.get(
            get_telephony_settings, get_telephony_settings
        )
        active_settings = settings_getter()

        resolver_getter = application.dependency_overrides.get(
            get_phone_assignment_resolver, None
        )
        if resolver_getter is not None:
            if callable(resolver_getter):
                try:
                    resolver = resolver_getter(settings=active_settings)
                except TypeError:
                    resolver = resolver_getter()
            else:
                resolver = resolver_getter
        else:
            resolver = BackendPhoneAssignmentResolver(settings=active_settings)

        gw = WebSocketAudioGateway(
            settings=active_settings,
            phone_assignment_resolver=resolver,
        )
        await gw.handle_stream(websocket=websocket, session_id=session_id)

    @application.websocket("/ws/telephony/stream/{session_id}")
    async def websocket_stream_session_endpoint(
        websocket: WebSocket,
        session_id: str,
    ) -> None:
        """Realtime WebSocket Audio Streaming Gateway Endpoint with session_id."""
        await _handle_gateway_ws(websocket=websocket, session_id=session_id)

    @application.websocket("/ws/telephony/stream")
    async def websocket_stream_direct_endpoint(
        websocket: WebSocket,
    ) -> None:
        """Realtime WebSocket Audio Streaming Gateway Endpoint for direct carrier streams."""
        await _handle_gateway_ws(websocket=websocket, session_id=None)

    @application.websocket("/ws/telephony/exotel")
    async def websocket_exotel_direct_endpoint(
        websocket: WebSocket,
    ) -> None:
        """Realtime WebSocket Audio Streaming Gateway Endpoint for direct Exotel Voicebot."""
        await _handle_gateway_ws(websocket=websocket, session_id=None)

    return application


app = create_app()
