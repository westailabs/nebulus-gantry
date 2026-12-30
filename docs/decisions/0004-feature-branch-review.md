# ADR 0004: Send feature work through develop review

## Context

The contributor guides describe `develop` as the integration branch and
`main` as the release branch. They direct contributors to use feature
branches and maintainer-approved review.

## Decision

Make changes on a feature branch and submit a pull request targeting
`develop`. Do not commit directly to the shared integration or release
branches. Do not force-push.

## Consequences

Review and integration happen before release. The no-force-push rule in this
guide is a repository task requirement; branch-protection settings are
**UNVERIFIED**.
