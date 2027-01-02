"""Lightweight runner task registry (in-memory, optional JSON persistence)."""
from __future__ import annotations

import json
import os
import tempfile
import threading
import uuid
from dataclasses import asdict, dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from backend.services.runner.errors import TaskNotFound

STATUS_CREATED = "created"
STATUS_PLANNED = "planned"
STATUS_DENIED = "denied"
STATUS_APPLIED = "applied"
STATUS_FAILED = "failed"


def _now() -> str:
    return datetime.now(timezone.utc).isoformat()


@dataclass
class Task:
    id: str
    prompt: str
    created_by: int | None
    status: str = STATUS_CREATED
    preview_id: str | None = None
    worktree_path: str | None = None
    plan_summary: str = ""
    error: str | None = None
    created_at: str = field(default_factory=_now)
    updated_at: str = field(default_factory=_now)

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


class TaskStore:
    """Thread-safe task registry; persists to ``path`` (JSON) when given."""

    def __init__(self, path: str | Path | None = None) -> None:
        self._lock = threading.Lock()
        self._tasks: dict[str, Task] = {}
        self._path = Path(path) if path else None
        if self._path is not None and self._path.is_file():
            self._load()

    def _load(self) -> None:
        assert self._path is not None
        try:
            raw = json.loads(self._path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            return
        for item in raw.get("tasks", []):
            known = {k: v for k, v in item.items() if k in Task.__dataclass_fields__}
            if "id" in known and "prompt" in known:
                known.setdefault("created_by", None)
                self._tasks[known["id"]] = Task(**known)

    def _persist(self) -> None:
        if self._path is None:
            return
        self._path.parent.mkdir(parents=True, exist_ok=True)
        payload = json.dumps({"tasks": [t.to_dict() for t in self._tasks.values()]}, indent=2)
        fd, tmp = tempfile.mkstemp(dir=self._path.parent, prefix=".tasks-", suffix=".json")
        try:
            with os.fdopen(fd, "w", encoding="utf-8") as fh:
                fh.write(payload)
            os.replace(tmp, self._path)
        except OSError:
            Path(tmp).unlink(missing_ok=True)
            raise

    def create(self, prompt: str, created_by: int | None) -> Task:
        task = Task(id=uuid.uuid4().hex, prompt=prompt, created_by=created_by)
        with self._lock:
            self._tasks[task.id] = task
            self._persist()
        return task

    def get(self, task_id: str) -> Task:
        with self._lock:
            task = self._tasks.get(task_id)
        if task is None:
            raise TaskNotFound(f"Task not found: {task_id}")
        return task

    def update(self, task_id: str, **fields: Any) -> Task:
        with self._lock:
            task = self._tasks.get(task_id)
            if task is None:
                raise TaskNotFound(f"Task not found: {task_id}")
            for key, value in fields.items():
                if key not in Task.__dataclass_fields__ or key in ("id", "created_at"):
                    raise ValueError(f"Cannot update task field {key!r}")
                setattr(task, key, value)
            task.updated_at = _now()
            self._persist()
            return task

    def find_by_preview(self, preview_id: str) -> Task | None:
        with self._lock:
            for task in self._tasks.values():
                if task.preview_id == preview_id:
                    return task
        return None

    def list(self) -> list[Task]:
        """Return tasks newest-first (by ``created_at``)."""
        with self._lock:
            items = list(self._tasks.values())
        return sorted(items, key=lambda t: t.created_at, reverse=True)

    def invalidate_user(self, user_id: int) -> int:
        """Fail pending tasks owned by a deleted user."""
        changed = 0
        with self._lock:
            for task in self._tasks.values():
                if task.created_by == user_id and task.status in (
                    STATUS_CREATED,
                    STATUS_PLANNED,
                ):
                    task.status = STATUS_FAILED
                    task.error = "Task invalidated because its owner was deleted."
                    task.preview_id = None
                    task.updated_at = _now()
                    changed += 1
            if changed:
                self._persist()
        return changed

    def clear(self) -> None:
        with self._lock:
            self._tasks.clear()
            self._persist()


_store: TaskStore | None = None
_store_lock = threading.Lock()


def get_task_store() -> TaskStore:
    global _store
    with _store_lock:
        if _store is None:
            from backend.config import settings

            _store = TaskStore(settings.runner_tasks_file or None)
        return _store


def reset_task_store(path: str | Path | None = None) -> TaskStore:
    """Test helper: replace the singleton with a fresh store (in-memory by default)."""
    global _store
    with _store_lock:
        _store = TaskStore(path)
        return _store
