# Roadmap

Later Gantry work, after the current CPA demo. This is not a complete product
plan, and it does not change current demo scope. The demo itself is documented
in `docs/cpa-demo-mode.md`.

These items were first folded in on 28 Nov 2026 (America/Chicago) from product
notes on xAI's public Legal Ops guide (notes dated the same day, outside this
repo). A follow-up the same day folded reviews from the security reviewer
(Lookout) and from Plumb. Both items stay **after-demo**. They are not
scheduled, and they are not implementation approval.

## After the CPA demo

### Two-layer agents

One shared firm-wide advisor holds procedures and dated tax guidance, so one
update reaches every client. Cheap per-client agents each hold only that
client's documents and (when designed) memory, and are spun up on demand on
the Mac mini.

This extends the default-deny client resolver on `feat/cpa-score-separation`
(verified at `78302ca`; not on `develop` at `766271b`). A cross-client leak is
a hard kill: the release gate is zero leaks across the named leak suite,
`scripts/cpa_demo_rehearse.py` with
`scripts/fixtures/cpa_rehearsal_expected.json` (35 negatives at `78302ca`),
plus a new per-client-agent probe set. One leak in any run blocks release,
including after a fix. The fix ships with a regression probe and the whole
suite re-runs green. There is no waiver and no "fixed in the design"
exception.

**Builds on (verified at `78302ca`)**

- Default-deny resolution: `ASK_KINDS` refusals are answered before retrieval
  and before any LLM call (`backend/services/client_resolver.py:105`,
  `backend/routers/chat.py:608-616`). Audit codes are `unknown_client`,
  `confirm_client`, `ambiguous_client`, `multiple_client`, `no_client`, plus
  `no_manifest`, `no_client_files`, and `no_firm_files`.
- Client floor 0.39 is a quality gate, not a hard boundary or an isolation
  boundary (`backend/services/document_service.py:36,39-46`). Isolation must
  not depend on it.
- Questions and aliases are NFKC-normalised before matching
  (`backend/services/client_resolver.py:145`).
- SSN and EIN masking (`backend/services/id_mask.py:17-20,65`), applied to
  questions, sources, the chunk viewer, and document search.
- Client lists live in `client_manifests`
  (`backend/models/client_manifest.py:15`). The owner-only PUT
  (`backend/routers/documents.py:109-131`, owner check at `:119`) is audited
  with counts only, not names.
- A "client" is one resolver unit. Retrieval may also include a household
  plus its LLC only when each lists the other in `may_share_with` (both
  directions required; default is no share)
  (`backend/services/client_resolver.py:392-394`).
- Today's isolation is a scope filter inside one retrieval store, enforced
  in code before retrieval. Separate stores or credentials are a design
  option, not today's behavior. Per-staff authorization (who on the firm may
  open which client) is not claimed; the manifest is not an access-control
  system (`docs/cpa-demo-mode.md:85-87`).
- In client mode, long-term memory and graph context are off
  (`client_mode` at `backend/routers/chat.py:567`;
  `use_ltm = not client_mode` at `backend/routers/chat.py:574`) and no
  history is replayed; the model sees the system prompt and the current
  question with ids masked (`backend/routers/chat.py:742-746`).
- No-source refusal: `NO_SOURCE_MESSAGE` at
  `backend/routers/chat.py:53,658`.

**Acceptance criteria**

- After a shared-source update, one probe question to each of two clients
  returns the new value with an `[n]` citation to the shared source, with no
  reindex of either per-client store, and the shared source's text appears
  in 0 chunks of any per-client store.
- A per-client agent can read only that client's documents and memory
  (including `may_share_with` pairs as defined above). A question about
  client A never returns client B's facts, documents, or memory.
- For an unknown, ambiguous, confirm, multiple, or none resolution: 0
  retrieval calls and 0 LLM calls, and the audit code is one of
  `unknown_client`, `confirm_client`, `ambiguous_client`,
  `multiple_client`, or `no_client`.
- "Cheap" and "on demand" mean: 0 idle per-client agents after T minutes,
  cold-start p95 <= N s, and <= M concurrent agents, with T, N, and M marked
  **TBD-by-measurement** on the Mac mini. They are not an always-on agent
  per client.
- The firm layer may hold procedures, templates, dated tax guidance, and
  topic counts. A roll-up that names clients and open items is allowed only
  as an owner-curated `firm_documents` file, masked by `mask_ids`,
  read-only, and never written back into a per-client store. A probe
  asserts that the firm layer's index contains 0 client documents other
  than manifest-listed `firm_documents`. (Today's demo roll-up already
  names Whitfield, Okafor, and Vega with outstanding items; this criterion
  reconciles that, rather than forbidding it.)
- Per-client memory, if added, lives in a store keyed to that one client.
  It is never the shared LTM (Neo4j on `:7688`) or the shared RAG. It is
  injected only into that client's thread, with ids masked. The leak suite
  includes a memory-poisoning probe: a fact saved for client A is never
  seen in a client B thread. Offboarding a client deletes its memory and
  index in one audited action, verified by a count of 0. Until that store,
  injection rule, and delete path are designed, client mode keeps LTM off.
  Retention and purge are not built today (`docs/cpa-demo-mode.md:85-87`).
- Isolation is enforced in code before retrieval and does not depend on
  the similarity floor or the prompt.
- Every tax-guidance answer from the firm advisor cites a dated source
  with its tax year and effective date, or the advisor refuses (the
  existing `NO_SOURCE_MESSAGE` path). Answers state they are a reference
  for the reviewing CPA, not advice to a client. A probe set of tax-law
  questions with no source in the library must return 0 uncited answers.
  A source older than the current tax year is flagged stale in the reply.
- The leak suite and the new per-client-agent probes exit 0 with 0
  failures. A filter-off mutation run must fail the suite.

**Caveats**

- The Mac mini has fixed capacity. An always-on agent for every client will
  not fit. Capacity numbers (T, N, M above) stay **TBD-by-measurement**.
  Deep research stays on demand.
- Shared tax guidance goes stale every year. The firm layer needs a dated
  source of truth, not last year's answer.
- Do not start this work until the default-deny resolver has landed (from
  `78302ca` or a later reviewed commit) and the zero-leak gate holds.

### Preview-and-confirm writes

Reads do not need preview-and-confirm. They still go through the client
resolver, the client floor, and masking; this control does not loosen them.
The B1 leak suite is a precondition. Any write to a ledger, document
system, or tax form is previewed and must be confirmed by a person before
it is applied. Read paths and write paths are separated: separate code
paths, credentials, and endpoints. Every applied write is audited.

This is a security-relevant control. The security reviewer (Lookout)
reviews the tightened design before any implementation. This follow-up
folds Lookout's review of `c6bf34d` (28 Nov 2026, America/Chicago; outside
this repo) into the criteria; it is not implementation approval.

**Prerequisites: existing write paths**

There is no ledger, tax-software, DMS, e-file, or payment connector in the
tree at `c6bf34d` (code parent `766271b`). A chat answer cannot, by itself,
call an external API today. There are already write-shaped paths in the
app. Any later write-path work must fix these first rather than build on
them. The following is factual, from Lookout's review of `c6bf34d` and
re-checked on that tree:

- Chat writes LTM embeddings from model replies through a shared Chroma
  client (`chroma_pool.get_vector_client`; `backend/routers/chat.py:839`).
  `get_chroma_settings()` is host and port only, with no auth, and the same
  client is used for vault retrieval and those memory writes. Graph facts
  are written to a per-user NetworkX JSON file
  (`backend/services/graph_service.py:71`; `backend/routers/chat.py:867`),
  not through Chroma. On `78302ca`, client mode skips both paths
  (`use_ltm = not client_mode` at `backend/routers/chat.py:574`).
- `POST /api/chat/dispatch` is open to any logged-in user
  (`get_current_user`) with no preview.
  `OVERLORD_ROUTING_ENABLED` defaults to true and is not in `.env.example`.
  Governance fail-opens: no project config, an import error, or an
  exception returns `approved: True`
  (`backend/services/overlord_service.py:581-602`). Overlord execute
  (admin) accepts `auto_approve`, and approving a proposal re-parses task
  text at apply time.
- The admin orchestrator submit route
  (`POST /api/orchestrator/jobs`, `require_admin`) accepts raw
  `workflow_yaml` and posts it to Atom. `OrchestratorClient` sends no auth
  headers.
- MCP `execute_tool` posts to `{url}/tools/{name}/execute` with no auth
  headers. It is not wired to chat today (tests and a verify script only).
- Audit writes are best-effort: a failed audit record is retried once and
  then counted, and it never blocks the request
  (`backend/services/audit_service.py:104-136`).

**Acceptance criteria**

- A write is any state change in an in-scope system of record (ledger,
  document system, tax form, and any other SoR named at design time).
  Calls that look like reads but change state (OAuth token write-back,
  mark-as-read, read receipts, sync or index updates into the SoR) are
  writes, or they are not used on the read path. Webhooks, retries, cron,
  and workers may apply a write only by attaching to an already-confirmed,
  unexpired preview. In-app memory, graph, vault, and search-index writes
  are either in scope of this control or explicitly exempt. If exempt,
  facts taken from model output must not later justify or populate an
  external write.
- A proposed write is shown as a preview of a frozen, server-held payload
  (hash or signature). Confirm refers to that preview by id, not an
  editable copy of the body. The payload cannot be edited, re-parsed, or
  refreshed between confirm and apply. If the source changed, the preview
  expires and a new one is required. Previews expire quickly (see
  caveats). Apply is idempotent; a replay or second confirm does not write
  twice.
- Confirmation is a privileged human action on a dedicated endpoint and
  UI. It is not a model tool, not a parsed chat answer, and not a flag the
  client or the model can set. There is no `auto_approve`, no bulk-approve
  in the first slice, no client-supplied trust elevation, and no
  "remember this approval" that covers later writes. A chat "yes" cannot
  confirm.
- A preview and its applied write are bound to one resolved client and to
  the session that created the preview. A write for client A cannot be
  confirmed or applied as client B. `may_share_with` is not a write share
  by default. Who can confirm is named: the authenticated user who
  created the preview. Gantry already has multiple users and roles;
  this is still not per-client authorization and must not be described
  as such until real per-client ACLs exist. A cross-client write is a
  kill criterion under the same zero-leak, no-waiver gate as the
  two-layer item.
- Read paths never use write credentials or write endpoints. Read
  credentials are issued with read-only scopes, and that is checked. Write
  credentials are held by the apply service only; the LLM, retrieval, and
  tool-proposal paths cannot load them. Connector credentials are per firm
  at minimum, and per client if the upstream system supports it.
- The only path that changes an in-scope SoR is propose → preview → human
  confirm → apply. Assistant text is never parsed into actions. Existing
  action surfaces (`/api/chat/dispatch`, Overlord execute and
  `auto_approve`, MCP `execute_tool`, orchestrator job submit) are out of
  the CPA write surface or are put behind the same gate for any SoR write.
  Governance fail-open is not an acceptable substitute for confirm.
- An applied write is fail-closed on audit: if the audit record cannot be
  written, the SoR write is not applied or is rolled back. Previews,
  confirms, rejects, cancels, expiries, replays, and failed applies are
  logged. An applied-write record stores who confirmed, confirmation id,
  client, session, the field names changed, a keyed integrity tag of the
  frozen payload, and the SoR outcome. It does not store raw values or
  SSNs. It does not store an unkeyed hash of a single low-entropy field
  (an SSN, EIN, or small amount): a plain digest of those can be
  brute-forced from the audit export. The integrity tag is a keyed HMAC
  (or equivalent) over the whole frozen preview, including the preview
  id; the key is not stored in the audit database. No HMAC key exists
  in the tree today. When this is built, the key lives in a secrets
  store, not in git, the app database, or the preview store; rotation
  is a named procedure (historical tags remain verifiable or are
  re-wrapped, and the old key is not destroyed until re-wrap or dual
  verification is complete); after the preview is purged, the index tag
  is not used as a way to recover the values. The frozen preview itself
  — the
  exact before and after — is retained in a separate, access-controlled
  store, referenced by confirmation id, for a stated retention window,
  so a reviewer with that access can reconstruct what changed. It is
  not written into the ordinary audit CSV or the per-answer chat audit
  link. After the retention window, the index row remains;
  reconstruction may then depend on the SoR. Ids in any retained
  preview are masked with `mask_ids` (the same rules as chat, not the
  older dashed-only audit redactor) for anyone who is not in the
  write-path audit role; `detail` is in scope; redaction cannot be
  disabled for these records when real client data is held. The
  following are future design criteria for that preview store, not
  existing behavior. The write-path audit role is a distinct role, not
  simply any signed-in user or the confirming user. Every privileged
  unmasked read is audited (who, when, which confirmation id). The
  store is not readable through the ordinary audit CSV, the chat audit
  link, or a list or export API without that role. The stored preview
  is encrypted at rest, or the default stored form is `mask_ids`-redacted
  and an unmasked reconstruct of the exact before and after is derived
  only in a break-glass path; the encryption or HMAC key is not in this
  store either. Neither option may store unmasked client values in
  plaintext at rest when real client data is held. If a break-glass
  path is used to reconstruct the exact before and after, it is limited
  to the write-path audit role or a narrower role, every use is audited
  as a privileged unmasked read (who, when, which confirmation id), and
  any unmasked material it holds is encrypted at rest with a key that
  is not stored in the preview store, the audit database, or git. The
  break-glass reconstruct is not an override that skips those gates.
  Its output is encrypted at rest or never persisted, so there is no
  plaintext unmasked sidecar. The retention window starts at apply
  time; its default
  duration is TBD-by-policy. At expiry the preview is deleted, verified
  by a count of 0 for that confirmation id, and the purge is audited.
  A failed purge is retried and does not leave a silent copy. The
  write-path audit is append-only (no update/delete API; preferably a
  hash chain or append-only store). A test: an audit index row for a
  write that touches an SSN field contains 0 unmasked 9-digit runs and
  0 unkeyed field-level digests of that SSN. Tests on the preview
  store itself: a non-privileged read of a preview that contains an
  SSN returns 0 unmasked 9-digit runs; a privileged read is logged;
  after purge, 0 preview bytes remain for that confirmation id. A
  reconstruct attempt without the write-path audit role is denied and
  logged.
- Preparing or saving a return in tax software is still a tax-form write
  and needs at least preview-and-confirm in the first slice. E-file, and
  any filing with a tax authority, stays out of that first slice. If it is
  added later, a "second confirmation" means a distinct step on the exact
  filing artifact being sent, not two clicks on the same preview. That bar
  is a product control, not a compliance claim.
- Money movement is denied in code: no connector, tool, workflow, or
  endpoint may originate a payment, ACH, wire, refund, or transfer. A
  "higher bar" than preview-and-confirm means a new design and a new
  Lookout review; changing the deny is not a settings flip.
- An automated hostile rehearsal covers at least: unconfirmed preview (SoR
  unchanged), cancel, expired or replayed confirm, a mutated payload after
  preview (must fail), prompt-injection or chat-"yes" auto-confirm (must
  fail), a write aimed at the wrong client (must fail), audit failure
  (write not applied), and a money-movement or e-file attempt (denied).

**Caveats**

- The current CPA demo has no write-back to any ledger, tax software,
  document system, or tax form. In-app writes (client list, uploads,
  deletes) are owner-only, authenticated, and out of scope for this item
  until they are brought under it; the client-list PUT is the first
  candidate. This item is not a reason to add external write-back to the
  demo, or to a future read-only books-review slice (not in this repo).
- Preview-and-confirm is the floor for writes, not the ceiling, for e-file
  and money movement.
- Confirmation expiry should be short (minutes, not days). Apply trusts
  the server clock, not the client.
- Write-path audit access and retention are a deliberate policy. The
  audit index rows are not shown through the ordinary per-answer chat
  audit link by default. The frozen preview is kept in a separate
  access-controlled store for a stated retention window that starts at
  apply time (duration TBD-by-policy) and is purged at expiry, not
  "keep forever in SQLite" by default.
- When per-client agents are built, a write is proposed and applied only
  for that client; the firm-wide layer cannot mint or confirm a preview
  for a client it does not hold.
- Confirmation fatigue (a burst of confirms) should be rate-limited or
  given a cooldown; that is named here, not designed.
- Implementation waits on Lookout's review of this tightened design, and
  on a later decision to add a write path at all.

## Related ideas not scheduled

Standing memory guidance from the same notes ("verify sources, make no
assumptions, use plain language, never invent facts") is prompt and review
policy, not a separate product surface. It is prompt-only and untested as
its own rule. When the firm-advisor layer is built, "verify sources" is
backed by the existing no-source refusal (`backend/routers/chat.py:53,658`
at `78302ca`); "never invent facts" is backed by the uncited-answer probe
above. It is not a substitute for the structural isolation criteria.

Other ideas from those notes (an engagement or return tracker,
guidance-consistency triage, a reviewer or evidence-gap pass) are larger
product surfaces and were not in the two items requested for this cut.
