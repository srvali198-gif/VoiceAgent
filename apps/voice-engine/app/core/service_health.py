"""Is the speech/AI provider (Sarvam) usable right now? Used for every customer:
- calls are checked at the start, so a caller never meets dead silence when credits run out or the service is down;
- a light canary every 10 minutes notices outages between calls;
- alerts go to Callwise's team (ALERT_WEBHOOK_URL) and the customer's own alert webhook (custom_settings.alert_webhook)."""
import asyncio
import os
import time

from app.core.logging import get_logger

logger = get_logger("core.service_health")

STATE = {"down_since": None, "reason": "", "last_ok": None, "consecutive_errors": 0, "recent_errors": []}
_ALERT_SENT = {}
FALLBACK_DIR = os.getenv("FALLBACK_AUDIO_DIR", "data/fallback_audio")

# Generic lines (no business name), so they work for every customer.
FALLBACK_TEXT = {
    "transfer": {
        "te-IN": "క్షమించండి, ప్రస్తుతం సాంకేతిక సమస్య ఉంది. మిమ్మల్ని మా టీమ్‌కి కలుపుతున్నాను, దయచేసి లైన్‌లో ఉండండి.",
        "en-IN": "Sorry, we are having a technical problem right now. I am connecting you to our team, please stay on the line.",
        "hi-IN": "क्षमा करें, अभी तकनीकी समस्या है। मैं आपको हमारी टीम से जोड़ रही हूँ, कृपया लाइन पर बने रहें।",
    },
    "call_later": {
        "te-IN": "క్షమించండి, ప్రస్తుతం సాంకేతిక సమస్య ఉంది. దయచేసి కొద్దిసేపటి తర్వాత మళ్ళీ కాల్ చేయండి. ధన్యవాదాలు.",
        "en-IN": "Sorry, we are having a technical problem right now. Please call again in a little while. Thank you.",
        "hi-IN": "क्षमा करें, अभी तकनीकी समस्या है। कृपया थोड़ी देर बाद फिर से कॉल करें। धन्यवाद।",
    },
}

QUOTA_MARKERS = ("insufficient_quota", "no credits", "credits exhausted")
AUTH_MARKERS = ("invalid_api_key", "sarvam_auth_failed", "rejected credentials")
_CODE = __import__("re").compile(r"(?:^|[^0-9a-z_])(402|403)(?![0-9a-z_])")   # a real status code, never part of an id


def is_quota_error(text) -> bool:
    t = str(text or "").lower()
    return any(m in t for m in QUOTA_MARKERS) or any(g == "402" for g in _CODE.findall(t))


def record_ok() -> None:
    if STATE["down_since"]:
        logger.info(f"[SERVICE_HEALTH] provider recovered after {time.time() - STATE['down_since']:.0f}s")
        try:
            asyncio.ensure_future(send_alert("provider_recovered", "Sarvam is working again.", None))
        except RuntimeError:
            pass
    STATE.update(down_since=None, reason="", last_ok=time.time(), consecutive_errors=0, recent_errors=[])


def is_fatal_error(text) -> bool:
    """No credits (402) or a bad key (403): every call will fail until someone fixes it."""
    t = str(text or "").lower()
    return is_quota_error(t) or any(m in t for m in AUTH_MARKERS) or any(g == "403" for g in _CODE.findall(t))


def record_failure(reason: str) -> None:
    """402/403 mean 'down' at once. Timeouts, 429 and 5xx only after 3 within 30 seconds, so one caller's bad
    connection never sends every other caller to the transfer."""
    now = time.time()
    STATE["consecutive_errors"] += 1
    STATE["recent_errors"] = [t for t in STATE["recent_errors"] if now - t <= 30.0] + [now]
    if STATE["down_since"] is None and (is_fatal_error(reason) or len(STATE["recent_errors"]) >= 3):
        STATE["down_since"] = time.time()
        STATE["reason"] = str(reason)[:200]
        logger.error(f"[SERVICE_HEALTH] provider DOWN: {STATE['reason']}")
        try:
            asyncio.ensure_future(send_alert("provider_down",
                                             f"Sarvam is failing ({STATE['reason']}). Callers get the fallback message and transfer.", None))
        except RuntimeError:
            pass


def is_down() -> bool:
    return STATE["down_since"] is not None


async def send_alert(kind: str, message: str, tenant_webhook) -> None:
    """Log + POST {"text": ...} to Callwise's webhook and the customer's webhook. At most once per 15 min per kind."""
    now = time.time()
    if now - _ALERT_SENT.get(kind, 0) < 900:
        return
    _ALERT_SENT[kind] = now
    logger.error(f"[ALERT] {kind}: {message}")
    urls = [u for u in (os.getenv("ALERT_WEBHOOK_URL"), tenant_webhook) if u]
    if not urls:
        return
    try:
        import httpx
        async with httpx.AsyncClient(timeout=5.0) as c:
            for u in urls:
                try:
                    await c.post(u, json={"text": f"[Callwise voice] {message}", "kind": kind})
                except Exception as e:
                    logger.warning(f"[ALERT] webhook failed: {e}")
    except Exception as e:
        logger.warning(f"[ALERT] could not send: {e}")


def fallback_path(kind: str, lang: str) -> str:
    return os.path.join(FALLBACK_DIR, f"{kind}_{lang}.pcm")


def load_fallback_pcm(kind: str, lang: str):
    for lg in (lang, "en-IN"):
        p = fallback_path(kind, lg)
        if os.path.exists(p):
            try:
                return open(p, "rb").read(), FALLBACK_TEXT[kind].get(lg, "")
            except Exception:
                pass
    return None, FALLBACK_TEXT[kind].get(lang) or FALLBACK_TEXT[kind]["en-IN"]


async def make_missing_fallback_clips(tts) -> int:
    """Record the generic fallback lines once (while the provider works) so they can play with zero API calls."""
    made = 0
    os.makedirs(FALLBACK_DIR, exist_ok=True)
    for kind, table in FALLBACK_TEXT.items():
        for lang, text in table.items():
            p = fallback_path(kind, lang)
            if os.path.exists(p):
                continue
            try:
                pcm = await tts.synthesize_text(text, language_code=lang, speaker=tts.resolve_speaker(lang))
                if pcm and len(pcm) > 3200:
                    open(p, "wb").write(pcm)
                    made += 1
            except Exception as e:
                logger.warning(f"[FALLBACK_AUDIO] could not record {kind}/{lang}: {e}")
    return made


async def canary_loop(settings, interval_s: float = 180.0) -> None:
    """Every 3 minutes: a one-letter voice request and a one-word AI request (fractions of a paisa)."""
    import httpx
    hdr = {"api-subscription-key": settings.sarvam_api_key}
    while True:
        try:
            async with httpx.AsyncClient(timeout=8.0) as c:
                tts = await c.post("https://api.sarvam.ai/text-to-speech", headers=hdr,
                                   json={"inputs": ["హ"], "target_language_code": "te-IN", "model": settings.tts_model,
                                         "speaker": settings.get_speaker_for_language("te-IN")})
                llm = await c.post("https://api.sarvam.ai/v1/chat/completions",
                                   headers={**hdr, "Authorization": f"Bearer {settings.sarvam_api_key}"},
                                   json={"model": settings.llm_model, "max_tokens": 1,
                                         "messages": [{"role": "user", "content": "hi"}]})
            bad = [f"{name} {r.status_code} {r.text[:100]}" for name, r in (("voice", tts), ("ai", llm)) if r.status_code != 200]
            if bad:
                for b in bad:
                    record_failure(b)
            else:
                record_ok()
        except Exception as e:
            record_failure(f"canary error {e}")
        await asyncio.sleep(interval_s)
