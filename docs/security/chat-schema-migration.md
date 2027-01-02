# Chat schema migration (foreign keys and ID reuse)

This migration hardens `conversations` and `messages` so known deleted IDs are
not reused and messages cannot outlive their conversation. It supports the
rules in [invariants.md](invariants.md), especially rules 2 and 3. A
pre-migration deleted ID that left no retained sequence, audit, or quarantine
evidence cannot be recovered; ID reuse is not guaranteed against all
historical IDs.

Do not run this against a live database until a person has taken a backup.
This repository change does not migrate production data.

## What changes

### SQLite

- Every SQLite connection sets `PRAGMA foreign_keys=ON`.
- `conversations.id` and `messages.id` are rebuilt with `AUTOINCREMENT`.
- `messages.conversation_id` gains `REFERENCES conversations(id) ON DELETE CASCADE`.
- Existing conversation and message rows keep their current IDs and column
  values.
- Messages whose `conversation_id` does not match a live conversation are
  copied to `orphaned_messages` and then removed from `messages`. That
  quarantine keeps the original row data. Deleting or reattaching those rows
  is a separate step that a person must approve.
- If an ID to be quarantined already exists in its quarantine table, the
  migration aborts instead of discarding either row. Review the backup and
  resolve the collision before retrying.
- Conversations whose `user_id` no longer matches a live user, and their
  messages, are quarantined in `orphaned_conversations` and
  `orphaned_messages` before removal from the live tables. The migration logs
  both quarantined counts; no such rows are silently discarded.
- `sqlite_sequence` for `conversations` is seeded to the highest of live
  conversation IDs, quarantined conversation IDs, numeric
  `audit_events.resource_id` values for `resource_type='conversation'`, any
  previous sequence value, and the persisted `chat_id_high_water` mark. The
  `messages` sequence also includes quarantined message IDs and valid
  `detail.message_id` values from `chat.query` audit rows. Malformed audit
  details are skipped. `chat_id_high_water` is seeded from those same known
  IDs and is only raised afterwards by ORM conversation and message inserts,
  and by the chat service's conditional message insert. Raw SQL inserts do
  not invoke ORM listeners. A deleted highest ID is protected when a retained
  source records it.
- Dangling `conversations.persona_id` values are set to NULL (the same
  outcome as `ON DELETE SET NULL`); logs identify each conversation and old
  persona ID. `PRAGMA foreign_key_check` runs before commit; any remaining
  violation rolls the migration back.
- Custom indexes and triggers on `conversations` and `messages` are replayed
  from `sqlite_master` after the rebuild. Views and their triggers are saved
  and recreated, and a view referencing an old chat table aborts the
  migration. Autoindexes are recreated by SQLite.

### PostgreSQL

- `messages.conversation_id` is given `ON DELETE CASCADE` if it does not
  already have it.
- Identity / serial columns already do not reuse IDs; the migration does not
  rewrite those sequences.
- Orphaned messages and conversations whose owner no longer exists are
  quarantined the same way as on SQLite.

The API process runs the migration at startup after `create_all`, using the
same helpers as the other idempotent schema updates in `backend/dependencies.py`.
A database that already has the new constraints is left unchanged.

### User IDs and vector collections

- SQLite `users.id` is rebuilt with `AUTOINCREMENT`; the migration seeds
  `sqlite_sequence` from the highest live ID, existing sequence, every
  non-null audit actor `user_id`, `resource_id` values for user resources,
  and IDs found in Chroma collection names or quarantine metadata and graph
  filenames. PostgreSQL sequences are similarly raised using retained
  evidence; they must be ascending, non-cycling and use `CACHE 1`. Direct ID
  insertion or manual sequence resets are outside the guarantee.
- At startup, Gantry scans Chroma and graph filenames for ID evidence and
  queues orphan user collections for quarantine. A failed rename remains
  queued for retry. If evidence collection or sequence migration fails,
  existing users can still operate, but account creation returns 503. Restore
  access to Chroma and the data directory, then restart Gantry to retry.
  Legacy collections belonging to live users are not automatically renamed.
  After backing up both the database and Chroma, run
  `PYTHONPATH=. python3 -m backend.scripts.reindex_documents` to inspect the
  SQL-backed chunk inventory, then run it with `--apply` during maintenance.
  Like startup, `--apply` runs the chat integrity migration before the user ID
  migration, including quarantine of orphaned chat rows. Review the chat
  preflight below before applying it.
  The default JSON report lists affected user IDs and document IDs and filenames,
  never document contents. Treat filenames as sensitive and restrict report access.
  The apply step renames legacy collections into `quarantine_*` names and
  rebuilds active document collections from complete `document_chunks` rows
  joined to currently owned, ready SQL documents. It also creates the new chunk-cache
  table. No legacy collection is deleted.
- Before this chunk cache was introduced, document text existed only in
  Chroma, not in SQL. Those older documents are reported as requiring
  re-upload; their quarantined vectors are deliberately not copied because
  old collection/document IDs do not prove which account originally owned
  the chunks. Before quarantine begins, affected records are marked
  `needs_reupload` and the owner sees “Needs re-upload” in Knowledge Vault,
  even if a later collection rename fails. Retry `--apply` after resolving the
  failure. The owner should upload the original file again and may delete the
  old record. The report includes previously marked records on subsequent runs.
- Documents with a complete SQL chunk cache are marked `reindex_pending` before
  quarantine and display “Reindex pending” until their owner's replacement
  collection is built. If the rebuild fails, retry `--apply`; cached documents
  remain eligible and become ready after their collection is installed.
- Document search and chunk reads require an owned, ready SQL document and
  matching `user_id` and `created_at` metadata in the vector result. New
  uploads persist extracted chunks in SQL so later reindexing does not depend
  on the active vector collection.
- The command does not restore quarantined legacy collections to active names;
  their provenance cannot be verified. For a database schema rollback, restore
  the pre-migration database backup. Do not run either migration against
  production before a person has taken and verified backups.

## Before you migrate a live database

1. Stop writers, or stop Gantry.
2. Take a SQLite backup with the procedure in the [runbook](../runbook.md),
   or a PostgreSQL dump if that is the configured `DATABASE_URL`.
3. Run the read-only preflight against a copy of the backup, not the live
   file. Dry-run reports orphaned messages, conversations and messages with a
   missing user, dangling `persona_id` values, and current foreign-key check
   rows. Message reports contain IDs only, not content or sources. The
   preflight does not change the database:

   ```bash
   PYTHONPATH=. python3 -c "
   from backend.database import get_engine
   from backend.chat_schema import migrate_chat_integrity
   engine = get_engine('sqlite:////absolute/path/to/gantry-copy.db')
   report = migrate_chat_integrity(engine, dry_run=True)
   print(report)
   "
   ```

4. Review the report. The real migration quarantines orphaned messages and
   missing-owner conversations, and sets dangling `persona_id` values to
   NULL. It does not attach orphans to a conversation and it does not delete
   the quarantine tables.

## Apply

Startup applies the migration automatically. To apply it to a copy:

```bash
PYTHONPATH=. python3 -c "
from backend.database import get_engine
from backend.chat_schema import migrate_chat_integrity
engine = get_engine('sqlite:////absolute/path/to/gantry-copy.db')
migrate_chat_integrity(engine)
"
```

Confirm:

- `PRAGMA foreign_keys` is `1` on a new SQLite connection.
- `sqlite_master.sql` for `conversations` and `messages` contains
  `AUTOINCREMENT`.
- `PRAGMA foreign_key_list(messages)` shows `ON DELETE CASCADE`.
- Row counts for conversations and non-orphaned messages match the backup.
- Any previously orphaned messages are in `orphaned_messages`.
- Conversations with deleted owners are in `orphaned_conversations`; their
  messages are in `orphaned_messages`.
- `PRAGMA foreign_key_check` returns no rows.
- `chat_id_high_water` holds the conversation and message marks, and the next
  IDs exceed those marks. Pre-migration deleted IDs absent from live rows,
  retained sequences, quarantine tables, and recognized audit history cannot
  be inferred. A develop-style ORM cascade that deletes the highest
  conversation and its messages, with no remaining audit row, is one such
  case.

## Rollback

The supported rollback is restore from the backup taken before the migration.
A code rollback alone does not undo `AUTOINCREMENT` or the new foreign key.

1. Stop Gantry.
2. Restore the pre-migration database file or dump with the runbook restore
   procedure.
3. Start the previous application revision.

If a person later decides the quarantined rows should be discarded, that is a
separate approved cleanup of `orphaned_messages` and
`orphaned_conversations`. Do not drop those tables as part of the schema
migration.

## Tests

`backend/tests/test_chat_schema.py` builds a SQLite database with realistic
users, conversations, messages, pins, personas, document scope, and
pre-existing orphaned messages, then asserts that the migration keeps live
rows, quarantines orphans, enables cascading deletes, and refuses ID reuse.
The same module runs the PostgreSQL path when `GANTRY_TEST_POSTGRES_URL` is
set.
