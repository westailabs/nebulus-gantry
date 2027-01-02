import asyncio
import logging
import threading
from datetime import datetime, timezone
from pathlib import Path
from typing import AsyncGenerator, Callable, Generator, Optional

from fastapi import APIRouter, Depends, HTTPException, Query, Request
from fastapi.responses import StreamingResponse, Response
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session as DBSession
from starlette.types import Receive, Scope, Send

from backend.dependencies import get_db
from backend.config import DATA_DIR
from backend.models.collection import Collection
from backend.models.conversation import Conversation
from backend.models.document import Document
from backend.models.message import Message
from backend.models.persona import Persona
from backend.models.session import Session
from backend.models.user import User
from backend.routers.auth import get_current_user
from backend.schemas.admin import (
    CreateUserRequest,
    DeleteUserResponse,
    ModelInfo,
    UpdateUserRequest,
    ModelListResponse,
    RestartServiceResponse,
    ServiceListResponse,
    ServiceStatus,
    SwitchModelRequest,
    SwitchModelResponse,
    UnloadModelResponse,
    UserAdminResponse,
    UserListResponse,
    ChatToolsSettingsResponse,
    ChatToolsSettingsUpdate,
    ChatToolsPersonaAllowlistUpdate,
)
from backend.services import audit_service
from backend.services.chroma_pool import get_chroma_client
from backend.services.audit_service import AuditService, client_ip, event_to_dict, events_to_csv
from backend.services.auth_service import AuthService, hash_password
from backend.services.model_service import ModelService
from backend.services.persona_service import PersonaService
from backend.services.docker_service import (
    DockerUnavailable,
    ServiceAccessDenied,
    release_log_stream_slot,
    try_acquire_log_stream_slot,
)
from backend.services.service_manager import ServiceManager
from backend.services.runner.service import get_runner_service
from backend.services.vector_quarantine import quarantine_user_collection
from backend.schemas.persona import PersonaCreate, PersonaUpdate, PersonaResponse
from backend.utils.rate_limit import reset_attempts

logger = logging.getLogger(__name__)

# Singleton service instances (gracefully handle unavailable backends)
_service_manager = ServiceManager()
_model_service = ModelService()

router = APIRouter(prefix="/api/admin", tags=["admin"])


def make_one_shot_releaser(release: Callable[[], None]) -> Callable[[], None]:
    """Return a releaser that runs ``release`` at most once (thread-safe)."""
    lock = threading.Lock()
    done = False

    def release_once() -> None:
        nonlocal done
        with lock:
            if done:
                return
            done = True
        release()

    return release_once


class GuardedStreamingResponse(StreamingResponse):
    """StreamingResponse that always runs ``on_done`` when the ASGI call ends.

    Needed so a concurrency slot reserved before headers are sent is released
    even when ``http.response.start`` fails and the body generator never runs.
    """

    def __init__(self, *args, on_done: Optional[Callable[[], None]] = None, **kwargs):
        super().__init__(*args, **kwargs)
        self._on_done = on_done

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        try:
            await super().__call__(scope, receive, send)
        finally:
            if self._on_done is not None:
                self._on_done()
            # Starlette may leave the body iterator open when response start
            # fails; always close it so generators/slots release promptly.
            iterator = getattr(self, "body_iterator", None)
            aclose = getattr(iterator, "aclose", None)
            if aclose is not None:
                try:
                    await aclose()
                except Exception:
                    pass


def _unavailable_detail() -> str:
    """503 detail; names the cause when Docker is off (for example, no explicit host)."""
    reason = getattr(_service_manager, "unavailable_reason", None)
    if isinstance(reason, str) and reason:
        return f"Service management is not available: {reason}"
    return "Service management is not available"


def shutdown_docker_service() -> None:
    """Close service management clients on application shutdown."""
    _service_manager.close()


def _cleanup_deleted_user_data(user_id: int) -> None:
    """Invalidate pending work and isolate persistent data for a deleted user."""
    try:
        runner = get_runner_service()
        runner.tasks.invalidate_user(user_id)
        runner.previews.invalidate_user(user_id)
    except Exception:
        logger.warning("Pending work invalidation failed for user_id=%s", user_id)

    try:
        (Path(DATA_DIR) / f"user_{user_id}_graph.json").unlink(missing_ok=True)
    except OSError:
        logger.warning("Graph cleanup failed for user_id=%s", user_id)

    try:
        chroma = get_chroma_client()
        if chroma is None:
            logger.warning("ChromaDB cleanup unavailable for user_id=%s", user_id)
            return
        for kind in ("documents", "messages"):
            try:
                quarantine_user_collection(chroma, user_id, kind)
            except Exception:
                logger.warning(
                    "ChromaDB cleanup failed for user_id=%s collection=%s",
                    user_id,
                    kind,
                )
    except Exception:
        logger.warning("ChromaDB cleanup unavailable for user_id=%s", user_id)


MAX_AUDIT_EXPORT_ROWS = 100_000


def require_admin(user=Depends(get_current_user)):
    """Dependency that ensures the current user has admin role.

    Raises HTTPException 403 if user is not an admin.
    """
    if user.role != "admin":
        raise HTTPException(status_code=403, detail="Admin access required")
    return user


# ── User Management ──────────────────────────────────────────────────────────


@router.get("/users", response_model=UserListResponse)
def list_users(
    db: DBSession = Depends(get_db),
    admin=Depends(require_admin),
):
    """List all users (does not return password hashes)."""
    users = db.query(User).all()
    return UserListResponse(users=users)


@router.post("/users", response_model=UserAdminResponse, status_code=201)
def create_user(
    request: CreateUserRequest,
    http_request: Request,
    db: DBSession = Depends(get_db),
    admin=Depends(require_admin),
):
    """Create a new user. Returns 409 if the email already exists."""
    auth_service = AuthService(db)
    try:
        user = auth_service.create_user(
            email=request.email,
            password=request.password,
            display_name=request.display_name,
            role=request.role,
        )
    except IntegrityError:
        db.rollback()
        raise HTTPException(status_code=409, detail="Email already exists")
    AuditService(db).record(
        "user.create", user=admin, resource_type="user", resource_id=user.id,
        ip_address=client_ip(http_request), detail={"email": user.email, "role": user.role},
    )
    return user


@router.patch("/users/{user_id}", response_model=UserAdminResponse)
def update_user(
    user_id: int,
    request: UpdateUserRequest,
    http_request: Request,
    db: DBSession = Depends(get_db),
    admin=Depends(require_admin),
):
    """Update a user's display name, role, or password."""
    user = db.query(User).filter(User.id == user_id).first()
    if not user:
        raise HTTPException(status_code=404, detail="User not found")
    role_before = user.role
    if request.display_name is not None:
        user.display_name = request.display_name
    if request.role is not None:
        user.role = request.role
    if request.password is not None:
        user.password_hash = hash_password(request.password)
        reset_attempts(user.email)  # a password reset also clears any login lockout
    db.commit()
    db.refresh(user)
    AuditService(db).record(
        "user.update", user=admin, resource_type="user", resource_id=user.id,
        ip_address=client_ip(http_request),
        detail={"email": user.email, "role_before": role_before, "role_after": user.role,
                "password_changed": request.password is not None,
                "display_name_changed": request.display_name is not None},
    )
    return user


@router.delete("/users/{user_id}", response_model=DeleteUserResponse)
def delete_user(
    user_id: int,
    http_request: Request,
    db: DBSession = Depends(get_db),
    admin=Depends(require_admin),
):
    """Delete a user by ID. Cannot delete yourself."""
    if user_id == admin.id:
        raise HTTPException(status_code=400, detail="Cannot delete yourself")
    user = db.query(User).filter(User.id == user_id).first()
    if not user:
        raise HTTPException(status_code=404, detail="User not found")
    owner_id = int(user.id)
    email = user.email
    role = user.role
    # Conversations and sessions have no ON DELETE CASCADE, so remove them
    # before the user row. Messages cascade from conversations.
    conv_ids = [
        row[0]
        for row in db.query(Conversation.id)
        .filter(Conversation.user_id == owner_id)
        .all()
    ]
    message_count = 0
    conversation_count = 0
    if conv_ids:
        message_count = db.query(Message).filter(Message.conversation_id.in_(conv_ids)).delete(
            synchronize_session=False
        )
        conversation_count = db.query(Conversation).filter(Conversation.user_id == owner_id).delete(
            synchronize_session=False
        )
    document_count = db.query(Document).filter(Document.user_id == owner_id).delete(
        synchronize_session=False
    )
    collection_count = db.query(Collection).filter(Collection.user_id == owner_id).delete(
        synchronize_session=False
    )
    persona_count = db.query(Persona).filter(Persona.user_id == owner_id).delete(
        synchronize_session=False
    )
    db.query(Session).filter(Session.user_id == owner_id).delete()

    _cleanup_deleted_user_data(owner_id)
    db.delete(user)
    db.commit()
    AuditService(db).record(
        "user.delete", user=admin, resource_type="user", resource_id=owner_id,
        ip_address=client_ip(http_request),
        detail={
            "conversation_ids": conv_ids,
            "conversations": conversation_count,
            "messages": message_count,
            "documents": document_count,
            "collections": collection_count,
            "personas": persona_count,
            "role": role,
        },
    )
    return DeleteUserResponse(message=f"User {email} deleted")


# ── Service Management ───────────────────────────────────────────────────────


@router.get("/services", response_model=ServiceListResponse)
def list_services(admin=Depends(require_admin)):
    """List Nebulus service statuses."""
    if not _service_manager.available:
        raise HTTPException(status_code=503, detail=_unavailable_detail())
    try:
        services = _service_manager.list_services()
    except DockerUnavailable as exc:
        raise HTTPException(
            status_code=503,
            detail=f"Service management is not available: {exc}",
        ) from exc
    return ServiceListResponse(
        services=[
            ServiceStatus(
                name=s["name"],
                status=s["status"],
                container_id=s.get("container_id"),
            )
            for s in services
        ]
    )


@router.post("/services/{service_name}/restart", response_model=RestartServiceResponse)
def restart_service(service_name: str, admin=Depends(require_admin)):
    """Restart a service by name."""
    if not _service_manager.available:
        raise HTTPException(status_code=503, detail=_unavailable_detail())
    try:
        success = _service_manager.restart_service(service_name)
    except ServiceAccessDenied:
        raise HTTPException(status_code=403, detail="Service is not permitted")
    except DockerUnavailable as exc:
        raise HTTPException(
            status_code=503,
            detail=f"Service management is not available: {exc}",
        ) from exc
    if not success:
        raise HTTPException(
            status_code=404, detail=f"Service '{service_name}' not found"
        )
    return RestartServiceResponse(
        message=f"Service '{service_name}' restarted successfully",
        service=service_name,
    )


# ── Model Management ─────────────────────────────────────────────────────────


@router.get("/models", response_model=ModelListResponse)
async def list_models(admin=Depends(require_admin)):
    """List available LLM models.

    Returns an empty list if the LLM server is unreachable (graceful degradation).
    """
    models = await _model_service.list_models()
    return ModelListResponse(
        models=[
            ModelInfo(id=m["id"], name=m["name"], active=m["active"])
            for m in models
        ]
    )


@router.post("/models/switch", response_model=SwitchModelResponse)
async def switch_model(request: SwitchModelRequest, admin=Depends(require_admin)):
    """Switch the active LLM model.

    Returns 503 if the model switch fails (e.g., LLM server unreachable
    or model switching not supported).
    """
    success = await _model_service.switch_model(request.model_id)
    if not success:
        raise HTTPException(
            status_code=503,
            detail="Failed to switch model. Is the LLM server available?",
        )
    return SwitchModelResponse(
        message=f"Model switched to {request.model_id}",
        model_id=request.model_id,
    )


@router.post("/models/unload", response_model=UnloadModelResponse)
async def unload_model(admin=Depends(require_admin)):
    """Unload the currently loaded model from the LLM server."""
    success = await _model_service.unload_model()
    if not success:
        raise HTTPException(
            status_code=503,
            detail="Failed to unload model. Is the LLM server available?",
        )
    return UnloadModelResponse(message="Model unloaded successfully")


# ── Log Streaming ─────────────────────────────────────────────────────────────


def _authorize_log_stream(service_name: str) -> None:
    """Raise HTTPException unless the named service may be streamed."""
    if not _service_manager.available:
        raise HTTPException(status_code=503, detail=_unavailable_detail())
    try:
        _service_manager.authorize(service_name)
    except ServiceAccessDenied:
        raise HTTPException(status_code=403, detail="Service is not permitted")
    except DockerUnavailable as exc:
        raise HTTPException(
            status_code=503,
            detail=f"Service management is not available: {exc}",
        ) from exc


async def _watch_client_disconnect(
    request: Request, stop_event: threading.Event
) -> None:
    while not stop_event.is_set():
        if await request.is_disconnected():
            stop_event.set()
            return
        await asyncio.sleep(0.1)


def _next_log_line(gen: Generator[str, None, None], exhausted: object):
    # StopIteration cannot cross asyncio.to_thread / Future boundaries.
    try:
        return next(gen)
    except StopIteration:
        return exhausted


async def _sse_log_events(
    request: Request,
    service_name: str,
    stop_event: threading.Event,
    release_once: Callable[[], None],
) -> AsyncGenerator[str, None]:
    """Yield SSE log lines; stop promptly on client disconnect."""
    watch: Optional[asyncio.Task] = None
    lines: Optional[Generator[str, None, None]] = None
    exhausted = object()
    try:
        watch = asyncio.create_task(_watch_client_disconnect(request, stop_event))
        lines = _service_manager.stream_logs(
            service_name,
            slot_reserved=True,
            stop_event=stop_event,
        )
        yielded = False
        while not stop_event.is_set():
            line = await asyncio.to_thread(_next_log_line, lines, exhausted)
            if line is exhausted:
                break
            yielded = True
            yield f"data: {line}\n\n"
        if not yielded and not stop_event.is_set():
            yield "data: [No service found]\n\n"
    finally:
        # Nested finally so CancelledError from ``await watch`` cannot skip
        # lines.close() / release_once(). Catch CancelledError + Exception only
        # — never BaseException (would swallow SystemExit/KeyboardInterrupt).
        stop_event.set()
        try:
            if watch is not None:
                watch.cancel()
                try:
                    await watch
                except asyncio.CancelledError:
                    pass
                except Exception:
                    pass
        finally:
            if lines is not None:
                try:
                    lines.close()
                except Exception:
                    pass
            release_once()


@router.get("/logs/{service_name}")
async def stream_logs(
    service_name: str,
    request: Request,
    admin=Depends(require_admin),
):
    """Stream service logs via SSE.

    Returns real-time log output from the named service.
    Returns 503 if service management is not available.
    """
    _authorize_log_stream(service_name)

    # Reserve the concurrency slot before SSE headers so a full cap is 503, not
    # a truncated 200 after StreamingResponse has already started.
    if not try_acquire_log_stream_slot():
        raise HTTPException(
            status_code=503,
            detail="Too many log streams are already active",
        )

    release_once = make_one_shot_releaser(release_log_stream_slot)
    stop_event = threading.Event()
    return GuardedStreamingResponse(
        _sse_log_events(request, service_name, stop_event, release_once),
        media_type="text/event-stream",
        on_done=release_once,
    )


# ── Data Export ─────────────────────────────────────────────────────────────


# ── Audit Log ─────────────────────────────────────────────────────────────────


@router.get("/audit")
def list_audit_events(
    action: str | None = Query(default=None),
    user_id: int | None = Query(default=None),
    limit: int = Query(default=100, ge=1, le=1000),
    offset: int = Query(default=0, ge=0),
    admin=Depends(require_admin),
    db: DBSession = Depends(get_db),
):
    """List audit events, newest first."""
    events, total = AuditService(db).list_events(action=action, user_id=user_id, limit=limit, offset=offset)
    return {"total": total, "events": [event_to_dict(e) for e in events],
            "audit_write_failures": audit_service.write_failures}


@router.get("/audit/export.csv")
def export_audit_csv(
    request: Request,
    action: str | None = Query(default=None),
    user_id: int | None = Query(default=None),
    admin=Depends(require_admin),
    db: DBSession = Depends(get_db),
):
    """Download audit events as CSV (up to 100k rows). The export is itself audited."""
    svc = AuditService(db)
    events, total = svc.list_events(action=action, user_id=user_id, limit=MAX_AUDIT_EXPORT_ROWS)
    body = events_to_csv(events)
    svc.record("audit.export", user=admin, ip_address=client_ip(request),
               detail={"rows": len(events), "total": total, "truncated": total > len(events),
                       "action_filter": action, "user_filter": user_id})
    stamp = datetime.now(timezone.utc).strftime("%Y%m%d-%H%M%SZ")
    return Response(
        content=body,
        media_type="text/csv",
        headers={"Content-Disposition": f"attachment; filename=gantry-audit-{stamp}.csv"},
    )


@router.post("/export/bulk")
def bulk_export(
    request: Request,
    user_id: int | None = Query(default=None),
    date_from: datetime | None = Query(default=None),
    date_to: datetime | None = Query(default=None),
    admin=Depends(require_admin),
    db: DBSession = Depends(get_db),
):
    """Export multiple conversations as a ZIP file of JSON exports.

    Args:
        user_id: Filter by specific user (None = all users).
        date_from: Filter conversations created after this date.
        date_to: Filter conversations created before this date.

    Returns:
        ZIP file containing JSON exports.
    """
    from backend.services.export_service import ExportService

    export_service = ExportService(db)
    zip_buffer = export_service.bulk_export(user_id, date_from, date_to)
    AuditService(db).record(
        "conversation.bulk_export", user=admin, ip_address=client_ip(request),
        detail={"user_filter": user_id,
                "date_from": date_from.isoformat() if date_from else None,
                "date_to": date_to.isoformat() if date_to else None},
    )

    return Response(
        content=zip_buffer.getvalue(),
        media_type="application/zip",
        headers={"Content-Disposition": "attachment; filename=conversations-export.zip"},
    )


# ── System Personas ─────────────────────────────────────────────────────────────


def get_persona_service(db: DBSession = Depends(get_db)) -> PersonaService:
    return PersonaService(db)


@router.post("/personas", response_model=PersonaResponse, status_code=201)
def create_system_persona(
    data: PersonaCreate,
    http_request: Request,
    admin=Depends(require_admin),
    service: PersonaService = Depends(get_persona_service),
):
    """Create a new system persona (available to all users)."""
    persona = service.create_persona(
        user_id=None,  # System persona
        name=data.name,
        description=data.description,
        system_prompt=data.system_prompt,
        temperature=data.temperature,
        model_id=data.model_id,
    )
    AuditService(service.db).record(
        "persona.create", user=admin, resource_type="persona", resource_id=persona.id,
        ip_address=client_ip(http_request), detail={"scope": "system", "name": persona.name, "changed": sorted(data.model_dump(exclude_unset=True))},
    )
    return _persona_to_response(persona)


@router.get("/personas", response_model=list[PersonaResponse])
def list_system_personas(
    admin=Depends(require_admin),
    service: PersonaService = Depends(get_persona_service),
):
    """List all system personas."""
    personas = service.list_system_personas()
    return [_persona_to_response(p) for p in personas]


@router.patch("/personas/{persona_id}", response_model=PersonaResponse)
def update_system_persona(
    persona_id: int,
    data: PersonaUpdate,
    http_request: Request,
    admin=Depends(require_admin),
    service: PersonaService = Depends(get_persona_service),
):
    """Update a system persona."""
    persona = service.update_system_persona(
        persona_id=persona_id,
        name=data.name,
        description=data.description,
        system_prompt=data.system_prompt,
        temperature=data.temperature,
        model_id=data.model_id,
    )
    if not persona:
        raise HTTPException(status_code=404, detail="System persona not found")
    AuditService(service.db).record(
        "persona.update", user=admin, resource_type="persona", resource_id=persona.id,
        ip_address=client_ip(http_request), detail={"scope": "system", "name": persona.name, "changed": sorted(data.model_dump(exclude_unset=True))},
    )
    return _persona_to_response(persona)


@router.delete("/personas/{persona_id}")
def delete_system_persona(
    persona_id: int,
    http_request: Request,
    admin=Depends(require_admin),
    service: PersonaService = Depends(get_persona_service),
):
    """Delete a system persona."""
    if not service.delete_system_persona(persona_id):
        raise HTTPException(status_code=404, detail="System persona not found")
    AuditService(service.db).record(
        "persona.delete", user=admin, resource_type="persona", resource_id=persona_id,
        ip_address=client_ip(http_request), detail={"scope": "system"},
    )
    return {"message": "System persona deleted"}


def _persona_to_response(persona) -> PersonaResponse:
    """Convert a Persona model to response."""
    return PersonaResponse(
        id=persona.id,
        user_id=persona.user_id,
        name=persona.name,
        description=persona.description,
        system_prompt=persona.system_prompt,
        temperature=persona.temperature,
        model_id=persona.model_id,
        is_default=persona.is_default,
        is_system=persona.user_id is None,
        created_at=persona.created_at,
    )


# ── Chat tools ────────────────────────────────────────────────────────────────


@router.get("/chat-tools", response_model=ChatToolsSettingsResponse)
def get_chat_tools_settings(
    db: DBSession = Depends(get_db),
    admin=Depends(require_admin),
):
    """Return the persisted chat-tools flag and allowlists."""
    from backend.services.chat_tools.settings_store import ChatToolsSettings

    return ChatToolsSettings(db).snapshot()


@router.put("/chat-tools", response_model=ChatToolsSettingsResponse)
def update_chat_tools_settings(
    request: ChatToolsSettingsUpdate,
    http_request: Request,
    db: DBSession = Depends(get_db),
    admin=Depends(require_admin),
):
    """Persist the chat-tools master switch and instance allowlist."""
    from backend.services.chat_tools.settings_store import ChatToolsSettings

    store = ChatToolsSettings(db)
    if request.enabled is not None:
        store.set_enabled(request.enabled)
    if request.instance_allowlist is not None:
        store.set_instance_allowlist(request.instance_allowlist)
    AuditService(db).record(
        "chat_tools.update",
        user=admin,
        ip_address=client_ip(http_request),
        detail={
            "enabled": store.is_enabled(),
            "instance_allowlist": store.instance_allowlist(),
        },
    )
    return store.snapshot()


@router.put(
    "/chat-tools/personas/{persona_id}",
    response_model=ChatToolsSettingsResponse,
)
def update_persona_chat_tools(
    persona_id: int,
    request: ChatToolsPersonaAllowlistUpdate,
    http_request: Request,
    db: DBSession = Depends(get_db),
    admin=Depends(require_admin),
):
    """Persist a persona allowlist. An empty list means instance defaults."""
    from backend.services.chat_tools.settings_store import ChatToolsSettings

    store = ChatToolsSettings(db)
    try:
        cleaned = store.set_persona_allowlist(persona_id, request.allowlist)
    except KeyError:
        raise HTTPException(status_code=404, detail="Persona not found")
    AuditService(db).record(
        "chat_tools.persona_allowlist",
        user=admin,
        resource_type="persona",
        resource_id=persona_id,
        ip_address=client_ip(http_request),
        detail={"allowlist": cleaned},
    )
    return store.snapshot()
