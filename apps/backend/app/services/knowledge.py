"""
Edu-Voice-Ai — Knowledge Base Ingestion & Semantic Vector RAG Service
Handles document downloading, PDF/text parsing, semantic chunking,
1024-dimensional dense vector embeddings, and tenant-isolated retrieval.
"""

import io
import math
import re
import hashlib
import json
import logging
from typing import Any, Dict, List, Optional, Tuple
from uuid import UUID, uuid4

import httpx
try:
    import pypdf
except ImportError:
    pypdf = None
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession

from app.schemas.knowledge import KnowledgeSearchResult

logger = logging.getLogger("edu_voice_backend.knowledge")


def generate_embedding(text_content: str, dim: int = 1024) -> List[float]:
    """
    Deterministic signed feature hashing vectorizer with L2 normalization.
    Maps unigrams, bigrams, and character trigrams into a 1024-dimensional dense vector.
    Produces valid cosine distances in pgvector and matches EMBEDDING_DIMENSION = 1024.
    """
    vec = [0.0] * dim
    clean = text_content.lower().strip()
    words = re.findall(r'\b[a-z0-9_.-]+\b', clean)

    if not words and not clean:
        return vec

    tokens = list(words)
    # Add bigrams for phrase preservation
    for i in range(len(words) - 1):
        tokens.append(f"{words[i]}_{words[i+1]}")

    # Add character 3-grams for subword and typo matching
    for w in words:
        if len(w) >= 3:
            for j in range(len(w) - 2):
                tokens.append(f"#{w[j:j+3]}")

    counts: Dict[str, int] = {}
    for tok in tokens:
        counts[tok] = counts.get(tok, 0) + 1

    for tok, cnt in counts.items():
        weight = 1.0 + math.log(cnt)
        h = int(hashlib.md5(tok.encode("utf-8")).hexdigest(), 16)
        idx = h % dim
        sign = 1.0 if ((h >> 32) & 1) == 1 else -1.0
        vec[idx] += sign * weight

    norm = math.sqrt(sum(x * x for x in vec))
    if norm > 0:
        return [round(x / norm, 6) for x in vec]
    return vec


def extract_text_from_pdf(pdf_bytes: bytes) -> str:
    """Extract and normalize all text from raw PDF bytes."""
    if pypdf is None:
        logger.warning("pypdf is not installed. PDF parsing unavailable.")
        return ""
    try:
        reader = pypdf.PdfReader(io.BytesIO(pdf_bytes))
        pages_text = []
        for page in reader.pages:
            txt = page.extract_text() or ""
            pages_text.append(txt)
        extracted = "\n\n".join(pages_text)
        # Normalize non-ASCII bullets and spaces
        extracted = extracted.replace("\u25a0", "- ").replace("\xa0", " ")
        return extracted
    except Exception as exc:
        logger.error(f"Error parsing PDF with pypdf: {exc}")
        raise ValueError(f"Failed to parse PDF document: {exc}") from exc


def _xml_text(xml_bytes: bytes, para_tag: str, text_tag: str) -> List[str]:
    import xml.etree.ElementTree as ET
    root = ET.fromstring(xml_bytes)
    out: List[str] = []
    for para in root.iter():
        if para.tag.endswith(para_tag):
            words = "".join(t.text or "" for t in para.iter() if t.tag.endswith(text_tag))
            if words.strip():
                out.append(words.strip())
    return out


def extract_text_from_docx(content: bytes) -> str:
    """Word .docx: paragraphs and table cells, using only the standard library."""
    import zipfile
    try:
        with zipfile.ZipFile(io.BytesIO(content)) as z:
            return "\n".join(_xml_text(z.read("word/document.xml"), "}p", "}t"))
    except Exception as exc:
        logger.error(f"Error reading DOCX: {exc}")
        return ""


def extract_text_from_xlsx(content: bytes) -> str:
    """Excel .xlsx: every sheet, one line per row ('cell | cell | cell')."""
    import re as _re
    import xml.etree.ElementTree as ET
    import zipfile
    try:
        with zipfile.ZipFile(io.BytesIO(content)) as z:
            shared: List[str] = []
            if "xl/sharedStrings.xml" in z.namelist():
                root = ET.fromstring(z.read("xl/sharedStrings.xml"))
                for si in root:
                    shared.append("".join(t.text or "" for t in si.iter() if t.tag.endswith("}t")))
            sheets = sorted(n for n in z.namelist() if _re.match(r"xl/worksheets/sheet\d+\.xml$", n))
            lines: List[str] = []
            for name in sheets:
                root = ET.fromstring(z.read(name))
                for row in root.iter():
                    if not row.tag.endswith("}row"):
                        continue
                    cells = []
                    for c in row:
                        if not c.tag.endswith("}c"):
                            continue
                        v = next((x.text for x in c if x.tag.endswith("}v")), None)
                        inline = "".join(t.text or "" for t in c.iter() if t.tag.endswith("}t"))
                        if c.get("t") == "s" and v is not None and v.isdigit() and int(v) < len(shared):
                            cells.append(shared[int(v)])
                        elif inline:
                            cells.append(inline)
                        elif v is not None:
                            cells.append(v)
                    if any(x.strip() for x in cells):
                        lines.append(" | ".join(x.strip() for x in cells))
            return "\n".join(lines)
    except Exception as exc:
        logger.error(f"Error reading XLSX: {exc}")
        return ""


def extract_text_from_file(content: bytes, filename_or_url: str) -> str:
    """Extract text from PDF, Word (.docx), Excel (.xlsx), CSV, TXT or markdown content."""
    lower_path = (filename_or_url or "").lower().split("?")[0]
    if lower_path.endswith(".pdf") or content.startswith(b"%PDF-"):
        return extract_text_from_pdf(content)
    if lower_path.endswith(".docx"):
        return extract_text_from_docx(content)
    if lower_path.endswith(".xlsx"):
        return extract_text_from_xlsx(content)
    try:
        decoded = content.decode("utf-8")
    except UnicodeDecodeError:
        decoded = content.decode("latin-1", errors="ignore")
    return decoded.replace("\xa0", " ").strip()


def chunk_text(text_content: str, chunk_size: int = 700, chunk_overlap: int = 100) -> List[str]:
    """
    Split text into coherent semantic chunks.
    Prioritizes numbered sections, headings, or paragraph boundaries.
    """
    text_content = text_content.replace("\r\n", "\n").strip()
    if not text_content:
        return []

    # Check for numbered sections (e.g., '1. College Overview', '2. Courses...')
    section_splits = re.split(r'\n(?=[0-9]+\.\s+[A-Z])', text_content)

    raw_chunks: List[str] = []
    for sec in section_splits:
        sec = sec.strip()
        if not sec:
            continue
        if len(sec) <= chunk_size * 1.3:
            raw_chunks.append(sec)
        else:
            paragraphs = sec.split("\n\n")
            current_chunk: List[str] = []
            current_len = 0
            for p in paragraphs:
                p = p.strip()
                if not p:
                    continue
                if current_len + len(p) + 2 <= chunk_size:
                    current_chunk.append(p)
                    current_len += len(p) + 2
                else:
                    if current_chunk:
                        raw_chunks.append("\n\n".join(current_chunk))
                    current_chunk = [p]
                    current_len = len(p)
            if current_chunk:
                raw_chunks.append("\n\n".join(current_chunk))

    if not raw_chunks:
        raw_chunks = [
            text_content[i:i + chunk_size]
            for i in range(0, len(text_content), max(50, chunk_size - chunk_overlap))
        ]

    cleaned_chunks: List[str] = []
    for c in raw_chunks:
        c = c.strip()
        if len(c) > 30:
            cleaned_chunks.append(c)

    return cleaned_chunks


async def ingest_document(
    document_id: UUID,
    organization_id: UUID,
    db: AsyncSession,
    file_bytes: Optional[bytes] = None,
) -> int:
    """
    Full document ingestion pipeline:
    1. Fetches file bytes (from file_url if not provided).
    2. Extracts text from PDF or raw bytes.
    3. Splits text into semantic chunks.
    4. Computes 1024-dimensional dense vector embeddings.
    5. Saves chunks into knowledge_chunks table.
    6. Updates knowledge_documents status to 'indexed' and sets total_chunks.
    """
    logger.info(f"Starting ingestion for document={document_id}, org={organization_id}")

    # 1. Fetch document record
    doc_res = await db.execute(
        text("SELECT id, title, source_type, category, file_url, file_size_bytes, metadata FROM public.knowledge_documents WHERE id = :id AND organization_id = :org_id"),
        {"id": document_id, "org_id": organization_id},
    )
    doc_row = doc_res.mappings().first()
    if not doc_row:
        raise ValueError(f"Knowledge document {document_id} not found for org {organization_id}")

    # Mark as processing
    await db.execute(
        text("UPDATE public.knowledge_documents SET status = 'processing', error_message = NULL, updated_at = NOW() WHERE id = :id"),
        {"id": document_id},
    )
    await db.commit()

    try:
        # 2. Retrieve file content
        content_bytes = file_bytes
        content_url = doc_row["file_url"]

        if not content_bytes and content_url:
            logger.info(f"Fetching document from URL: {content_url}")
            async with httpx.AsyncClient(follow_redirects=True, timeout=45.0) as client:
                resp = await client.get(content_url)
                resp.raise_for_status()
                content_bytes = resp.content

        extracted_text = ""
        if content_bytes:
            meta = doc_row["metadata"] or {}
            name_hint = (meta.get("original_filename") if isinstance(meta, dict) else None) or content_url or doc_row["title"]
            extracted_text = extract_text_from_file(content_bytes, name_hint)
        elif doc_row["metadata"] and "text" in doc_row["metadata"]:
            extracted_text = str(doc_row["metadata"]["text"])
        else:
            raise ValueError("No file content or URL available to ingest.")

        if not extracted_text.strip():
            raise ValueError("No readable text could be extracted from the document.")

        # 3. Create semantic chunks
        chunks = chunk_text(extracted_text)
        if not chunks:
            raise ValueError("Document text yielded 0 chunks after filtering.")

        logger.info(f"Generated {len(chunks)} chunks for document {document_id}")

        # 4. Remove any existing chunks for this document
        await db.execute(
            text("DELETE FROM public.knowledge_chunks WHERE document_id = :doc_id"),
            {"doc_id": document_id},
        )

        # 5. Insert new chunks with vector embeddings
        for idx, chunk_content in enumerate(chunks):
            chunk_id = uuid4()
            emb_vec = generate_embedding(chunk_content, dim=1024)
            emb_str = "[" + ",".join(str(x) for x in emb_vec) + "]"
            chunk_metadata = json.dumps({
                "source": doc_row["title"],
                "category": doc_row["category"],
                "char_length": len(chunk_content),
            })

            await db.execute(
                text("""
                    INSERT INTO public.knowledge_chunks (
                        id, organization_id, document_id, chunk_index, content, metadata, embedding, created_at
                    ) VALUES (
                        :id, :org_id, :doc_id, :chunk_idx, :content, CAST(:metadata AS jsonb), CAST(:emb AS vector), NOW()
                    )
                """),
                {
                    "id": chunk_id,
                    "org_id": organization_id,
                    "doc_id": document_id,
                    "chunk_idx": idx,
                    "content": chunk_content,
                    "metadata": chunk_metadata,
                    "emb": emb_str,
                },
            )

        # 6. Update document record to 'indexed'
        file_size = len(content_bytes) if content_bytes else doc_row["file_size_bytes"]
        await db.execute(
            text("""
                UPDATE public.knowledge_documents
                SET status = 'indexed',
                    total_chunks = :total_chunks,
                    file_size_bytes = :file_size,
                    error_message = NULL,
                    updated_at = NOW()
                WHERE id = :id
            """),
            {
                "id": document_id,
                "total_chunks": len(chunks),
                "file_size": file_size,
            },
        )
        await db.commit()
        logger.info(f"Successfully indexed document {document_id} with {len(chunks)} chunks")
        return len(chunks)

    except Exception as exc:
        logger.exception(f"Ingestion failed for document {document_id}: {exc}")
        await db.rollback()
        await db.execute(
            text("""
                UPDATE public.knowledge_documents
                SET status = 'failed',
                    error_message = :err,
                    updated_at = NOW()
                WHERE id = :id
            """),
            {"id": document_id, "err": str(exc)},
        )
        await db.commit()
        raise


async def search_knowledge_chunks(
    organization_id: UUID,
    query: str,
    top_k: int = 5,
    category: Optional[str] = None,
    match_threshold: float = 0.60,
    db: AsyncSession = None,
) -> List[KnowledgeSearchResult]:
    """
    Tenant-isolated semantic search using 1024-dimension vector embeddings
    combined with hybrid token matching.
    """
    q_vec = generate_embedding(query, dim=1024)
    q_str = "[" + ",".join(str(x) for x in q_vec) + "]"

    query_tokens = [w for w in re.findall(r'\b[a-z0-9]+\b', query.lower()) if len(w) >= 2]

    sql = """
        SELECT
            kc.id,
            kc.document_id,
            kd.title AS document_title,
            kd.category,
            kc.content,
            kc.metadata,
            CASE
                WHEN kc.embedding IS NOT NULL THEN (1 - (CAST(:q_vec AS vector) <=> kc.embedding))
                ELSE 0.0
            END AS vector_sim
        FROM public.knowledge_chunks kc
        INNER JOIN public.knowledge_documents kd ON kc.document_id = kd.id
        WHERE kc.organization_id = :org_id
          AND kd.status = 'indexed'
    """

    params: Dict[str, Any] = {
        "org_id": organization_id,
        "q_vec": q_str,
    }

    if category:
        sql += " AND kd.category = :category"
        params["category"] = category


    result = await db.execute(text(sql), params)
    rows = result.mappings().all()

    candidates: List[Tuple[float, Dict[str, Any]]] = []

    for row in rows:
        vec_sim = float(row["vector_sim"])
        content_lower = row["content"].lower()
        title_lower = row["document_title"].lower()

        # Hybrid token match calculation
        token_matches = sum(1 for tok in query_tokens if tok in content_lower or tok in title_lower)
        keyword_score = (token_matches / len(query_tokens)) if query_tokens else 0.0
        phrase_boost = 0.20 if query.lower().strip() in content_lower else 0.0

        # Weighted hybrid score
        combined_score = (0.65 * vec_sim) + (0.25 * keyword_score) + phrase_boost
        raw_score = max(vec_sim, combined_score)
        # Calibrate score to standard 0-1 scale where relevant matches land in 0.60-0.95 range
        final_similarity = round(min(0.98, max(0.0, raw_score * 1.85)), 4)

        candidates.append((final_similarity, dict(row)))


    # Sort descending by similarity
    candidates.sort(key=lambda x: x[0], reverse=True)

    # Filter by match_threshold if candidates exceed it, or fallback to top candidates with score >= 0.15
    filtered = [c for c in candidates if c[0] >= match_threshold]
    if not filtered and candidates:
        # Graceful fallback: return top candidates with positive match so search is not empty
        filtered = [c for c in candidates if c[0] >= 0.15][:top_k]
    else:
        filtered = filtered[:top_k]

    results: List[KnowledgeSearchResult] = []
    for score, row in filtered:
        metadata_val = row["metadata"] if isinstance(row["metadata"], dict) else {}
        results.append(
            KnowledgeSearchResult(
                id=row["id"],
                document_id=row["document_id"],
                document_title=row["document_title"],
                category=row["category"],
                content=row["content"],
                metadata=metadata_val,
                similarity=score,
            )
        )

    return results
