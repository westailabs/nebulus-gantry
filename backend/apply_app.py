"""gantry-apply ASGI app (port 8002): sole writer of task worktrees.

Creates worktrees and applies an already-approved frozen diff once.
Approval and expiry are enforced by gantry-api before it calls here. Keep this
service on the internal network; ``GANTRY_APPLY_TOKEN`` must be non-empty.
"""
from __future__ import annotations

import os
from pathlib import Path

from fastapi import Depends, FastAPI, HTTPException
from pydantic import BaseModel, Field

from backend.config import settings
from backend.services.preview_store import content_hash as hash_payload
from backend.services.runner.apply_service import already_applied_result, apply_diff
from backend.services.runner.errors import ApplyError, InvalidDiffError, RunnerError
from backend.services.redact import redact_explicit_secrets
from backend.services.runner.plan_patch import (
    delete_plan_diff,
    hold_apply_lock,
    load_checked_plan_diff,
    sweep_plan_temps,
)
from backend.services.runner.internal_auth import (
    apply_token,
    make_token_dependency,
    require_apply_token_at_startup,
)
from backend.services.runner.worktree import get_or_create_worktree

require_internal_token = make_token_dependency(apply_token)

app = FastAPI(title="Gantry Apply")


@app.on_event("startup")
def _refuse_blank_token() -> None:
    require_apply_token_at_startup()
    sweep_plan_temps()


class ApplyRequest(BaseModel):
    preview_id: str
    content_hash: str = Field(min_length=16)
    # Full frozen preview payload — hash is recomputed and must match content_hash.
    payload: dict
    pending_id: int | None = None


class EnsureWorktreeRequest(BaseModel):
    task_id: str = Field(min_length=1, max_length=64)
    source: str | None = None


def _assert_source_allowlisted(source: str | None) -> None:
    """Refuse ``source`` unless it is under an allowlisted project path (R2-4)."""
    if source is None or not str(source).strip():
        return
    workspaces = (os.getenv("GANTRY_WORKSPACES_ROOT") or "/workspaces").strip() or "/workspaces"
    allowed = list(settings.projects_allowed or [])
    roots = [Path(workspaces).resolve()]
    for name in allowed:
        roots.append((Path(workspaces) / name).resolve())
    try:
        target = Path(source).resolve(strict=False)
    except OSError as exc:
        raise RunnerError(f"Invalid worktree source: {source!r}") from exc
    for root in roots:
        try:
            target.relative_to(root)
            return
        except ValueError:
            continue
    raise RunnerError(
        f"Worktree source {source!r} is not under an allowlisted project path "
        f"(GANTRY_PROJECTS_ALLOWED / {workspaces})"
    )


@app.get("/health")
def health() -> dict[str, str]:
    return {"status": "healthy", "service": "gantry-apply"}


@app.post("/internal/ensure_worktree", dependencies=[Depends(require_internal_token)])
def ensure_worktree(body: EnsureWorktreeRequest) -> dict:
    """Create (or return) the task worktree. Only gantry-apply may write here."""
    try:
        _assert_source_allowlisted(body.source)
        path = get_or_create_worktree(body.task_id, source=body.source)
    except RunnerError as exc:
        raise HTTPException(
            status_code=400, detail=redact_explicit_secrets(str(exc))
        ) from exc
    return {"task_id": body.task_id, "worktree_path": str(path)}


@app.post("/internal/apply", dependencies=[Depends(require_internal_token)])
def apply(body: ApplyRequest) -> dict:
    recomputed = hash_payload(body.payload)
    if recomputed != body.content_hash:
        raise HTTPException(
            status_code=422,
            detail="content_hash does not match the frozen preview payload",
        )
    worktree_path = body.payload.get("worktree_path")
    task_id = body.payload.get("task_id")
    expected = body.payload.get("raw_diff_sha256")
    if not isinstance(worktree_path, str) or not isinstance(task_id, str):
        raise HTTPException(
            status_code=422,
            detail="Frozen payload must include string task_id and worktree_path",
        )
    if not isinstance(expected, str) or len(expected) < 16:
        raise HTTPException(
            status_code=422,
            detail="Frozen payload must include the raw plan content hash",
        )
    try:
        from backend.services.runner.plan_patch import plan_diff_path

        if not plan_diff_path(task_id).is_file():
            prior = already_applied_result(body.preview_id, worktree_path)
            if prior is not None:
                return prior.to_dict()
        with hold_apply_lock(task_id):
            raw = load_checked_plan_diff(task_id, expected)
            result = apply_diff(
                body.preview_id, raw, worktree_path, pending_id=body.pending_id
            )
    except (ApplyError, InvalidDiffError) as exc:
        delete_plan_diff(task_id)
        raise HTTPException(
            status_code=422, detail=redact_explicit_secrets(str(exc))
        ) from exc
    except RunnerError as exc:
        delete_plan_diff(task_id)
        raise HTTPException(
            status_code=400, detail=redact_explicit_secrets(str(exc))
        ) from exc
    delete_plan_diff(task_id)
    return result.to_dict()
