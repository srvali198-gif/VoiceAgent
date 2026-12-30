"""Private voice catalogue and previews using the same provider as inbound calls."""
import asyncio
import base64
import io
import re
import secrets
import time
import wave

import httpx
from fastapi import APIRouter, Depends, Header, HTTPException
from pydantic import BaseModel, Field

from app.core.config import get_settings
from app.tts.elevenlabs import ElevenLabsTTSProvider


def service_only(x_internal_service_key: str = Header(default="")):
    expected = get_settings().configured_service_key
    if not expected or not secrets.compare_digest(expected.encode(), x_internal_service_key.encode()):
        raise HTTPException(403, "Service access required")


router = APIRouter(prefix="/internal/voice-library", dependencies=[Depends(service_only)])
_lock = asyncio.Lock()
_catalog = []
_expiry = 0.0


@router.get("")
async def catalog():
    global _catalog, _expiry
    cfg = get_settings()
    if not cfg.elevenlabs_api_key:
        raise HTTPException(503, "Premium unavailable")
    async with _lock:
        if time.monotonic() < _expiry:
            return _catalog
        entries = []
        try:
            async with httpx.AsyncClient(base_url="https://api.elevenlabs.io", timeout=6,
                                         headers={"xi-api-key": cfg.elevenlabs_api_key}) as client:
                models, page = await asyncio.gather(client.get("/v1/models"), client.get("/v2/voices", params={"page_size": 100}))
                model = next(m for m in models.raise_for_status().json() if m["model_id"] == cfg.elevenlabs_model)
                codes = {v["language_id"] for v in model["languages"]}
                supported = [code for code in ["en-IN", "hi-IN", "te-IN", "ta-IN", "kn-IN", "ml-IN", "mr-IN", "bn-IN", "gu-IN", "pa-IN"] if code[:2] in codes]
                paid = False
                if any(v.get("category") == "professional" and v.get("sharing") for v in page.json()["voices"]):
                    try:
                        subscription = await client.get("/v1/user/subscription", timeout=2)
                        tier = subscription.raise_for_status().json().get("tier")
                        paid = bool(tier and tier != "free")
                    except (httpx.HTTPError, ValueError):
                        pass
                telugu = any(m["model_id"]=="eleven_v4_turbo" and any(l["language_id"]=="te" for l in m["languages"]) for m in models.json())
                if telugu and "te-IN" not in supported:
                    supported.append("te-IN")
                while True:
                    data = page.raise_for_status().json()
                    for item in data["voices"]:
                        if not paid and item.get("category") == "professional" and item.get("sharing"):
                            continue
                        vid = item["voice_id"]
                        labels = item.get("labels") or {}
                        if not re.fullmatch(r"[a-zA-Z0-9_-]{6,80}", vid):
                            continue
                        entries.append(dict(id="elevenlabs:"+vid, name=item["name"], provider="elevenlabs",
                            gender=(labels.get("gender") or "Unspecified").title(),
                            accent=labels.get("accent") or "", language=labels.get("language") or "",
                            tone=labels.get("use_case") or labels.get("descriptive") or "General",
                            model=cfg.elevenlabs_model, supported_languages=supported))
                    if not data.get("has_more") or len(entries)>=500:
                        break
                    page = await client.get("/v2/voices", params={"page_size":100, "next_page_token":data["next_page_token"]})
        except Exception:
            raise HTTPException(503, "Premium catalogue unavailable") from None
        _catalog, _expiry = entries, time.monotonic()+180
        return entries


class Sample(BaseModel):
    voice_id: str
    language_code: str
    text: str = Field(min_length=1, max_length=300)


@router.post("/preview")
async def preview(body: Sample):
    voice = next((v for v in await catalog() if v["id"] == body.voice_id), None)
    if not voice or body.language_code not in voice["supported_languages"]:
        raise HTTPException(422, "Voice or language unavailable")
    cfg = get_settings()
    tts = ElevenLabsTTSProvider(api_key=cfg.elevenlabs_api_key, model_id=cfg.elevenlabs_model,
                                voice_id=body.voice_id.split(":",1)[1])
    try:
        pcm = await asyncio.wait_for(tts.synthesize_text(body.text, language_code=body.language_code), 18)
        if not pcm:
            raise ValueError()
        buf = io.BytesIO()
        with wave.open(buf, "wb") as w:
            w.setparams((1,2,16000,0,"NONE","NONE"))
            w.writeframes(pcm)
        return dict(audio_base64=base64.b64encode(buf.getvalue()).decode(),duration_seconds=len(pcm)/32000,
                    provider="elevenlabs",model="eleven_v4_turbo" if body.language_code=="te-IN" else voice["model"],**body.model_dump())
    except Exception:
        raise HTTPException(502,"Could not generate premium preview") from None
    finally:
        await tts.close()
