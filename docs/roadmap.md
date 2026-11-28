# Roadmap

Later Gantry work, after the current CPA demo. This is not a complete product
plan, and it does not change current demo scope. The demo itself is documented
in `docs/cpa-demo-mode.md`.

The two items below were folded in on 28 Nov 2026 (America/Chicago) at Jason's
request, from the Legal Ops notes. Both are **after-demo**. They are not
scheduled, and they are not implementation approval.

## After the CPA demo

### Two-layer agents

One shared firm-wide advisor holds procedures and tax rules, so one update
reaches every client. Cheap per-client agents each hold only that client's
documents and memory, and are spun up on demand on the Mac mini.

This extends the default-deny client resolver on `feat/cpa-score-separation`
(not on `develop` as of this commit). A cross-client leak remains a kill
criterion: one contamination that cannot be fixed in the design stops the work.

**Acceptance criteria**

- A change to a shared procedure or tax-rule source is used by every
  per-client agent without copying that source into each client's store.
- A per-client agent can read only that client's documents and memory.
  A question about client A never returns client B's facts, documents, or
  memory.
- An unknown or unresolved client is refused before any client-store
  retrieval.
- Per-client agents start on demand when that client is in use. They are not
  left always-on for the whole client list.
- The shared firm layer does not store client documents, client memory, or
  other client facts. Firm-wide digests, if any, carry topics only.
- Client memory and retrieval isolation is structural (separate stores, scope,
  and credentials), not a prompt-only rule.
- An automated rehearsal covers at least: unknown client, a cross-client leak
  attempt, and a shared-rule update reaching two clients.

**Caveats**

- The Mac mini has fixed capacity. A full always-on agent for every client
  (the notes use a 400-client firm as the example) will not fit. The design is
  a shared base plus lazy spin-up, not the GTM "strategic account expert"
  pattern (always-on media rundown).
- Deep research stays on demand. Always-on research for every client will not
  fit tax-season load.
- Shared tax guidance goes stale every year. The firm layer needs a dated
  source of truth, not last year's answer.
- Do not start this work until the default-deny resolver has landed and the
  cross-client leak checks hold.

### Preview-and-confirm writes

Reads stay unrestricted by this control (no preview or confirmation required).
Any write to a ledger, document system, or tax form is previewed and must be
confirmed by a person before it is applied. Read paths and write paths are
separated: separate code paths, credentials, and endpoints. Every applied
write is audited.

This is a security-relevant control. Lookout reviews the design before any
implementation.

**Acceptance criteria**

- A read (lookup, summary, or question) never uses write credentials or write
  endpoints.
- A proposed write is shown as a preview (the exact change) and is not applied
  until a person confirms it. Dismissing or canceling the preview leaves the
  system of record unchanged.
- There is no silent or implicit write path from a chat answer or a background
  job.
- Every applied write has an audit record (who confirmed, what changed, and
  the outcome).
- E-file, and any filing with a tax authority, is out of the first write-path
  slice. If it is added later, a single preview-and-confirm is not enough; it
  needs at least an explicit second confirmation. That bar is a product
  control, not a compliance claim.
- Money movement is out of scope for this item and would need a higher bar
  than preview-and-confirm.

**Caveats**

- The current CPA demo is read-only. This item is not a reason to add
  write-back to the demo, or to any first read-only books-review slice.
- Preview-and-confirm is the floor for writes, not the ceiling, for e-file
  and money movement.
- Implementation waits on Lookout's review of the write-path control, and on
  a later decision to add a write path at all.

## Idea 4 and what was left out

In the Legal Ops recommended short list, idea 4 is the two-layer design above.

In the same notes' crew-coordination list, idea 4 is standing memory guidance
("verify sources, make no assumptions, use plain language, never invent
facts"). That is prompt and review policy, not a separate product surface, so
it does not get its own roadmap item. Apply it in the firm-advisor prompts
when that layer is built, next to the existing citation and no-source-refusal
rules.

Other short-list ideas (engagement/return tracker, guidance-consistency
triage, reviewer/evidence-gap pass) are not folded here. They are larger
product surfaces and were not in the two ideas requested for this cut.
