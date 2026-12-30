"""
Edu-Voice-Ai - Unified Health, Readiness & Metrics Router
Combines Database Health, Voice Engine Health, and Gateway Metrics.
"""

from typing import Annotated, Any
from fastapi import APIRouter, Depends, HTTPException, status
from pydantic import BaseModel, Field

from app.core.config import settings
from app.db.session import check_database_health
from app.services.voice_engine import voice_engine_client
from app.schemas.health import HealthResponse as BaseHealthResponse, ReadinessResponse as BaseReadinessResponse

# Yasin Gateway Telephony Settings & Metrics (Optional if running in standalone backend)
try:
    from app.services.telephony.config import TelephonySettings, get_telephony_settings
    from app.services.telephony.metrics import get_gateway_metrics
    from app.services.telephony.session_manager import get_realtime_session_manager
    HAS_TELEPHONY = True
except ImportError:
    HAS_TELEPHONY = False

router = APIRouter(prefix="/health", tags=["Health"])


@router.get("", response_model=BaseHealthResponse, status_code=status.HTTP_200_OK)
async def get_health() -> BaseHealthResponse:
    """Basic liveness probe to verify FastAPI application is running."""
    return BaseHealthResponse(
        status="ok",
        service=settings.PROJECT_NAME,
        version=settings.VERSION,
        environment=settings.ENVIRONMENT,
    )


@router.get("/ready", response_model=BaseReadinessResponse, status_code=status.HTTP_200_OK)
async def get_readiness() -> BaseReadinessResponse:
    """Readiness probe checking DB and external Voice Engine connection."""
    db_ok = await check_database_health()
    ve_ok = await voice_engine_client.check_health()

    is_ready = db_ok and ve_ok
    status_code = status.HTTP_200_OK if is_ready else status.HTTP_503_SERVICE_UNAVAILABLE

    return BaseReadinessResponse(
        status="ready" if is_ready else "degraded",
        database=db_ok,
        voice_engine=ve_ok,
    )


@router.get("/metrics", summary="Telephony Gateway Metrics")
async def get_telephony_metrics() -> dict[str, Any]:
    """Retrieve operational metrics for the realtime telephony gateway."""
    if not HAS_TELEPHONY:
        return {"status": "ok", "telephony": "not_loaded"}
    metrics = get_gateway_metrics()
    session_manager = get_realtime_session_manager()
    active_sessions = session_manager.get_active_session_count()

    snapshot = metrics.get_snapshot()
    snapshot["active_sessions"] = active_sessions
    return snapshot
