# Runbook

This runbook covers the repository's guarded Docker Compose deployment.
Commands assume Docker Compose v2 and a configured local `.env`. Never put
credentials or `.env` contents in logs, tickets, or commits.

## Deploy and operate

1. Copy `.env.example` to `.env` and configure the required settings. The
   runner and apply services require distinct values for
   `GANTRY_RUNNER_TOKEN` and `GANTRY_APPLY_TOKEN`, each at least 32 characters.
2. Inspect the planned setup, then start through the isolation gate:

   ```bash
   ./scripts/gantry-start --dry-run
   bin/gantry start
   ```

3. Open `http://localhost:3002`. To include the local Ollama profile, use
   `bin/gantry start --ollama` and follow [local model setup](local-testing.md).

Use the guarded CLI for routine operations:

```bash
bin/gantry status
bin/gantry logs
bin/gantry restart
bin/gantry stop
```

Do not use plain `docker compose up`, `start`, or `restart`; those skip the
network-isolation gate. `bin/gantry rebuild` restarts via the guarded startup
script; it does not explicitly rebuild images.

The nginx and Caddy files in `deploy/tls/` are samples for a separate proxy.
The nginx API location must allow at least the application's 25 MiB upload
limit; the provided sample sets `client_max_body_size 32m`. The Compose web
proxy allows 50 MiB. A separate live proxy is not configured by this repo.
See [TLS fronting notes](tls-front.md).

## Roll back an application release

There is no automated release rollback command. Keep a known-good source
revision and a database backup before deploying. To return to an earlier
revision in a checkout:

```bash
git checkout <known-good-revision>
GANTRY_GATE_OK=1 docker compose build
bin/gantry start
```

The explicit gate variable above is for image build configuration only; start
the services through `bin/gantry`. A code rollback does not roll back database
changes. **UNVERIFIED:** compatibility of a database with an arbitrary older
revision; test restoration before relying on it.

## SQLite backup

The Compose API stores its SQLite database in the persistent `gantry-data`
volume at `/app/data/gantry.db`. Use SQLite's backup API to get a consistent
copy while the service is running, then copy that file out of the volume:

```bash
mkdir -p "$HOME/gantry-backups"
GANTRY_GATE_OK=1 docker compose exec -T gantry-api python -c \
  'import sqlite3; source=sqlite3.connect("/app/data/gantry.db"); target=sqlite3.connect("/app/data/gantry.db.backup"); source.backup(target); target.close(); source.close()'
GANTRY_GATE_OK=1 docker compose cp gantry-api:/app/data/gantry.db.backup \
  "$HOME/gantry-backups/gantry-$(date +%F-%H%M%S).db"
```

Keep backups outside the repository and test that they open before depending
on them. Chroma data, if configured, is external to this Compose stack and
needs its own backup procedure.

## Chat schema migration

On startup the API enables SQLite foreign keys and runs the user-ID and chat
integrity migrations. SQLite user IDs are rebuilt with `AUTOINCREMENT`,
seeded from live and audited IDs, pending cleanup IDs, Chroma collection names
(including recognized quarantines), and graph filenames. PostgreSQL user
sequences must be ascending, non-cycling, and use `CACHE 1` for safe reseeding.
The chat migration rebuilds `conversations` and `messages` with `AUTOINCREMENT`,
adds `ON DELETE CASCADE` from messages to
conversations, quarantines pre-existing orphaned messages into
`orphaned_messages`, and clears dangling `conversations.persona_id` values.
Back up the live database first, then run the read-only preflight on a copy.
Do not drop quarantine tables without separate human review.

Before accepting new accounts, startup scans Chroma and the graph data directory,
updates the user sequence, and queues orphaned Chroma collections for quarantine.
If scanning, sequence migration, or queueing fails, existing users can still
sign in, but account creation returns HTTP 503. Check Chroma, data directory
access, and sequence configuration, then restart Gantry to retry; inspect the
startup error type in the logs.
Individual failed quarantine renames remain queued and are retried on startup or
subsequent cleanup. Do not remove the queue or quarantine data without review.

Stop Gantry and all writers, take both database and Chroma backups, and run
the chat preflight against a copy. Then inspect the reindex plan and apply it
before restarting Gantry or allowing new accounts to be created:

```bash
PYTHONPATH=. python3 -m backend.scripts.reindex_documents
PYTHONPATH=. python3 -m backend.scripts.reindex_documents --apply
```

Apply mode migrates SQLite user IDs, preserves legacy Chroma collections
under quarantine, and rebuilds active document collections from SQL-backed
chunks. The dry run lists document IDs and filenames requiring re-upload by
user. Apply marks these documents as needing re-upload; their owners must
upload them again. Never run apply before the backup and
preflight review. Full migration and rollback details are in
[chat schema migration](security/chat-schema-migration.md).

## Restore SQLite

Stop Gantry before replacing the active database. The following uses the
existing backend image, the Compose volume label, and the API's unprivileged
user. It expects exactly one matching data volume; stop if the check fails.

```bash
bin/gantry stop
DATA_VOLUME="$(docker volume ls -q --filter label=com.docker.compose.volume=gantry-data)"
test "$(printf '%s\n' "$DATA_VOLUME" | sed '/^$/d' | wc -l)" -eq 1
docker run --rm --network none --user 10001:10001 \
  -v "$DATA_VOLUME:/app/data" \
  -v "$PWD/gantry-backup.db:/restore.db:ro" \
  nebulus-gantry-backend:local \
  python -c 'import sqlite3; source=sqlite3.connect("/restore.db"); target=sqlite3.connect("/app/data/gantry.db"); source.backup(target); target.close(); source.close()'
bin/gantry start
```

Replace `gantry-backup.db` with the selected backup file. Confirm login and
application health after restart. **UNVERIFIED:** this restore procedure has
not been exercised against a production volume.

## Common failures

| Symptom | Check |
|---|---|
| Startup refuses to continue | Read the isolation-gate output and `data/gantry-start.log`; do not bypass the gate to make a deployment work. |
| Runner/apply token validation fails | Configure distinct values of at least 32 characters for both required settings; do not share their values. |
| UI loads but chat is unavailable | The Compose text-model URL is empty by default. Configure a reachable OpenAI-compatible endpoint or use the local Ollama profile. |
| Vision upload times out or reports a missing model | Start the local vision model, check its configured URL/model, and allow time for a cold load. |
| Upload returns HTTP 413 | Backend document limit is 25 MiB. Increase the applicable proxy body limit; the repository TLS nginx sample uses `client_max_body_size 32m`. |
| Document search has no vector results | Chroma is not started by Compose. Check the configured Chroma service and URL. |
| Task preview or approval is denied | Task changes are admin-only. Check the signed-in user's role and preview state. |
| Login fails behind HTTPS proxy | Check the proxy's forwarded-protocol handling and `HTTPS_ENABLED`; use the [TLS notes](tls-front.md). |
