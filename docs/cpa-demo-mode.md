# CPA demo mode

One runtime switch turns a normal Gantry instance into the CPA demo profile. It is a
profile, not a fork: the same code and build serve both, and the flag only changes what
the UI shows.

## Switches

| Variable | Default | Effect |
|---|---|---|
| `GANTRY_DEMO_MODE` | off | `true`, `1` or `yes` (any case) turns on the CPA demo profile. Anything else, or unset, leaves Gantry unchanged. |
| `GANTRY_DEMO_FIRM_NAME` | empty | Fictional firm name for the demo welcome screen and header. Empty shows no firm name. Never use a real firm or client. The demo uses `Sample & Co. CPAs` (quote it in an env file). |

Both are read from the backend's environment at startup and served, read-only and without
authentication, by `GET /api/config`:

```json
{"demo_mode": true, "demo_firm_name": "Sample & Co. CPAs"}
```

The frontend fetches this on load, so an instance can switch profiles with an env change
and a backend restart, without rebuilding the frontend. If the fetch fails the UI stays in
the normal (non-demo) profile.

## What the flag changes

With the flag off, every item below stays exactly as it is in normal Gantry.

- **Dev chrome (non-admins only).** No Situation Map toggle or panel (so no Halt All or
  Daily Budget), no model picker (messages go out with no model override, so the
  instance's configured model is used), no Orchestrator tab, and `/orchestrator` redirects
  home. Admins keep all of it for setup.
- **Model override (always on, not tied to the flag).** The API ignores the `model` field
  of a chat message from a non-admin, in demo mode and in normal Gantry alike, so only an
  admin can trigger a server-side model switch. With the flag off a non-admin still sees
  the model picker, but the instance's configured model answers.
- **Starter cards.** Four questions over Client Files replace the four code cards. The copy
  lives in `frontend/src/demo/cpaStarterCards.json`, which the rehearsal script reads too.
- **Client Files.** The Knowledge Vault pane is labeled "Client Files" and starts open.
- **Persona prompt.** The chat system prompt says "Client Files" instead of "Knowledge Vault"
  to match the pane. The stored persona and the flag-off prompt are unchanged.
- **Audit link.** Each saved assistant answer has a "View audit entry" link that opens its
  `chat.query` row (your own answers only). See `docs/audit-log-and-citations.md`.
- **White-label.** The welcome screen shows `GANTRY_DEMO_FIRM_NAME` (if set) above the
  greeting and a small "Powered by West AI Labs" line; the header shows the firm name next
  to the product mark. No logos, and no IRS, SOC 2, Safeguards or HIPAA claims anywhere in
  the demo UI.
- **Welcome copy.** The subtitle is "Your data stays on your own hardware" and the
  motorcycle emoji becomes the Gantry mark. There is deliberately no offline or "network
  not required" badge until a pulled-network rehearsal passes.

## Client separation (default-deny)

In demo mode a question reaches retrieval and the model only when its scope is known.

| What the question names | What happens |
|---|---|
| Exactly one client in the manifest (or a household plus its LLC, when each lists the other in `may_share_with`) | Retrieval is limited to that client's documents (plus any `include_files` and shared documents), under the client floor. |
| No name, with a strong firm-wide cue ("which clients", "who else", "client", "firm") | Retrieval is limited to the firm roll-up documents (`firm_documents`), under the normal floor (`GANTRY_MIN_SOURCE_SIMILARITY`). |
| A pronoun follow-up after a bound client, even if it also says "any" or "other" | The bound client's files, under the client floor. Weak cues ("any", "other") are firm-wide only when no client is bound. |
| An unknown name (any case, possessive or ALL-CAPS), a partial name, two clients that may not share, or no name and no cue | Refused before retrieval, with no model call: a clarifying question or "I don't have files for that client". Audit refusal codes: `unknown_client`, `confirm_client`, `ambiguous_client`, `multiple_client`, `no_client`. |
| A scoped collection with no manifest | Refused (`no_manifest`). Fails closed. |

- **Follow-ups.** The binding is recomputed from the stored user turns (no extra column). A
  pronoun follow-up keeps the client through a confirm, an ambiguous reply or a two-client
  turn; a follow-up after a declined or unresolved turn asks again and never goes firm-wide.
  A follow-up that names a person or company that is not the bound client (or its allowed
  share) — including lowercase, sentence-initial and ALL-CAPS forms — is refused or confirmed,
  never inherited. Terse bound follow-ups are embedded with the client's name.
- **Unicode.** The question and the manifest aliases are NFKC-normalised, and format characters
  (zero-width, bidi) are stripped, before matching. Mentions and unknown-name checks share one
  string and one set of offsets, so a length-changing case-fold cannot hide an unknown name.
- **Client floor.** `GANTRY_CLIENT_MIN_SIMILARITY` (default 0.39, never above the global floor).
  On the recorded corpus, on-topic client questions score 0.41 and up; the six recorded off-topic
  asks that only name a client score 0.35-0.378 and stay under the floor. The floor is a quality
  gate, not a hard boundary: other off-topic asks (a joke, "what's for dinner") can still score
  above 0.39 and reach the model, which is limited to that client's files and told to answer only
  from the sources. Recorded in `scripts/fixtures/cpa_floor_calibration.json` (`client_scoped`) and
  pinned by `backend/tests/test_cpa_floor_calibration.py`. Re-record after any corpus, manifest or
  embedding change.
- **Isolation follows the manifest, not the flag.** In any thread whose collection has a
  manifest: no long-term-memory or graph context, no history replay (the model sees the system
  prompt and the current question), and SSN/ITIN/EIN-shaped numbers are masked in the question,
  the sources, the chunk viewer and document search (`backend/services/id_mask.py`).
- **Not claimed.** Per-staff authorization (who on the firm may open which client) and
  retention/purge controls are not built. The manifest is a convenience for the demo, not an
  access-control system.

### Migration and rollback

The only schema change is the `client_manifests` table (created on startup by `create_all`; no
data migration). To roll back, deploy the previous build and, if you want the table gone,
`DROP TABLE client_manifests;` (nothing else references it). Deleting a user through the admin
route removes that user's manifest rows; manifests whose collection no longer exists can be
dropped with `DELETE FROM client_manifests WHERE collection_id NOT IN (SELECT id FROM collections);`.

## Seeding the demo instance

`scripts/cpa_demo_seed.py` resets an instance for the walkthrough. It is re-runnable, a dry
run by default, and logs every step (default `cpa_demo_seed.log`, or `--log`). It talks only
to the instance API, so its changes are audited. It refuses to write unless
`GET /api/config` reports `demo_mode: true`, and refuses a non-loopback target unless
`--yes` is given and the URL is https.

```bash
# placeholders: use your instance's backend URL and your own password files
export GANTRY_SMOKE_URL=http://127.0.0.1:<backend-port>
export GANTRY_SMOKE_PASSWORD_FILE=<file holding the admin password>
export GANTRY_DEMO_USER_PASSWORD_FILE=<file holding the walkthrough user's password>
# plan only (reads, no writes)
python scripts/cpa_demo_seed.py --log <path>/cpa_demo_seed.log
# then make the changes
python scripts/cpa_demo_seed.py --apply --log <path>/cpa_demo_seed.log
```

The admin and the walkthrough user must be different accounts: if `--user-email` is the admin's
own address the script refuses (dry run and `--apply`) rather than demote the admin, and it never
changes the last remaining admin to a user.

It makes sure that:

1. The walkthrough user is a non-admin, `sarah.chen@gantry-demo.example.com`, shown as
   "Sarah Chen, CPA". The account is created if missing, and its name and role are fixed if
   they differ.
2. No account is shown as "Demo Admin". The setup admin is renamed "Setup Admin" and stays
   an admin for setup only; don't use it for the walkthrough.
3. Leftover threads owned by the admin or by the walkthrough user are deleted only when the
   title starts with `Moto`, `Smoke` or `Probe`, or is just `test`, `tests`, `testing` or
   `debug` (optionally numbered). A title that merely contains the word ("Safe-harbor test",
   "Attestation prep", "Contest notes") is kept. The dry run lists each thread it
   would delete (owner, id, title) in the log. Other users' threads are never touched.
4. The walkthrough user has a `SAMPLE Clients (synthetic)` collection with every
   `scripts/fixtures/cpa_demo_samples/SAMPLE_*.txt` file. Missing files are uploaded. A
   same-named document whose content differs from the repo file is replaced (deleted, then
   re-uploaded; the plan shows `replace_sample`). Content is compared by the server's hash
   when the API reports one, otherwise by byte size (`file_size`), which is what
   `GET /api/documents` returns today.
5. Any collection whose name doesn't read as synthetic is reported, never deleted.

Passwords come only from files and are never printed. The script never opens the Gantry
database or `.env` files. Set `GANTRY_SEED_FORBIDDEN_ROOTS` (an `os.pathsep`-separated list of
directories) to make it refuse to read from, say, another checkout on the same host.

### Live redeploy: stale sample copies

An instance seeded before the payer rename holds an older `SAMPLE_whitfield_irs_cp2000_2024.txt`
(its Reason line names a real-sounding catering company instead of "Sample Catering Co.
(fictional)"); the 2025 Form 1040 summary and the engagement letter also changed.

- **Walkthrough user's SAMPLE collection: nothing to do by hand.** The seed compares each
  uploaded document with the repo file (byte size today; a content hash if the API ever reports
  one) and replaces a same-named copy that differs (`replace_sample`: delete, then upload). Read
  the dry-run plan first; it should list `replace_sample` for those three files and nothing for
  the unchanged ones. An edit that keeps the exact byte size would be missed.
- **Any other account that uploaded samples (the setup admin, earlier smoke runs): do this by
  hand.** The seed only touches the walkthrough user's collection. Sign in as that account, list
  `GET /api/documents?collection_id=<id>`, compare each `file_size` with
  `wc -c < scripts/fixtures/cpa_demo_samples/<file>` from the commit being deployed, and delete
  the differing copies in Client Files or with `DELETE /api/documents/<id>` (opening a document
  to check the payer is recorded in the audit log). Written down for the operator; nothing runs
  it automatically.
- After reseeding, re-run `scripts/cpa_demo_smoke.py calibrate`, because the corpus changed.

## Rehearsal

Run `scripts/cpa_demo_rehearse.py --apply` before every demo. See "Run this before every
demo" in `docs/audit-log-and-citations.md`.
