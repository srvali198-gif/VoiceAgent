"""Re-make the most used phrases (greetings, openers) at startup, so the first caller after a restart or a
voice-setting change never waits on a cold cache. /ready reports when this is done."""
import asyncio
import time

from app.core.logging import get_logger

logger = get_logger("tts.warmup")

STATE = {"done": False, "started_at": None, "warmed": 0, "total": 0}
MAX_PHRASES = 80
MAX_SECONDS = 120.0


async def run_startup_warmup(settings) -> None:
    STATE["started_at"] = time.time()
    try:
        from app.tts.cache import TTSCacheManager
        from app.tts.sarvam import SarvamTTSProvider
        entries = TTSCacheManager.load_warm_list()[:MAX_PHRASES]
        STATE["total"] = len(entries)
        if not entries or not settings.sarvam_api_key:
            return
        tts = SarvamTTSProvider(
            api_key=settings.sarvam_api_key, model=settings.tts_model,
            default_speaker=settings.get_speaker_for_language("en-IN"),
            telugu_speaker=settings.get_speaker_for_language("te-IN"),
            voice_mode=settings.tts_voice_mode, min_chars=settings.tts_min_chars, max_chars=settings.tts_max_chars,
            pace=settings.tts_pace, telugu_pace=settings.tts_telugu_pace,
            telugu_output_gain=settings.tts_telugu_output_gain,
        )
        sem = asyncio.Semaphore(4)

        async def one(e):
            async with sem:
                if time.time() - STATE["started_at"] > MAX_SECONDS:
                    return
                try:
                    await tts.synthesize_text(e["text"], language_code=e["lang"], speaker=e.get("speaker"))
                    STATE["warmed"] += 1
                except Exception as ex:
                    logger.debug(f"[TTS_WARM] {ex}")

        await asyncio.gather(*(one(e) for e in entries))
    except Exception as e:
        logger.warning(f"[TTS_WARM] startup warm-up failed: {e}")
    finally:
        STATE["done"] = True
        logger.info(f"[TTS_WARM] startup warm-up finished: {STATE['warmed']}/{STATE['total']} phrases in "
                    f"{time.time() - (STATE['started_at'] or time.time()):.1f}s")


def is_ready() -> bool:
    started = STATE["started_at"]
    return STATE["done"] or (started is not None and time.time() - started > MAX_SECONDS)
