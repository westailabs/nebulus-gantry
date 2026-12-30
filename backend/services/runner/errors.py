"""Runner error types."""
from __future__ import annotations


class RunnerError(Exception):
    """Base error for runner failures."""


class RunnerBinaryNotFound(RunnerError):
    """The configured CLI binary is missing or not executable."""


class InvalidDiffError(RunnerError):
    """The diff is malformed or touches paths outside the task worktree."""


class ApplyError(RunnerError):
    """The previewed diff could not be applied."""


class TaskNotFound(RunnerError):
    """No task with the given id."""


class RemoteServiceError(RunnerError):
    """The runner or apply microservice returned an error."""
