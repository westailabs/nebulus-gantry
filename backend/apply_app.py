"""gantry-apply ASGI app (port 8002): applies an already-approved frozen diff once.

Run with ``uvicorn backend.apply_app:app``. Approval and expiry are enforced by
gantry-api before it calls here; this service only refuses invalid diffs and
replays. Keep it on the internal network and set ``GANTRY_INTERNAL_TOKEN``.
"""
from __future__ import annotations

import hmac

from fastapi import Depends, FastAPI, Header, HTTPException
from pydantic import BaseModel

from backend.config import settings
from backend.services.runner.apply_service import apply_diff
from backend.services.runner.errors import ApplyError, InvalidDiffError, RunnerError

app = FastAPI(title="Gantry Apply")


def require_internal_token(x_gantry_internal_token: str | None = Header(default=None)) -> None:
    expected = settings.internal_token
    if expected and not hmac.compare_digest(expected, x_gantry_internal_token or ""):
        raise HTTPException(status_code=401, detail="Invalid internal token")


class ApplyRequest(BaseModel):
    preview_id: str
    content_hash: str
    diff: str
    worktree_path: str


@app.get("/health")
def health() -> dict[str, str]:
    return {"status": "healthy", "service": "gantry-apply"}


@app.post("/internal/apply", dependencies=[Depends(require_internal_token)])
def apply(body: ApplyRequest) -> dict:
    try:
        result = apply_diff(body.preview_id, body.diff, body.worktree_path)
    except (ApplyError, InvalidDiffError) as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    except RunnerError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    return result.to_dict()
