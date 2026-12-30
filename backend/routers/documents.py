"""
Documents Router for Knowledge Vault.

Endpoints for managing collections and documents.
"""
import asyncio
import logging
import os

from fastapi import APIRouter, Depends, HTTPException, Request
from sqlalchemy.orm import Session as DBSession
from starlette.concurrency import run_in_threadpool
from starlette.datastructures import Headers, UploadFile
from starlette.formparsers import MultiPartException, MultiPartParser

from backend.dependencies import get_db
from backend.routers.auth import get_current_user
from backend.services.audit_service import AuditService, client_ip
from backend.services.document_service import DocumentService
from backend.services.extraction import ExtractionError, assert_magic_bytes
from backend.schemas.document import (
    CollectionCreate,
    CollectionUpdate,
    CollectionResponse,
    DocumentResponse,
    DocumentSearchRequest,
    DocumentSearchResponse,
    DocumentSearchResult,
)

logger = logging.getLogger(__name__)

router = APIRouter(prefix="/api/documents", tags=["documents"])


def get_document_service(db: DBSession = Depends(get_db)) -> DocumentService:
    return DocumentService(db)


# ========== Collections ==========


@router.post("/collections", response_model=CollectionResponse)
def create_collection(
    data: CollectionCreate,
    user=Depends(get_current_user),
    service: DocumentService = Depends(get_document_service),
):
    """Create a new collection."""
    collection = service.create_collection(
        user_id=user.id,
        name=data.name,
        description=data.description,
    )
    return _collection_to_response(collection)


@router.get("/collections", response_model=list[CollectionResponse])
def list_collections(
    user=Depends(get_current_user),
    service: DocumentService = Depends(get_document_service),
):
    """List all collections for the current user."""
    collections = service.list_collections(user.id)
    return [_collection_to_response(c) for c in collections]


@router.get("/collections/{collection_id}", response_model=CollectionResponse)
def get_collection(
    collection_id: int,
    user=Depends(get_current_user),
    service: DocumentService = Depends(get_document_service),
):
    """Get a single collection."""
    collection = service.get_collection(collection_id, user.id)
    if not collection:
        raise HTTPException(status_code=404, detail="Collection not found")
    return _collection_to_response(collection)


@router.patch("/collections/{collection_id}", response_model=CollectionResponse)
def update_collection(
    collection_id: int,
    data: CollectionUpdate,
    user=Depends(get_current_user),
    service: DocumentService = Depends(get_document_service),
):
    """Update a collection."""
    collection = service.update_collection(
        collection_id=collection_id,
        user_id=user.id,
        name=data.name,
        description=data.description,
    )
    if not collection:
        raise HTTPException(status_code=404, detail="Collection not found")
    return _collection_to_response(collection)


@router.delete("/collections/{collection_id}")
def delete_collection(
    collection_id: int,
    user=Depends(get_current_user),
    service: DocumentService = Depends(get_document_service),
):
    """Delete a collection and all its documents."""
    if not service.delete_collection(collection_id, user.id):
        raise HTTPException(status_code=404, detail="Collection not found")
    return {"message": "Collection deleted"}


# ========== Documents ==========


ALLOWED_CONTENT_TYPES = {
    "application/pdf": "pdf",
    "text/plain": "txt",
    "text/csv": "csv",
    "application/vnd.openxmlformats-officedocument.wordprocessingml.document": "docx",
    "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet": "xlsx",
    "application/vnd.openxmlformats-officedocument.presentationml.presentation": "pptx",
    "image/png": "png",
    "image/jpeg": "jpeg",
    "image/jpg": "jpeg",
    "image/webp": "webp",
    "image/gif": "gif",
}

EXT_TO_TYPE = {
    "pdf": "pdf",
    "txt": "txt",
    "text": "txt",
    "csv": "csv",
    "docx": "docx",
    "xlsx": "xlsx",
    "pptx": "pptx",
    "png": "png",
    "jpg": "jpeg",
    "jpeg": "jpeg",
    "webp": "webp",
    "gif": "gif",
}

MAX_UPLOAD_BYTES = 25 * 1024 * 1024
MAX_UPLOAD_BODY_BYTES = MAX_UPLOAD_BYTES + (1024 * 1024)
DEFAULT_UPLOAD_TIMEOUT = 600
DEFAULT_UPLOAD_CONCURRENCY = 2
ALLOWED_TYPES_MESSAGE = (
    "Unsupported file type. Allowed: PDF, DOCX, XLSX, PPTX, TXT, CSV, "
    "PNG, JPG, WEBP, GIF"
)
_upload_slots: asyncio.Semaphore | None = None


def _upload_concurrency() -> int:
    raw = (os.getenv("NEBULUS_UPLOAD_CONCURRENCY") or "").strip()
    try:
        value = int(raw) if raw else DEFAULT_UPLOAD_CONCURRENCY
    except ValueError:
        value = DEFAULT_UPLOAD_CONCURRENCY
    return max(1, value)


def _upload_timeout() -> int:
    raw = (os.getenv("NEBULUS_UPLOAD_TIMEOUT") or "").strip()
    try:
        value = int(raw) if raw else DEFAULT_UPLOAD_TIMEOUT
    except ValueError:
        value = DEFAULT_UPLOAD_TIMEOUT
    return max(30, value)


def _upload_semaphore() -> asyncio.Semaphore:
    global _upload_slots
    if _upload_slots is None:
        _upload_slots = asyncio.Semaphore(_upload_concurrency())
    return _upload_slots


async def _read_capped_body(request: Request) -> bytes:
    """Read the request body, stopping once the upload cap is exceeded."""
    declared = request.headers.get("content-length")
    if declared:
        try:
            if int(declared) > MAX_UPLOAD_BODY_BYTES:
                raise HTTPException(
                    status_code=400,
                    detail="File too large. Maximum size is 25MB.",
                )
        except ValueError:
            pass
    chunks: list[bytes] = []
    total = 0
    async for chunk in request.stream():
        total += len(chunk)
        if total > MAX_UPLOAD_BODY_BYTES:
            raise HTTPException(
                status_code=400,
                detail="File too large. Maximum size is 25MB.",
            )
        chunks.append(chunk)
    return b"".join(chunks)


async def _parse_upload_form(request: Request) -> tuple[UploadFile, int | None]:
    body = await _read_capped_body(request)

    async def _stream():
        yield body

    parser = MultiPartParser(
        Headers(request.headers),
        _stream(),
        max_files=1,
        max_fields=8,
        max_part_size=MAX_UPLOAD_BYTES,
    )
    try:
        form = await parser.parse()
    except MultiPartException as exc:
        raise HTTPException(status_code=400, detail="Upload one file at a time.") from exc

    upload = form.get("file")
    if not isinstance(upload, UploadFile):
        raise HTTPException(status_code=400, detail="Upload one file at a time.")
    raw_collection = form.get("collection_id")
    collection_id = None
    if raw_collection not in (None, ""):
        try:
            collection_id = int(str(raw_collection))
        except ValueError as exc:
            raise HTTPException(status_code=400, detail="Collection not found") from exc
    return upload, collection_id


def _upload_with_deadline(
    service: DocumentService,
    user_id: int,
    filename: str,
    content: bytes,
    content_type: str,
    collection_id: int | None,
    timeout: int,
):
    """Run upload work with a best-effort deadline checked inside extraction."""
    from backend.services.extraction import begin_upload_deadline, end_upload_deadline

    token = begin_upload_deadline(timeout)
    try:
        return service.upload_document(
            user_id, filename, content, content_type, collection_id
        )
    finally:
        end_upload_deadline(token)


def resolve_doc_type(filename: str, content_type: str) -> str | None:
    """Map a filename/MIME pair to a normalized document type."""
    ext = filename.rsplit(".", 1)[-1].lower() if "." in filename else ""
    if ext in EXT_TO_TYPE:
        return EXT_TO_TYPE[ext]
    if content_type in ALLOWED_CONTENT_TYPES:
        return ALLOWED_CONTENT_TYPES[content_type]
    return None


@router.post("/upload", response_model=DocumentResponse)
async def upload_document(
    request: Request,
    user=Depends(get_current_user),
    service: DocumentService = Depends(get_document_service),
    db: DBSession = Depends(get_db),
):
    """Upload a document to the knowledge vault."""
    file, collection_id = await _parse_upload_form(request)
    filename = file.filename or ""
    doc_type = resolve_doc_type(filename, file.content_type or "")
    if not doc_type:
        raise HTTPException(status_code=400, detail=ALLOWED_TYPES_MESSAGE)

    content = await file.read()
    if len(content) > MAX_UPLOAD_BYTES:
        raise HTTPException(
            status_code=400,
            detail="File too large. Maximum size is 25MB.",
        )
    try:
        assert_magic_bytes(content, doc_type)
    except ExtractionError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc

    try:
        async with _upload_semaphore():
            document = await run_in_threadpool(
                _upload_with_deadline,
                service,
                user.id,
                file.filename or "unnamed",
                content,
                doc_type,
                collection_id,
                _upload_timeout(),
            )
    except ValueError as e:
        safe = str(e) if isinstance(e, ExtractionError) else "Document processing failed."
        if str(e) == "Collection not found":
            safe = "Collection not found"
        AuditService(db).record(
            "document.upload_failed", user=user, resource_type="document",
            detail={"filename": file.filename, "error": safe[:200]}, ip_address=client_ip(request),
        )
        raise HTTPException(status_code=400, detail=safe)
    if document.status != "ready":
        error = document.error_message or "Document processing failed"
        AuditService(db).record(
            "document.upload_failed", user=user, resource_type="document",
            resource_id=document.id,
            detail={"filename": file.filename, "error": error[:200]},
            ip_address=client_ip(request),
        )
        raise HTTPException(status_code=400, detail=error)
    AuditService(db).record(
        "document.upload", user=user, resource_type="document", resource_id=document.id,
        doc_ids=[document.id], ip_address=client_ip(request),
        detail={"filename": document.filename, "collection_id": collection_id,
                "chunks": document.chunk_count, "status": document.status},
    )
    return document


@router.get("", response_model=list[DocumentResponse])
def list_documents(
    collection_id: int | None = None,
    user=Depends(get_current_user),
    service: DocumentService = Depends(get_document_service),
):
    """List documents, optionally filtered by collection."""
    return service.list_documents(user.id, collection_id)


@router.get("/{document_id}", response_model=DocumentResponse)
def get_document(
    document_id: int,
    user=Depends(get_current_user),
    service: DocumentService = Depends(get_document_service),
):
    """Get a single document."""
    document = service.get_document(document_id, user.id)
    if not document:
        raise HTTPException(status_code=404, detail="Document not found")
    return document


@router.get("/{document_id}/chunks/{chunk_index}")
def get_document_chunk(
    document_id: int,
    chunk_index: int,
    request: Request,
    user=Depends(get_current_user),
    service: DocumentService = Depends(get_document_service),
    db: DBSession = Depends(get_db),
):
    """Return one chunk of a document so the UI can show a cited source."""
    document = service.get_document(document_id, user.id)
    if not document or chunk_index < 0 or chunk_index >= (document.chunk_count or 0):
        raise HTTPException(status_code=404, detail="Source not found")
    text = service.get_chunk_text(user.id, document_id, chunk_index)
    if text is None:
        raise HTTPException(status_code=404, detail="Source text unavailable")
    AuditService(db).record(
        "document.view_source", user=user, resource_type="document", resource_id=document_id,
        doc_ids=[document_id], detail={"chunk_index": chunk_index}, ip_address=client_ip(request),
    )
    return {
        "document_id": document.id,
        "filename": document.filename,
        "chunk_index": chunk_index,
        "chunk_count": document.chunk_count,
        "text": text,
    }


@router.delete("/{document_id}")
def delete_document(
    document_id: int,
    request: Request,
    user=Depends(get_current_user),
    service: DocumentService = Depends(get_document_service),
    db: DBSession = Depends(get_db),
):
    """Delete a document."""
    if not service.delete_document(document_id, user.id):
        raise HTTPException(status_code=404, detail="Document not found")
    AuditService(db).record(
        "document.delete", user=user, resource_type="document", resource_id=document_id,
        doc_ids=[document_id], ip_address=client_ip(request),
    )
    return {"message": "Document deleted"}


@router.post("/search", response_model=DocumentSearchResponse)
def search_documents(
    data: DocumentSearchRequest,
    user=Depends(get_current_user),
    service: DocumentService = Depends(get_document_service),
):
    """Search documents using semantic search."""
    results = service.search_documents(
        user_id=user.id,
        query=data.query,
        collection_ids=data.collection_ids,
        top_k=data.top_k,
    )
    return DocumentSearchResponse(
        results=[
            DocumentSearchResult(
                document_id=r["document_id"],
                filename=r["filename"],
                chunk_text=r["chunk_text"],
                similarity=r["similarity"],
            )
            for r in results
        ]
    )


def _collection_to_response(collection) -> CollectionResponse:
    """Convert a Collection model to response with document count."""
    return CollectionResponse(
        id=collection.id,
        name=collection.name,
        description=collection.description,
        is_default=collection.is_default,
        document_count=len(collection.documents) if collection.documents else 0,
        created_at=collection.created_at,
    )
