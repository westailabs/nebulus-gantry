"""gantry-runner ASGI app (port 8001): plan-only endpoint (mock, Grok, or local).

Never applies a diff and never creates worktrees (gantry-apply is the only
writer). Worktree mounts are read-only. ``GANTRY_RUNNER_TOKEN`` must be set.
"""
from __future__ import annotations

from pathlib import Path

from fastapi import Depends, FastAPI, HTTPException
from pydantic import BaseModel, Field

from backend.config import settings
from backend.services.runner.adapters import get_adapter
from backend.services.runner.diffs import diff_paths
from backend.services.runner.errors import InvalidDiffError, RunnerBinaryNotFound, RunnerError
from backend.services.runner.internal_auth import (
    make_token_dependency,
    require_runner_token_at_startup,
    runner_token,
)
from backend.services.runner.sandbox import sandbox_requested, verify_sandbox
from backend.services.runner.worktree import assert_within_root, validate_task_id, worktree_path_for

require_internal_token = make_token_dependency(runner_token)

app = FastAPI(title="Gantry Runner")


@app.on_event("startup")
def _refuse_blank_token() -> None:
    require_runner_token_at_startup()
    if sandbox_requested():
        verify_sandbox()


class PlanRequest(BaseModel):
    task_id: str
    prompt: str = Field(min_length=1, max_length=10000)
    worktree_path: str


@app.get("/health")
def health() -> dict:
    adapter = settings.runner_adapter
    payload: dict = {
        "status": "healthy",
        "service": "gantry-runner",
        "runner_adapter": adapter,
    }
    if adapter == "mock":
        payload["warning"] = "MOCK_ADAPTER_ACTIVE"
        payload["mock_adapter"] = True
    return payload


@app.post("/internal/plan", dependencies=[Depends(require_internal_token)])
def plan(body: PlanRequest) -> dict:
    try:
        validate_task_id(body.task_id)
        requested = assert_within_root(body.worktree_path)
        expected = worktree_path_for(body.task_id).resolve()
        if requested != expected:
            raise RunnerError("worktree_path does not belong to this task")
        # Read-only mount: the worktree must already exist (created by gantry-apply).
        if not (Path(requested) / ".git").exists():
            raise RunnerError(
                f"Worktree {requested} is not initialised; call gantry-apply "
                "/internal/ensure_worktree first"
            )
        result = get_adapter().run_plan(body.task_id, body.prompt, str(requested))
        diff_paths(result.diff)
    except RunnerBinaryNotFound as exc:
        raise HTTPException(status_code=503, detail=str(exc)) from exc
    except InvalidDiffError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    except RunnerError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    return result.to_dict()
