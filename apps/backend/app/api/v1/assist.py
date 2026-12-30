"""
"Thought to text": a business owner types an idea or a few keywords and gets ready-to-use wording.

Example idea: "promo for my 10,000 clinic patients, free dental check-up this Sunday"
Returns, in the chosen language:
  - call_opening : the first line the AI agent says (warm, personal, gives the reason; no "do you have 2 minutes?")
  - call_points  : the few key points the agent should cover
  - whatsapp_message : a short message with a clear way to stop messages (TRAI / WhatsApp rules)

Rules baked in: say who is calling and why, no false urgency, no guarantees, never ask for OTP/bank details,
always let people opt out.
"""
from __future__ import annotations

import json
import re
from typing import List, Optional
from uuid import UUID

import httpx
from fastapi import APIRouter, Depends, Query
from pydantic import BaseModel, Field
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import settings
from app.core.exceptions import ValidationException
from app.core.logging import logger
from app.db.models.organization import Organization
from app.db.session import get_db
from app.dependencies.auth import require_org_member_or_service_key

router = APIRouter(tags=["Writing assistant"])

LANG_NAMES = {"te-IN": "Telugu (Telugu script, common English words are fine)", "en-IN": "Indian English",
              "hi-IN": "Hindi (Devanagari script, common English words are fine)"}


class WriteMessageRequest(BaseModel):
    idea: str = Field(..., min_length=3, max_length=1000, description="The owner's idea or keywords, in any words")
    language: str = Field(default="en-IN", description="te-IN, en-IN or hi-IN")
    agent_name: Optional[str] = Field(default=None, max_length=60)


class WriteMessageResponse(BaseModel):
    call_opening: str
    call_points: List[str]
    whatsapp_message: str
    written_by: str  # "ai" or "template"


SYSTEM = (
    "You write short, warm, honest wording for an Indian business's phone calls and WhatsApp messages. "
    "Follow these rules strictly:\n"
    "1. Phone opening: ONE or TWO short sentences. Greet, say the caller's name is {agent} (an AI assistant) from {biz}, "
    "and give the reason in an interesting, personal way. Never start with 'Do you have two minutes?' or a plain 'Hello'.\n"
    "2. Call points: 3 to 5 very short points the agent should say, in plain words.\n"
    "3. WhatsApp message: under 60 words, friendly, says who it is from, the offer or reason, one clear next step, "
    "and ends with a way to stop messages (for example 'Reply STOP to stop messages').\n"
    "4. No false urgency ('only today', 'last chance'), no guarantees, no invented prices or dates that the owner did not give. "
    "Never ask for OTP, card or bank details.\n"
    "5. Write everything in {lang}.\n"
    "Return ONLY JSON: {{\"call_opening\": \"...\", \"call_points\": [\"...\"], \"whatsapp_message\": \"...\"}}"
)


def _template(idea: str, biz: str, agent: str, lang: str) -> WriteMessageResponse:
    idea_short = idea.strip().rstrip(".")
    if lang == "te-IN":
        return WriteMessageResponse(
            call_opening=f"నమస్కారం అండి! నేను {agent}, {biz} నుంచి ఏఐ అసిస్టెంట్‌ని. మీకు ఉపయోగపడే ఒక విషయం చెప్పడానికి కాల్ చేశాను: {idea_short}.",
            call_points=[f"విషయం: {idea_short}", "వారికి ఎలా ఉపయోగపడుతుందో ఒక్క వాక్యంలో చెప్పండి", "తదుపరి అడుగు: కాల్ బ్యాక్ లేదా విజిట్", "ఇంట్రెస్ట్ లేకపోతే మర్యాదగా ధన్యవాదాలు చెప్పండి"],
            whatsapp_message=f"నమస్కారం! {biz} నుంచి: {idea_short}. మరిన్ని వివరాలకు ఈ నంబర్‌కి రిప్లై చేయండి. మెసేజ్‌లు ఆపడానికి STOP అని రిప్లై చేయండి.",
            written_by="template")
    if lang == "hi-IN":
        return WriteMessageResponse(
            call_opening=f"नमस्ते जी! मैं {agent}, {biz} की एआई असिस्टेंट हूँ। आपके काम की एक बात बताने के लिए कॉल किया है: {idea_short}.",
            call_points=[f"विषय: {idea_short}", "एक वाक्य में बताइए कि इससे उन्हें क्या फ़ायदा है", "अगला कदम: कॉल बैक या विज़िट", "रुचि न हो तो विनम्रता से धन्यवाद कहिए"],
            whatsapp_message=f"नमस्ते! {biz} की ओर से: {idea_short}. ज़्यादा जानकारी के लिए इस नंबर पर रिप्लाई करें। मैसेज बंद करने के लिए STOP लिखें।",
            written_by="template")
    return WriteMessageResponse(
        call_opening=f"Hello, this is {agent}, an AI assistant from {biz}. I'm calling to share something useful for you: {idea_short}.",
        call_points=[f"Topic: {idea_short}", "Say in one line how it helps them", "Next step: a callback or a visit", "If not interested, thank them politely and end"],
        whatsapp_message=f"Hi! From {biz}: {idea_short}. Reply to this number for details. Reply STOP to stop messages.",
        written_by="template")


async def _ai_write(idea: str, biz: str, agent: str, lang: str) -> Optional[WriteMessageResponse]:
    self_hosted = settings.SELF_HOSTED_LLM_URL.rstrip("/")
    key = "self-hosted" if self_hosted else (settings.SARVAM_API_KEY or "").strip()
    if not key:
        return None
    payload = {
        "model": (settings.SELF_HOSTED_LLM_MODEL if self_hosted
                  else getattr(settings, "SARVAM_LLM_MODEL", None) or "sarvam-105b-conversations"),
        "temperature": 0.4,
        "max_tokens": 600,
        "messages": [
            {"role": "system", "content": SYSTEM.format(agent=agent, biz=biz, lang=LANG_NAMES.get(lang, LANG_NAMES["en-IN"]))},
            {"role": "user", "content": f"Business: {biz}\nOwner's idea: {idea}"},
        ],
    }
    try:
        async with httpx.AsyncClient(timeout=25.0) as client:
            r = await client.post(f"{self_hosted or 'https://api.sarvam.ai/v1'}/chat/completions",
                                  headers={"Authorization": f"Bearer {key}", "Content-Type": "application/json"}, json=payload)
        if r.status_code != 200:
            logger.warning(f"[ASSIST] writer AI returned {r.status_code}")
            return None
        text = r.json()["choices"][0]["message"]["content"] or ""
        m = re.search(r"\{.*\}", text, re.S)
        data = json.loads(m.group(0)) if m else {}
        opening = str(data.get("call_opening") or "").strip()
        msg = str(data.get("whatsapp_message") or "").strip()
        points = [str(p).strip() for p in (data.get("call_points") or []) if str(p).strip()][:5]
        if not (opening and msg and points):
            return None
        if "STOP" not in msg.upper():
            msg += " Reply STOP to stop messages."
        return WriteMessageResponse(call_opening=opening, call_points=points, whatsapp_message=msg, written_by="ai")
    except Exception as exc:  # noqa: BLE001
        logger.warning(f"[ASSIST] writer AI failed: {exc}")
        return None


@router.post("/organizations/{organization_id}/assist/write-message", response_model=WriteMessageResponse)
async def write_message(
    organization_id: UUID,
    payload: WriteMessageRequest,
    db: AsyncSession = Depends(get_db),
    auth=Depends(require_org_member_or_service_key),
) -> WriteMessageResponse:
    lang = payload.language if payload.language in LANG_NAMES else "en-IN"
    org = (await db.execute(select(Organization).where(Organization.id == organization_id))).scalar_one_or_none()
    biz = (org.name if org and org.name else "our team")
    agent = (payload.agent_name or "").strip() or "an AI assistant"
    if not payload.idea.strip():
        raise ValidationException("Please type your idea.")
    return (await _ai_write(payload.idea, biz, agent, lang)) or _template(payload.idea, biz, agent, lang)
