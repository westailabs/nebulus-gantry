# ADR 0001: Prefer local model routing

## Context

The project vision is a private AI server, with Gantry as its web interface.
Chat uses a configurable OpenAI-compatible endpoint. Compose does not silently
select a chat endpoint, and an optional local Ollama profile is available.

## Decision

Prefer local models. Configure any remote or paid model endpoint only by
deliberate operator choice. Local-first is an owner policy; the application
supports configured remote endpoints and does not enforce that policy.

## Consequences

Operators choose their model endpoint and can run the optional local model
service. Chat remains unavailable until an endpoint is configured.
