"""gantry-runner ASGI app (port 8001): plan-only endpoint backed by the mock or Grok adapter.

Run with ``uvicorn backend.runner_app:app``. It never applies a diff and has no
user auth; keep it on the internal network and set ``GANTRY_INTERNAL_TOKEN``.
"""
from __future__ import annotations

import hmac

from fastapi import Depends, FastAPI, Header, HTTPException
from pydantic import BaseModel, Field

from backend.config import settings
from backend.services.runner.adapters import get_adapter
from backend.services.runner.diffs import diff_paths
from backend.services.runner.errors import InvalidDiffError, RunnerBinaryNotFound, RunnerError
from backend.services.runner.worktree import assert_within_root, get_or_create_worktree, validate_task_id

app = FastAPI(title="Gantry Runner")


def require_internal_token(x_gantry_internal_token: str | None = Header(default=None)) -> None:
    expected = settings.internal_token
    if expected and not hmac.compare_digest(expected, x_gantry_internal_token or ""):
        raise HTTPException(status_code=401, detail="Invalid internal token")


class PlanRequest(BaseModel):
    task_id: str
    prompt: str = Field(min_length=1, max_length=10000)
    worktree_path: str


@app.get("/health")
def health() -> dict[str, str]:
    return {"status": "healthy", "service": "gantry-runner"}


@app.post("/internal/plan", dependencies=[Depends(require_internal_token)])
def plan(body: PlanRequest) -> dict:
    try:
        validate_task_id(body.task_id)
        requested = assert_within_root(body.worktree_path)
        worktree = get_or_create_worktree(body.task_id)
        if requested != worktree:
            raise RunnerError("worktree_path does not belong to this task")
        result = get_adapter().run_plan(body.task_id, body.prompt, str(worktree))
        diff_paths(result.diff)
    except RunnerBinaryNotFound as exc:
        raise HTTPException(status_code=503, detail=str(exc)) from exc
    except InvalidDiffError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    except RunnerError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    return result.to_dict()
