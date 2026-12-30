"""
Helpers for knowledge uploads: allowed file types, category mapping, and (optional) saving the
original file to Supabase Storage.

The database only allows these categories:
  admissions, courses, fees, hostel, placements, policy, general
The dashboard may send any label (e.g. "Fee Structure 2026", "Campus Placements"); it is mapped to
the closest allowed one and the original label is kept in the document metadata.
"""

import logging
import re
from typing import Optional, Tuple
from uuid import UUID, uuid4

import httpx

from app.core.config import settings

logger = logging.getLogger("edu_voice_backend.knowledge_files")

MAX_UPLOAD_BYTES = 15 * 1024 * 1024
ALLOWED_CATEGORIES = ("admissions", "courses", "fees", "hostel", "placements", "policy", "general")
_KEYWORDS = [
    ("fees", ("fee", "fees", "tuition", "payment", "scholarship", "cost", "price")),
    ("hostel", ("hostel", "accommodation", "mess", "transport", "bus", "campus life", "facilities")),
    ("placements", ("placement", "placements", "career", "recruit", "internship", "job")),
    ("courses", ("course", "courses", "program", "programme", "syllabus", "branch", "department", "curriculum", "b.tech", "btech", "m.tech", "mba", "degree")),
    ("admissions", ("admission", "admissions", "eligibility", "entrance", "apply", "application", "counselling", "counseling", "seat", "intake")),
    ("policy", ("policy", "policies", "rule", "rules", "regulation", "bylaw", "terms", "refund", "exam", "examination", "attendance")),
]
_SOURCE_TYPES = {".pdf": "pdf", ".docx": "docx", ".txt": "txt", ".md": "txt", ".csv": "csv", ".xlsx": "csv"}
_CONTENT_TYPES = {
    ".pdf": "application/pdf",
    ".docx": "application/vnd.openxmlformats-officedocument.wordprocessingml.document",
    ".xlsx": "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
    ".csv": "text/csv", ".txt": "text/plain", ".md": "text/markdown",
}


def normalize_category(label: Optional[str]) -> Tuple[str, str]:
    """Returns (category allowed by the database, original label)."""
    raw = (label or "").strip()
    low = raw.lower()
    if low in ALLOWED_CATEGORIES:
        return low, raw
    for cat, words in _KEYWORDS:
        if any(re.search(rf"\b{re.escape(w)}", low) for w in words):
            return cat, raw
    return "general", raw or "General"


def _ext(filename: str) -> str:
    m = re.search(r"(\.[A-Za-z0-9]+)$", filename or "")
    return m.group(1).lower() if m else ""


def source_type_for(filename: str) -> Optional[str]:
    return _SOURCE_TYPES.get(_ext(filename))


def storage_configured() -> bool:
    url = settings.SUPABASE_URL or ""
    key = getattr(settings, "SUPABASE_SERVICE_ROLE_KEY", "") or ""
    return bool(url and key and "placeholder" not in url and "placeholder" not in key)


async def store_original_file(organization_id: UUID, filename: str, data: bytes, content_type: Optional[str] = None,
                              transport: Optional[httpx.AsyncBaseTransport] = None) -> Optional[str]:
    """Saves the original file in the private Supabase Storage bucket (if the service key is set).
    Returns the storage path, or None. Never fails the upload."""
    if not storage_configured():
        return None
    bucket = getattr(settings, "KNOWLEDGE_STORAGE_BUCKET", "knowledge-documents") or "knowledge-documents"
    safe = re.sub(r"[^A-Za-z0-9._-]+", "_", filename or "document")[-120:]
    path = f"{organization_id}/{uuid4().hex[:12]}_{safe}"
    base = settings.SUPABASE_URL.rstrip("/")
    key = settings.SUPABASE_SERVICE_ROLE_KEY
    headers = {"Authorization": f"Bearer {key}", "apikey": key}
    try:
        async with httpx.AsyncClient(timeout=60, transport=transport) as client:
            resp = await client.post(
                f"{base}/storage/v1/object/{bucket}/{path}", content=data,
                headers={**headers, "Content-Type": content_type or _CONTENT_TYPES.get(_ext(filename), "application/octet-stream"),
                         "x-upsert": "false"},
            )
            if resp.status_code in (400, 404) and "not found" in resp.text.lower():
                # Bucket missing: create it as PRIVATE, then retry once
                await client.post(f"{base}/storage/v1/bucket", headers=headers, json={"id": bucket, "name": bucket, "public": False})
                resp = await client.post(
                    f"{base}/storage/v1/object/{bucket}/{path}", content=data,
                    headers={**headers, "Content-Type": content_type or "application/octet-stream", "x-upsert": "false"},
                )
        if resp.status_code < 300:
            return f"supabase://{bucket}/{path}"
        logger.warning("knowledge file not stored in Supabase (%s): %s", resp.status_code, resp.text[:200])
    except Exception as exc:
        logger.warning("knowledge file not stored in Supabase: %s", exc)
    return None
