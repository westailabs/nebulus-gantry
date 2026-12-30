# ADR 0003: Review task changes before applying

## Context

The task runner can modify a worktree. Planning and applying a change have
different risk and should not be one implicit action.

## Decision

Planning creates a frozen preview. An authorized admin reviews it and
explicitly approves or denies it before a change is applied. The apply service
applies a preview once; state changes are audited.

## Consequences

The preview is the review boundary and approval is not implicit. Task
mutations require admin access, and the runner and apply service are separate
Compose services.
