# Chat data invariants

These rules are the must-never-break contract for Gantry chat data. Tests and
reviews should cite the rule number when a change touches conversations,
messages, documents, pins, personas, or exports.

Property tests in `backend/tests/test_chat_invariants.py` re-check every rule
after each step of a random two-user action sequence.

## Rules

1. A user can never read or write another user's conversations, messages,
   documents, pins, personas, or exports. After the user-ID migration, newly
   generated SQLite user IDs and their vector namespaces are not reused.
   Historical deleted IDs without retained audit or sequence evidence cannot
   be recovered.
2. After the integrity migration, SQLite does not reuse conversation or
   message IDs represented by live rows, retained sequences, quarantine rows,
   or recognized audit history; PostgreSQL identity sequences do not reuse
   generated IDs. A deleted ID from before migration that left no such evidence
   cannot be recovered, so this is not a guarantee over all historical IDs.
3. Deleting a conversation removes or makes unreachable all of its messages
   and attachments. No message row may remain whose `conversation_id` does not
   match a live conversation.
4. Every read or write of a conversation or message is scoped to its owner,
   and to the `created_at` of the row it targets where an ID could otherwise
   match a newer row.

## How the rules are enforced

- Rule 1 is an application rule. Handlers and services filter by the
  authenticated user on the same statement or transaction as the read or
  write. SQLite user IDs use `AUTOINCREMENT`, seeded above IDs in live rows
  audit history, Chroma collection names, and graph filenames. A pre-migration
  deleted ID absent from all retained sources cannot be inferred, so legacy
  Chroma collections must be quarantined before
  allowing new accounts to be created. Document vector hits are checked
  against current SQL ownership and the row creation timestamp.
- Rule 2 is a schema rule with a historical limit. SQLite
  `conversations` and `messages` use `AUTOINCREMENT`. Migration seeds
  `sqlite_sequence` and `chat_id_high_water` from IDs recoverable at that
  point, and later writes only raise those marks. PostgreSQL identity columns
  do not reuse generated values, and the same high-water table is seeded
  there. A pre-migration deletion absent from every retained ID source cannot
  be detected or guaranteed.
- Rule 3 is a schema rule. `messages.conversation_id` references
  `conversations.id` with `ON DELETE CASCADE`, and every SQLite connection
  sets `PRAGMA foreign_keys=ON`. Chat attachments live in the owner's
  Knowledge Vault; deleting a conversation drops that conversation's
  `document_scope` so those files are no longer reachable through the thread.
- Rule 4 is an application rule. Message inserts, history reads, export,
  search, pin, document-scope, persona assignment, and post-write reloads
  include owner (and `created_at` when the caller already observed the row).

## Related documents

- [Chat schema migration](chat-schema-migration.md) — rebuild, orphan report,
  and rollback.
- Issue 37 covers foreign keys and ID reuse. Issue 39 covers export scoping.
