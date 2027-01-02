from contextlib import asynccontextmanager

from fastapi import FastAPI
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse

from backend.config import CORS_ALLOW_CREDENTIALS, log_transport_warnings, settings, validate_cors_config
from backend.dependencies import UserCreationUnavailable
from backend.routers import (
    admin, auth, chat, config, csv, documents, health, mcp, models, orchestrator, overlord, personas, preferences, suggestions, tasks,
)
from backend.services.chroma_pool import close_chroma_client
from backend.services.token_pair import (
    MissingInternalTokenError,
    validate_token_pair,
)
from backend.version import APP_VERSION


@asynccontextmanager
async def lifespan(app: FastAPI):
    # Pair check lives here (and in gantry-start); runner/apply hold only their own token.
    try:
        validate_token_pair()
    except MissingInternalTokenError:
        # Local pytest / in-process runs often omit tokens; only enforce when either is set.
        import os

        if (os.getenv("GANTRY_RUNNER_TOKEN") or os.getenv("GANTRY_APPLY_TOKEN") or "").strip():
            raise
    from backend.dependencies import disable_user_creation, initialize_user_creation_safety

    initialize_user_creation_safety()
    # Plumb R4-2: close orphan pending apply_result rows left by crashes / old bugs.
    try:
        from backend.dependencies import SessionLocal
        from backend.services.audit_service import abandon_stale_pending_apply_results

        db = SessionLocal()
        try:
            abandon_stale_pending_apply_results(db)  # uses GANTRY_PENDING_ABANDON_SECONDS
        finally:
            db.close()
    except Exception:  # pragma: no cover - startup best-effort
        pass
    from backend.services.gantry_help import check_help_doc_at_startup

    check_help_doc_at_startup()
    try:
        yield
    finally:
        disable_user_creation()
        close_chroma_client()
        admin.shutdown_docker_service()


app = FastAPI(title="Nebulus Gantry", version=APP_VERSION, lifespan=lifespan)


@app.exception_handler(UserCreationUnavailable)
async def user_creation_unavailable_handler(_request, exc: UserCreationUnavailable):
    return JSONResponse(status_code=503, content={"detail": str(exc)})


# CORS. Fails fast (import time, so uvicorn exits) if '*' is combined with credentials.
validate_cors_config(settings.cors_origins, CORS_ALLOW_CREDENTIALS, settings.https_enabled)
log_transport_warnings(settings)
app.add_middleware(
    CORSMiddleware,
    allow_origins=settings.cors_origins,
    allow_credentials=CORS_ALLOW_CREDENTIALS,
    allow_methods=["GET", "POST", "PUT", "DELETE", "OPTIONS"],
    allow_headers=["Content-Type", "Authorization"],
)

# Routers
app.include_router(admin.router)
app.include_router(auth.router)
app.include_router(chat.router)
app.include_router(config.router)
app.include_router(csv.router)
app.include_router(documents.router)
app.include_router(mcp.router)
app.include_router(models.router)
app.include_router(orchestrator.router)
app.include_router(overlord.router)
app.include_router(personas.router)
app.include_router(preferences.router)
app.include_router(suggestions.router)
app.include_router(tasks.router)
app.include_router(health.router)


@app.get("/health")
def health_check():
    adapter = getattr(settings, "runner_adapter", None)
    if not isinstance(adapter, str) or not adapter:
        adapter = "mock"
    gantry_env = getattr(settings, "gantry_env", None)
    if not isinstance(gantry_env, str):
        gantry_env = None
    payload = {
        "status": "healthy",
        "runner_adapter": adapter,
        "mock_adapter": adapter == "mock",
        "gantry_env": gantry_env or None,
    }
    if adapter == "mock":
        payload["warning"] = "MOCK_ADAPTER_ACTIVE"
    return payload
