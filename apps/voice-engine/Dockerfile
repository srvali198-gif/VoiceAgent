# ==============================================================================
# Callwise Voice Engine — Production & Local Dockerfile
# Base: Python 3.12 Slim (Debian Bookworm)
# Security: Non-root user, multi-stage build structure, zero baked secrets
# Container Port: configurable via $PORT (defaults to 8000)
# ==============================================================================

FROM python:3.12-slim-bookworm AS base

# Prevent Python from writing .pyc files and enable unbuffered streaming logs
ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PYTHONFAULTHANDLER=1 \
    PIP_NO_CACHE_DIR=1 \
    PIP_DISABLE_PIP_VERSION_CHECK=1

# Install system dependencies required for audio processing (libsndfile) and healthcheck (curl)
RUN apt-get update && apt-get install -y --no-install-recommends \
    curl \
    libsndfile1 \
    ca-certificates \
    && rm -rf /var/lib/apt/lists/*

# Create dedicated non-root application user and group
RUN groupadd -g 10001 appgroup && \
    useradd -u 10001 -g appgroup -s /bin/bash -m appuser

# Set working directory
WORKDIR /app

# Install Python dependencies first for optimal Docker layer caching
COPY requirements.txt pyproject.toml readme.md /app/
COPY vendor/flatbuffers-25.12.19-py2.py3-none-any.whl /app/vendor/
COPY vendor/onnxruntime-1.31.1-cp312-cp312-manylinux_2_28_x86_64.whl /app/vendor/
RUN printf '%s  %s\n' '7634f50c427838bb021c2d66a3d1168e9d199b0607e6329399f04846d42e20b4' '/app/vendor/flatbuffers-25.12.19-py2.py3-none-any.whl' | sha256sum -c - \
    && printf '%s  %s\n' '1f3dea47f2f0e5117c2404cea7d21fd253ae7836a3bf167a501cdfbb2600d536' '/app/vendor/onnxruntime-1.31.1-cp312-cp312-manylinux_2_28_x86_64.whl' | sha256sum -c - \
    && python -m pip install --no-cache-dir --no-deps /app/vendor/flatbuffers-25.12.19-py2.py3-none-any.whl \
    && python -m pip install --no-cache-dir --no-deps /app/vendor/onnxruntime-1.31.1-cp312-cp312-manylinux_2_28_x86_64.whl \
    && python -m pip install --no-cache-dir --timeout=300 --retries=10 -r requirements.txt

# Copy application source code, configuration templates, and runtime assets
COPY --chown=appuser:appgroup app /app/app
COPY --chown=appuser:appgroup assets /app/assets
COPY --chown=appuser:appgroup configs /app/configs
COPY --chown=appuser:appgroup REVISION /app/REVISION

# Set permissions for non-root execution
RUN chown -R appuser:appgroup /app

# Switch to non-root runtime user
USER appuser

# Container runtime configuration defaults
ENV HOST=0.0.0.0 \
    PORT=8000 \
    APP_ENV=production \
    ENVIRONMENT=production \
    DEBUG=false \
    LOG_LEVEL=INFO \
    VAD_PROVIDER=silero \
    STT_PROVIDER=sarvam \
    TTS_PROVIDER=sarvam \
    LLM_PROVIDER=sarvam

# Expose internal container port
EXPOSE 8000

# Application readiness health check
HEALTHCHECK --interval=15s --timeout=5s --start-period=10s --retries=3 \
    CMD curl -f http://127.0.0.1:${PORT:-8000}/health || exit 1

# Start ASGI server using python -m app.main to honor all settings and PORT
CMD ["sh", "-c", "exec uvicorn app.main:app --host ${HOST:-0.0.0.0} --port ${PORT:-8000} --workers 1"]

