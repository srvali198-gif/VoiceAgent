"""
Internal knowledge retrieval for the voice engine (X-Internal-Service-Key).

The voice engine's BackendRAGClient posts {query, organization_id, agent_id, top_k, match_threshold}
and expects {"success": true, "items": [{id, content, score, organization_id, agent_id, ...}]}.

Uploaded documents are mostly English while callers speak Telugu/Hindi/English, so common
Telugu/Hindi words are expanded with English keywords before searching.
"""

import logging
import re
from typing import Any, Dict, List, Optional
from uuid import UUID

from fastapi import APIRouter, Depends
from pydantic import BaseModel, Field
from sqlalchemy.ext.asyncio import AsyncSession

from app.db.session import get_db
from app.dependencies.auth import verify_internal_service_key
from app.services.knowledge import search_knowledge_chunks

logger = logging.getLogger("edu_voice_backend.internal.knowledge")
router = APIRouter(prefix="/internal/knowledge", tags=["Internal Knowledge"])

# Telugu / Hindi (and romanised) words -> English search keywords
_KEYWORDS = [
    (("ఫీజు", "ఫీజ్", "ఖర్చు", "ధర", "డబ్బు", "కట్టాలి", "पैसे", "फीस", "शुल्क", "कीमत", "fees", "kharchu", "entha"), "fee fees price payment cost"),
    (("అడ్వాన్స్", "ముందుగా", "एडवांस", "advance"), "advance payment balance"),
    (("బ్యాలెన్స్", "మిగతా", "बाकी", "बैलेंस"), "balance remaining offer letter"),
    (("కోర్సు", "కోర్సులు", "కోర్స్", "కోర్సెస్", "కోర్సులు", "ట్రైనింగ్", "కోర్సు", "कोर्स", "पाठ्यक्रम", "ट्रेनिंग"), "course courses training tracks"),
    (("ఆన్లైన్", "ఆన్‌లైన్", "ఆన్ లైన్", "ऑनलाइन"), "online batches classes"),
    (("ఆఫ్లైన్", "ఆఫ్‌లైన్", "నేరుగా", "ऑफलाइन"), "offline in-person training location"),
    (("ఎక్కడ", "అడ్రస్", "అడ్రెస్", "లొకేషన్", "ఆఫీస్", "కహాఁ", "कहाँ", "पता", "लोकेशन", "ऑफिस", "where", "address"), "location address office Ameerpet Kondapur"),
    (("ఉద్యోగం", "ఉద్యోగ", "జాబ్", "ప్లేస్మెంట్", "ప్లేస్‌మెంట్", "नौकरी", "जॉब", "प्लेसमेंट"), "job assistance placement offer letter"),
    (("అర్హత", "ఎవరు", "జాయిన్", "చేరవచ్చా", "డిగ్రీ", "बी.टेक", "योग्यता", "डिग्री", "eligible", "eligibility"), "eligibility degree B.Tech who can enroll non-IT"),
    (("ఎన్ని రోజులు", "ఎన్ని నెలలు", "డ్యూరేషన్", "టైమింగ్", "బ్యాచ్", "कितने दिन", "कितने महीने", "अवधि", "बैच"), "course duration batch timing schedule"),
    (("సర్టిఫికెట్", "సర్టిఫికేట్", "सर्टिफिकेट"), "certificate SC-300 certification"),
    (("రికార్డింగ్", "रिकॉर्डिंग"), "recordings"),
    (("ఇంగ్లీష్", "इंग्लिश", "अंग्रेजी"), "English communication skills"),
    (("నంబర్", "ఫోన్", "కాంటాక్ట్", "नंबर", "संपर्क"), "contact number phone"),
    (("రిఫండ్", "ఈఎంఐ", "రుణం", "रिफंड", "ईएमआई", "लोन"), "refund EMI loan policy"),
]
_NON_LATIN = re.compile(r"[ऀ-ॿఀ-౿]")


def expand_query(q: str) -> str:
    low = (q or "").lower()
    extra: List[str] = []
    for words, english in _KEYWORDS:
        if any(w.lower() in low for w in words):
            extra.append(english)
    return f"{q} {' '.join(extra)}".strip() if extra else q


class RetrieveRequest(BaseModel):
    query: Optional[str] = Field(None, max_length=2000)
    query_text: Optional[str] = Field(None, max_length=2000)
    organization_id: UUID
    agent_id: Optional[str] = None
    top_k: int = Field(4, ge=1, le=10)
    category: Optional[str] = None
    match_threshold: Optional[float] = Field(None, ge=0.0, le=1.0)


@router.post("/retrieve")
async def retrieve(body: RetrieveRequest, db: AsyncSession = Depends(get_db), _: bool = Depends(verify_internal_service_key)) -> Dict[str, Any]:
    raw = (body.query or body.query_text or "").strip()
    if not raw:
        return {"success": True, "items": []}
    q = expand_query(raw)
    # Knowledge is organization-wide; category filters from the voice engine are advisory only.
    threshold = 0.45 if body.match_threshold is None else min(body.match_threshold, 0.45)
    results = await search_knowledge_chunks(
        organization_id=body.organization_id, query=q, top_k=body.top_k, category=None,
        match_threshold=threshold, db=db,
    )
    items = [
        {
            "id": str(r.id),
            "content": r.content,
            "score": max(0.0, min(1.0, float(r.similarity or 0.0))),
            "organization_id": str(body.organization_id),
            "agent_id": body.agent_id or "",
            "document_id": str(r.document_id),
            "document_title": r.document_title,
            "category": r.category,
            "metadata": r.metadata or {},
        }
        for r in results
        if (r.content or "").strip()
    ]
    logger.info("internal retrieve org=%s q_len=%s expanded=%s hits=%s top=%.2f",
                body.organization_id, len(raw), q != raw, len(items), items[0]["score"] if items else 0.0)
    return {"success": True, "items": items}
