"""
Documents Router for Knowledge Vault.

Endpoints for managing collections and documents.
"""
import logging
from fastapi import APIRouter, Depends, HTTPException, UploadFile, File, Form, Request
from sqlalchemy.orm import Session as DBSession

from backend.dependencies import get_db
from backend.routers.auth import get_current_user
from backend.services.audit_service import AuditService, client_ip
from backend.services.document_service import DocumentService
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
ALLOWED_TYPES_MESSAGE = (
    "Unsupported file type. Allowed: PDF, DOCX, XLSX, PPTX, TXT, CSV, "
    "PNG, JPG, WEBP, GIF"
)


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
    file: UploadFile = File(...),
    collection_id: int | None = Form(None),
    user=Depends(get_current_user),
    service: DocumentService = Depends(get_document_service),
    db: DBSession = Depends(get_db),
):
    """Upload a document to the knowledge vault."""
    filename = file.filename or ""
    doc_type = resolve_doc_type(filename, file.content_type or "")
    if not doc_type:
        raise HTTPException(status_code=400, detail=ALLOWED_TYPES_MESSAGE)

    # Read file content
    content = await file.read()

    if len(content) > MAX_UPLOAD_BYTES:
        raise HTTPException(
            status_code=400,
            detail="File too large. Maximum size is 25MB.",
        )

    try:
        document = service.upload_document(
            user_id=user.id,
            filename=file.filename or "unnamed",
            content=content,
            content_type=doc_type,
            collection_id=collection_id,
        )
    except ValueError as e:
        AuditService(db).record(
            "document.upload_failed", user=user, resource_type="document",
            detail={"filename": file.filename, "error": str(e)[:200]}, ip_address=client_ip(request),
        )
        raise HTTPException(status_code=400, detail=str(e))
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
