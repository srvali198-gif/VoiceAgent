"""Main FastAPI application entrypoint for Callwise Voice Engine."""
import os
from contextlib import asynccontextmanager
from fastapi import FastAPI
from fastapi.middleware.cors import CORSMiddleware
from app.api.health import router as health_router
from app.api.websocket import router as ws_router
from app.core.config import CALLWISE_DOMAIN, get_settings
from app.core.logging import configure_logging, get_logger

settings = get_settings()
configure_logging(level=settings.log_level)
logger = get_logger("main")


@asynccontextmanager
async def lifespan(app: FastAPI):
    """Application startup and shutdown hooks."""
    import asyncio
    if settings.is_production and not settings.configured_service_key:
        raise RuntimeError("Production requires INTERNAL_SERVICE_KEY")
    logger.info("Initializing Callwise Realtime Voice Engine...")
    logger.info(
        f"[CONFIG] STT model: {settings.stt_model} | LLM model: {settings.llm_model} | TTS model: {settings.tts_model} | Supported languages: {', '.join(settings.supported_languages)}"
    )
    # Load the graph before accepting calls instead of blocking the first WebSocket.
    from app.vad.silero import SileroVADProvider
    await asyncio.to_thread(SileroVADProvider)
    # Initialize TTS deduplication cache
    from app.tts.cache import TTSCacheManager
    TTSCacheManager.initialize(disk_cache_dir=os.getenv("TTS_CACHE_DIR", "data/tts_cache"))

    # Provider canary every 10 min + record the generic fallback clips once while the provider works.
    if settings.sarvam_api_key and os.getenv("SERVICE_CANARY", "true").lower() != "false":
        from app.core.service_health import canary_loop, make_missing_fallback_clips
        asyncio.create_task(canary_loop(settings))

        async def _clips():
            try:
                from app.tts.sarvam import SarvamTTSProvider
                tts = SarvamTTSProvider(api_key=settings.sarvam_api_key, model=settings.tts_model,
                                        default_speaker=settings.get_speaker_for_language("en-IN"),
                                        telugu_speaker=settings.get_speaker_for_language("te-IN"),
                                        pace=settings.tts_pace, telugu_pace=settings.tts_telugu_pace)
                n = await make_missing_fallback_clips(tts)
                if n:
                    logger.info(f"[FALLBACK_AUDIO] recorded {n} fallback clips")
            except Exception as e:
                logger.warning(f"[FALLBACK_AUDIO] {e}")
        asyncio.create_task(_clips())

    # Re-make the most used phrases in the background; /ready turns 200 when done (calls are served meanwhile).
    from app.tts.warmup import STATE, run_startup_warmup
    if settings.sarvam_api_key and os.getenv("STARTUP_WARMUP", "true").lower() != "false":
        asyncio.create_task(run_startup_warmup(settings))
    else:
        STATE["done"] = True

    # Optional background warm-up of FastRouter TTS cache (default disabled to prevent cost explosion)
    if settings.enable_startup_tts_precache:
        try:
            from app.tts.sarvam import SarvamTTSProvider
            from app.pipeline.engine import SpeechToSpeechEngine
            tts = SarvamTTSProvider(api_key=settings.sarvam_api_key, model=settings.tts_model, default_speaker=settings.tts_speaker, voice_id=settings.voice_id)
            asyncio.create_task(SpeechToSpeechEngine.warmup_fast_query_cache(tts))
        except Exception as e:
            logger.warning(f"Failed to trigger FastRouter TTS pre-caching: {e}")
    else:
        logger.info("[FAST_CACHE] Startup live API TTS pre-caching is disabled (on-demand caching enabled)")
    yield
    logger.info("Shutting down Callwise Realtime Voice Engine...")


app = FastAPI(
    title="VoiceKing-Live",
    description="Low-latency S2S Voice Engine with Silero VAD, Sarvam STT/TTS, Sarvam-105B LLM, RAG & Barge-In",
    contact={"name": "Callwise", "url": f"https://{CALLWISE_DOMAIN}"},
    version="0.1.0",
    lifespan=lifespan
)

# CORS middleware for local frontend/test clients
app.add_middleware(
    CORSMiddleware,
    allow_origins=[f"https://{CALLWISE_DOMAIN}", f"https://www.{CALLWISE_DOMAIN}", "http://localhost:3100", "http://127.0.0.1:3100"],
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)

# Attach routers
app.include_router(health_router)
app.include_router(ws_router)
from app.api.voice_library import router as voice_library_router
app.include_router(voice_library_router)



if __name__ == "__main__":
    import uvicorn
    uvicorn.run("app.main:app", host=settings.host, port=settings.port, reload=settings.debug)
