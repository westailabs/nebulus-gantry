# ADR 0002: Use semantic CSS variables for themes

## Context

The UI provides multiple selectable theme presets, including Railscasts and
Grok Bot. Styling needs to consume the same semantic colors regardless of the
selected palette.

## Decision

Store each preset's semantic tokens in the theme registry and apply them as
CSS custom properties. Persist the theme locally and sync it through the
user-preferences API.

## Consequences

Components can share theme-aware styles. Adding a preset requires supplying
its tokens and keeping theme selection and persistence compatible.
