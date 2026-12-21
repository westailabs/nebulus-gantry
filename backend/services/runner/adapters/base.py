"""Runner adapter contract."""
from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, Protocol, runtime_checkable


@dataclass
class PlanResult:
    """Outcome of a plan-only run: a unified diff (never applied) plus steps."""

    diff: str
    steps: list[str] = field(default_factory=list)
    summary: str = ""
    adapter: str = ""

    def to_dict(self) -> dict[str, Any]:
        return {
            "diff": self.diff,
            "steps": list(self.steps),
            "summary": self.summary,
            "adapter": self.adapter,
        }

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> "PlanResult":
        return cls(
            diff=str(data.get("diff") or ""),
            steps=[str(s) for s in data.get("steps") or []],
            summary=str(data.get("summary") or ""),
            adapter=str(data.get("adapter") or ""),
        )


@runtime_checkable
class RunnerAdapter(Protocol):
    """Plans a change for a task. Implementations must never modify the worktree."""

    name: str

    def run_plan(self, task_id: str, prompt: str, worktree_path: str) -> PlanResult:
        ...
