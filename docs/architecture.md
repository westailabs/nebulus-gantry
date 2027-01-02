# Architecture

## Overview

Gantry is the browser interface to a local-first Nebulus AI server. The owner
prefers local models; cloud models are used only when deliberately configured.
The application accepts OpenAI-compatible chat endpoints, and the optional
Compose Ollama profile serves a local model. Code does not enforce the owner's
cloud-use policy.

## Compose services and ports

The guarded Compose stack is the supported local run path. Only the web proxy
is published, on `http://localhost:3002` by default (host port configurable).
The proxy listens on container port 8080. The API listens internally on 8000;
the task runner on 8001; the apply service on 8002. Optional Ollama listens on
11434 and is not published. Work services share an internal-only network; the
web proxy also joins it to reach the API. Startup checks that network before
and after starting the stack.

Chroma is not started by Compose. It is an optional external integration
configured through `NEBULUS_CHROMA_URL`. The task runner defaults to its mock
adapter in local development; its Grok CLI adapter is optional.

```mermaid
flowchart LR
    Browser -->|localhost:3002| Web
    Web -->|8080 to internal API| API[FastAPI API: 8000]
    API -->|internal HTTP| Runner[Task runner: 8001]
    API -->|internal HTTP| Apply[Apply service: 8002]
    API -->|configured OpenAI-compatible endpoint| LLM[Text model]
    API -. optional .-> Chroma
    API -. optional image and scanned-page extraction .-> Ollama[Local Ollama: 11434]
    Runner --> Worktree[Task worktree]
    Apply --> Worktree
```

## Host proxy and Compose

The Compose stack includes an nginx web proxy, serves the built React app, and
routes API requests to the internal FastAPI service. Its only published port
defaults to loopback on port 3002.

`deploy/tls/nginx-gantry.conf.sample` and `deploy/tls/Caddyfile.sample` are
examples for a separately managed TLS proxy. The nginx sample sends `/api/`
directly to the API on `localhost:8003`; its frontend example uses a Vite
server on `localhost:3000`, or can be replaced by static files. Samples are not
installed or activated by this repository. A complete supported host install
behind an independently managed proxy is **UNVERIFIED**. See
[TLS fronting notes](tls-front.md).

## Authentication and user data

Login creates a server-side session and sets an HTTP-only, strict same-site
cookie. The cookie is marked secure for HTTPS requests or when `HTTPS_ENABLED`
is enabled. Protected routes resolve the current user from that session.

Documents and conversations include a user ID. Document collections, reads,
searches, and deletes are filtered by the authenticated user. Task reads are
limited to the creator and admins; task mutations require an admin. Chat data
must also obey the numbered rules in [chat data invariants](security/invariants.md):
cross-user isolation, no reuse of deleted conversation or message IDs, no
orphaned messages after a conversation delete, and owner/`created_at` scoping
on conversation and message reads and writes. SQLite connections enable
foreign keys, and `messages.conversation_id` cascades on conversation delete.
Existing databases are upgraded by the startup migration described in
[chat schema migration](security/chat-schema-migration.md).
SQLite user IDs also use `AUTOINCREMENT`, seeded from retained audit IDs.
Document search and chunk reads require a current SQL-owned document and
matching owner/creation metadata in the vector result. Legacy per-user Chroma
collections must be quarantined and rebuilt with
`python3 -m backend.scripts.reindex_documents --apply`; SQL-backed chunks
support future reindexing, while older documents without cached chunks must
be uploaded again.

## Document upload and extraction

Knowledge Vault uploads and chat attachments use a shared local extractor.
Supported formats are PDF, DOCX, XLSX, PPTX, TXT, CSV, PNG, JPEG, WEBP, and GIF.
The document route enforces a 25 MiB file limit, checks file signatures, then
extracts and chunks text for the normal indexing path.

Text PDFs and Office documents use local libraries. Images and scanned or
low-text PDF pages are rendered locally and sent to the configured Ollama
vision model; its text result then follows the same chunking path. The default
PDF page and image render caps are enforced in the extractor.

PR #27 has merged into `develop`; its multi-format extraction is present here
and is no longer pending. The user-facing summary is in
[Gantry help](help/gantry.md). See [AI insights](AI_INSIGHTS.md) and
[TLS notes](tls-front.md) for related operational details.

## Theme system

Theme presets supply semantic color tokens as CSS custom properties. The UI
applies a theme before first paint, saves the choice in browser storage, and
also syncs the user's preference through the preferences API. The preset list
and storage key are defined in `frontend/src/theme/themes.ts`. Settings offers
Gantry Dark, Light, Cyberpunk, Dracula, Nord, Monokai, Solarized Dark,
Railscasts, and Grok Bot.

## Task runner

The task lifecycle is **plan → frozen preview → approve or deny → apply once**.
Planning creates a preview but does not change the worktree. The UI shows the
previewed diff before a decision. Mutating task operations are admin-only;
approval is explicit and audited. See `backend/services/runner/` and
`frontend/src/pages/Tasks.tsx`.

## LLM backends

Chat uses a generic OpenAI-compatible API client. `NEBULUS_LLM_URL` and the
selected model configure the text backend; the hardened Compose default is
unset, so chat needs an explicitly configured endpoint. Ollama can run as an
optional local Compose profile, but its model must be seeded before use.
Vision extraction is a separate local Ollama integration and does not replace
the configured chat model. See [local testing](local-testing.md).
