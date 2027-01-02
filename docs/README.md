# Documentation index

Start with the [architecture](architecture.md), [runbook](runbook.md), and
[decisions](decisions/README.md). [Local testing](local-testing.md) explains
the guarded Compose development setup.

## Repository guides

- [Root README](../README.md)
- [Agent and engineer guide](../AGENTS.md)
- [AI directives](../AI_DIRECTIVES.md)
- [Context](../CONTEXT.md)
- [Contributing](../CONTRIBUTING.md)
- [Workflow](../WORKFLOW.md)
- [Security](../SECURITY.md)
- [Changelog](../CHANGELOG.md)
- [Claude notes](../CLAUDE.md)

## Core architecture and operations

- [Documentation index](README.md)
- [Architecture](architecture.md)
- [Runbook](runbook.md)
- [Decision index](decisions/README.md)
- [ADR 0001: Local-first model routing](decisions/0001-local-first-model-routing.md)
- [ADR 0002: Theme CSS variables](decisions/0002-theme-css-variables.md)
- [ADR 0003: Reviewed task application](decisions/0003-reviewed-task-application.md)
- [ADR 0004: Feature branch review](decisions/0004-feature-branch-review.md)
- [AI insights](AI_INSIGHTS.md) — existing project pitfalls and notes.
- [TLS fronting notes](tls-front.md) — linked, not edited for this documentation
  work.
- [Gantry user help](help/gantry.md) — linked, not edited for this documentation
  work.
- [Local testing](local-testing.md)
- [Login rate limiting](login-rate-limiting.md)
- [Chat data invariants](security/invariants.md)
- [Chat schema migration](security/chat-schema-migration.md)
- [Feature template](feature_template.md)
- [Wiki publishing guide](wiki-publish-guide.md)
- [Wiki sync script](sync-wiki.sh) — script, not a Markdown guide.

## Design, plans, and project notes

- [SEO improvements](SEO-IMPROVEMENTS.md)
- [Admin Docker access](admin-docker-access.md)
- [Audit log and citations](audit-log-and-citations.md)
- [CPA demo mode](cpa-demo-mode.md)
- [Chat tools design](design/chat-tools.md)
- [Issue 001: ORM split brain](bugs/issue_001_orm_split_brain.md)
- [Phase 1A local MVP](features/phase-1a-local-mvp.md)
- [Archived: LTM threads and entities](features/archive/41_ltm_threads_entities.md)
- [Archived: Add notes navigation](features/archive/add_notes_nav.md)
- [Archived: Login improvements](features/archive/login_improvements.md)
- [Archived: LTM integration](features/archive/ltm_integration.md)
- [Archived: Project structure refactor](features/archive/refactor_project_structure.md)
- [Archived: UI JavaScript refactor](features/archive/refactor_ui_js_driven.md)
- [Archived: Notes UI refinement](features/archive/refine_notes_ui.md)
- [Archived: Workspace UI refinement](features/archive/refine_workspace_ui.md)
- [Archived: Research agent](features/archive/research_agent.md)
- [Issues dated 2026-02-05](issues-2026-02-05.md)
- [Phase 0 gates](phase-0-gates.md)
- [2026-02-02 Gantry redesign plan](plans/2026-02-02-gantry-redesign.md)
- [2026-02-02 Gantry v2 implementation plan](plans/2026-02-02-gantry-v2-implementation.md)
- [2026-02-03 Admin log streaming plan](plans/2026-02-03-admin-log-streaming.md)
- [2026-02-03 hardening and polish plan](plans/2026-02-03-hardening-and-polish.md)
- [2026-02-05 module system plan](plans/2026-02-05-gantry-module-system.md)
- [Regression test plan](qa/regression_test_plan.md)
- [Model switching test report](test-report-model-switching-2026-02-06.md)

## Wiki pages

- [Wiki home](wiki/Home.md)
- [Quick start](wiki/Quick-Start-Guide.md)
- [Installation](wiki/Installation.md)
- [Development setup](wiki/Development-Setup.md)
- [Testing](wiki/Testing.md)
- [Architecture](wiki/Architecture.md)
- [API reference](wiki/API-Reference.md)
- [Configuration](wiki/Configuration.md)
- [Docker deployment](wiki/Docker-Deployment.md)
- [Reverse proxy setup](wiki/Reverse-Proxy-Setup.md)
- [Production checklist](wiki/Production-Checklist.md)
- [Common issues](wiki/Common-Issues.md)
- [Debugging guide](wiki/Debugging-Guide.md)
- [Contributing](wiki/Contributing.md)
- [Chat interface](wiki/Chat-Interface.md)
- [Admin dashboard](wiki/Admin-Dashboard.md)
- [Knowledge Vault](wiki/Knowledge-Vault.md)
- [Long-term memory](wiki/Long-Term-Memory.md)
- [Model switching](wiki/Model-Switching.md)
- [Scaling and performance](wiki/Scaling-Performance.md)

## Stale or contradictory material

These files are retained for context. Prefer the current code, this guide, and
the guarded [local testing](local-testing.md) instructions when they conflict.

- [Docker deployment](wiki/Docker-Deployment.md) is marked historical, but
  retains old direct Compose commands, topology, and example service names.
- [Knowledge Vault](wiki/Knowledge-Vault.md) says uploads may be 50 MB; the
  current document-upload route caps files at 25 MiB.
- [Configuration](wiki/Configuration.md) shows database copy examples for a
  local `data/` file. The current Compose API stores its database in the
  persistent `gantry-data` volume instead.
- [Production checklist](wiki/Production-Checklist.md) is marked historical
  and includes deployment and restore examples that do not describe the
  guarded Compose setup.
