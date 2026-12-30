from datetime import datetime
from typing import List, Optional
from uuid import UUID
import secrets
from fastapi import APIRouter, Depends, Query, status, File, Form, UploadFile, Header
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer
from sqlalchemy import select, func
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import selectinload

from app.core.config import settings
from app.core.exceptions import (
    AppException,
    NotFoundException,
    UnauthorizedException,
    TenantAccessDeniedException,
    ValidationException,
)
from app.core.security import verify_supabase_jwt
from app.db.models.knowledge import KnowledgeDocument, KnowledgeChunk
from app.db.models.organization import Organization, OrganizationMember
from app.db.session import get_db
from app.dependencies.tenant import get_tenant_membership
from app.dependencies.rbac import require_org_member, require_org_staff, require_org_admin
from app.schemas.common import SuccessResponse, PaginatedResponse, PaginatedMeta
from app.schemas.knowledge import (
    KnowledgeDocumentCreate,
    KnowledgeDocumentUpdate,
    KnowledgeDocumentResponse,
    KnowledgeChunkResponse,
    KnowledgeSearchRequest,
    KnowledgeSearchResult,
)
from app.services.knowledge import (
    ingest_document,
    search_knowledge_chunks,
)

security_bearer = HTTPBearer(auto_error=False)


async def require_org_member_or_service_key(
    organization_id: UUID,
    x_internal_service_key: Optional[str] = Header(None, alias="X-Internal-Service-Key"),
    auth_header: Optional[HTTPAuthorizationCredentials] = Depends(security_bearer),
    db: AsyncSession = Depends(get_db),
):
    """
    Dual-auth dependency for Knowledge Search:
    1. Service-to-Service: Allows Voice Engine via X-Internal-Service-Key header.
    2. Frontend/User: Allows active organization members via Authorization: Bearer <JWT>.
    """
    # 1. Voice Engine S2S Auth
    if x_internal_service_key:
        expected_key = settings.INTERNAL_SERVICE_KEY
        if expected_key and secrets.compare_digest(x_internal_service_key, expected_key):
            org = await db.get(Organization, organization_id)
            if not org:
                raise NotFoundException(f"Organization '{organization_id}' not found.")
            return True
        else:
            raise AppException(
                message="Invalid X-Internal-Service-Key header.",
                status_code=status.HTTP_401_UNAUTHORIZED,
                error_code="UNAUTHORIZED_INTERNAL_SERVICE",
            )

    # 2. Frontend User Auth
    if auth_header and auth_header.credentials:
        current_user = verify_supabase_jwt(auth_header.credentials)
        try:
            user_uuid = UUID(current_user.id)
        except ValueError:
            raise ValidationException("Invalid user identity format.")

        stmt = select(OrganizationMember).where(
            OrganizationMember.organization_id == organization_id,
            OrganizationMember.user_id == user_uuid,
        )
        result = await db.execute(stmt)
        membership = result.scalar_one_or_none()
        if not membership:
            raise TenantAccessDeniedException(
                message=f"Access denied: You are not a member of organization '{organization_id}'."
            )
        return membership

    raise UnauthorizedException("Authentication required: Provide either Authorization Bearer token or X-Internal-Service-Key.")


router = APIRouter(prefix="/organizations/{organization_id}/knowledge", tags=["Knowledge Base & RAG"])



@router.get("", response_model=PaginatedResponse[KnowledgeDocumentResponse])
async def list_knowledge_documents(
    organization_id: UUID,
    page: int = Query(1, ge=1),
    page_size: int = Query(20, ge=1, le=100),
    category_filter: Optional[str] = Query(None, alias="category"),
    status_filter: Optional[str] = Query(None, alias="status"),
    db: AsyncSession = Depends(get_db),
    membership=Depends(require_org_member),
) -> PaginatedResponse[KnowledgeDocumentResponse]:
    """List institutional knowledge base documents."""
    stmt = select(KnowledgeDocument).where(KnowledgeDocument.organization_id == organization_id)
    count_stmt = select(func.count(KnowledgeDocument.id)).where(KnowledgeDocument.organization_id == organization_id)

    if category_filter:
        stmt = stmt.where(KnowledgeDocument.category == category_filter)
        count_stmt = count_stmt.where(KnowledgeDocument.category == category_filter)

    if status_filter:
        stmt = stmt.where(KnowledgeDocument.status == status_filter)
        count_stmt = count_stmt.where(KnowledgeDocument.status == status_filter)

    total_count_res = await db.execute(count_stmt)
    total_count = total_count_res.scalar_one()

    offset = (page - 1) * page_size
    stmt = stmt.order_by(KnowledgeDocument.created_at.desc()).offset(offset).limit(page_size)
    result = await db.execute(stmt)
    docs = result.scalars().all()

    items = [
        KnowledgeDocumentResponse(
            id=d.id,
            organization_id=d.organization_id,
            title=d.title,
            source_type=d.source_type,
            category=d.category,
            file_url=d.file_url,
            file_size_bytes=d.file_size_bytes,
            status=d.status,
            error_message=d.error_message,
            total_chunks=d.total_chunks,
            metadata=d.metadata_,
            created_at=d.created_at,
            updated_at=d.updated_at,
        )
        for d in docs
    ]

    return PaginatedResponse(
        success=True,
        data=items,
        meta=PaginatedMeta(
            total=total_count,
            page=page,
            page_size=page_size,
            total_pages=(total_count + page_size - 1) // page_size if page_size else 1,
        ),
    )


@router.post("", response_model=SuccessResponse[KnowledgeDocumentResponse], status_code=status.HTTP_201_CREATED)
async def create_knowledge_document(
    organization_id: UUID,
    payload: KnowledgeDocumentCreate,
    db: AsyncSession = Depends(get_db),
    membership=Depends(require_org_staff),
) -> SuccessResponse[KnowledgeDocumentResponse]:
    """Register and create a new knowledge base document metadata entry, automatically triggering ingestion if file_url is provided."""
    doc = KnowledgeDocument(
        organization_id=organization_id,
        title=payload.title,
        source_type=payload.source_type,
        category=payload.category,
        file_url=payload.file_url,
        file_size_bytes=payload.file_size_bytes,
        status="pending",
        metadata_=payload.metadata,
    )
    db.add(doc)
    await db.commit()
    await db.refresh(doc)

    # Ingest document if file_url or raw text is provided
    if doc.file_url or (doc.metadata_ and "text" in doc.metadata_):
        try:
            await ingest_document(doc.id, organization_id, db)
            await db.refresh(doc)
        except Exception:
            await db.refresh(doc)

    return SuccessResponse(
        success=True,
        data=KnowledgeDocumentResponse(
            id=doc.id,
            organization_id=doc.organization_id,
            title=doc.title,
            source_type=doc.source_type,
            category=doc.category,
            file_url=doc.file_url,
            file_size_bytes=doc.file_size_bytes,
            status=doc.status,
            error_message=doc.error_message,
            total_chunks=doc.total_chunks,
            metadata=doc.metadata_,
            created_at=doc.created_at or datetime.utcnow(),
            updated_at=doc.updated_at or datetime.utcnow(),
        ),
        message="Knowledge document registered and indexed successfully." if doc.status == "indexed" else "Knowledge document created successfully.",
    )


@router.post("/search", response_model=SuccessResponse[List[KnowledgeSearchResult]])
async def search_knowledge(
    organization_id: UUID,
    payload: KnowledgeSearchRequest,
    db: AsyncSession = Depends(get_db),
    auth_context=Depends(require_org_member_or_service_key),
) -> SuccessResponse[List[KnowledgeSearchResult]]:
    """
    Search institutional knowledge base using semantic vector retrieval + hybrid keyword ranking.
    Supports query, top_k, category filtering, and match_threshold.
    """
    results = await search_knowledge_chunks(
        organization_id=organization_id,
        query=payload.query,
        top_k=payload.top_k,
        category=payload.category,
        match_threshold=payload.match_threshold,
        db=db,
    )

    return SuccessResponse(
        success=True,
        data=results,
        message=f"Found {len(results)} relevant knowledge chunks." if results else "No knowledge chunks matched the query criteria.",
    )


@router.post("/upload", response_model=SuccessResponse[KnowledgeDocumentResponse], status_code=status.HTTP_201_CREATED)
async def upload_knowledge_document(
    organization_id: UUID,
    file: UploadFile = File(...),
    title: Optional[str] = Form(None),
    category: str = Form("admissions"),
    db: AsyncSession = Depends(get_db),
    membership=Depends(require_org_staff),
) -> SuccessResponse[KnowledgeDocumentResponse]:
    """
    Direct multipart/form-data document upload route.
    Extracts text, creates chunks, computes 1024-dim embeddings, and registers as indexed.
    """
    from app.services.knowledge_files import (
        MAX_UPLOAD_BYTES, normalize_category, source_type_for, store_original_file,
    )

    file_bytes = await file.read()
    filename = file.filename or "document.txt"
    doc_title = (title or "").strip() or filename.rsplit(".", 1)[0] or "Uploaded Document"
    file_size = len(file_bytes)

    if not file_bytes:
        raise AppException(message="The file is empty.", status_code=status.HTTP_400_BAD_REQUEST, error_code="EMPTY_FILE")
    if file_size > MAX_UPLOAD_BYTES:
        raise AppException(message=f"The file is too big. The limit is {MAX_UPLOAD_BYTES // (1024 * 1024)} MB.",
                           status_code=status.HTTP_400_BAD_REQUEST, error_code="FILE_TOO_LARGE")
    source_type = source_type_for(filename)
    if not source_type:
        raise AppException(message="Please upload a PDF, Word (.docx), Excel (.xlsx), CSV or text file.",
                           status_code=status.HTTP_400_BAD_REQUEST, error_code="UNSUPPORTED_FILE_TYPE")

    db_category, category_label = normalize_category(category)
    file_url = await store_original_file(organization_id, filename, file_bytes, file.content_type)

    doc = KnowledgeDocument(
        organization_id=organization_id,
        title=doc_title[:200],
        source_type=source_type,
        category=db_category,
        file_url=file_url,
        file_size_bytes=file_size,
        status="pending",
        metadata_={"original_filename": filename, "category_label": category_label, "stored_in_supabase": bool(file_url)},
    )
    db.add(doc)
    await db.commit()
    await db.refresh(doc)

    try:
        await ingest_document(doc.id, organization_id, db, file_bytes=file_bytes)
        await db.refresh(doc)
    except Exception:
        await db.rollback()
        await db.refresh(doc)

    if doc.status != "indexed":
        raise AppException(
            message=f"The file was saved but could not be read: {doc.error_message or 'no readable text'}. "
                    "If it is a scanned PDF, upload a typed PDF or a Word file instead.",
            status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
            error_code="DOCUMENT_NOT_READABLE",
            details={"document_id": str(doc.id)},
        )

    return SuccessResponse(
        success=True,
        data=KnowledgeDocumentResponse(
            id=doc.id,
            organization_id=doc.organization_id,
            title=doc.title,
            source_type=doc.source_type,
            category=doc.category,
            file_url=doc.file_url,
            file_size_bytes=doc.file_size_bytes,
            status=doc.status,
            error_message=doc.error_message,
            total_chunks=doc.total_chunks,
            metadata=doc.metadata_,
            created_at=doc.created_at or datetime.utcnow(),
            updated_at=doc.updated_at or datetime.utcnow(),
        ),
        message="Document uploaded and indexed successfully." if doc.status == "indexed" else f"Document upload finished with status: {doc.status}",
    )


AGENT_KNOWLEDGE_MAX_CHARS = 20_000


@router.post("/extract", status_code=status.HTTP_200_OK)
async def extract_agent_knowledge(
    organization_id: UUID,
    file: UploadFile = File(...),
    membership=Depends(require_org_staff),
) -> SuccessResponse[dict]:
    """Read the text of an uploaded PDF/Word/Excel/CSV/text file for an agent's knowledge.

    Nothing is stored: the dashboard puts the text into the agent's instructions, so the
    agent answers from it on calls (agents with their own instructions don't use search).
    Long files are cut at AGENT_KNOWLEDGE_MAX_CHARS characters and flagged as truncated.
    """
    from app.services.knowledge import extract_text_from_file
    from app.services.knowledge_files import MAX_UPLOAD_BYTES, source_type_for

    data = await file.read()
    filename = file.filename or "document.pdf"
    if not data:
        raise AppException(message="The file is empty.", status_code=status.HTTP_400_BAD_REQUEST, error_code="EMPTY_FILE")
    if len(data) > MAX_UPLOAD_BYTES:
        raise AppException(message=f"The file is too big. The limit is {MAX_UPLOAD_BYTES // (1024 * 1024)} MB.",
                           status_code=status.HTTP_400_BAD_REQUEST, error_code="FILE_TOO_LARGE")
    if not source_type_for(filename):
        raise AppException(message="Please upload a PDF, Word (.docx), Excel (.xlsx), CSV or text file.",
                           status_code=status.HTTP_400_BAD_REQUEST, error_code="UNSUPPORTED_FILE_TYPE")
    try:
        text = extract_text_from_file(data, filename) or ""
    except ValueError as exc:
        raise AppException(message=str(exc), status_code=status.HTTP_422_UNPROCESSABLE_ENTITY, error_code="DOCUMENT_NOT_READABLE")
    lines = [ln.rstrip() for ln in text.replace("\r", "").split("\n")]
    cleaned, blank = [], False
    for ln in lines:
        if ln.strip():
            cleaned.append(ln)
            blank = False
        elif not blank:
            cleaned.append("")
            blank = True
    text = "\n".join(cleaned).strip()
    if len(text) < 20:
        raise AppException(
            message="No readable text found. If it is a scanned PDF, upload a typed PDF or a Word file instead.",
            status_code=status.HTTP_422_UNPROCESSABLE_ENTITY, error_code="DOCUMENT_NOT_READABLE",
        )
    truncated = len(text) > AGENT_KNOWLEDGE_MAX_CHARS
    title = filename.rsplit(".", 1)[0][:120] or "Uploaded document"
    return SuccessResponse(
        success=True,
        data={"title": title, "filename": filename, "text": text[:AGENT_KNOWLEDGE_MAX_CHARS],
              "chars": min(len(text), AGENT_KNOWLEDGE_MAX_CHARS), "truncated": truncated},
        message="Text extracted.",
    )


@router.post("/{doc_id}/ingest", response_model=SuccessResponse[KnowledgeDocumentResponse])
async def trigger_document_ingestion(
    organization_id: UUID,
    doc_id: UUID,
    db: AsyncSession = Depends(get_db),
    membership=Depends(require_org_staff),
) -> SuccessResponse[KnowledgeDocumentResponse]:
    """Manually trigger or retry ingestion and chunk extraction for an existing document."""
    stmt = select(KnowledgeDocument).where(
        KnowledgeDocument.id == doc_id,
        KnowledgeDocument.organization_id == organization_id,
    )
    res = await db.execute(stmt)
    doc = res.scalar_one_or_none()
    if not doc:
        raise NotFoundException(f"Knowledge document with ID '{doc_id}' not found.")

    await ingest_document(doc.id, organization_id, db)
    await db.refresh(doc)

    return SuccessResponse(
        success=True,
        data=KnowledgeDocumentResponse(
            id=doc.id,
            organization_id=doc.organization_id,
            title=doc.title,
            source_type=doc.source_type,
            category=doc.category,
            file_url=doc.file_url,
            file_size_bytes=doc.file_size_bytes,
            status=doc.status,
            error_message=doc.error_message,
            total_chunks=doc.total_chunks,
            metadata=doc.metadata_,
            created_at=doc.created_at or datetime.utcnow(),
            updated_at=doc.updated_at or datetime.utcnow(),
        ),
        message=f"Document ingested successfully: {doc.total_chunks} chunks indexed.",
    )



@router.get("/{doc_id}", response_model=SuccessResponse[KnowledgeDocumentResponse])
async def get_knowledge_document(
    organization_id: UUID,
    doc_id: UUID,
    db: AsyncSession = Depends(get_db),
    membership=Depends(require_org_member),
) -> SuccessResponse[KnowledgeDocumentResponse]:
    """Get knowledge document details."""
    stmt = select(KnowledgeDocument).where(KnowledgeDocument.id == doc_id, KnowledgeDocument.organization_id == organization_id)
    result = await db.execute(stmt)
    doc = result.scalar_one_or_none()
    if not doc:
        raise NotFoundException(f"Knowledge document with ID '{doc_id}' not found.")

    return SuccessResponse(
        success=True,
        data=KnowledgeDocumentResponse(
            id=doc.id,
            organization_id=doc.organization_id,
            title=doc.title,
            source_type=doc.source_type,
            category=doc.category,
            file_url=doc.file_url,
            file_size_bytes=doc.file_size_bytes,
            status=doc.status,
            error_message=doc.error_message,
            total_chunks=doc.total_chunks,
            metadata=doc.metadata_,
            created_at=doc.created_at,
            updated_at=doc.updated_at,
        ),
        message="Knowledge document retrieved successfully.",
    )


@router.patch("/{doc_id}", response_model=SuccessResponse[KnowledgeDocumentResponse])
async def update_knowledge_document(
    organization_id: UUID,
    doc_id: UUID,
    payload: KnowledgeDocumentUpdate,
    db: AsyncSession = Depends(get_db),
    membership=Depends(require_org_staff),
) -> SuccessResponse[KnowledgeDocumentResponse]:
    """Update knowledge document status, category, title, or indexing error message."""
    stmt = select(KnowledgeDocument).where(KnowledgeDocument.id == doc_id, KnowledgeDocument.organization_id == organization_id)
    result = await db.execute(stmt)
    doc = result.scalar_one_or_none()
    if not doc:
        raise NotFoundException("Knowledge document not found.")

    update_dict = payload.model_dump(exclude_unset=True)
    if "metadata" in update_dict:
        doc.metadata_ = update_dict.pop("metadata")

    for key, value in update_dict.items():
        setattr(doc, key, value)

    await db.commit()
    await db.refresh(doc)

    # Re-ingest if file_url was modified
    if "file_url" in update_dict and doc.file_url:
        try:
            await ingest_document(doc.id, organization_id, db)
            await db.refresh(doc)
        except Exception:
            await db.refresh(doc)


    return SuccessResponse(
        success=True,
        data=KnowledgeDocumentResponse(
            id=doc.id,
            organization_id=doc.organization_id,
            title=doc.title,
            source_type=doc.source_type,
            category=doc.category,
            file_url=doc.file_url,
            file_size_bytes=doc.file_size_bytes,
            status=doc.status,
            error_message=doc.error_message,
            total_chunks=doc.total_chunks,
            metadata=doc.metadata_,
            created_at=doc.created_at,
            updated_at=doc.updated_at,
        ),
        message="Knowledge document updated successfully.",
    )


@router.delete("/{doc_id}", status_code=status.HTTP_204_NO_CONTENT)
async def delete_knowledge_document(
    organization_id: UUID,
    doc_id: UUID,
    db: AsyncSession = Depends(get_db),
    membership=Depends(require_org_admin),
):
    """Delete knowledge document and cascade remove all its indexed chunks (Admin only)."""
    stmt = select(KnowledgeDocument).where(KnowledgeDocument.id == doc_id, KnowledgeDocument.organization_id == organization_id)
    result = await db.execute(stmt)
    doc = result.scalar_one_or_none()
    if not doc:
        raise NotFoundException("Knowledge document not found.")

    await db.delete(doc)
    await db.commit()


@router.get("/{doc_id}/chunks", response_model=SuccessResponse[List[KnowledgeChunkResponse]])
async def list_document_chunks(
    organization_id: UUID,
    doc_id: UUID,
    db: AsyncSession = Depends(get_db),
    membership=Depends(require_org_member),
) -> SuccessResponse[List[KnowledgeChunkResponse]]:
    """List text chunks generated for a knowledge document."""
    # Verify document exists in organization
    doc_res = await db.execute(select(KnowledgeDocument).where(KnowledgeDocument.id == doc_id, KnowledgeDocument.organization_id == organization_id))
    if not doc_res.scalar_one_or_none():
        raise NotFoundException("Knowledge document not found.")

    stmt = select(KnowledgeChunk).where(KnowledgeChunk.document_id == doc_id, KnowledgeChunk.organization_id == organization_id).order_by(KnowledgeChunk.chunk_index.asc())
    result = await db.execute(stmt)
    chunks = result.scalars().all()

    items = [
        KnowledgeChunkResponse(
            id=c.id,
            organization_id=c.organization_id,
            document_id=c.document_id,
            chunk_index=c.chunk_index,
            content=c.content,
            metadata=c.metadata_,
            created_at=c.created_at,
        )
        for c in chunks
    ]

    return SuccessResponse(success=True, data=items, message="Knowledge chunks retrieved successfully.")
