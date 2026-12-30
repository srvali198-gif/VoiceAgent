"""
Edu-Voice-Ai — Structured Backend Logging
Provides safe, uniform logging without leaking secrets or auth tokens.
"""

import logging
import sys
from app.core.config import settings
from app.core.request_context import RequestIdLogFilter, SensitiveDataLogFilter


def setup_logging() -> None:
    """Configures application-wide logging formats and log levels."""
    log_level = logging.DEBUG if settings.DEBUG else logging.INFO

    logging_format = (
        "%(asctime)s | %(levelname)-8s | rid=%(request_id)s | %(name)s:%(funcName)s:%(lineno)d - %(message)s"
    )

    handler = logging.StreamHandler(sys.stdout)
    # Every record gets the request id, and phone numbers / tokens / secret keys are masked
    # no matter which module or library logged them.
    handler.addFilter(RequestIdLogFilter())
    handler.addFilter(SensitiveDataLogFilter())

    logging.basicConfig(
        level=log_level,
        format=logging_format,
        handlers=[handler],
    )
    # If logging was configured earlier (e.g. by uvicorn), basicConfig is a no-op: still
    # attach the filters to whatever handlers the root logger has.
    for existing in logging.getLogger().handlers:
        for log_filter in (RequestIdLogFilter, SensitiveDataLogFilter):
            if not any(isinstance(f, log_filter) for f in existing.filters):
                existing.addFilter(log_filter())

    # Silence overly verbose external loggers
    logging.getLogger("uvicorn.access").setLevel(logging.INFO)
    logging.getLogger("asyncio").setLevel(logging.WARNING)
    logging.getLogger("httpx").setLevel(logging.WARNING)


def get_logger(name: str = "edu_voice_backend") -> logging.Logger:
    """Returns a named logger instance."""
    return logging.getLogger(name)


logger = logging.getLogger("edu_voice_backend")
