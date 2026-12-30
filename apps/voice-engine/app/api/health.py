"""Healthcheck, liveness, and telemetry endpoints."""
from fastapi import APIRouter
from app.session.manager import get_session_manager
from app.metrics.events import MetricsCollector

router = APIRouter(tags=["Health & Telemetry"])


@router.get("/health")
async def health_check():
    """Service health and liveness probe."""
    manager = get_session_manager()
    active_sessions = await manager.active_session_count()
    return {
        "status": "healthy",
        "service": "VoiceKing-Live",
        "active_sessions": active_sessions
    }


@router.get("/ready")
async def readiness_check():
    """200 once the startup voice warm-up has finished (deploys wait for this before calling it done)."""
    from fastapi.responses import JSONResponse
    from app.tts.warmup import STATE, is_ready
    body = {"ready": is_ready(), "warmed": STATE["warmed"], "total": STATE["total"]}
    return JSONResponse(body, status_code=200 if body["ready"] else 503)


@router.get("/metrics")
async def get_metrics():
    """Retrieve turn latency percentiles and performance metrics."""
    tracker = MetricsCollector.get_tracker()
    return tracker.calculate_percentiles()
